import json
import sys
import threading
from datetime import datetime, timedelta

import httpx
import pytest

from ancilla_bot import pages
from ancilla_bot.api import server
from ancilla_bot.autonomy import routine_runner, routines
from ancilla_bot.autonomy.steps import host_sha, validate_steps
from ancilla_bot.cli.main import main
from ancilla_bot.core import events
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.heartbeat import db
from ancilla_bot.api import tokens
from ancilla_bot.notifications.store import list_notifications
from ancilla_bot.skills import drafts

LATER = datetime.now() + timedelta(minutes=30)
GT = {"tool": "get_time", "args": {}, "save_as": "now.txt"}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(routine_runner, "load_active_history", lambda: [])

    def boom(*a, **k):
        raise AssertionError("LLM was called")

    monkeypatch.setattr(routine_runner, "run_agent_loop_with_tools", boom)
    import ancilla_bot.tools.bash as bash_mod
    import ancilla_bot.tools.sandbox as sb_mod

    box = {"sandbox": [], "bash": [], "out": "sb-out", "real_sb": sb_mod.sandbox_run}

    def sb(command, **kw):
        box["sandbox"].append(command)
        return box["out"]

    def bh(command, **kw):
        box["bash"].append(command)
        return "host-out"

    monkeypatch.setattr(sb_mod, "sandbox_run", sb)
    monkeypatch.setattr(bash_mod, "bash", bh)
    return box


def make(steps, kind="interval", **kw):
    args = dict(title="手順", prompt="説明", kind=kind, steps=steps)
    if kind == "interval":
        args["every_min"] = 5
    out = routines.tool_routine_create(**{**args, **kw})
    assert out.startswith("{"), out
    return json.loads(out)["id"]


def run(now=LATER):
    return routine_runner.run_due_routines(AgentRuntime(), now)


def notes():
    return [n for n in list_notifications(since_id=0, limit=50) if n["category"] == "routine"]


def steps_of(run_id_status=None):
    runs = [r for r in db.list_agent_runs() if r["source"] == "routine"]
    return runs, db.list_agent_run_steps(runs[0]["id"])


def test_validate():
    ok = validate_steps({"steps": [GT, {"script": "ls", "runner": "sandbox"}], "page": {"slug": "a-b", "title": "t"}})
    assert ok["page"] == {"slug": "a-b", "title": "t"} and len(ok["steps"]) == 2
    assert validate_steps(json.dumps({"steps": [GT]}))["steps"][0]["tool"] == "get_time"
    bad = [
        {"steps": [{"tool": "bash", "args": {"command": "ls"}}]},  # privileged
        {"steps": [{"tool": "routine_stop", "args": {}}]},  # local_write
        {"steps": [{"tool": "nope"}]},
        {"steps": []},
        {"steps": [GT] * 11},
        {"steps": [{"script": "x" * 8193, "runner": "sandbox"}]},
        {"steps": [{"script": "ls", "runner": "docker"}]},
        {"steps": [{"script": "ls"}]},
        {"steps": [{"tool": "get_time", "args": {"a": "x" * 4100}}]},
        {"steps": [{"tool": "get_time", "save_as": "../x"}]},
        {"steps": [{"tool": "get_time", "save_as": "a/b"}]},
        {"steps": [{"hello": 1}]},
        {"steps": [GT], "page": {"slug": "Bad Slug", "title": "t"}},
        "not json",
    ]
    for b in bad:
        with pytest.raises(ValueError):
            validate_steps(b)
    assert routines.tool_routine_create("t", "p", "interval", every_min=5, steps={"steps": [{"tool": "bash"}]}).startswith("Error")


def test_runs_without_llm_and_records(env):
    rid = make({"steps": [GT, {"script": "cat routines/1/now.txt", "runner": "sandbox"}], "page": {"slug": "out-p", "title": "出力"}})
    assert run() == 1
    assert env["sandbox"] == ["cat routines/1/now.txt"] and env["bash"] == []
    assert (routines.get_routine(rid)["last_status"]) in ("ok", "late")
    from ancilla_bot.tools.workspace_io import get_workspace_root

    assert (get_workspace_root() / "sandbox" / "routines" / str(rid) / "now.txt").read_text(encoding="utf-8").strip()
    assert notes()[0]["message"] == "sb-out"
    assert pages.get_page("out-p")["content"] == "sb-out"
    runs, st = steps_of()
    assert runs[0]["status"] == "completed"
    assert [(s["action"], s["status"]) for s in st] == [("get_time", "tool_succeeded"), ("sandbox_run", "tool_succeeded")]


def test_failing_step_stops(env):
    env["out"] = "Error: boom"
    make({"steps": [{"script": "a", "runner": "sandbox"}, {"script": "b", "runner": "sandbox"}]})
    run()
    assert env["sandbox"] == ["a"]
    n = notes()[0]
    assert "失敗" in n["message"] and n["level"] == "warning"
    runs, st = steps_of()
    assert runs[0]["status"] == "failed" and st[0]["status"] == "tool_failed"
    assert routines.list_routines()[0]["last_status"] == "failed"


def test_sandbox_unavailable_never_falls_back(env, monkeypatch):
    import ancilla_bot.tools.sandbox as sb_mod

    monkeypatch.setattr(sb_mod, "sandbox_run", env["real_sb"])
    monkeypatch.setattr(sb_mod, "docker_available", lambda: False)
    make({"steps": [{"script": "echo hi", "runner": "sandbox"}]})
    run()
    assert env["bash"] == []
    assert "失敗" in notes()[0]["message"] and "Docker" in notes()[0]["detail"]


