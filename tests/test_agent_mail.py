"""Ancilla 自身のメール: アカウント・持ち主の確認・読む・送る。本物のサーバーには繋がない。"""

import imaplib
import json
import re
import smtplib
import threading
from contextlib import closing
from datetime import datetime, timedelta
from email.message import EmailMessage

import httpx
import pytest
from loguru import logger

from ancilla_bot import settings, vault
from ancilla_bot.api import server, tokens
from ancilla_bot.core.run_context import run_agent, run_source
from ancilla_bot.heartbeat import db
from ancilla_bot.mail import agent, tools as mt
from ancilla_bot.runtime import capability, policy

PW = "PW-MARKER-agent-s3cret"
ME = "ancilla@example.com"
OWNER = "owner@example.org"
IMAP_DEST, SMTP_DEST = "imap://imap.example.com:993", "smtp://smtp.example.com:465"


def _plain(subject, body, mid="<r1@example.com>", refs=""):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"], m["Message-ID"] = "Alice <alice@example.com>", ME, subject, "Mon, 21 Dec 2026 09:00:00 +0900", mid
    if refs:
        m["References"] = refs
    m.set_content(body)
    return m.as_bytes()


MESSAGES = {
    "1": (_plain("hello", "plain body", refs="<old@example.com>"), False),
    "2": (_plain("認証コード", "あなたの認証コードは 482913 です。", mid="<otp@svc>"), False),
}


class FakeIMAP:
    instances: list = []

    def __init__(self, host, port, ssl_context=None, timeout=None):
        assert ssl_context is not None
        self.host, self.port, self.cmds, self.seen = host, port, [], set()
        FakeIMAP.instances.append(self)

    def login(self, user, pw):
        self.cmds.append(("login", user))
        if pw != PW:
            raise imaplib.IMAP4.error("bad")
        return "OK", [b"ok"]

    def logout(self):
        self.cmds.append(("logout",))

    def select(self, name, readonly=False):
        self.cmds.append(("select", name, readonly))
        return "OK", [b"1"]

    def uid(self, cmd, *a):
        self.cmds.append(("uid", cmd) + a)
        if cmd == "SEARCH":
            return "OK", [" ".join(MESSAGES).encode()]
        raw, seen = MESSAGES[a[0]]
        if "HEADER.FIELDS" in a[1]:
            raw = b"".join(ln for ln in raw.splitlines(True) if ln.lower().startswith((b"message-id", b"references")))
        return "OK", [(b"1 (UID " + a[0].encode() + b" FLAGS () BODY[] {%d}" % len(raw), raw), b")"]


class FakeSMTP:
    instances: list = []
    starttls_offered = True
    kind = "plain"

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.context, self.cmds, self.sent = host, port, context, [], []
        self.kind = type(self).kind
        FakeSMTP.instances.append(self)

    def ehlo(self):
        self.cmds.append("ehlo")

    def has_extn(self, name):
        return name == "starttls" and FakeSMTP.starttls_offered

    def starttls(self, context=None):
        assert context is not None
        self.cmds.append("starttls")

    def login(self, user, pw):
        self.cmds.append(("login", user))
        if pw != PW:
            raise smtplib.SMTPAuthenticationError(535, b"bad")

    def send_message(self, msg):
        self.cmds.append("send")
        self.sent.append(msg)

    def quit(self):
        self.cmds.append("quit")


class FakeSMTPSSL(FakeSMTP):
    kind = "ssl"


@pytest.fixture
def am(monkeypatch):
    FakeIMAP.instances, FakeSMTP.instances, FakeSMTP.starttls_offered = [], [], True
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    monkeypatch.setattr(mt, "_notified", set())
    notes = []
    monkeypatch.setattr("ancilla_bot.notifications.append_notification", lambda message, **kw: notes.append(message))
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_ADDRESS", ME)
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_IMAP", "imap.example.com")
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SMTP", "smtp.example.com")
    vault.put("agent-mail", PW, "", [IMAP_DEST, SMTP_DEST])
    return notes


def _verify(addr=OWNER):
    agent.request_owner(addr)
    code = re.search(r"確認コード: (\d{6})", FakeSMTP.instances[-1].sent[0].get_content()).group(1)
    agent.confirm_owner(code)
    return code


