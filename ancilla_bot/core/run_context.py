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

# 会話の Run のスレッド（許可の範囲に使う。会話でなければ None）
run_thread: ContextVar[int | None] = ContextVar("run_thread", default=None)

# 承認されたツールを実行する間だけ入る、承認した内容（カードの無い承認は空の dict）。それ以外は None
approved_card: ContextVar[dict | None] = ContextVar("approved_card", default=None)

# この Run が外のもの（Web・検索・外部サービス）を読んだ印。外で読んだ内容に動かされうるので、方針が厳しくなる
read_external: ContextVar[bool] = ContextVar("read_external", default=False)


def mark_read_external() -> None:
    read_external.set(True)


def has_read_external() -> bool:
    return read_external.get()


# 外のエージェント（MCP 経由）の依頼で動いている Run の依頼元（トークン名）。入っている間は利用者の私的な文脈を渡さない
run_agent: ContextVar[str] = ContextVar("run_agent", default="")

# "mcp" は今は使わないが、古い DB に残る Run を自律のまま扱うために残す
_AUTONOMOUS = frozenset({"idle_reflection", "heartbeat", "event", "routine", "job", "mcp"})


def is_autonomous() -> bool:
    return run_source.get() in _AUTONOMOUS


def current_source() -> str:
    src = run_source.get()
    if src == "idle_reflection":
        return "idle"
    if src in ("heartbeat", "event", "routine", "job"):
        return "scheduler"
    if src == "mcp":
        return "agent"
    return "user"
