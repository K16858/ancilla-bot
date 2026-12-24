import imaplib
import json
import re
from email.message import EmailMessage

import pytest
from loguru import logger

import ancilla_bot.tools  # noqa: F401  先に読む。mail.tools から読み始めると循環して失敗する
from ancilla_bot import vault
from ancilla_bot.autonomy.routines import TEMPLATES
from ancilla_bot.heartbeat import db, migrations
from ancilla_bot.mail import tools as mt
from ancilla_bot.runtime import capability, policy

PW = "PW-MARKER-s3cret-xyz"
DEST = "imap://imap.example.com:993"


def _plain(subject, body, frm="Alice <alice@example.com>", mid="<m1@example.com>"):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"], m["Message-ID"] = frm, "me@example.com", subject, "Mon, 21 Dec 2026 09:00:00 +0900", mid
    m.set_content(body)
    return m.as_bytes()


def _jis():
    m = EmailMessage()
    m["From"], m["To"], m["Date"] = "bob@example.com", "me@example.com", "Mon, 21 Dec 2026 10:00:00 +0900"
    m["Subject"] = "=?ISO-2022-JP?B?" + __import__("base64").b64encode("会議の件".encode("iso-2022-jp")).decode() + "?="
    m.set_content("明日の会議は10時です。", charset="iso-2022-jp")
    return m.as_bytes()


def _html():
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = "news@example.com", "me@example.com", "html only", "Mon, 21 Dec 2026 11:00:00 +0900"
    m.set_content("<html><style>p{}</style><body><p>Hello</p><div>World &amp; co</div><script>evil()</script></body></html>", subtype="html")
    return m.as_bytes()


def _attach():
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = "c@example.com", "me@example.com", "with file", "Mon, 21 Dec 2026 12:00:00 +0900"
    m.set_content("see attached " + "x" * 9000)
    m.add_attachment(b"data", maintype="application", subtype="pdf", filename="invoice.pdf")
    return m.as_bytes()


MESSAGES = {  # uid -> (raw, seen)
    "1": (_plain("hello", "plain body"), False),
    "2": (_jis(), False),
    "3": (_html(), False),
    "4": (_attach(), False),
    "5": (_plain("認証コード", "あなたの認証コードは 482913 です。", frm="Svc 4829 <noreply@svc.example.com>", mid="<otp@svc>"), False),
    "6": (_plain("Your account", "Use 771155 as your security code to continue.", mid="<otp2@svc>"), False),
}


class FakeIMAP:
    instances: list = []
    list_lines = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"']

    def __init__(self, host, port, ssl_context=None, timeout=None):
        assert ssl_context is not None and timeout
        self.host, self.port, self.cmds, self.appended, self.seen = host, port, [], [], set()
        self.messages = {k: v for k, v in MESSAGES.items()}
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

    def list(self):
        return "OK", self.list_lines

    def uid(self, cmd, *a):
        self.cmds.append(("uid", cmd) + a)
        if cmd == "SEARCH":
            return "OK", [" ".join(self.messages).encode()]
        spec = a[1]
        raw, seen = self.messages[a[0]]
        if "BODY[" in spec:  # PEEK でない取り出しは既読にする
            self.seen.add(a[0])
        flags = b"\\Seen" if seen or a[0] in self.seen else b""
        if "HEADER.FIELDS" in spec:
            raw = b"".join(ln for ln in raw.splitlines(True) if ln.lower().startswith((b"message-id", b"references")))
        return "OK", [(b"1 (UID " + a[0].encode() + b" FLAGS (" + flags + b") BODY[] {%d}" % len(raw), raw), b")"]

    def append(self, folder, flags, date, msg):
        self.cmds.append(("append", folder, flags))
        self.appended.append((folder, flags, msg))
        return "OK", [b"done"]


@pytest.fixture
def mail(monkeypatch):
    FakeIMAP.instances = []
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(mt, "_notified", set())
    sent = []
    monkeypatch.setattr("ancilla_bot.notifications.append_notification", lambda message, **kw: sent.append((message, kw)))
    monkeypatch.setenv("ANCILLA_MAIL_HOST", "imap.example.com")
    monkeypatch.setenv("ANCILLA_MAIL_USER", "me@example.com")
    monkeypatch.setenv("ANCILLA_MAIL_DRAFTS", "true")
    vault.put("mail-imap", PW, "メール", [DEST])
    return sent