def _audit():
    with closing(db._conn()) as c:
        return [(r[0], r[1]) for r in c.execute("SELECT tool_name, args_summary FROM audit_log")]


def _row():
    with closing(db._conn()) as c:
        return c.execute("SELECT address, code_hash, expires_at, attempts, verified_at FROM mail_owner").fetchone()


# ---------- SMTP ----------

def test_smtp_ports(am, monkeypatch):
    agent._deliver(agent._new_message([OWNER], "s", "b"))
    s = FakeSMTP.instances[-1]
    assert s.kind == "ssl" and s.port == 465 and s.context is not None and "starttls" not in s.cmds and ("login", ME) in s.cmds and "send" in s.cmds
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SMTP", "smtp.example.com:587")
    vault.put("agent-mail", PW, "", [IMAP_DEST, "smtp://smtp.example.com:587"])
    agent._deliver(agent._new_message([OWNER], "s", "b"))
    s = FakeSMTP.instances[-1]
    assert s.kind == "plain" and s.cmds.index("starttls") < s.cmds.index(("login", ME)) and "quit" in s.cmds


def test_starttls_missing_refuses_login(am, monkeypatch):
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SMTP", "smtp.example.com:587")
    vault.put("agent-mail", PW, "", [IMAP_DEST, "smtp://smtp.example.com:587"])
    FakeSMTP.starttls_offered = False
    with pytest.raises(mt.MailError, match="STARTTLS"):
        agent._deliver(agent._new_message([OWNER], "s", "b"))
    s = FakeSMTP.instances[-1]
    assert not any(isinstance(c, tuple) and c[0] == "login" for c in s.cmds) and "send" not in s.cmds


def test_password_only_for_matching_destinations(am, monkeypatch):
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SMTP", "evil.example.net")
    with pytest.raises(mt.MailError) as e:
        agent._deliver(agent._new_message([OWNER], "s", "b"))
    assert "agent-mail --for smtp://evil.example.net:465" in str(e.value) and PW not in str(e.value) and not FakeSMTP.instances
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SMTP", "smtp.example.com")
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_IMAP", "evil.example.net")
    assert agent.agent_mail_list().startswith("Error") and not FakeIMAP.instances
    vault.put("agent-mail", PW, "", [IMAP_DEST])  # SMTP 宛てを外す
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_IMAP", "imap.example.com")
    with pytest.raises(mt.MailError):
        agent._deliver(agent._new_message([OWNER], "s", "b"))
    assert any("refused agent-mail -> smtp://smtp.example.com:465" in s for _, s in _audit())


def test_wrong_password_is_japanese_error(am):
    vault.put("agent-mail", "other", "", [IMAP_DEST, SMTP_DEST])
    with pytest.raises(mt.MailError, match="SMTP にログインできません") as e:
        agent._deliver(agent._new_message([OWNER], "s", "b"))
    assert "other" not in str(e.value) and "quit" in FakeSMTP.instances[-1].cmds


# ---------- 持ち主の確認 ----------

def test_owner_request_sends_code_and_stores_only_hash(am):
    assert agent.owner() is None
    agent.request_owner("Owner@Example.org")
    [msg] = FakeSMTP.instances[-1].sent
    code = re.search(r"確認コード: (\d{6})", msg.get_content()).group(1)
    assert msg["From"] == ME and msg["To"] == OWNER
    addr, h, exp, attempts, ver = _row()
    assert addr == OWNER and h == agent._hash(code) and code not in "".join(map(str, _row())) and ver is None
    assert timedelta(minutes=14) < datetime.fromisoformat(exp) - datetime.now() <= timedelta(minutes=15)
    assert agent.owner() is None and agent.owner_status() == {"address": OWNER, "verified": False}
    assert agent.confirm_owner(code) == OWNER and agent.owner() == OWNER and _row()[1] == ""
    assert agent.owner_status() == {"address": OWNER, "verified": True}
    with pytest.raises(mt.MailError):  # 使い終わったコードは使えない
        agent.confirm_owner(code)
    assert code not in json.dumps(_audit())


