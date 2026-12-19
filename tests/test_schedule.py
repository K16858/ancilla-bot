from datetime import datetime

import pytest

from ancilla_bot.autonomy.schedule import describe, next_run, validate


def dt(*a):
    return datetime(*a)


def test_daily_before_after_exact():
    s = {"kind": "daily", "time": "08:00"}
    assert next_run(s, dt(2026, 12, 19, 7, 0)) == dt(2026, 12, 19, 8, 0)
    assert next_run(s, dt(2026, 12, 19, 9, 0)) == dt(2026, 12, 20, 8, 0)
    assert next_run(s, dt(2026, 12, 19, 8, 0)) == dt(2026, 12, 20, 8, 0)
    assert next_run(s, dt(2026, 12, 19, 8, 0, 30)) == dt(2026, 12, 20, 8, 0)


def test_weekly_wraps_week_end():
    s = {"kind": "weekly", "time": "21:00", "weekdays": [0, 2]}
    # 2026-12-19 は土曜 -> 次は月曜 12-21
    assert next_run(s, dt(2026, 12, 19, 12, 0)) == dt(2026, 12, 21, 21, 0)
    # 月曜21:00ちょうど -> 水曜
    assert next_run(s, dt(2026, 12, 21, 21, 0)) == dt(2026, 12, 23, 21, 0)
    # 水曜の夜 -> 翌週月曜
    assert next_run(s, dt(2026, 12, 23, 22, 0)) == dt(2026, 12, 28, 21, 0)


def test_weekly_same_day_later():
    s = {"kind": "weekly", "time": "21:00", "weekdays": [5]}
    assert next_run(s, dt(2026, 12, 19, 12, 0)) == dt(2026, 12, 19, 21, 0)
    assert next_run(s, dt(2026, 12, 19, 21, 0)) == dt(2026, 12, 26, 21, 0)


def test_interval():
    s = {"kind": "interval", "every_min": 60}
    assert next_run(s, dt(2026, 12, 19, 23, 30, 15)) == dt(2026, 12, 20, 0, 30, 15)


def test_long_gap_collapses_to_one():
    s = {"kind": "daily", "time": "08:00"}
    now = dt(2026, 12, 19, 10, 0)  # 最後の実行から3日空いた
    assert next_run(s, now) == dt(2026, 12, 20, 8, 0)


def test_validate_normalises():
    assert validate({"kind": "daily", "time": "8:05"}) == {"kind": "daily", "time": "08:05"}
    assert validate({"kind": "weekly", "time": "09:00", "weekdays": [4, 0, 4]})["weekdays"] == [0, 4]


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "monthly"},
        {},
        {"kind": "daily"},
        {"kind": "daily", "time": "25:00"},
        {"kind": "daily", "time": "8-00"},
        {"kind": "daily", "time": "08:60"},
        {"kind": "daily", "time": "08:00", "x": 1},
        {"kind": "weekly", "time": "08:00"},
        {"kind": "weekly", "time": "08:00", "weekdays": []},
        {"kind": "weekly", "time": "08:00", "weekdays": [7]},
        {"kind": "weekly", "time": "08:00", "weekdays": ["1"]},
        {"kind": "interval", "every_min": 4},
        {"kind": "interval", "every_min": "10"},
        {"kind": "interval", "every_min": 10.5},
        {"kind": "interval", "every_min": True},
        {"kind": "interval", "every_min": 10, "time": "08:00"},
    ],
)
def test_validate_errors(bad):
    with pytest.raises(ValueError):
        validate(bad)


def test_describe():
    assert describe({"kind": "daily", "time": "8:00"}) == "毎日 08:00"
    assert describe({"kind": "weekly", "time": "21:00", "weekdays": [4, 0, 2]}) == "毎週 月・水・金 21:00"
    assert describe({"kind": "interval", "every_min": 60}) == "60分ごと"
