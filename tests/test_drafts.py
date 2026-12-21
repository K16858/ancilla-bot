import sys
import threading
from datetime import datetime, timedelta

import httpx
import pytest

from ancilla_bot.api import server
from ancilla_bot.autonomy import routines
from ancilla_bot.cli.main import main
from ancilla_bot.core.run_context import current_run_id, read_external
from ancilla_bot.heartbeat import db
from ancilla_bot.homelab import store
from ancilla_bot.notifications import store as notif
from ancilla_bot.skills import drafts
from ancilla_bot.skills.loader import format_skills_catalog, list_skills, read_skill
from ancilla_bot.tools import workspace_io as w

SK = "---\nname: {n}\ndescription: desc {n}.\n---\nbody {v}\n"
P = "skills/foo/SKILL.md"


@pytest.fixture(autouse=True)
def ws(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    (bundled / "bund").mkdir(parents=True)
    (bundled / "bund" / "SKILL.md").write_text(SK.format(n="bund", v=1), encoding="utf-8")
    monkeypatch.setenv("ANCILLA_SKILLS_DIR", str(bundled))
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path / "ws"))
    return tmp_path / "ws"


@pytest.fixture
def tainted():
    t1, t2 = read_external.set(True), current_run_id.set("run-1")
    yield
    current_run_id.reset(t2)
    read_external.reset(t1)


def names():
    return [s.name for s in list_skills()]


def draft_notes():
    return [n for n in notif.list_notifications(since_id=0, limit=50) if n["category"] == "draft"]


def audit():
    with db._conn() as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='drafts' ORDER BY id")]


def test_untainted_write_is_active():
    w.write_file(P, SK.format(n="foo", v=1))
    assert names() == ["bund", "foo"] and draft_notes() == []


def test_tainted_write_is_draft_until_approved(tainted):
    w.write_file(P, SK.format(n="foo", v=1))
    assert names() == ["bund"]
    assert read_skill("foo").startswith("Error: unknown skill")
    assert "foo" not in format_skills_catalog()
    [n] = draft_notes()
    assert "承認するまで使わない" in n["reason"]
    [d] = drafts.list_drafts()["skills"]
    assert d["name"] == "foo" and d["run_id"] == "run-1" and "body 1" in d["preview"]
    drafts.approve_skill("foo")
    assert "foo" in names() and read_skill("foo") == "body 1"
    assert drafts.list_drafts()["skills"] == []
    w.edit_file_safe(P, "append", content="more\n")  # 承認後にまた外部を読んだ実行が書く
    assert "foo" not in names()
    drafts.approve_skill("foo")
    assert audit() == ["approve skill foo", "approve skill foo"]


def test_user_edit_and_bundled_unaffected(ws, tainted):
    w.write_file(P, SK.format(n="foo", v=1))
    (ws / "skills" / "foo" / "SKILL.md").write_text(SK.format(n="foo", v=2), encoding="utf-8")  # 利用者の手書き
    assert "foo" in names()
    with pytest.raises(ValueError):
        drafts.approve_skill("foo")  # 下書きの内容ではない
    w.write_file("skills/bund/SKILL.md", "x")  # 同梱名は workspace から上書きできない
    assert read_skill("bund") == "body 1"


def test_edit_and_move_paths_record(ws, tainted):
    t = read_external.set(False)
    w.write_file(P, SK.format(n="foo", v=1))
    read_external.reset(t)
    assert "foo" in names()
    w.edit_file_safe(P, "replace", old="body 1", new="body 2")
    assert "foo" not in names()
    w.write_file("tmp.md", SK.format(n="bar", v=1))
    w.move_file("tmp.md", "skills/bar/SKILL.md")
    assert "bar" not in names()
    assert len(draft_notes()) == 2


def test_reject_skill_trashes(ws, tainted):
    w.write_file(P, SK.format(n="foo", v=1))
    drafts.reject_skill("foo")
    assert not (ws / "skills" / "foo").exists() and list((ws / ".trash").iterdir())
    with pytest.raises(LookupError):
        drafts.approve_skill("foo")
    assert audit() == ["reject skill foo"]


