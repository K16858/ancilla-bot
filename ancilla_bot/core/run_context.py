"""実行の出所。ツールはシグネチャを変えずここから読む。"""

from __future__ import annotations

from contextvars import ContextVar

run_source: ContextVar[str] = ContextVar("run_source", default="unknown")

# 承認した人（cli / discord / slack / webui:<token名>）。承認後の実行中だけ入る
approver: ContextVar[str] = ContextVar("approver", default="")

# 実行中の Run の id（tool が last_run_id を記録するのに使う）
current_run_id: ContextVar[str] = ContextVar("current_run_id", default="")

# いまの Run が担当している job の id（背景の実行者だけが入れる）
run_task_id: ContextVar[int | None] = ContextVar("run_task_id", default=None)

_AUTONOMOUS = frozenset({"idle_reflection", "heartbeat", "proactive", "event", "routine", "job"})


def is_autonomous() -> bool:
    return run_source.get() in _AUTONOMOUS


def current_source() -> str:
    src = run_source.get()
    if src in ("idle_reflection", "proactive"):
        return "idle"
    if src in ("heartbeat", "event", "routine", "job"):
        return "scheduler"
    return "user"
