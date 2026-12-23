"""Ancilla 自身の受信箱を見に行き、持ち主からの依頼のメールを仕事（job）にする。

メールの中身は外からの入力。ここでやるのは次の 4 つだけで、メールを承認として扱うことはない。
  1. 認証コードなどのメール: AI に渡さず、通知だけ（件名と差出人。数字は伏せる）。
  2. 確認済みの持ち主から、送信元の認証（DKIM・SPF・DMARC）に通ったメール: 仕事にする。
  3. 持ち主を名乗るが認証に通らないメール: 仕事にせず、警告を通知する。
  4. それ以外（知らない差出人、Cc など）: 仕事にも返信にもせず、届いたことだけ通知する。
処理したメールは mail_inbox に記録して既読にする（Ancilla 専用の受信箱なので、読み書きで開く）。
"""

from __future__ import annotations

import re
import threading
from contextlib import closing
from datetime import datetime
from email.utils import getaddresses

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.heartbeat import db
from ancilla_bot.mail import agent
from ancilla_bot.mail import tools as mt

MAX_PER_ROUND = 20
MAX_BODY = 4000
MIN_POLL = 30
MAX_BACKOFF = 900  # 失敗が続いたときの待ちの上限（15 分）
_METHOD = re.compile(r"(dkim|spf|dmarc)(?:/\d+)?=([a-z]+)", re.I)  # 各結果の頭の method[/version]=result


def _strip_cfws(s: str) -> str:
    """コメント（入れ子あり）と引用符の文字列を消す。送り手が書ける文字（MAIL FROM の local part など）はここに入る。"""
    out, depth, quoted, esc = [], 0, False, False
    for ch in s:
        if esc:
            esc = False
        elif ch == "\\" and (quoted or depth):
            esc = True
        elif quoted:
            quoted = ch != '"'
        elif ch == "(":
            depth += 1
        elif depth:
            depth -= ch == ")"
        elif ch == '"':
            quoted = True
            out.append('""')
        else:
            out.append(ch)
    return "".join(out)


def _results(top: str) -> tuple[str, dict[str, set[str]]]:
    """(authserv-id, {method: {result}})。RFC 8601 の形どおり、; で区切った各部分の頭の method=result だけを読む
    （smtp.mailfrom=dmarc=pass@… のような、値の中の文字は数えない）。"""
    parts = _strip_cfws(top).split(";")
    head = parts[0].split()
    found: dict[str, set[str]] = {}
    for part in parts[1:]:
        tok = part.split()
        if tok and (m := _METHOD.fullmatch(tok[0])):
            found.setdefault(m.group(1).lower(), set()).add(m.group(2).lower())
    return (head[0].lower() if head else ""), found


def poll_sec() -> int:
    try:
        return max(MIN_POLL, int(settings.get("ANCILLA_AGENT_MAIL_POLL_SEC")))
    except (TypeError, ValueError):
        return 120


def authserv_id() -> str:
    """受け取る側（Ancilla のメールの提供元）が Authentication-Results の先頭に書く名前（例: mx.google.com）。空なら照らせない。"""
    return (settings.get("ANCILLA_AGENT_MAIL_AUTHSERV_ID") or "").strip().lower()


def _authenticated(msg) -> bool:
    """いちばん上の Authentication-Results（受け取った提供元が最後に足すもの）が、設定した受け取り側の名前で始まり、
    dkim・spf・dmarc が 3 つとも pass のときだけ True。名前が未設定なら常に False（照らせないので仕事にしない）。
    提供元がヘッダを足さないと、いちばん上は送り手が書いたものになる。名前で照らすのはそのため。下の方のヘッダは見ない。
    """
    pinned = authserv_id()
    if not pinned:
        return False
    try:
        hdrs = msg.get_all("Authentication-Results") or []
        top = " ".join(str(hdrs[0]).split()) if hdrs else ""
    except Exception:  # 壊れたヘッダ
        return False
    aid, found = _results(top)
    # dkim は署名ごとに結果が出るので、1 つ pass があればよい（送り手が別の署名を足せても、揃うかは dmarc が見る）
    return aid == pinned and all("pass" in found.get(k, ()) for k in ("dkim", "spf")) and found.get("dmarc") == {"pass"}


def _auto_reply(msg) -> bool:
    """自動の返信（不在の返事など）。仕事にすると、返事のたびに仕事が増える（RFC 3834 の Auto-Submitted）。"""
    v = mt._h(msg, "Auto-Submitted").lower()
    return bool(v) and v != "no"


def _from_owner(msg) -> bool:
    """差出人がちょうど 1 人で、確認済みの持ち主のアドレスと同じ。"""
    me = agent.owner()
    if not me:
        return False
    try:
        addrs = [a.strip().lower() for _n, a in getaddresses([str(h) for h in msg.get_all("From", [])]) if a.strip()]
    except Exception:
        return False
    return len(addrs) == 1 and addrs[0] == me


