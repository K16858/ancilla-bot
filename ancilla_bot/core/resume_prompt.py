"""中断した Run の記録から、続きを進めるためのプロンプトを作る。"""

from __future__ import annotations

from typing import Any


def _clip(text: object, limit: int = 80) -> str:
    s = str(text or "").replace("\n", " ")
    return s if len(s) <= limit else s[: limit - 3] + "..."


def build_resume_prompt(run: dict[str, Any], steps: list[dict[str, Any]]) -> str:
    lines = [
        "[RESUME_AGENT_RUN]",
        f"Original run id: {run['id']}",
        f"Original status: {run['status']}",
        f"Original source: {run['source']}",
        "",
        "Original user input:",
        str(run["user_input"]),
        "",
        "Recorded steps:",
    ]
    for step in steps:
        detail = step.get("error") or step.get("observation") or ""
        action = step.get("action") or "-"
        lines.append(
            f"- turn={step['turn_index']} status={step['status']} "
            f"action={action} detail={_clip(detail, 300)}"
        )
    lines.extend(
        [
            "",
            "Continue this run from the recorded state. Use tools if needed.",
        ]
    )
    return "\n".join(lines)