def test_owner_rejects_bad_or_own_address(am):
    for bad in ("nobody", "a@b", "a b@c.com", ME, ME.upper()):
        with pytest.raises(mt.MailError):
            agent.request_owner(bad)
    assert not FakeSMTP.instances


def test_expired_code_fails(am):
    agent.request_owner(OWNER)
    code = re.search(r"(\d{6})", FakeSMTP.instances[-1].sent[0].get_content().split("確認コード:")[1]).group(1)
    with closing(db._conn()) as c, c:
        c.execute("UPDATE mail_owner SET expires_at = ?", ((datetime.now() - timedelta(seconds=1)).isoformat(),))
    with pytest.raises(mt.MailError, match="期限"):
        agent.confirm_owner(code)
    assert agent.owner() is None


def test_five_wrong_attempts_invalidate_code(am):
    agent.request_owner(OWNER)
    code = re.search(r"確認コード: (\d{6})", FakeSMTP.instances[-1].sent[0].get_content()).group(1)
    wrong = "000000" if code != "000000" else "111111"
    for i in range(4):
        with pytest.raises(mt.MailError, match="合いません"):
            agent.confirm_owner(wrong)
    with pytest.raises(mt.MailError, match="無効"):
        agent.confirm_owner(wrong)
    with pytest.raises(mt.MailError):  # 正しいコードでも、もう通らない
        agent.confirm_owner(code)
    assert agent.owner() is None


def test_new_address_resets_verification(am):
    _verify()
    assert agent.owner() == OWNER
    agent.request_owner("other@example.org")
    assert agent.owner() is None  # 確認が済むまで持ち主なし
    assert agent.owner_status() == {"address": "other@example.org", "verified": False}
    assert capability.tool_available("agent_mail_send") is False


def test_owner_api_core_only_and_settings_cannot_set_owner(am):
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "x")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
    h = lambda n, role: {"Authorization": f"Bearer {tokens.create_api_token(n, role)}"}  # noqa: E731
    op, rd = h("op", "operate"), h("rd", "read")
    try:
        body = {"address": OWNER}
        assert httpx.post(base + "/mail/owner", headers={**op, "X-Forwarded-For": "203.0.113.5"}, json=body).status_code == 403
        assert httpx.post(base + "/mail/owner", headers=rd, json=body).status_code == 403
        assert httpx.post(base + "/mail/owner", json=body).status_code == 401
        assert not FakeSMTP.instances
        assert httpx.post(base + "/mail/owner", headers=op, json=body).status_code == 200
        code = re.search(r"確認コード: (\d{6})", FakeSMTP.instances[-1].sent[0].get_content()).group(1)
        assert httpx.post(base + "/mail/owner/confirm", headers={**op, "Via": "1.1 proxy"}, json={"code": code}).status_code == 403
        assert httpx.get(base + "/mail/owner", headers=rd).json() == {"address": OWNER, "verified": False}
        assert httpx.get(base + "/mail/owner").status_code == 401
        r = httpx.post(base + "/mail/owner/confirm", headers=op, json={"code": code})
        assert r.status_code == 200 and code not in r.text
        assert httpx.get(base + "/mail/owner", headers=rd).json() == {"address": OWNER, "verified": True}
        assert httpx.post(base + "/mail/owner/confirm", headers=op, json={"code": 123}).status_code == 400
        # 設定の PATCH では持ち主は変えられない（そういう設定は無い）
        for name in ("ANCILLA_AGENT_MAIL_OWNER", "ANCILLA_MAIL_OWNER"):
            assert httpx.patch(base + "/settings", headers=op, json={"values": {name: "evil@example.net"}}).status_code == 400
        assert agent.owner() == OWNER
        assert httpx.patch(base + "/settings", headers={**op, "X-Forwarded-For": "203.0.113.5"}, json={"values": {"ANCILLA_AGENT_MAIL_SEND_OTHERS": "true"}}).status_code == 403
    finally:
        srv.shutdown()
        srv.server_close()


# ---------- 見えるか ----------