def _notify(message: str, level: str, title: str, category: str = "mail") -> None:
    try:
        from ancilla_bot.notifications import append_notification

        append_notification(message, source="email", level=level, category=category, title=title)
    except Exception as e:
        logger.warning("agent mail notify failed: {}", type(e).__name__)


def _claim(key: str) -> bool:
    """処理済みの記録を足す。すでにあれば False（もう動かない）。"""
    db.ensure_schema()
    with closing(db._conn()) as c, c:
        cur = c.execute("INSERT OR IGNORE INTO mail_inbox (msg_key, handled_at) VALUES (?, ?)", (key, datetime.now().isoformat(timespec="seconds")))
        return cur.rowcount == 1


def _unclaim(key: str) -> None:
    with closing(db._conn()) as c, c:
        c.execute("DELETE FROM mail_inbox WHERE msg_key = ?", (key,))


def _create_job(uid: str, msg, body: str) -> int:
    content = (
        f"メールのid: {uid}\n件名: {mt._h(msg, 'Subject')[:200]}\n受信日時: {mt._h(msg, 'Date')[:80]}\n本文:\n"
        + body[:MAX_BODY] + ("\n…（長いため途中まで）" if len(body) > MAX_BODY else "")
    )
    return db.create_user_task("job", content, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), owner="mail", source="mail")


def _handle(uid: str, msg) -> None:
    subject = mt._h(msg, "Subject")
    body = mt._body(msg)
    who = mt.parseaddr(mt._h(msg, "From"))
    if mt._is_otp(subject, body):
        mt._notify_withheld(uid, msg, agent.ITEM)
    elif _auto_reply(msg):
        logger.info("agent mail: uid {} は自動の返信なので仕事にしない", uid)
    elif _from_owner(msg):
        if _authenticated(msg):
            _create_job(uid, msg, body)
        elif not authserv_id():
            _notify(f"持ち主からのメールを仕事にしませんでした（受け取り側のサーバー名 ANCILLA_AGENT_MAIL_AUTHSERV_ID が未設定のため）: {mt._strip_digits(subject)[:80]}",
                    "info", "メールの依頼を受けるには設定が要ります")
        else:
            _notify(f"持ち主のアドレスを名乗るメールが、送信元の認証（DKIM・SPF・DMARC）に通りませんでした: {mt._strip_digits(subject)[:80]}", "warning", "認証に通らないメール")
    else:
        _notify(f"Ancilla 宛てにメールが届きました: {mt._strip_digits(who[0] or who[1])[:60]}・{mt._strip_digits(subject)[:80]}", "info", "Ancilla 宛てのメール",
                category="mail-inbox")  # 急ぎではないので、まとめに回る


def poll_once() -> int:
    """未読を古い順に最大 20 通処理する。処理した数を返す。受信箱の失敗は例外のまま（呼び出し側が待ちを延ばす）。
    1 通の処理の失敗は記録を戻して未読のまま残し（次の回にやり直す）、ほかのメールは続ける。"""
    n = 0
    with mt._connect(agent._acct()) as m:
        typ, _ = m.select("INBOX")  # 読み書き。処理したら既読にする
        if typ != "OK":
            raise mt.MailError("受信箱を開けません。")
        typ, data = m.response("UIDVALIDITY")
        validity = (data[0] or b"0").decode() if typ == "UIDVALIDITY" and data else "0"
        typ, data = m.uid("SEARCH", None, "UNSEEN")
        if typ != "OK":
            raise mt.MailError("メールを検索できません。")
        for uid in sorted((u.decode() for u in (data[0] or b"").split()), key=int)[:MAX_PER_ROUND]:
            got = mt._fetch(m, uid)
            if got is None:
                continue
            msg = got[0]
            key = mt._h(msg, "Message-ID") or f"{validity}:{uid}"
            if _claim(key):
                try:
                    _handle(uid, msg)
                except Exception as e:  # 1 通が壊れていても、後ろのメールを止めない
                    _unclaim(key)
                    logger.warning("agent mail: uid {} の処理に失敗（次の回にやり直す）: {}", uid, type(e).__name__)
                    continue
                n += 1
            m.uid("STORE", uid, "+FLAGS", r"(\Seen)")
    return n


def _delay(fails: int) -> float:
    return min(poll_sec() * 2**fails, MAX_BACKOFF) if fails else poll_sec()


def run(stop: threading.Event) -> None:
    fails = 0
    while not stop.is_set():
        if agent.configured():  # 設定が外れたら何もせず待つ（毎回確かめる）
            try:
                poll_once()
                fails = 0
            except Exception as e:  # パスワードを含みうるものは出さない。型と短い文だけ
                fails += 1
                logger.warning("agent mail poll failed: {}: {}", type(e).__name__, str(e)[:100] if isinstance(e, mt.MailError) else "")
        stop.wait(_delay(fails))
