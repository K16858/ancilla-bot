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
    """今この環境で使えるツールか。使えないものは LLM に見せず、呼ばれても実行しない。"""
    if tool_name == "sandbox_run":
        from ancilla_bot.tools.sandbox import docker_available

        return docker_available()
    if tool_name.startswith("homelab_"):  # homelab.yaml が無ければ、HomeLab のツールは「未設定」と返すだけなので見せない
        from ancilla_bot.homelab.inventory import inventory_path

        return inventory_path().is_file()
    return True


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