def test_availability(am, monkeypatch):
    import ancilla_bot.tools.defs  # noqa: F401

    names = ("agent_mail_list", "agent_mail_read", "agent_mail_send")
    assert [capability.tool_available(n) for n in names] == [True, True, False]  # 持ち主がまだ
    _verify()
    assert [capability.tool_available(n) for n in names] == [True] * 3
    assert [capability.effect_for(n) for n in names] == ["external_read", "external_read", "send"]
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SMTP", "")
    assert [capability.tool_available(n) for n in names] == [False] * 3
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SMTP", "smtp.example.com")
    vault.delete("agent-mail")
    assert [capability.tool_available(n) for n in names] == [False] * 3


def test_unconfigured_never_falls_back_to_users_mailbox(monkeypatch):
    monkeypatch.setenv("ANCILLA_MAIL_HOST", "imap.example.com")
    monkeypatch.setenv("ANCILLA_MAIL_USER", "me@example.com")
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    FakeIMAP.instances = []
    assert agent.agent_mail_list().startswith("Error") and agent.agent_mail_read("1").startswith("Error") and not FakeIMAP.instances


# ---------- 読む ----------

def test_list_read_own_mailbox_read_only_and_filters_otp(am):
    out = json.loads(agent.agent_mail_list())
    assert [m["id"] for m in out["messages"]] == ["1"] and out["hidden"] == 1
    conn = FakeIMAP.instances[0]
    assert ("login", ME) in conn.cmds and ("select", "INBOX", True) in conn.cmds
    assert not any(c[:2] == ("uid", "STORE") for c in conn.cmds)
    assert agent.agent_mail_read("2").startswith("Error") and "482913" not in agent.agent_mail_read("2")
    assert json.loads(agent.agent_mail_read("1"))["body"] == "plain body"
    assert len(am) == 1 and "482913" not in am[0]  # 通知は 1 回、コードなし


# ---------- 方針 ----------

def _hook(args, autonomous=False):
    return agent._policy_hook("agent_mail_send", args, autonomous)


def _mode(monkeypatch, mode):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)


def test_owner_only_is_allowed_everywhere(am, monkeypatch):
    import ancilla_bot.tools.defs  # noqa: F401

    _verify()
    for mode in ("careful", "standard", "auto"):
        _mode(monkeypatch, mode)
        assert _hook({"to": OWNER.upper(), "subject": "s", "body": "b"}) == (policy.ALLOW, "")
        assert _hook({"to": OWNER, "cc": f"Owner <{OWNER}>"}, autonomous=True)[0] == policy.ALLOW
        tok = run_source.set("heartbeat")
        try:
            assert policy.decide("agent_mail_send", {"to": OWNER, "subject": "s", "body": "b"}).verdict == policy.ALLOW
        finally:
            run_source.reset(tok)


def test_others_denied_by_default(am, monkeypatch):
    import ancilla_bot.tools.defs  # noqa: F401

    _verify()
    for args in ({"to": "x@example.net"}, {"to": OWNER, "cc": "x@example.net"}, {"to": OWNER + ",x@example.net"}):  # 混在は「ほか」扱い
        v, msg = _hook(args)
        assert v == policy.DENY and "ANCILLA_AGENT_MAIL_SEND_OTHERS" in msg
        assert policy.decide("agent_mail_send", {**args, "subject": "s", "body": "b"}).verdict == policy.DENY
    assert _hook({"to": "not-an-address"})[0] == policy.DENY and _hook({})[0] == policy.DENY


def test_others_need_approval_when_enabled(am, monkeypatch):
    import ancilla_bot.tools.defs  # noqa: F401

    _verify()
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SEND_OTHERS", "true")
    args = {"to": OWNER, "cc": "x@example.net", "subject": "s", "body": "b"}
    for mode in ("careful", "standard"):
        _mode(monkeypatch, mode)
        assert policy.decide("agent_mail_send", args).verdict == policy.REQUIRE_APPROVAL
    _mode(monkeypatch, "auto")
    assert policy.decide("agent_mail_send", args).verdict == policy.ALLOW
    _mode(monkeypatch, "standard")
    for source in ("heartbeat", "routine"):
        tok = run_source.set(source)
        try:
            assert policy.decide("agent_mail_send", args).verdict == policy.DENY  # 自律では承認カードの代わりに拒否
        finally:
            run_source.reset(tok)
    _mode(monkeypatch, "auto")
    tok = run_source.set("heartbeat")
    try:
        assert policy.decide("agent_mail_send", args).verdict == policy.DENY
    finally:
        run_source.reset(tok)


