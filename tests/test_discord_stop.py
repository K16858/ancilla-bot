from ancilla_bot.discord_bot import _stop_reply


def test_stop_reply() -> None:
    assert _stop_reply(True) == "会話の処理を止めました。"
    assert _stop_reply(False) == "止める会話の処理はありませんでした。"
    assert "失敗" in _stop_reply(None)
