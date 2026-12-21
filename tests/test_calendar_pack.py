import json
from datetime import datetime, timezone
from dateutil.tz import gettz

import pytest

from ancilla_bot.autonomy.routines import TEMPLATES
from ancilla_bot.calendar import tools as ct
from ancilla_bot.calendar.ics import parse_ics
from ancilla_bot.runtime import capability

JST = gettz("Asia/Tokyo")
W0 = datetime(2026, 12, 21, tzinfo=JST)
W1 = datetime(2026, 12, 22, tzinfo=JST)


def cal(*events, extra=""):
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + extra + "".join(
        "BEGIN:VEVENT\r\n" + "\r\n".join(e) + "\r\nEND:VEVENT\r\n" for e in events) + "END:VCALENDAR\r\n"


def run(text, a=W0, b=W1):
    return parse_ics(text, a, b, JST)


def test_all_day_utc_tzid_floating():
    r = run(cal(
        ["UID:1", "DTSTART;VALUE=DATE:20261221", "SUMMARY:休み"],
        ["UID:2", "DTSTART:20261221T000000Z", "DTEND:20261221T010000Z", "SUMMARY:utc"],
        ["UID:3", "DTSTART;TZID=America/New_York:20261220T200000", "DTEND;TZID=America/New_York:20261220T210000", "SUMMARY:ny"],
        ["UID:4", "DTSTART:20261221T150000", "DURATION:PT30M", "SUMMARY:float"],
    ), W0, W1.replace(day=23))
    by = {e["title"]: e for e in r}
    assert by["休み"]["all_day"] and by["休み"]["start"].startswith("2026-12-21T00:00:00+09:00")
    assert by["utc"]["start"] == "2026-12-21T09:00:00+09:00" and not by["utc"]["all_day"]
    assert by["ny"]["start"] == "2026-12-21T10:00:00+09:00"
    assert by["float"]["start"] == "2026-12-21T15:00:00+09:00" and by["float"]["end"] == "2026-12-21T15:30:00+09:00"
    assert [e["title"] for e in r] == ["休み", "utc", "ny", "float"]


def test_windows_and_unknown_tzid():
    r = run(cal(
        ["UID:1", "DTSTART;TZID=Tokyo Standard Time:20261221T090000", "SUMMARY:win"],
        ["UID:2", "DTSTART;TZID=Nowhere/Land:20261221T100000", "SUMMARY:unk"],
    ))
    assert {e["title"]: e["start"] for e in r} == {"win": "2026-12-21T09:00:00+09:00", "unk": "2026-12-21T10:00:00+09:00"}


def test_folding_escaping_cancelled_malformed():
    r = run(cal(
        ["UID:1", "DTSTART:20261221T000000Z", "SUMMARY:a\\, b\\; c\\\\ d\\nline", " continued", "LOCATION:Room\\, 3"],
        ["UID:2", "DTSTART:20261221T010000Z", "STATUS:CANCELLED", "SUMMARY:gone"],
        ["UID:3", "DTSTART:garbage", "SUMMARY:bad"],
        ["UID:4", "SUMMARY:no start"],
        ["UID:5", "DTSTART:20261221T020000Z", "RRULE:FREQ=NONSENSE", "SUMMARY:bad rule"],
    ))
    assert [e["title"] for e in r] == ["a, b; c\\ d\nlinecontinued"]
    assert r[0]["location"] == "Room, 3"


def test_window_bounds():
    r = run(cal(
        ["UID:1", "DTSTART:20261220T150000Z", "DTEND:20261220T160000Z", "SUMMARY:before"],  # 12-21 00:00-01:00 JST: in
        ["UID:2", "DTSTART:20261219T150000Z", "DTEND:20261220T150000Z", "SUMMARY:ends at start"],  # ends exactly at W0
        ["UID:3", "DTSTART:20261221T150000Z", "SUMMARY:at end"],  # starts exactly at W1: out
        ["UID:4", "DTSTART:20261221T140000Z", "DTEND:20261221T160000Z", "SUMMARY:straddle"],
    ))
    assert [e["title"] for e in r] == ["before", "straddle"]


def test_rrule_exdate_and_override():
    text = cal(
        ["UID:w", "DTSTART;TZID=Asia/Tokyo:20261207T100000", "DTEND;TZID=Asia/Tokyo:20261207T110000",
         "RRULE:FREQ=WEEKLY;COUNT=10", "EXDATE;TZID=Asia/Tokyo:20261214T100000", "SUMMARY:weekly"],
        ["UID:w", "RECURRENCE-ID;TZID=Asia/Tokyo:20261221T100000", "DTSTART;TZID=Asia/Tokyo:20261221T130000",
         "DTEND;TZID=Asia/Tokyo:20261221T140000", "SUMMARY:moved"],
        ["UID:w", "RECURRENCE-ID;TZID=Asia/Tokyo:20261228T100000", "STATUS:CANCELLED", "DTSTART;TZID=Asia/Tokyo:20261228T100000"],
    )
    big = lambda a, b: [(e["title"], e["start"][:16]) for e in parse_ics(text, a, b, JST)]  # noqa: E731
    assert big(datetime(2026, 12, 1, tzinfo=JST), datetime(2027, 1, 5, tzinfo=JST)) == [
        ("weekly", "2026-12-07T10:00"), ("moved", "2026-12-21T13:00"), ("weekly", "2027-01-04T10:00")]