def test_agent_runs_are_denied():
    import ancilla_bot.tools.defs  # noqa: F401

    tok = run_agent.set("other-agent")
    try:
        for n in ("agent_mail_list", "agent_mail_read", "agent_mail_send"):
            assert policy.decide(n, {"to": OWNER}).verdict == policy.DENY
    finally:
        run_agent.reset(tok)


def test_tool_itself_refuses_others_without_setting(am):
    _verify()
    r = agent.agent_mail_send(to="x@example.net", subject="s", body="b")
    assert r.startswith("Error") and len(FakeSMTP.instances) == 1  # 確認コードのメールだけ


# ---------- 送る ----------

def test_send_to_owner_reply_headers_and_audit_without_body(am):
    _verify()
    n = len(FakeSMTP.instances)
    r = agent.agent_mail_send(to=OWNER, subject="hello", body="SECRET-BODY-TEXT 了解です", in_reply_to_id="1")
    assert "送りました" in r and "SECRET-BODY-TEXT" not in r
    msg = FakeSMTP.instances[n].sent[0]
    assert msg["From"] == ME and msg["To"] == OWNER and msg["Subject"] == "Re: hello"
    assert msg["In-Reply-To"] == "<r1@example.com>" and msg["References"] == "<old@example.com> <r1@example.com>"
    assert ("select", "INBOX", True) in FakeIMAP.instances[0].cmds and FakeIMAP.instances[0].seen == set()
    [(tool, summary)] = [a for a in _audit() if a[0] == "agent_mail"]
    assert OWNER in summary and "hello" in summary and "SECRET-BODY-TEXT" not in json.dumps(_audit())
    assert agent.agent_mail_send(to=OWNER, subject="x", body="b", in_reply_to_id="abc").startswith("Error")


def test_new_message_has_no_reply_headers_and_cc_is_delivered(am, monkeypatch):
    _verify()
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SEND_OTHERS", "true")
    n = len(FakeSMTP.instances)
    assert "送りました" in agent.agent_mail_send(to=OWNER, cc="Bob <bob@example.net>", subject="s", body="b")
    msg = FakeSMTP.instances[n].sent[0]
    assert msg["In-Reply-To"] is None and msg["Cc"] == "bob@example.net" and msg["Subject"] == "s"


def test_header_injection_and_invalid_recipients(am):
    _verify()
    n = len(FakeSMTP.instances)
    for to in (OWNER + "\r\nBcc: x@example.net", "nobody", ""):
        assert agent.agent_mail_send(to=to, subject="s", body="b").startswith("Error")
    assert agent.agent_mail_send(to=OWNER, subject="s\r\nBcc: x@example.net", body="b").startswith(("送りました", "Error"))
    sent = [m for s in FakeSMTP.instances[n:] for m in s.sent]
    assert all(m["Bcc"] is None and "\n" not in str(m["Subject"]) for m in sent)


def test_recipient_cap(am, monkeypatch):
    _verify()
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_SEND_OTHERS", "true")
    n = len(FakeSMTP.instances)
    many = ",".join(f"u{i}@example.net" for i in range(6))
    assert agent.agent_mail_send(to=many, subject="s", body="b").startswith("Error") and len(FakeSMTP.instances) == n
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_MAX_RECIPIENTS", "6")
    assert "送りました" in agent.agent_mail_send(to=many, subject="s", body="b")
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_MAX_RECIPIENTS", "1")
    assert agent.agent_mail_send(to=OWNER, cc="a@example.net", subject="s", body="b").startswith("Error")  # To と Cc の合計


