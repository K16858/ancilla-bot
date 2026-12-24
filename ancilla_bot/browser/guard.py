"""browser_click / browser_type / browser_fill_secret の判定と承認カード。

同じサイトは 1 回の承認で、その会話（その仕事）の間だけ続けられる。買い物・支払い・金融・SNS らしいサイトと
慎重モードは毎回カード。お金とアカウントの確定ボタンは、どのモードでも承認があっても押さない。
判定に使う事実は、今のページから Core が読む（session.inspect）。
保管庫の値を入れる許可は、押す・打つ許可とは別で、項目とサイトの組ごと。値はここでは扱わない（名前だけ）。
"""

from __future__ import annotations

import json
import re
import unicodedata
from contextvars import ContextVar
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from ancilla_bot import settings, vault
from ancilla_bot.browser.session import SESSION, BrowserError
from ancilla_bot.core.run_context import approved_card, run_task_id, run_thread
from ancilla_bot.runtime import policy
from ancilla_bot.runtime.rules import active_permit, create_permit, match_rule

OPS = {"browser_click": "click", "browser_type": "type", "browser_fill_secret": "secret"}
PERMIT_HOURS = 2
# 承認カードと、操作の直前の今のページとで、すべて同じでなければ操作しない
FACTS = ("op", "ref", "loader", "node", "kind", "site", "top", "element", "role", "raw", "text", "enter", "button", "item", "takes")

# hook が調べた相手。ツールか approval_card が 1 回だけ取り出す（SESSION は仕事と会話で共有なので置かない）
judged: ContextVar[dict | None] = ContextVar("browser_judged", default=None)

# ---- 押さないボタン ----
# ponytail: 名前の照合なので、アイコン・画像・変わった言い回しは通る。うっかりを止める柵で、保証ではない

_JA = re.compile(
    "購入する|購入を確定|購入を完了|今すぐ購入|今すぐ買う|注文する|注文を?確定|注文を送信|支払う|支払いを?(する|確定|実行)|決済(する|を?(確定|実行))|"
    "送金(する|を?(確定|実行))|振り?込む|振り?込み?を?(する|確定|実行)|入札する|出金する|チャージする|課金する|売却する|寄付する|"
    "(パスワード|暗証番号)を?(変更|再設定|リセット)する|(アカウント|登録)を?(削除|解約)(?!について|方法|の|とは)|退会する|(二|2)(段階|要素)認証を?(無効|解除|オフ)"
)
_JA_BUTTON = frozenset("購入 買う 決済 送金 振込 振り込み 入札 出金 売却 寄付".split())
_EN = re.compile(
    r"\b(?:buy (?:it )?now\b|place (?:your |my |an? )?(?:order|bid)\b|"
    r"(?:complete|confirm|submit) (?:your |my |the )?(?:order|purchase|payment|transfer)\b|"
    r"pay now\b|pay (?:with\b|[$€£¥]?\d)|confirm and pay\b|order now\b|send money\b|(?:transfer|wire|withdraw) (?:money|funds)\b|"
    r"(?:delete|close) (?:my |your |this )?account\b|(?:change|reset|update) (?:my |your )?password\b|"
    r"(?:disable|turn off|remove) (?:two|2)[- ]?(?:factor|step))"
)
_EN_BUTTON = frozenset("buy purchase pay donate bid transfer withdraw".split())


def fenced(role: str, name: str) -> bool:
    """押すと、お金かアカウントの取り返しのつかない操作が確定しそうな名前か。"""
    text = unicodedata.normalize("NFKC", name or "")
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")  # 見えない文字を挟んでも同じに読む
    squeezed, english = "".join(text.split()), " ".join(text.split()).lower()
    if _JA.search(squeezed) or _EN.search(english):
        return True
    return role == "button" and (squeezed in _JA_BUTTON or english in _EN_BUTTON)


def _fenced_target(t: dict) -> bool:
    """click は押す要素の名前、enter はフォームの送信ボタンの名前を見る。打つ文字は見ない（選択欄では、選ぶ選択肢の名前なので見る）。"""
    if t.get("op") == "click":
        return fenced(str(t.get("role", "")), str(t.get("raw", "")))
    if t.get("kind") == "select" and fenced("option", str(t.get("text", ""))):
        return True
    return bool(t.get("enter")) and fenced("button", str(t.get("button", "")))


# ---- 毎回確認するサイト ----
# 多めに当たってよい（カードが増えるだけ）

_BRANDS = frozenset(
    "amazon rakuten paypal ebay mercari yodobashi zozo aliexpress alibaba temu shein etsy walmart shopify qoo10 booth "
    "smbc mufg mizuho sbi jcb visa mastercard americanexpress stripe wise revolut coinbase binance bitflyer "
    "twitter facebook instagram tiktok linkedin threads reddit youtube pinterest tumblr snapchat telegram whatsapp discord "
    "mastodon bsky mixi weibo".split()
)
_WORDS = (
    "bank pay card securities shop store wallet coin credit loan money finance invest trade crypto insurance "
    "checkout billing cart market mall auction social"
).split()
_DOMAINS = ("x.com", "fb.com", "line.me")


