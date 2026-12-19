from datetime import datetime

from ancilla_bot.core.agent_loop import _inject_time_note


def test_time_note_has_weekday_and_replaces_old_note():
    msgs = [{"role": "system", "content": "base\n[System Note: 現在時刻: 2000-01-01 00:00]"}]
    _inject_time_note(msgs)
    body = msgs[0]["content"]
    assert body.count("[System Note: 現在時刻:") == 1
    assert f"（{'月火水木金土日'[datetime.now().weekday()]}曜日）" in body