def test_availability(monkeypatch):
    import ancilla_bot.tools.defs  # noqa: F401

    names = ("mail_list", "mail_read", "mail_draft")
    for k in ("ANCILLA_MAIL_HOST", "ANCILLA_MAIL_USER", "ANCILLA_MAIL_DRAFTS"):
        monkeypatch.delenv(k, raising=False)
    assert [capability.tool_available(n) for n in names] == [False] * 3
    monkeypatch.setenv("ANCILLA_MAIL_HOST", "imap.example.com")
    monkeypatch.setenv("ANCILLA_MAIL_USER", "me@example.com")
    assert [capability.tool_available(n) for n in names] == [False] * 3  # 保管庫が無い
    vault.put("mail-imap", PW, "", [DEST])
    assert [capability.tool_available(n) for n in names] == [True, True, False]  # 下書きは別の設定
    monkeypatch.setenv("ANCILLA_MAIL_DRAFTS", "1")
    assert capability.tool_available("mail_draft") is True
    monkeypatch.delenv("ANCILLA_MAIL_USER")
    assert capability.tool_available("mail_list") is False
    assert [capability.effect_for(n) for n in names] == ["external_read", "external_read", "local_write"]


def test_list_is_read_only_and_hides_otp(mail):
    out = json.loads(mt.mail_list(unread_only=True))
    ids = [m["id"] for m in out["messages"]]
    assert ids == ["4", "3", "2", "1"] and out["hidden"] == 2 and "表示していません" in out["note"]
    conn = FakeIMAP.instances[0]
    assert ("select", "INBOX", True) in conn.cmds and ("logout",) in conn.cmds and conn.seen == set()
    assert not any(c[:2] == ("uid", "STORE") for c in conn.cmds)
    assert ("uid", "SEARCH", None, "SINCE", mt._imap_date(__import__("datetime").date.today() - __import__("datetime").timedelta(days=3)), "UNSEEN") in conn.cmds
    by = {m["id"]: m for m in out["messages"]}
    assert by["2"]["subject"] == "会議の件" and "明日の会議は10時です" in by["2"]["snippet"] and by["1"]["unread"] is True
    blob = json.dumps(out["messages"], ensure_ascii=False)
    assert "482913" not in blob and "771155" not in blob and "認証コード" not in blob


def test_otp_notified_once_without_code(mail):
    mt.mail_list()
    mt.mail_list()
    assert mt.mail_read("5").startswith("Error") and "482913" not in mt.mail_read("5")
    assert len(mail) == 2  # 5 と 6 を 1 回ずつ
    for msg, kw in mail:
        assert msg.startswith("認証コードなどのメールが届いています（AI には渡していません）: ")
        assert not re.search(r"\d{4}", msg) and "482913" not in msg and "771155" not in msg
    assert any("Svc" in m for m, _ in mail) and any("Your account" in m for m, _ in mail)


def test_read_decodes_html_attachments_truncates(mail):
    jis = json.loads(mt.mail_read("2"))
    assert jis["subject"] == "会議の件" and jis["body"].strip() == "明日の会議は10時です。"
    h = json.loads(mt.mail_read("3"))
    assert h["body"] == "Hello\nWorld & co" and "evil" not in h["body"] and "p{}" not in h["body"]
    a = json.loads(mt.mail_read("4"))
    assert a["attachments"] == ["invoice.pdf"] and len(a["body"]) < 8100 and "途中まで" in a["body"]
    assert all(c[1] != "STORE" for i in FakeIMAP.instances for c in i.cmds if c[0] == "uid")
    assert all(i.seen == set() for i in FakeIMAP.instances)
    assert mt.mail_read("abc").startswith("Error")