def _domain(entry: str) -> str:
    host = urlsplit(entry if "//" in entry else f"//{entry}").hostname or ""
    host = host.lstrip("*.").rstrip(".")  # *.example.com と書いても同じ
    try:
        return host.encode("idna").decode()  # CDP の出どころは punycode
    except UnicodeError:
        return host


def sensitive(origin: str) -> bool:
    host = (urlsplit(origin).hostname or "").rstrip(".")
    if not host or any(label in _BRANDS for label in host.split(".")) or any(w in host for w in _WORDS):
        return True
    own = [d for d in (_domain(x.strip()) for x in (settings.get("ANCILLA_BROWSER_ASK_SITES") or "").split(",") if x.strip()) if d]
    return any(host == d or host.endswith("." + d) for d in (*_DOMAINS, *own))


# ---- 判定 ----

def _scope() -> str:
    """許可の範囲。仕事は task:<id>、会話は conversation:<スレッド>。分からなければ空（許可は使わず、作らない）。"""
    if (tid := run_task_id.get()) is not None:
        return f"task:{tid}"
    thread = run_thread.get()
    return f"conversation:{thread}" if thread is not None else ""


def _rule(name: str = "") -> str:
    r = match_rule(name, "external_write")
    return r["verdict"] if r else ""


def _keep(name: str, t: dict) -> bool:
    """この承認の後、同じサイトを確認なしで続けてよいか。"""
    from ancilla_bot.runtime.persona import tool_requires_approval_by_persona

    return bool(
        t.get("scope") and policy.approval_mode() != "careful" and _rule(name) in ("", "allow")
        and not tool_requires_approval_by_persona(name)
        and not sensitive(t["site"]) and not sensitive(t["top"])
    )


def _call(args: dict[str, Any]) -> tuple[Any, Any, Any]:
    """(ref, text, enter)。省略と null は同じ。"""
    return args.get("ref"), args.get("text") or "", args.get("enter") or False


def _same_call(name: str, args: dict[str, Any], t: dict) -> bool:
    if t.get("name") != name:
        return False
    if t.get("op") == "secret":  # モデルが item を省いたときは、判定で決めた項目
        return t.get("ref") == args.get("ref") and args.get("item") in (None, "", t.get("item"))
    return (t.get("ref"), t.get("text"), t.get("enter")) == _call(args)


def _target(t: dict) -> str:
    """許可の対象。値を入れる許可と、押す・打つ許可は混ぜない。"""
    return f"browser-secret:{t['item']}@{t['site']}" if t.get("op") == "secret" else f"browser:{t['site']}"


def _pick_item(site: str, item: str | None) -> str:
    """このサイトに入れる保管庫の項目。ほかのサイトの項目の名前は出さない。"""
    names = vault.names_for(site)
    if item and item in names:
        return item
    if not item and len(names) == 1:
        return names[0]
    if not names:
        raise BrowserError(f"このサイトに使える保管庫の項目がありません。利用者に `ancilla vault set <名前> --for {site}` か、WebUI の接続ページの「保管庫」で追加してもらってください")
    raise BrowserError(f"item に、このサイトの項目名を指定してください: {', '.join(names)}")


def _inspect(op: str, **kwargs) -> tuple[dict, tuple]:
    """SESSION.lock を持って呼ぶ。ページから来る文は、ここで保管庫の値を伏せる（カードは保存される）。
    押さないボタンかは、伏せる前の名前で見て fenced に入れる。"""
    try:
        facts, where = SESSION.inspect(op, **kwargs)
        facts["fenced"] = _fenced_target(facts)
        for k in ("element", "raw", "button"):
            facts[k] = vault.scrub(facts[k])
        return facts, where
    except BrowserError:
        raise
    except Exception as e:  # 読めなければ操作しない
        raise BrowserError(f"ページを調べられませんでした（{type(e).__name__}）") from None


_FENCE_MESSAGE = "Error: お金やアカウントの確定にあたるボタンは押しません（どの承認モードでも）。利用者に自分で操作してもらってください（WebUI の「ブラウザ」で引き継げます）。"


