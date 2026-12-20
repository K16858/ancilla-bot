"""
ツールレジストリ
"""

from ancilla_bot.memory.core import build_core_memory
# 組み込みツールは defs/ が宣言する。import するだけで登録される
from ancilla_bot.tools.defs import get_time, load_skill, search_memory  # noqa: F401
from ancilla_bot.tools.spec import TOOL_DESCRIPTIONS, TOOL_REGISTRY  # noqa: F401  (公開名を維持)

from ancilla_bot.mcp.bridge import register_meta_tools

register_meta_tools()


def _short_tool_description(desc: str) -> str:
    head = desc.split("action_input:", 1)[0].strip()
    return head.rstrip(".") + "."


def build_tools_system_prompt() -> str:
    """
    ツール呼び出し用の System メッセージを組み立てる。
    """
    from ancilla_bot.runtime.capability import format_tools_block

    return build_core_memory(format_tools_block())