def test_draft_goes_to_special_use_folder_with_reply_headers(mail, monkeypatch):
    r = mt.mail_draft(to="alice@example.com", subject="hello", body="了解です", in_reply_to_id="1")
    assert "送っていません" in r
    conn = FakeIMAP.instances[0]
    [(folder, flags, raw)] = conn.appended
    assert folder == '"[Gmail]/Drafts"' and flags == r"(\Draft)"
    text = raw.decode()
    assert "Subject: Re: hello" in text and "In-Reply-To: <m1@example.com>" in text and "References: <m1@example.com>" in text
    assert "From: me@example.com" in text and ("select", "INBOX", True) in conn.cmds
    FakeIMAP.list_lines = [b'(\\HasNoChildren) "/" "INBOX"']
    try:
        mt.mail_draft(to="a@example.com", subject="x", body="y")
        assert FakeIMAP.instances[1].appended[0][0] == '"Drafts"'
    finally:
        FakeIMAP.list_lines = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"']
    assert mt.mail_draft(to="nobody", subject="x", body="y").startswith("Error")
    assert mt.mail_draft(to="a@example.com\r\nBcc: x@example.com", subject="x", body="y").startswith("Error")


def test_draft_disabled(mail, monkeypatch):
    monkeypatch.setenv("ANCILLA_MAIL_DRAFTS", "false")
    assert mt.mail_draft(to="a@example.com", subject="x", body="y").startswith("Error")
    assert not FakeIMAP.instances


def test_wrong_destination_or_missing_item_is_japanese_error_without_password(mail, monkeypatch):
    monkeypatch.setenv("ANCILLA_MAIL_HOST", "evil.example.net")
    r = mt.mail_list()
    assert r.startswith("Error") and "ancilla vault set mail-imap --for imap://evil.example.net:993" in r and PW not in r
    assert not FakeIMAP.instances  # 接続もしていない
    monkeypatch.setenv("ANCILLA_MAIL_HOST", "imap.example.com")
    vault.delete("mail-imap")
    r = mt.mail_read("1")
    assert r.startswith("Error") and "mail-imap" in r and PW not in r


def test_wrong_password_and_connect_failure(mail, monkeypatch):
    vault.put("mail-imap", "other", "", [DEST])
    r = mt.mail_list()
    assert r.startswith("Error") and "ログインできません" in r and "other" not in r and ("logout",) in FakeIMAP.instances[0].cmds

    def boom(*a, **k):
        raise OSError("down")

    monkeypatch.setattr(imaplib, "IMAP4_SSL", boom)
    assert "接続できません" in mt.mail_list()


def test_password_never_in_results_or_logs(mail):
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG")
    try:
        outs = [mt.mail_list(), mt.mail_read("1"), mt.mail_read("5"), mt.mail_draft(to="a@example.com", subject="s", body="b")]
    finally:
        logger.remove(sink)
    assert not any(PW in x for x in outs + lines + [m for m, _ in mail])
    assert not any(PW in x for x in vault_audit())


def vault_audit():
    from contextlib import closing

    with closing(db._conn()) as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log")]


def test_agent_runs_are_denied(monkeypatch):
    import ancilla_bot.tools.defs  # noqa: F401
    from ancilla_bot.core.run_context import run_agent

    tok = run_agent.set("other-agent")
    try:
        for n in ("mail_list", "mail_read", "mail_draft"):
            assert policy.decide(n, {}).verdict == policy.DENY
    finally:
        run_agent.reset(tok)


def test_morning_brief_has_conditional_mail_step():
    p = TEMPLATES["morning-brief"]["prompt"]
    assert "mail_list がツールの一覧にあるときだけ" in p


def test_v18_adds_mail_step_only_to_untouched_prompts(monkeypatch):
    from ancilla_bot.autonomy import routines

    with monkeypatch.context() as m:
        cut = migrations.MIGRATIONS.index(migrations._v18_morning_brief_mail)
        m.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:cut])
        db.ensure_schema()
        sched = {"kind": "daily", "time": "08:00"}
        old = routines.create_routine("朝のまとめ", migrations._MORNING_BRIEF_V3, sched, source="template")
        mine = routines.create_routine("朝のまとめ", migrations._MORNING_BRIEF_V3 + "天気も。", sched)
    db.ensure_schema()
    with db._conn() as c:
        got = {r[0]: r[1] for r in c.execute("SELECT id, prompt FROM routines")}
    assert got[old["id"]] == TEMPLATES["morning-brief"]["prompt"] and "mail_list" in got[old["id"]]
    assert got[mine["id"]].endswith("天気も。") and "mail_list" not in got[mine["id"]]
