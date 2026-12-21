from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.core.run_context import has_read_external, is_autonomous, run_source
from ancilla_bot.runtime.capability import get_capability

ALLOW = "allow"
DENY = "deny"
REQUIRE_APPROVAL = "require_approval"

# 会話での承認モード × effect の判定表。載っていない effect は ALLOW。
# careful は今は standard と同じ（standard のスコープ付き許可は 2-4c で足す）。
_ASK = REQUIRE_APPROVAL
_STANDARD = {"external_write": _ASK, "send": _ASK, "destructive": _ASK, "privileged": _ASK}
_MODE_TABLE: dict[str, dict[str, str]] = {
    "careful": dict(_STANDARD),
    "standard": dict(_STANDARD),
    "auto": {"external_write": ALLOW, "send": ALLOW, "destructive": ALLOW, "privileged": _ASK},
}


def approval_mode() -> str:
    """不明な値は警告して careful（厳しい側）。"""
    mode = settings.get("ANCILLA_APPROVAL_MODE").strip().lower()
    if mode not in _MODE_TABLE:
        logger.warning("unknown ANCILLA_APPROVAL_MODE {!r}; using careful", mode)
        return "careful"
    return mode


def _mode_verdict(effect: str) -> str:
    mode = approval_mode()
    if mode == "auto" and (is_autonomous() or has_read_external()):  # 外を読んだ Run は auto でも standard
        mode = "standard"
    return _MODE_TABLE[mode].get(effect, ALLOW)


def effect_verdict(effect: str) -> str:
    """今の実行でこの effect がどうなるか（自律ではカードの代わりに拒否）。自己モデルの表示用。"""
    v = _mode_verdict(effect)
    return DENY if is_autonomous() and v == REQUIRE_APPROVAL else v


@dataclass(frozen=True)
class Decision:
    verdict: str
    message: str = ""


HOMELAB_ACTION_TOOL = "homelab_run_action"


def _persona_switch_loosens(args: dict[str, Any] | None) -> bool:
    """ツールでペルソナを替えると、今のペルソナの拒否・承認の規則が外れるか（規則を変えるのは利用者だけ）。"""
    from ancilla_bot.runtime.persona import get_active_persona, load_persona

    name = str((args or {}).get("name") or "").strip()
    if not name:
        return False
    cur, new = get_active_persona(), load_persona(name)
    still_gated = set(new.tools_deny) | set(new.tools_require_approval)
    return not set(cur.tools_deny) <= set(new.tools_deny) or not set(cur.tools_require_approval) <= still_gated


def decide(tool_name: str, args: dict[str, Any] | None = None) -> Decision:
    """args は引数を見て判定するツール（homelab_run_action）用。args なしは fail closed で DENY。"""
    from ancilla_bot.runtime.persona import (
        tool_denied_by_persona,
        tool_requires_approval_by_persona,
    )

    cap = get_capability(tool_name)
    if cap is None:
        return Decision(DENY, f"Error: capability '{tool_name}' is not registered.")
    from ancilla_bot.runtime.never import never_match

    if (m := never_match(tool_name, args)) is not None:
        return Decision(
            DENY,
            f"Error: '{tool_name}' is never executed ({m[0]}): {m[1]}. "
            "This is denied in every approval mode.",
        )
    hook: Decision | None = None
    if tool_name == HOMELAB_ACTION_TOOL:
        # 主体 × Action × 対象 の細粒度判定（宣言は homelab.yaml）。effect は privileged のまま
        # = このフックを通らない経路は effect で承認必須/自律 DENY になる
        from ancilla_bot.homelab.actions import llm_verdict

        a = args if isinstance(args, dict) else {}
        verdict, msg = llm_verdict(
            a.get("action"), a.get("target"), {"lines": a.get("lines")}, is_autonomous()
        )
        hook = Decision(verdict, msg)
        if hook.verdict == DENY:
            return hook
    elif is_autonomous() and _mode_verdict(cap.effect) == REQUIRE_APPROVAL:
        return Decision(
            DENY,
            f"Error: capability '{tool_name}' ({cap.effect}) is denied for {run_source.get()}.",
        )
    if tool_name == "set_persona" and _persona_switch_loosens(args):
        if is_autonomous():
            return Decision(DENY, f"Error: switching persona to loosen its tool rules is denied for {run_source.get()}.")
        return Decision(
            REQUIRE_APPROVAL,
            "Error: switching persona would lift the current persona's tool rules, so it requires approval.",
        )
    if tool_requires_approval_by_persona(tool_name):
        return Decision(
            REQUIRE_APPROVAL,
            f"Error: capability '{tool_name}' requires approval for the active persona.",
        )
    if tool_denied_by_persona(tool_name):
        return Decision(
            DENY,
            f"Error: capability '{tool_name}' is denied for the active persona.",
        )
    if hook is not None:
        return hook
    if _mode_verdict(cap.effect) == REQUIRE_APPROVAL:
        return Decision(
            REQUIRE_APPROVAL,
            f"Error: capability '{tool_name}' ({cap.effect}) requires approval.",
        )
    return Decision(ALLOW)


def check(tool_name: str, args: dict[str, Any] | None = None) -> str | None:
    decision = decide(tool_name, args)
    if decision.verdict == ALLOW:
        return None
    return decision.message


def gated_call(
    tool_name: str,
    func: Callable[..., str],
    args: dict[str, Any],
) -> tuple[str, str]:
    decision = decide(tool_name, args)
    if decision.verdict == DENY:
        return "policy_denied", decision.message
    if decision.verdict == REQUIRE_APPROVAL:
        return "approval_pending", decision.message
    return "tool_succeeded", func(**args)
