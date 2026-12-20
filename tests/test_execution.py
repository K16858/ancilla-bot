import threading

import pytest

from ancilla_bot.core import daemon
from ancilla_bot.core.execution import AgentRuntime, ConversationBusy


def test_wait_first_reply_timeout_is_silent():
    rt = AgentRuntime()
    rt.begin("interactive")
    try:
        assert rt.wait_first_reply(0.05) is None
        assert rt._returned_early
    finally:
        rt.end()


def test_wait_first_reply_returns_offered_text():
    rt = AgentRuntime()
    rt.begin("interactive")
    try:
        rt.offer_first_reply("hello")
        assert rt.wait_first_reply(0.05) == "hello"
        assert not rt._returned_early
    finally:
        rt.end()


def test_busy_interactive_raises_and_queues():
    rt = AgentRuntime()
    rt.begin("interactive")
    daemon.PENDING_MESSAGES.clear()
    try:
        with pytest.raises(ConversationBusy):
            daemon._handle_message("hi", [], rt, 1000, None, source="api")
        assert daemon.PENDING_MESSAGES == [
            {"input": "hi", "images": None, "source": "api"}
        ]
    finally:
        rt.end()
        daemon.PENDING_MESSAGES.clear()


def test_try_begin_fails_while_running():
    rt = AgentRuntime()
    assert rt.try_begin("autonomous")
    try:
        assert not rt.try_begin("interactive")
        assert not rt.try_begin("autonomous")
        assert rt.current_kind() == "autonomous"
    finally:
        rt.end()
    assert rt.try_begin("interactive")
    rt.end()


def test_preempt_suspends_background_run_then_starts_interactive():
    from ancilla_bot.core.cancel import clear_suspend, is_suspended

    clear_suspend()
    rt = AgentRuntime()
    rt.set_resume_handler(None)
    assert rt.try_begin("autonomous")
    seen = {}

    def background():
        # 一時停止の旗が立つまで待ち、止まったことを伝えて終わる
        for _ in range(200):
            if is_suspended():
                break
            threading.Event().wait(0.01)
        seen["suspended"] = is_suspended()
        rt.note_suspended("run-1")
        rt.end()

    t = threading.Thread(target=background)
    t.start()
    try:
        rt.preempt_for_interactive()
        t.join(timeout=5)
        assert seen["suspended"] is True
        assert not is_suspended()
        assert rt.current_kind() == "interactive"
        assert rt._resume_ids == ["run-1"]
    finally:
        rt.end()
        clear_suspend()


def test_interactive_end_calls_resume_handler_with_suspended_id():
    rt = AgentRuntime()
    got: list[str] = []
    called = threading.Event()

    def handler(run_id: str) -> None:
        got.append(run_id)
        called.set()

    rt.set_resume_handler(handler)
    rt.note_suspended("run-7")
    rt.end()  # 会話ではない終わりでは再開しない
    assert not called.wait(0.1)
    rt.begin("interactive")
    rt.end()
    assert called.wait(2)
    assert got == ["run-7"]
    assert rt._resume_ids == []


def test_cancel_with_nothing_running_leaves_no_flag():
    from ancilla_bot.core.cancel import is_cancelled, reset_cancel

    reset_cancel()
    rt = AgentRuntime()
    assert rt.cancel() is False
    assert not is_cancelled()


def test_cancel_hits_running_run_and_next_run_starts_clean():
    from ancilla_bot.core.cancel import is_cancelled, reset_cancel

    reset_cancel()
    rt = AgentRuntime()
    rt.begin("interactive")
    assert rt.cancel() is True
    assert is_cancelled()
    rt.end()
    rt.begin("autonomous")  # 明示的な reset なしで始まる
    try:
        assert not is_cancelled()
    finally:
        rt.end()


def test_resumed_background_run_starts_uncancelled_after_chat_cancel():
    from ancilla_bot.core.cancel import is_cancelled, reset_cancel

    reset_cancel()
    rt = AgentRuntime()
    seen: list[bool] = []
    done = threading.Event()

    def resume(_run_id: str) -> None:
        rt.begin("autonomous")
        seen.append(is_cancelled())
        rt.end()
        done.set()

    rt.set_resume_handler(resume)
    rt.note_suspended("run-1")
    rt.begin("interactive")
    assert rt.cancel("interactive") is True
    rt.end()
    assert done.wait(2)
    assert seen == [False]


def test_suspended_background_end_does_not_release_the_conversation():
    from ancilla_bot.core.cancel import clear_suspend, is_suspended

    clear_suspend()
    rt = AgentRuntime()
    called: list[str] = []
    rt.set_resume_handler(called.append)
    assert rt.try_begin("autonomous")
    t = threading.Thread(target=rt.preempt_for_interactive)
    t.start()
    try:
        for _ in range(200):
            if is_suspended():
                break
            threading.Event().wait(0.01)
        rt.note_suspended("r1")
        t.join(timeout=5)
        assert rt.current_kind() == "interactive"
        rt.end()  # 背景の Run の後始末（finally）。譲った先の会話を終わらせてはいけない
        assert rt.current_kind() == "interactive"
        assert not rt.try_begin("autonomous")
        assert called == []
    finally:
        rt.end()  # 会話の終わり。ここで再開が呼ばれる
        clear_suspend()