def test_daily_cap(am, monkeypatch):
    _verify()
    monkeypatch.setenv("ANCILLA_AGENT_MAIL_DAILY_LIMIT", "2")
    n = len(FakeSMTP.instances)
    assert "送りました" in agent.agent_mail_send(to=OWNER, subject="1", body="b")
    assert "送りました" in agent.agent_mail_send(to=OWNER, subject="2", body="b")
    r = agent.agent_mail_send(to=OWNER, subject="3", body="b")
    assert r.startswith("Error") and "上限" in r and len(FakeSMTP.instances) == n + 2
    with closing(db._conn()) as c, c:  # 昨日の分は数えない
        c.execute("UPDATE audit_log SET created_at = ? WHERE tool_name = 'agent_mail'", ((datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d 23:59:59"),))
    assert "送りました" in agent.agent_mail_send(to=OWNER, subject="4", body="b")
    assert not any(a[0] == "agent_mail" and "subject=3" in a[1] for a in _audit())  # 断った分は送信として数えない


def test_approval_detail(am):
    _verify()
    body = "あ" * 250
    d = agent._approval_detail("agent_mail_send", {"to": "x@example.net", "cc": OWNER, "subject": "件名です", "body": body})
    assert ME in d and "x@example.net" in d and OWNER in d and "件名です" in d and "あ" * 200 in d and "あ" * 201 not in d
    assert agent._approval_detail("other", {}) is None
    from ancilla_bot import packs

    assert "件名です" in packs.approval_detail("agent_mail_send", {"to": "x@example.net", "subject": "件名です", "body": "b"})


def test_agent_loop_audit_drops_body(am, monkeypatch):
    from ancilla_bot.core import agent_loop

    src = open(agent_loop.__file__, encoding="utf-8").read()
    assert 'parsed_result.action == "agent_mail_send"' in src  # 実行ループの監査から本文を除く


# ---------- 漏れ ----------

def test_password_and_code_never_leak(am):
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="TRACE")
    try:
        agent.request_owner(OWNER)
        code = re.search(r"確認コード: (\d{6})", FakeSMTP.instances[-1].sent[0].get_content()).group(1)
        outs = [agent.confirm_owner(code), agent.agent_mail_list(), agent.agent_mail_read("1"),
                agent.agent_mail_send(to=OWNER, subject="s", body="b"), agent.agent_mail_send(to="x@example.net", subject="s", body="b")]
        vault.put("agent-mail", "wrong-pw-xyz", "", [IMAP_DEST, SMTP_DEST])
        outs.append(agent.agent_mail_list())
        with pytest.raises(mt.MailError) as e:
            agent._deliver(agent._new_message([OWNER], "s", "b"))
        outs.append(str(e.value))
    finally:
        logger.remove(sink)
    blob = json.dumps(outs + lines + am + [f"{a} {b}" for a, b in _audit()], ensure_ascii=False)
    assert PW not in blob and "wrong-pw-xyz" not in blob and code not in blob


# ---------- プリセット・CLI ----------

def test_presets_and_cli(monkeypatch, capsys):
    import argparse

    from ancilla_bot.mail import cli

    assert agent.PRESETS["gmail"][2] == "mx.google.com" and agent.PRESETS["outlook"][2] == ""
    for imap, smtp, _aid in agent.PRESETS.values():
        assert re.fullmatch(r"[a-z0-9.-]+:993", imap) and re.fullmatch(r"[a-z0-9.-]+:(465|587)", smtp)
    seen = []
    monkeypatch.setattr("ancilla_bot.cli.commands.setup._setup_set", lambda pairs: seen.extend(pairs) or 0)
    ns = argparse.Namespace(mail_command="preset", name="gmail", address="me@gmail.com")
    assert cli.cmd_mail(ns) == 0
    out = capsys.readouterr().out
    assert seen == ["ANCILLA_AGENT_MAIL_ADDRESS=me@gmail.com", "ANCILLA_AGENT_MAIL_IMAP=imap.gmail.com:993", "ANCILLA_AGENT_MAIL_SMTP=smtp.gmail.com:465",
                    "ANCILLA_AGENT_MAIL_AUTHSERV_ID=mx.google.com"]
    assert "ancilla vault set agent-mail --for imap://imap.gmail.com:993 --for smtp://smtp.gmail.com:465" in out
    assert cli.cmd_mail(argparse.Namespace(mail_command="preset", name="gmail", address="")) == 1


def test_settings_defaults():
    assert settings.get("ANCILLA_AGENT_MAIL_SEND_OTHERS") is False
    assert settings.get("ANCILLA_AGENT_MAIL_MAX_RECIPIENTS") == 5 and settings.get("ANCILLA_AGENT_MAIL_DAILY_LIMIT") == 20
