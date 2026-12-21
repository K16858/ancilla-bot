"""
チャット（雑談）・Companion・heartbeat の経路で、LLM に送る固定部分
（system プロンプト + native tools の JSON）の大きさをオフラインで測る。LLM は呼ばない。

    python scripts/prompt_size.py

トークン数は文字数 / 3 の概算（日本語が多い文と JSON 向けの目安。実トークナイザではない）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CHARS_PER_TOKEN = 3


def _system(source: str, user_input: str) -> str:
    from ancilla_bot.core import agent_loop

    orig = agent_loop.retrieve_context
    agent_loop.retrieve_context = lambda *a, **k: ""  # 実データの記憶検索は外す
    try:
        return agent_loop.compose_run_system(user_input, source=source)
    finally:
        agent_loop.retrieve_context = orig


def _tools_json() -> str:
    from ancilla_bot.llm.tool_adapter import _build_ollama_tools

    return json.dumps(_build_ollama_tools(), ensure_ascii=False, separators=(",", ":"))


def _row(label: str, chars: int) -> str:
    return f"{label:<28}{chars:>8} chars {chars // CHARS_PER_TOKEN:>7} tok"


def main() -> int:
    tools = _tools_json()
    print(f"tokens ~= chars / {CHARS_PER_TOKEN} (rough heuristic for Japanese-heavy text and JSON)\n")
    print(_row("tools (native, json)", len(tools)))
    for label, source, text in (
        ("chat (small talk)", "unknown", "こんにちは、今日もよろしくね"),
        ("companion", "companion", "タイマーセットして"),
        ("heartbeat", "heartbeat", "[SYSTEM_EVENT: HEARTBEAT]"),
    ):
        system = _system(source, text)
        print(_row(f"{label}: system", len(system)))
        print(_row(f"{label}: system+tools", len(system) + len(tools)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
