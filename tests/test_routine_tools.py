import json

from ancilla_bot.autonomy import routines
from ancilla_bot.core.run_context import run_source
from ancilla_bot.runtime import capability
from ancilla_bot.tools.registry import TOOL_REGISTRY
from ancilla_bot.tools.schemas import TOOL_PARAMETERS


def _autonomous(fn, *a, **kw):
    token = run_source.set("heartbeat")
    try:
        return fn(*a, **kw)
    finally:
        run_source.reset(token)


def test_create_daily_ignores_irrelevant_keys():
    out = json.loads(
        routines.tool_routine_create(
            title="朝", prompt="報告して", kind="daily", time="8:00", weekdays=[], every_min=0
        )
    )
    assert out["schedule_text"] == "毎日 08:00" and out["next_run_at"] and out["owner"] == "user"
    assert routines.get_routine(out["id"])["source"] == "user"


def test_create_weekly_and_interval():
    w = json.loads(
        routines.tool_routine_create("週", "p", "weekly", "21:00", weekdays=["4", 0], every_min=None)
    )
    assert w["schedule_text"] == "毎週 月・金 21:00"
    i = json.loads(routines.tool_routine_create("間", "p", "interval", time="", every_min="30"))
    assert i["schedule_text"] == "30分ごと"


def test_create_invalid():
    c = routines.tool_routine_create
    assert c("t", "p", "daily", "25:00").startswith("Error:")
    assert c("t", "p", "weekly", "08:00").startswith("Error:")
    assert c("t", "p", "weekly", "08:00", weekdays="1").startswith("Error:")
    assert c("t", "p", "weekly", "08:00", weekdays=["x"]).startswith("Error:")
    assert c("t", "p", "interval", every_min=3).startswith("Error:")
    assert c("t", "p", "interval", every_min="abc").startswith("Error:")
    assert c("t", "p", "monthly").startswith("Error:")
    assert c("", "p", "daily", "08:00").startswith("Error:")
    assert routines.list_routines() == []


def test_list_hides_disabled_by_default():
    a = json.loads(routines.tool_routine_create("a", "do a", "daily", "08:00"))
    b = json.loads(routines.tool_routine_create("b", "do b", "daily", "09:00"))
    routines.tool_routine_stop(b["id"])
    shown = json.loads(routines.tool_routine_list())
    assert [r["id"] for r in shown] == [a["id"]] and shown[0]["prompt"] == "do a"
    assert {"schedule_text", "enabled", "next_run_at", "last_run_at", "last_status", "owner"} <= set(shown[0])
    assert len(json.loads(routines.tool_routine_list(include_disabled=True))) == 2


def test_stop_by_id_and_string_and_errors():
    a = json.loads(routines.tool_routine_create("a", "p", "daily", "08:00"))
    b = json.loads(routines.tool_routine_create("b", "p", "daily", "08:00"))
    assert json.loads(routines.tool_routine_stop(a["id"]))["enabled"] is False
    assert json.loads(routines.tool_routine_stop(str(b["id"])))["enabled"] is False
    assert routines.tool_routine_stop(999).startswith("Error:")
    assert routines.tool_routine_stop("x").startswith("Error:")
    assert routines.tool_routine_stop().startswith("Error:")


def test_autonomous_create_is_agent_owned():
    out = json.loads(_autonomous(routines.tool_routine_create, "t", "p", "daily", "08:00"))
    assert out["owner"] == "agent"
    assert routines.get_routine(out["id"])["source"] == "agent"


def test_autonomous_stop_ownership():
    user = json.loads(routines.tool_routine_create("u", "p", "daily", "08:00"))
    agent = json.loads(_autonomous(routines.tool_routine_create, "a", "p", "daily", "08:00"))
    assert _autonomous(routines.tool_routine_stop, user["id"]).startswith("Error:")
    assert routines.get_routine(user["id"])["enabled"] is True
    assert json.loads(_autonomous(routines.tool_routine_stop, agent["id"]))["enabled"] is False


def test_registered_with_effects():
    for name, eff in (
        ("routine_create", "local_write"),
        ("routine_list", "local_read"),
        ("routine_stop", "local_write"),
    ):
        assert name in TOOL_REGISTRY and name in TOOL_PARAMETERS
        assert capability.effect_for(name) == eff


def test_notify_user_refused_in_routine_runs():
    from ancilla_bot.notifications.store import list_notifications
    from ancilla_bot.tools.notify_user import notify_user

    token = run_source.set("routine")
    try:
        out = notify_user("おはよう", intent="inform")
    finally:
        run_source.reset(token)
    assert out.startswith("Error:") and list_notifications() == []
    assert not notify_user("おはよう", intent="inform").startswith("Error:")  # ルーチンの外では送れる
