"""notes を Pack として登録する。ANCILLA_NOTES_DIR が空か、フォルダが無いときはツールを見せない。"""

from __future__ import annotations

from ancilla_bot.packs import Pack


def _register_tools() -> None:
    from ancilla_bot.notes import tools  # noqa: F401  import するだけで ToolSpec が登録される


def _tool_available(name: str) -> bool | None:
    if not name.startswith("notes_"):
        return None
    from ancilla_bot.notes.tools import vault_root

    return vault_root() is not None


PACK = Pack(name="notes", register_tools=_register_tools, tool_available=_tool_available)