def test_routine_draft(tainted):
    out = routines.tool_routine_create(title="t", prompt="p", kind="interval", every_min=5)
    assert '"draft": true' in out
    [r] = routines.list_routines()
    assert r["draft"] and draft_notes()
    later = datetime.now() + timedelta(days=1)
    assert routines.due_routines(later) == []
    assert routines.next_future_run(datetime.now()) is None
    assert drafts.list_drafts()["routines"][0]["id"] == r["id"]
    drafts.approve_routine(r["id"])
    assert [x["id"] for x in routines.due_routines(later)] == [r["id"]]
    assert audit() == [f"approve routine {r['id']}"]


def test_routine_untainted_and_reject():
    routines.tool_routine_create(title="t", prompt="p", kind="interval", every_min=5)
    assert not routines.list_routines()[0]["draft"]
    t = read_external.set(True)
    routines.tool_routine_create(title="u", prompt="p", kind="interval", every_min=5)
    read_external.reset(t)
    rid = routines.list_routines()[1]["id"]
    drafts.reject_routine(rid)
    assert [r["title"] for r in routines.list_routines()] == ["t"]
    with pytest.raises(LookupError):
        drafts.reject_routine(rid)


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/v1/drafts"
    srv.shutdown()
    srv.server_close()


def H(role):
    return {"Authorization": "Bearer " + store.create_api_token(f"t-{role}", role)}


def test_api(api, tainted):
    w.write_file(P, SK.format(n="foo", v=1))
    routines.tool_routine_create(title="t", prompt="p", kind="interval", every_min=5)
    assert httpx.get(api).status_code == 401
    body = httpx.get(api, headers=H("read")).json()
    assert [s["name"] for s in body["skills"]] == ["foo"] and body["routines"][0]["draft"] is True
    assert httpx.post(f"{api}/skills/foo/approve", headers=H("read")).status_code == 403
    o = H("operate")
    assert httpx.post(f"{api}/skills/nope/approve", headers=o).status_code == 404
    assert httpx.post(f"{api}/routines/99/approve", headers=o).status_code == 404
    assert httpx.post(f"{api}/skills/foo/approve", headers=o).status_code == 200
    assert "foo" in names()
    assert httpx.post(f"{api}/skills/foo/approve", headers=o).status_code == 404
    rid = body["routines"][0]["id"]
    assert httpx.post(f"{api}/routines/{rid}/reject", headers=o).status_code == 200
    assert routines.list_routines() == []
    assert audit() == ["approve skill foo", f"reject routine {rid}"]


def test_api_409_after_rewrite(api, ws, tainted):
    w.write_file(P, SK.format(n="foo", v=1))
    (ws / "skills" / "foo" / "SKILL.md").write_text(SK.format(n="foo", v=9), encoding="utf-8")
    assert httpx.post(f"{api}/skills/foo/approve", headers=H("operate")).status_code == 409


def test_cli(monkeypatch, capsys, tainted):
    monkeypatch.chdir(".")
    w.write_file(P, SK.format(n="foo", v=1))

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["ancilla", "drafts", *argv])
        code = main()
        return code, capsys.readouterr().out

    code, out = run()
    assert code == 0 and "skill\tfoo" in out
    assert run("approve", "skill", "foo")[0] == 0 and "foo" in names()
    assert run("approve", "skill", "foo")[0] == 1
    assert run()[1].strip() == "(下書きなし)"


def test_clean_edit_of_unapproved_draft_stays_draft(tainted):
    """外を読んだ実行の下書きを、外を読んでいない実行が少し直しても、下書きの中身が残るので下書きのまま。"""
    w.write_file(P, SK.format(n="foo", v=1))
    t = read_external.set(False)
    try:
        w.edit_file_safe(P, "append", content="small fix\n")
        assert "foo" not in names()
        drafts.approve_skill("foo")
        w.edit_file_safe(P, "append", content="after approval\n")  # 承認の後は、外を読んでいない実行の直しはそのまま使う
        assert "foo" in names()
    finally:
        read_external.reset(t)