def test_rrule_unbounded_is_bounded_and_allday():
    text = cal(["UID:d", "DTSTART;VALUE=DATE:20200101", "RRULE:FREQ=DAILY", "SUMMARY:daily"],
               ["UID:u", "DTSTART;VALUE=DATE:20261215", "RRULE:FREQ=DAILY;UNTIL=20261220", "SUMMARY:ended"])
    r = run(text, W0, datetime(2026, 12, 24, tzinfo=JST))
    assert [e["title"] for e in r] == ["daily"] * 3 and all(e["all_day"] for e in r)


@pytest.fixture
def feeds(monkeypatch):
    ct._cache.clear()
    calls = []
    data = {}

    def dl(url):
        calls.append(url)
        v = data[url]
        if isinstance(v, Exception):
            raise v
        return v.encode()

    monkeypatch.setattr(ct, "_download", dl)
    return calls, data


A = "https://example.com/a?token=SECRETA"
B = "https://example.com/b?token=SECRETB"


def ev(title, hour, name=""):
    return cal(["UID:" + title, f"DTSTART:20261221T{hour:02d}0000Z", "SUMMARY:" + title],
               extra=f"X-WR-CALNAME:{name}\r\n" if name else "")


def test_availability_and_effect(monkeypatch):
    import ancilla_bot.tools.defs  # noqa: F401
    monkeypatch.delenv("ANCILLA_CALENDAR_URLS", raising=False)
    assert capability.tool_available("calendar_events") is False
    monkeypatch.setenv("ANCILLA_CALENDAR_URLS", A)
    assert capability.tool_available("calendar_events") is True
    assert capability.effect_for("calendar_events") == "external_read"


def test_merge_sorted_webcal_and_cache(monkeypatch, feeds):
    calls, data = feeds
    monkeypatch.setenv("ANCILLA_CALENDAR_URLS", "webcal://example.com/a?token=SECRETA\n" + B)
    data[A], data[B] = ev("late", 5, "Work"), ev("early", 1)
    monkeypatch.setattr(ct, "tzlocal", lambda: JST)
    out = json.loads(ct.calendar_events(start="2026-12-21"))
    assert [(e["title"], e["calendar"]) for e in out["events"]] == [("early", "2"), ("late", "Work")]
    assert calls == [A, B]
    ct.calendar_events(start="2026-12-21")
    assert calls == [A, B]  # cached
    t = ct._now() + 301
    monkeypatch.setattr(ct, "_now", lambda: t)
    ct.calendar_events(start="2026-12-21")
    assert calls == [A, B, A, B]


def test_one_feed_fails_without_leaking_url(monkeypatch, feeds):
    _, data = feeds
    monkeypatch.setenv("ANCILLA_CALENDAR_URLS", f"{A} {B}")
    monkeypatch.setattr(ct, "tzlocal", lambda: JST)
    data[A], data[B] = ct.FeedError("HTTP 404"), ev("ok", 1)
    r = ct.calendar_events(start="2026-12-21")
    assert "カレンダー 1 を読めませんでした (HTTP 404)" in r and "ok" in r
    assert "SECRET" not in r and "example.com" not in r
    data[B] = ct.FeedError("タイムアウト")
    ct._cache.clear()
    r = ct.calendar_events(start="2026-12-21")
    assert r.startswith("Error") and "SECRET" not in r


def test_download_errors_hide_url(monkeypatch):
    import httpx

    def boom(*a, **k):
        raise httpx.ConnectError("failed " + A)

    monkeypatch.setattr(httpx, "Client", boom)
    with pytest.raises(ct.FeedError) as e:
        ct._download(A)
    assert "SECRET" not in str(e.value)


def test_bad_args(monkeypatch, feeds):
    monkeypatch.setenv("ANCILLA_CALENDAR_URLS", A)
    assert ct.calendar_events(start="tomorrow").startswith("Error")


def test_call_marks_run_read_external(monkeypatch, feeds):
    from ancilla_bot.core import agent_loop
    from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
    from ancilla_bot.heartbeat import db
    from tests.test_agent_loop_e2e import FakeCaller, _act, _answer

    _, data = feeds
    db.ensure_schema()
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setenv("ANCILLA_CALENDAR_URLS", A)
    data[A] = ev("x", 1)
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: FakeCaller(_act("calendar_events"), _answer("ok")))
    run_agent_loop_with_tools("hi", source="user")
    assert [r["read_external"] for r in db.list_agent_runs()] == [1]


def test_morning_brief_is_conditional():
    p = TEMPLATES["morning-brief"]["prompt"]
    for name in ("calendar_events", "homelab_list_incidents"):
        assert f"{name} がツールの一覧にあるときだけ" in p
    assert "4. homelab_list_incidents で" not in p