def policy_hook(name: str, args: dict[str, Any], autonomous: bool) -> tuple[str, str]:
    judged.set(None)
    op = OPS[name]
    args = args if isinstance(args, dict) else {}
    with SESSION.lock:
        try:
            SESSION.refuse_if_held()  # 承認した後に引き継がれた操作も、ここで止める
        except BrowserError as e:
            return policy.DENY, f"Error: {e}"
    card = approved_card.get()
    if card is not None:  # 承認の後。今のページではなく承認した内容を見る（今のページとの照合はツールがする）
        if not _same_call(name, args, card):
            return policy.DENY, "Error: 承認した内容を確かめられないので、操作しません。browser_open で開き直してください。"
        if _fenced_target(card):
            return policy.DENY, _FENCE_MESSAGE
        if _rule() == "deny":
            return policy.DENY, f"Error: capability '{name}' is denied by your approval rule."
        return policy.ALLOW, ""
    ref, text, enter = _call(args)
    if not isinstance(ref, int) or isinstance(ref, bool) or not isinstance(text, str) or not isinstance(enter, bool):
        return policy.DENY, "Error: ref は整数、text は文字列、enter は true か false で指定してください。"
    item = args.get("item")
    if item is not None and not isinstance(item, str):
        return policy.DENY, "Error: item は文字列で指定してください。"
    with SESSION.lock:
        try:
            facts, _ = _inspect(op, ref=ref, text=text, enter=enter)
            if op == "secret":
                facts["item"] = _pick_item(facts["site"], item)
        except BrowserError as e:
            return policy.DENY, f"Error: {e}"
        finally:
            if SESSION.running():
                SESSION.touch()
    if facts.pop("fenced"):
        return policy.DENY, _FENCE_MESSAGE
    if autonomous and run_task_id.get() is None:
        return policy.DENY, "Error: 自律の実行では、仕事（job）のときだけブラウザを操作できます。"
    rule = _rule()
    if rule == "deny":
        return policy.DENY, f"Error: capability '{name}' is denied by your approval rule."
    scope = _scope()
    allowed = bool(
        scope and rule != "ask" and policy.approval_mode() != "careful"
        and not sensitive(facts["site"]) and not sensitive(facts["top"])
        and active_permit(_target(facts), scope)
    )
    judged.set({**facts, "name": name, "scope": scope, "allowed": allowed})
    if allowed:
        return policy.ALLOW, ""
    return policy.REQUIRE_APPROVAL, f"Error: capability '{name}' (external_write) requires approval."


def approval_card(name: str, args: dict[str, Any]) -> dict | None:
    t = judged.get()
    judged.set(None)
    if name not in OPS or not t or not _same_call(name, args, t):
        return None
    return {**{k: v for k, v in t.items() if k != "allowed"}, "keep": _keep(name, t)}


def approval_detail(name: str, args: dict[str, Any], created: datetime | None = None) -> str | None:
    if name not in OPS:
        return None
    card = args.get("_card")
    if not isinstance(card, dict):
        return ""
    lines = [f"サイト: {card['site']}" + (f"（開いているタブ: {card['top']}）" if card["top"] != card["site"] else ""),
             f"対象: {card['element']}"]
    if card["op"] == "type":
        lines.append(f"入力する文字: {json.dumps(card['text'], ensure_ascii=False)}")  # 改行でカードの行を作れないように
        if card["enter"]:
            button = f"送信ボタン: {json.dumps(card['button'], ensure_ascii=False)}" if card["button"] else "送信ボタンは見つかりません"
            lines.append(f"Enter を押します（{button}）")
    secret = card["op"] == "secret"
    if secret:
        lines.append(f"保管庫の項目: {card['item']}（値は表示しません）")
        if card["site"].startswith("http://"):
            lines.append("http のサイトなので、送るときに暗号化されません")
    if card["keep"]:
        who = "この仕事" if card["scope"].startswith("task:") else "この会話"
        does = "この項目を入れます" if secret else "操作を続けます"
        lines.append(f"承認すると、{who}の間、このサイト{'に' if secret else 'の'}{does}（最長{PERMIT_HOURS}時間）")
    else:
        lines.append("このサイトは毎回確認します。10分以上たつと画面が閉じるので、もう一度確認することがあります")
    return vault.scrub("\n".join(lines)) + "\n"


# ---- 実行 ----

def take_target(name: str, args: dict[str, Any]) -> dict:
    """ツールが操作してよい相手（承認カードか、確認なしでよいと判定したもの）。無ければ BrowserError。"""
    card, t = approved_card.get(), judged.get()
    judged.set(None)
    if card is None and t and t["allowed"] and _same_call(name, args, t):
        return t
    if card is None or not _same_call(name, args, card):
        raise BrowserError("承認されていない操作です")
    # 先に許可を作る。画面が変わっていてここで止まっても、仕事はやり直せる
    if card.get("keep") and _keep(name, card) and not active_permit(_target(card), card["scope"]):
        create_permit(_target(card), card["scope"], PERMIT_HOURS)
    return card


def locate(want: dict) -> tuple[dict, tuple]:
    """相手を今のページでもう一度調べ、何も変わっていないことを確かめる。SESSION.lock を持って呼ぶ。"""
    by = {"ref": want["ref"], "at": (want["loader"], want["node"])}
    try:
        facts, where = _inspect(want["op"], text=want["text"], enter=want["enter"], **by)
        if want["op"] == "secret":  # 項目がまだ、今のサイトに使えるか
            facts["item"] = _pick_item(facts["site"], want.get("item"))
    except BrowserError as e:
        raise BrowserError(f"{e}（操作していません。browser_open で開き直してください）") from None
    if facts["fenced"] or any(facts.get(k) != want.get(k) for k in FACTS) or _scope() != want["scope"]:
        raise BrowserError("確認した後で画面の内容が変わったので、操作していません。browser_open で開き直してください")
    return facts, where
