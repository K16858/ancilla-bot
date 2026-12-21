from __future__ import annotations

from ancilla_bot import settings
from ancilla_bot.core.run_context import run_source
from ancilla_bot.runtime.persona import get_active_persona


def format_runtime_self_model() -> str:
    from ancilla_bot.runtime.capability import list_capabilities
    from ancilla_bot.runtime.policy import approval_mode, effect_verdict

    caps = list_capabilities()
    names = [c.name for c in caps if "__" not in c.name]
    mcp_n = sum(1 for c in caps if "__" in c.name)
    allow = settings.get("ANCILLA_BASH_ALLOWLIST").strip() or "(none)"
    persona = get_active_persona()
    lines = [
        "## Runtime self model",
        f"active_persona: {persona.name}",
        f"run_source: {run_source.get()}",
        f"sandbox_run: {'available' if any(c.name == 'sandbox_run' and c.available for c in caps) else 'unavailable (no Docker)'}",
        f"bash_allowlist: {allow}",
        f"approval_mode: {approval_mode()}",
        "permissions:",
        *(f"  {e}: {effect_verdict(e)}" for e in ("privileged", "external_write", "send", "destructive")),
        "capabilities: " + ", ".join(names),
    ]
    if persona.resources_notes:
        lines.append(f"resources: {persona.resources_notes}")
    if mcp_n:
        lines.append(f"mcp_tools: {mcp_n}")
    return "\n".join(lines)
