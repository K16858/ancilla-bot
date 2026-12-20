"""ツールの定義（実体・説明・引数スキーマ・権限）の名前が揃っていることを確かめる。"""

from __future__ import annotations

from ancilla_bot.mcp.bridge import MCP_NATIVE_SCHEMAS
from ancilla_bot.runtime import capability
from ancilla_bot.tools.registry import TOOL_DESCRIPTIONS, TOOL_REGISTRY
from ancilla_bot.tools.schemas import TOOL_PARAMETERS

# MCPサーバーから同期されたツール（server__tool）は組み込みの対象外
_META = {n for n in TOOL_REGISTRY if n.startswith("mcp_") and "__" not in n}


def _builtin() -> set[str]:
    return {n for n in TOOL_REGISTRY if "__" not in n}


def test_meta_tools_exist():
    assert _META and _META <= set(MCP_NATIVE_SCHEMAS)


def test_descriptions_match_registry():
    assert set(TOOL_DESCRIPTIONS) >= _builtin()
    assert {n for n in TOOL_DESCRIPTIONS if "__" not in n} == _builtin()


def test_capability_covers_registry():
    assert _builtin() == set(capability._BUILTIN)
    for name in _builtin():
        assert capability.get_capability(name) is not None


def test_parameters_cover_registry_except_meta():
    assert {n for n in TOOL_PARAMETERS if "__" not in n} == _builtin() - _META
