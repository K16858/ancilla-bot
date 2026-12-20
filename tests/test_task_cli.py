import sys

import pytest

from ancilla_bot.cli.main import main
from ancilla_bot.heartbeat import db


@pytest.fixture
def run(monkeypatch, capsys):
    monkeypatch.chdir(".")

    def _run(*argv):
        monkeypatch.setattr(sys, "argv", ["ancilla", "task", *argv])
        return main(), capsys.readouterr().out

    return _run


def test_list_and_show(run):
    assert run("list") == (0, "(タスクなし)\n")
    t = db.create_user_task("todo", "提出する", "2999-01-01 09:00:00")
    j = db.create_user_task("job", "調べて", "2000-01-01 00:00:00")
    db.create_agent_run("r1", source="routine", user_input="u")
    assert db.start_job(j, "r1")
    db.update_user_task(j, progress="半分", artifacts=["out/a.md"], last_run_id="r1")
    db.set_user_task_status([t], "cancelled")
    code, out = run("list")
    assert code == 0 and f"{j}\tjob\tin_progress" in out and "提出する" not in out
    assert "提出する" in run("list", "--all")[1]
    code, out = run("show", str(j))
    assert code == 0 and "progress: 半分" in out and "artifacts: out/a.md" in out
    assert "last_run: r1 (running)" in out
    assert run("show", "99")[0] == 1
