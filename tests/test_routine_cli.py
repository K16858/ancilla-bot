import sys

import pytest

from ancilla_bot.autonomy import routines
from ancilla_bot.cli.main import main
from ancilla_bot.runtime import capability
from ancilla_bot.tools.registry import TOOL_REGISTRY


@pytest.fixture
def run(monkeypatch, capsys):
    monkeypatch.chdir(".")  # main() が chdir するので、終了後に元へ戻す

    def _run(*argv):
        monkeypatch.setattr(sys, "argv", ["ancilla", "routine", *argv])
        code = main()
        return code, capsys.readouterr().out

    return _run


def test_add_daily_weekly_every(run):
    code, out = run("add", "朝", "--prompt", "報告して", "--daily", "08:00")
    assert code == 0 and "毎日 08:00" in out
    code, out = run("add", "週", "--prompt", "p", "--weekly", "21:00", "--days", "mon,Wed,fri")
    assert code == 0 and "毎週 月・水・金 21:00" in out
    code, out = run("add", "週2", "--prompt", "p", "--weekly", "21:00", "--days", "土,日")
    assert code == 0 and "毎週 土・日 21:00" in out
    code, out = run("add", "間", "--prompt", "p", "--every", "30")
    assert code == 0 and "30分ごと" in out
    rows = routines.list_routines()
    assert [r["title"] for r in rows] == ["朝", "週", "週2", "間"]
    assert all(r["owner"] == "user" and r["source"] == "user" for r in rows)


def test_add_errors(run):
    assert run("add", "t", "--prompt", "p", "--weekly", "08:00")[0] == 1
    code, out = run("add", "t", "--prompt", "p", "--daily", "08:00", "--days", "mon")
    assert code == 1 and "Error:" in out
    assert run("add", "t", "--prompt", "p", "--weekly", "08:00", "--days", "xyz")[0] == 1
    assert run("add", "t", "--prompt", "p", "--every", "3")[0] == 1
    assert run("add", "t", "--prompt", "p", "--daily", "99:00")[0] == 1
    assert routines.list_routines() == []
    with pytest.raises(SystemExit):  # 時刻指定なし
        run("add", "t", "--prompt", "p")


def test_list_hides_stopped(run):
    assert "(ルーチンなし)" in run("list")[1]
    run("add", "a", "--prompt", "p", "--daily", "08:00")
    run("add", "b", "--prompt", "p", "--daily", "09:00")
    assert run("stop", "2")[0] == 0
    out = run("list")[1]
    assert "a" in out and "\tb" not in out and "enabled" in out
    out = run("list", "--all")[1]
    assert "stopped" in out and "\tb" in out


def test_stop_start_delete_and_not_found(run):
    run("add", "a", "--prompt", "p", "--daily", "08:00")
    assert run("stop", "1")[0] == 0 and routines.get_routine(1)["enabled"] is False
    assert run("start", "1")[0] == 0 and routines.get_routine(1)["enabled"] is True
    assert run("delete", "1")[0] == 0 and routines.get_routine(1) is None
    for cmd in ("stop", "start", "delete"):
        code, out = run(cmd, "99")
        assert code == 1 and "Error:" in out


def test_templates_and_add_template(run):
    code, out = run("templates")
    assert code == 0 and "morning-brief	朝のまとめ	毎日 08:00" in out
    code, out = run("add-template", "morning-brief")
    assert code == 0 and "毎日 08:00" in out
    code, out = run("add-template", "morning-brief", "--time", "6:30")
    assert code == 0 and "毎日 06:30" in out
    a, b = routines.list_routines()
    assert a["source"] == b["source"] == "template" and a["title"] == "朝のまとめ" and a["owner"] == "user"
    code, out = run("add-template", "nope")
    assert code == 1 and "Error:" in out and "morning-brief" in out
    assert run("add-template", "morning-brief", "--time", "99:00")[0] == 1
    assert len(routines.list_routines()) == 2


def test_template_tools_exist_and_are_autonomous_safe():
    prompt = routines.TEMPLATES["morning-brief"]["prompt"]
    names = ("manage_state", "timer_list", "homelab_list_incidents", "homelab_get_status")
    for n in names:
        assert n in prompt and n in TOOL_REGISTRY
        assert capability.effect_for(n) not in ("external_write", "destructive", "privileged")
