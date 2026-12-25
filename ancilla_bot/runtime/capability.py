from __future__ import annotations

from dataclasses import dataclass

from ancilla_bot.tools.spec import TOOL_EFFECTS
from ancilla_bot.tools.registry import TOOL_DESCRIPTIONS, TOOL_REGISTRY, _short_tool_description

# tool name -> (effect, scope)
_BUILTIN = TOOL_EFFECTS

@dataclass(frozen=True)
class Capability:
    name: str
    tool_name: str
    effect: str
    scope: str
    available: bool = True


def _spec(tool_name: str) -> tuple[str, str]:
    if tool_name in _BUILTIN:
        return _BUILTIN[tool_name]
    if "__" in tool_name:
        server = tool_name.split("__", 1)[0]
        return ("external_write", server)
    return ("privileged", "os")


def effect_for(tool_name: str) -> str:
    return _spec(tool_name)[0]


def scope_for(tool_name: str) -> str:
    return _spec(tool_name)[1]


def tool_available(tool_name: str) -> bool:
    """今この環境で使えるツールか。使えないものは LLM に見せない（実行の判定には使わない。呼ばれたら各ツールが「未設定」などの誤りを返す）。"""
    from ancilla_bot.runtime.policy import agent_may_use

    if not agent_may_use(tool_name):
        return False
    if tool_name == "sandbox_run":
        from ancilla_bot.tools.sandbox import docker_available

        return docker_available()
    from ancilla_bot import packs

    r = packs.tool_available(tool_name)
    return True if r is None else r


def list_capabilities() -> list[Capability]:
    return [
        Capability(
            name=name,
            tool_name=name,
            effect=effect_for(name),
            scope=scope_for(name),
            available=tool_available(name),
        )
        for name in TOOL_REGISTRY
    ]


def get_capability(name: str) -> Capability | None:
    if name not in TOOL_REGISTRY:
        return None
    return Capability(
        name=name,
        tool_name=name,
        effect=effect_for(name),
        scope=scope_for(name),
        available=tool_available(name),
    )


def format_tools_block() -> str:
    lines = []
    for name in TOOL_REGISTRY:
        if not tool_available(name):
            continue
        desc = TOOL_DESCRIPTIONS.get(name, name)
        lines.append(f"- {name}: {_short_tool_description(desc)}")
    return "\n".join(lines)
