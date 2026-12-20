"""
ツールの宣言（1か所）。名前・説明・引数スキーマ・権限・実体をここに集める。
このモジュールはパッケージ内の他モジュールをimportしない（循環を避ける）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    effect: str
    scope: str
    fn: Callable[..., str]


# registry.py / schemas.py / capability.py はこれらと同じオブジェクトを公開する（再代入しない）
TOOL_REGISTRY: dict[str, Callable[..., str]] = {}
TOOL_DESCRIPTIONS: dict[str, str] = {}
TOOL_PARAMETERS: dict[str, dict[str, Any]] = {}
TOOL_EFFECTS: dict[str, tuple[str, str]] = {}  # name -> (effect, scope)


def register(spec: ToolSpec) -> None:
    TOOL_REGISTRY[spec.name] = spec.fn
    TOOL_DESCRIPTIONS[spec.name] = spec.description
    TOOL_PARAMETERS[spec.name] = spec.parameters
    TOOL_EFFECTS[spec.name] = (spec.effect, spec.scope)


def unregister(name: str) -> None:
    for d in (TOOL_REGISTRY, TOOL_DESCRIPTIONS, TOOL_PARAMETERS, TOOL_EFFECTS):
        d.pop(name, None)
