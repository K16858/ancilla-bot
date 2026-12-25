from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.core.run_context import has_read_external, is_autonomous, run_agent, run_source, run_task_id
from ancilla_bot.runtime.capability import get_capability

ALLOW = "allow"
DENY = "deny"
REQUIRE_APPROVAL = "require_approval"

# 会話での承認モード × effect の判定表。載っていない effect は ALLOW。
# careful は standard と同じ表（スコープ付き許可は standard だけで効く）。
# auto の privileged が ALLOW なのは、毎回カードにする役を同梱ルール（effect:privileged = ask）に移したため。
_ASK = REQUIRE_APPROVAL
_STANDARD = {"external_write": _ASK, "send": _ASK, "destructive": _ASK, "privileged": _ASK}
_MODE_TABLE: dict[str, dict[str, str]] = {
    "careful": dict(_STANDARD),
    "standard": dict(_STANDARD),
    "auto": {"external_write": ALLOW, "send": ALLOW, "destructive": ALLOW, "privileged": ALLOW},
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
    from ancilla_bot.runtime.rules import match_rule

    rule = match_rule("", effect)  # effect 単位のルールだけ見る（ツール名のルールは個別）
    if rule is not None and rule["verdict"] in ("ask", "deny"):
        v = DENY if rule["verdict"] == "deny" else REQUIRE_APPROVAL
    return DENY if is_autonomous() and v == REQUIRE_APPROVAL else v


@dataclass(frozen=True)
class Decision:
    verdict: str
    message: str = ""


def _persona_switch_loosens(args: dict[str, Any] | None) -> bool:
    """ツールでペルソナを替えると、今のペルソナの拒否・承認の規則が外れるか（規則を変えるのは利用者だけ）。"""
    from ancilla_bot.runtime.persona import get_active_persona, load_persona

    name = str((args or {}).get("name") or "").strip()
    if not name:
        return False
    cur, new = get_active_persona(), load_persona(name)
    still_gated = set(new.tools_deny) | set(new.tools_require_approval)
    return not set(cur.tools_deny) <= set(new.tools_deny) or not set(cur.tools_require_approval) <= still_gated


# ponytail: agent 発の Run では allow ルールを無視する。routine / job は agent 所有のものも含めて
# 適格扱い（run_source では持ち主を区別できない）。持ち主が分かれたら agent 所有を外す。
_AGENT_INITIATED = frozenset({"heartbeat", "idle_reflection", "event"})


def _allow_rule_eligible(effect: str) -> bool:
    """allow ルールが効く実行か。ホストでの実行（privileged）は、会話でしか allow ルールで通さない。"""
    if effect == "privileged" and is_autonomous():
        return False
    return run_source.get() not in _AGENT_INITIATED and not has_read_external()


def _permit_allows(tool_name: str, effect: str) -> bool:
    """standard の external_write だけ、スコープ付き許可で承認なしにできる（careful・send・destructive・privileged は対象外）。"""
    if effect != "external_write" or approval_mode() != "standard" or has_read_external():
        return False
    from ancilla_bot.runtime.rules import active_permit

    tid = run_task_id.get()
    return active_permit(tool_name, f"task:{tid}" if tid is not None else "conversation")


# 外のエージェント（MCP）の依頼で動く Run に使わせてよいツール。これ以外はすべて断る（後から足した道具や、コネクタの道具 <server>__<tool> も）。
# 利用者の記憶・メモ・予定・家電・通知・ルーチン・接続先など、本人の権限で見る・動かすものは入れない
_AGENT_ALLOWED = frozenset({
    "finish", "load_skill", "get_time", "tool_schema", "task_update",
    "read_file", "list_workspace", "write_file", "edit_file_safe", "move_file",
    "web_search", "fetch_page", "search_arxiv",
})


def agent_may_use(tool_name: str) -> bool:
    """外のエージェントの依頼で動く Run でなければ、いつも True。見せる道具（capability.tool_available）と実行の判定で同じものを使う。"""
    return not run_agent.get() or tool_name in _AGENT_ALLOWED


def decide(tool_name: str, args: dict[str, Any] | None = None) -> Decision:
    """args は引数を見て判定するツール（homelab_run_action）用。args なしは fail closed で DENY。"""
    if not agent_may_use(tool_name):
        return Decision(DENY, f"Error: capability '{tool_name}' is denied for requests from other agents.")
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
    from ancilla_bot.runtime.rules import match_rule

    # Pack の「引数を見て判定するツール」（homelab_run_action など）は effect が privileged のままだが、判定は Pack のフックが担う。
    # effect: ルール（同梱の privileged = ask 含む）はここでは効かせず、ツール名のルールだけ見る。
    from ancilla_bot import packs

    rule = match_rule(tool_name, "" if tool_name in packs.args_tools() else cap.effect)
    hook: Decision | None = None
    if tool_name in packs.args_tools():
        # effect は privileged のまま = このフックを通らない経路は effect で承認必須/自律 DENY になる
        verdict, msg = packs.policy_verdict(tool_name, args, is_autonomous())
        hook = Decision(verdict, msg)
        if hook.verdict == DENY:
            return hook
    elif (
        is_autonomous()
        and _mode_verdict(cap.effect) == REQUIRE_APPROVAL
        and not (rule is not None and rule["verdict"] == "allow" and _allow_rule_eligible(cap.effect))
        and not _permit_allows(tool_name, cap.effect)
    ):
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
    if rule is not None and rule["verdict"] == "deny":
        return Decision(DENY, f"Error: capability '{tool_name}' is denied by your approval rule.")
    if rule is not None and rule["verdict"] == "ask":
        if is_autonomous():
            return Decision(DENY, f"Error: capability '{tool_name}' ({cap.effect}) is denied for {run_source.get()}.")
        return Decision(REQUIRE_APPROVAL, f"Error: capability '{tool_name}' requires approval by your approval rule.")
    if hook is not None:  # 引数判定ツールは deny / ask ルールだけ効く（allow は効かない）
        return hook
    if rule is not None and rule["verdict"] == "allow" and _allow_rule_eligible(cap.effect):
        return Decision(ALLOW)
    if _mode_verdict(cap.effect) == REQUIRE_APPROVAL and not _permit_allows(tool_name, cap.effect):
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