def test_host_script_needs_approval_then_runs(env):
    steps = {"steps": [{"script": "echo 1", "runner": "host"}]}
    rid = make(steps)
    assert routines.get_routine(rid)["approved_script_sha"] == ""
    run()
    assert env["bash"] == [] and "承認が必要" in notes()[0]["message"]
    assert routines.get_routine(rid)["last_status"] == "needs_approval"
    d = drafts.list_drafts()
    assert d["scripts"][0]["id"] == rid and d["scripts"][0]["script"] == "echo 1"
    drafts.approve_script(rid)
    assert drafts.list_drafts()["scripts"] == []
    run(LATER + timedelta(minutes=30))
    assert env["bash"] == ["echo 1"] and notes()[0]["message"] == "host-out"


def test_changed_script_asks_again(env):
    rid = make({"steps": [{"script": "echo 1", "runner": "host"}]})
    drafts.approve_script(rid)
    r = routines.get_routine(rid)
    assert r["approved_script_sha"] == host_sha(r["steps"])
    changed = {"steps": [{"script": "echo 2", "runner": "host"}]}
    with db._conn() as c:  # 更新の経路は無いので、手順だけ書き換えて確かめる
        c.execute("UPDATE routines SET steps = ? WHERE id = ?", (json.dumps(changed), rid))
    assert [s["id"] for s in drafts.list_drafts()["scripts"]] == [rid]
    run()
    assert env["bash"] == [] and "承認が必要" in notes()[0]["message"]


def test_never_list_refused_even_when_approved(env):
    rid = make({"steps": [{"script": "cat .env", "runner": "host"}]})
    drafts.approve_script(rid)
    run()
    assert env["bash"] == []
    assert "失敗" in notes()[0]["message"]


def test_cli_created_host_script_is_preapproved(env, monkeypatch, capsys, tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"steps": [{"script": "echo cli", "runner": "host"}]}), encoding="utf-8")
    monkeypatch.chdir(".")
    monkeypatch.setattr(sys, "argv", ["ancilla", "routine", "add", "cli", "--prompt", "p", "--every", "5", "--steps", str(f)])
    assert main() == 0
    assert "承認済み" in capsys.readouterr().out
    assert drafts.list_drafts()["scripts"] == []
    run()
    assert env["bash"] == ["echo cli"]


def test_drafts_cli(env, monkeypatch, capsys):
    rid = make({"steps": [{"script": "echo 1", "runner": "host"}]})

    def cli(*a):
        monkeypatch.setattr(sys, "argv", ["ancilla", "drafts", *a])
        code = main()
        return code, capsys.readouterr().out

    code, out = cli()
    assert code == 0 and f"script\t{rid}" in out and "echo 1" in out
    assert cli("approve", "script", str(rid))[0] == 0
    assert "(下書きなし)" in cli()[1]
    assert cli("approve", "script", str(rid))[0] == 1
    rid2 = make({"steps": [{"script": "echo 2", "runner": "host"}]})
    assert cli("reject", "script", str(rid2))[0] == 0
    assert routines.get_routine(rid2)["enabled"] is False
    with db._conn() as c:
        a = [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='drafts' ORDER BY id")]
    assert a == [f"approve script {rid}", f"reject script {rid2}"]


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/v1/drafts"
    srv.shutdown()
    srv.server_close()


def H(role):
    return {"Authorization": "Bearer " + tokens.create_api_token(f"t-{role}", role)}


def test_drafts_api(api, env):
    rid = make({"steps": [{"script": "echo 1", "runner": "host"}]})
    body = httpx.get(api, headers=H("read")).json()
    assert body["scripts"] == [{"id": rid, "title": "手順", "schedule_text": body["scripts"][0]["schedule_text"], "script": "echo 1"}]
    assert httpx.post(f"{api}/scripts/{rid}/approve", headers=H("read")).status_code == 403
    o = H("operate")
    assert httpx.post(f"{api}/scripts/99/approve", headers=o).status_code == 404
    assert httpx.post(f"{api}/scripts/{rid}/approve", headers=o).status_code == 200
    assert httpx.post(f"{api}/scripts/{rid}/approve", headers=o).status_code == 404
    run()
    assert env["bash"] == ["echo 1"]
    with db._conn() as c:
        assert [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='drafts'")] == [f"approve script {rid}"]


def test_event_routine_with_steps_gets_events_json(env, monkeypatch, tmp_path):
    (tmp_path / "homelab.yaml").write_text("", encoding="utf-8")
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "homelab.yaml"))
    rid = make(
        {"steps": [{"script": "cat routines/1/events.json", "runner": "sandbox"}]},
        kind="event", event="homelab.incident",
    )
    events.emit("homelab.incident", source="homelab", subject="nas-1", payload={"reopened": False})
    assert run(datetime.now() + timedelta(minutes=1)) == 1
    from ancilla_bot.tools.workspace_io import get_workspace_root

    data = json.loads((get_workspace_root() / "sandbox" / "routines" / str(rid) / "events.json").read_text(encoding="utf-8"))
    assert data[0]["subject"] == "nas-1" and env["sandbox"]
