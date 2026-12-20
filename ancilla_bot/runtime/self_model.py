from __future__ import annotations

from ancilla_bot import settings
from ancilla_bot.core.run_context import run_source
from ancilla_bot.runtime.persona import get_active_persona


def format_runtime_self_model() -> str:
    from ancilla_bot.runtime.capability import list_capabilities

    caps = list_capabilities()
    names = [c.name for c in caps if "__" not in c.name]
    mcp_n = sum(1 for c in caps if "__" in c.name)
    sandbox = settings.get("ANCILLA_SANDBOX").strip().lower() or "none"
    allow = settings.get("ANCILLA_BASH_ALLOWLIST").strip() or "(none)"
    persona = get_active_persona()
    lines = [
        "## Runtime self model",
        f"active_persona: {persona.name}",
        f"run_source: {run_source.get()}",
        f"sandbox: {sandbox}",
        f"bash_allowlist: {allow}",
        "permissions:",
        "  privileged: deny_autonomous",
        "  external_write: deny_autonomous",
        "  destructive: deny_autonomous",
        "capabilities: " + ", ".join(names),
    ]
    if persona.resources_notes:
        lines.append(f"resources: {persona.resources_notes}")
    if mcp_n:
        lines.append(f"mcp_tools: {mcp_n}")
    return "\n".join(lines)
