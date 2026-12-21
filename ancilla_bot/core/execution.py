"""AgentExecution: interactive / autonomous / maintenance の排他と suspend/resume。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Literal

from ancilla_bot import settings
from ancilla_bot.core.cancel import clear_suspend, request_cancel, request_suspend, reset_cancel

Kind = Literal["interactive", "autonomous", "maintenance"]
State = Literal["ready", "running", "suspended", "waiting", "completed", "failed"]

def first_reply_sec() -> float:
    return max(5.0, settings.get("ANCILLA_FIRST_REPLY_SEC"))


class ConversationBusy(Exception):
    pass


class AgentExecution:
    def __init__(self) -> None:
        self.kind: Kind | None = None
        self.state: State = "ready"


class AgentRuntime:
    def __init__(self) -> None:
        self._cv = threading.Condition()
        self.current = AgentExecution()
        self._resume_ids: list[str] = []
        self._resume_handler: Callable[[str], None] | None = None
        self._first_event = threading.Event()
        self._first_text: str | None = None
        self._returned_early = False
        self._suspended_thread: int | None = None  # 会話に譲って止まった Run のスレッド

    def set_resume_handler(self, handler: Callable[[str], None] | None) -> None:
        self._resume_handler = handler

    def current_kind(self) -> Kind | None:
        with self._cv:
            return self.current.kind if self.current.state == "running" else None

    def try_begin(self, kind: Kind) -> bool:
        with self._cv:
            if self.current.state == "running":
                return False
            self._start_locked(kind)
            return True

    def begin(self, kind: Kind) -> None:
        with self._cv:
            while self.current.state == "running":
                self._cv.wait()
            self._start_locked(kind)

    def preempt_for_interactive(self) -> None:
        with self._cv:
            while self.current.state == "running" and self.current.kind == "interactive":
                self._cv.wait(timeout=0.5)
            if self.current.state == "running":
                request_suspend()
                while self.current.state == "running":
                    self._cv.wait(timeout=0.5)
                clear_suspend()
            self._start_locked("interactive")

    def end(self, *, failed: bool = False) -> None:
        resume_id: str | None = None
        with self._cv:
            if self._suspended_thread == threading.get_ident():
                self._suspended_thread = None
                if self.current.state != "suspended":  # 譲った先の会話がもう動いている。それを終わらせない
                    return
            was = self.current.kind
            self.current.kind = None
            self.current.state = "failed" if failed else "ready"
            self._cv.notify_all()
            if was == "interactive" and self._resume_ids:
                resume_id = self._resume_ids.pop(0)
        from ancilla_bot.core import events  # 関数内 import（循環を避ける）

        events.wake()  # 会話の Run が終わったら、背景ループがすぐ再試行できるように
        if resume_id and self._resume_handler is not None:
            rid = resume_id
            threading.Thread(
                target=self._resume_handler,
                args=(rid,),
                daemon=True,
                name="agent-resume",
            ).start()

    def note_suspended(self, run_id: str) -> None:
        with self._cv:
            if run_id and run_id not in self._resume_ids:
                self._resume_ids.append(run_id)
            self._suspended_thread = threading.get_ident()
            self.current.state = "suspended"
            self._cv.notify_all()

    def offer_first_reply(self, text: str) -> None:
        if self._first_event.is_set():
            return
        self._first_text = (text or "").strip() or None
        self._first_event.set()

    def wait_first_reply(self, timeout_sec: float) -> str | None:
        if self._first_event.wait(timeout=timeout_sec):
            return self._first_text
        self._returned_early = True
        return None

    def cancel(self, kind: Kind | None = None) -> bool:
        """動いている Run にだけ取り消しを立てる。何も動いていなければ旗を残さない。"""
        with self._cv:
            if self.current.state != "running" or (kind is not None and self.current.kind != kind):
                return False
            request_cancel()
            return True

    def _start_locked(self, kind: Kind) -> None:
        reset_cancel()  # 新しい Run は必ず取り消されていない状態で始まる
        if self._suspended_thread == threading.get_ident():  # 同じスレッドが次の Run を始めた。止まった Run は終わっている
            self._suspended_thread = None
        self.current.kind = kind
        self.current.state = "running"
        self._first_event.clear()
        self._first_text = None
        self._returned_early = False


_runtime: AgentRuntime | None = None
_runtime_lock = threading.Lock()


def get_runtime() -> AgentRuntime:
    global _runtime
    with _runtime_lock:
        if _runtime is None:
            _runtime = AgentRuntime()
        return _runtime
