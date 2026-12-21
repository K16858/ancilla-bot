"""アイドル時の自律内省（Idle Reflection）。"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Final

from loguru import logger

from ancilla_bot import settings
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat.db import (
    get_due_reminders,
    list_agent_run_steps,
    list_agent_runs,
    manage_state as db_manage_state,
)
from ancilla_bot.memory.conversation_store import load_active_history

# Idle Reflection 設定（環境変数で上書き可）
IDLE_POLL_SEC: Final[int] = 60  # アイドル監視のポーリング間隔（秒）
_STARTED = time.time()  # 最初の idle では「前回」がないので起動時刻を基準にする（再起動で全ファイルが並ばない）
_SKIP_DIRS = frozenset({"sandbox", "pages", "skills"})
_SCAN_LIMIT = 2000


def idle_threshold_sec() -> int:
    return settings.get("ANCILLA_IDLE_THRESHOLD_MIN") * 60


def idle_cooldown_sec() -> int:
    return settings.get("ANCILLA_IDLE_COOLDOWN_MIN") * 60


def _load_pending_self_tasks() -> str:
    """source='self' かつ completed=0 の agent_tasks を取得してプロンプト用文字列に変換する。"""
    try:
        import json
        raw = db_manage_state(
            table="agent_tasks",
            operation="select",
            payload={"source": "self", "completed": False, "limit": 20},
        )
        tasks = json.loads(raw) if raw and raw.startswith("[") else []
        if not tasks:
            return ""
        lines = [f"  [{t['id']}] {t['content']}" for t in tasks]
        return "\n".join(lines)
    except Exception:
        return ""


def _load_idle_working_memory() -> str:
    try:
        import json
        raw = db_manage_state(
            table="idle_memory",
            operation="select",
            payload={"status": "open", "limit": 20},
        )
        items = json.loads(raw) if raw and raw.startswith("[") else []
        wakeups = get_due_reminders(kind="agent_wakeup")
        lines: list[str] = []
        for it in items:
            lines.append(f"  [{it.get('id')}][{it.get('kind')}] {it.get('subject')}: {it.get('content')}")
        for w in wakeups:
            lines.append(f"  [wakeup {w['id']}] {w['content']} @ {w['scheduled_at']}")
        return "\n".join(lines)
    except Exception:
        return ""


_SECTION_CAP = 10
_DEADLINE_DAYS = 14
_THREAD_DAYS = 7


def _cap(lines: list[str]) -> str:
    extra = f"\n  (+{len(lines) - _SECTION_CAP} more)" if len(lines) > _SECTION_CAP else ""
    return "\n".join(lines[:_SECTION_CAP]) + extra


def _routine_lines() -> list[str]:
    from ancilla_bot.autonomy.routines import list_routines

    lines: list[str] = []
    for r in list_routines():
        if r["draft"]:
            lines.append(
                f"  [draft {r['id']}] {r['title']} ({r['schedule_text']}): waiting for the USER's approval; "
                "you cannot approve it. Remind the user via notify_user if it has been waiting."
            )
        elif r["enabled"] and r.get("last_status") in ("failed", "late"):
            lines.append(
                f"  [routine {r['id']}] {r['title']} ({r['schedule_text']}): last run {r['last_status']}"
                f" at {r.get('last_run_at') or '?'}"
            )
    return lines


def _thread_lines() -> list[str]:
    # threads テーブルは kind/title/updated_at だけで、未解決の項目は持たない。
    # いちばん正直な信号は「最近動いたトピック」なので、直近7日に動いたものをタイトルで出す。
    from ancilla_bot.heartbeat.db import list_threads

    cutoff = (datetime.now() - timedelta(days=_THREAD_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    return [
        f"  [thread {t['id']}] {t['title']} (last active {t['updated_at']})"
        for t in list_threads()
        if t["kind"] == "topic" and t["updated_at"] >= cutoff
    ]


def _goal_lines() -> list[str]:
    # 目標は memories(kind='goal') に入り、期限は expires_at。list_memories は期限切れを隠すので直接読む。
    from ancilla_bot.heartbeat import db

    db.ensure_schema()
    with db._conn() as c:
        rows = c.execute(
            "SELECT id, content, expires_at FROM memories WHERE kind = 'goal' AND lifecycle = 'active' "
            "AND status IN ('user', 'observed') AND expires_at IS NOT NULL AND expires_at != '' ORDER BY expires_at"
        ).fetchall()
    today = datetime.now().date()
    lines: list[str] = []
    for mid, content, expires in rows:
        try:
            days = (datetime.fromisoformat(str(expires).replace("Z", "+00:00")).date() - today).days
        except ValueError:
            continue
        if days <= _DEADLINE_DAYS:
            when = f"overdue by {-days} days" if days < 0 else f"due in {days} days"
            lines.append(f"  [goal {mid}] {content} ({when})")
    return lines


def _new_file_lines() -> list[str]:
    from ancilla_bot.cli.paths import get_workspace

    since = STATE.last_idle_reflection_time or _STARTED
    root = get_workspace()
    found: list[str] = []
    seen = 0
    # ponytail: 走査は2000エントリで打ち切る。巨大な作業場では新しいファイルを見落とすことがある。上限を上げるか差分監視にする
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and not (dirpath == str(root) and d in _SKIP_DIRS)]
        for name in files:
            seen += 1
            if seen > _SCAN_LIMIT:
                return found
            if name.startswith("."):
                continue
            p = os.path.join(dirpath, name)
            try:
                if os.path.getmtime(p) > since:
                    found.append("  " + os.path.relpath(p, root).replace("\\", "/"))
            except OSError:
                continue
    return found


def _safe(fn) -> list[str]:
    try:
        return fn()
    except Exception as e:
        logger.warning("idle commitments: {} failed: {}", fn.__name__, e)
        return []


def _build_commitments_block() -> str:
    """コードが組む「いま抱えていること」。モデルの申告ではなく DB の中身だけを並べる。"""
    sections: list[tuple[str, str]] = [
        ("Your pending self-tasks (source=self, completed=0)", _load_pending_self_tasks()),
        ("Idle working memory (open) and due agent_wakeups", _load_idle_working_memory()),
        ("Routines needing attention (last run failed/late, or drafts awaiting user approval)", _cap(_safe(_routine_lines))),
        (f"Topic threads active in the last {_THREAD_DAYS} days", _cap(_safe(_thread_lines))),
        (f"Goals due within {_DEADLINE_DAYS} days or overdue", _cap(_safe(_goal_lines))),
        ("New files in the workspace since the last idle reflection", _cap(_safe(_new_file_lines))),
    ]
    return "\n\n".join(f"[{title}]:\n{body}" for title, body in sections if body.strip())


def _build_idle_reflection_message(idle_min: int = 0) -> str:
    """
    Idle Reflection メッセージを組み立てる。
    idle_min: ユーザーからの最終入力からの経過分数。
    """
    idle_str = f"{idle_min} minutes" if idle_min > 0 else "a while"
    commitments = _build_commitments_block()
    commit_block = (
        "[YOUR COMMITMENTS — loaded automatically from the database]\n" + commitments
        if commitments
        else "[YOUR COMMITMENTS] Nothing is open right now."
    )

    return (
        f"[SYSTEM_EVENT: IDLE_REFLECTION] No user input for {idle_str}.\n\n"
        f"{commit_block}\n\n"
        "Step 1 — commitments first.\n"
        "  - Go through the commitments above. For each, either do the next step yourself or propose it to the user via notify_user.\n"
        "  - Routine drafts need the user's approval; you cannot approve them, only remind.\n"
        "  - Update your self-task status as you make progress.\n\n"
        "Step 2 — explore freely, only once nothing is left to do in step 1.\n"
        "  - Any topic or action is fine: research, note updates, cleanup, brainstorming, a casual check-in.\n"
        "  - Do not repeat what you did in recent idle cycles; switch topic or angle. "
        "Avoid notifications with essentially the same content as recent ones.\n\n"
        "If nothing meaningful is found, finish with a brief final answer."
    )


def _arg_summary(raw: str) -> str:
    try:
        args = json.loads(raw or "{}")
    except ValueError:
        args = raw
    text = json.dumps(args, ensure_ascii=False) if not isinstance(args, str) else args
    text = " ".join(text.split())
    return text if len(text) <= 80 else text[:77] + "..."


def _build_activity_record(run_ids: list[str]) -> str:
    """実際のツール呼び出し（agent_run_steps）だけから、1行1件の記録を作る。モデルの最終回答は入れない。"""
    steps = [s for rid in run_ids for s in list_agent_run_steps(rid) if s.get("action")]
    lines = [
        f"{'✗ ' if s['status'] in ('failed', 'denied', 'error') or s.get('error') else ''}"
        f"{s['action']}: {_arg_summary(s.get('action_input_json') or '')}"
        for s in steps
    ]
    if len(lines) > 15:
        lines = lines[:15] + [f"ほか {len(lines) - 15} 件"]
    return "\n".join(lines)


def _record_activity(before_ids: set[str]) -> None:
    from ancilla_bot.notifications.store import append_notification

    # ponytail: Run の id はループの中で作られ返らないので、前後の差分で取る（idle は自律の枠で1本だけなので混ざらない）。
    # ループが run_id を返すようになったら、それを使う
    run_ids = [
        r["id"] for r in reversed(list_agent_runs(limit=20))
        if r["source"] == "idle_reflection" and r["id"] not in before_ids
    ]
    message = _build_activity_record(run_ids)
    if message:
        append_notification(
            message,
            source="report",
            category="activity",
            title="空き時間にしたこと",
            reason="空き時間に自分で動いた記録（実際のツール呼び出しから）",
        )


def idle_reflection_loop(runtime: AgentRuntime, stop: threading.Event) -> None:
    """
    アイドル時間を監視し、閾値を超えたら Idle Reflection を実行する。
    ANCILLA_IDLE_THRESHOLD_MIN（デフォルト30分）以上入力がなく、
    かつ ANCILLA_IDLE_COOLDOWN_MIN（デフォルト60分）以上前に最後の reflection が実行されていれば発動。
    """
    while not stop.is_set():
        stop.wait(IDLE_POLL_SEC)
        if stop.is_set():
            break
        try:
            now = time.time()
            idle_sec = now - STATE.last_user_input_time
            since_last = now - STATE.last_idle_reflection_time
            if idle_sec < idle_threshold_sec():
                continue
            if since_last < idle_cooldown_sec():
                continue
            if not runtime.try_begin("autonomous"):
                continue
            try:
                idle_min = int(idle_sec / 60)
                msg = _build_idle_reflection_message(idle_min)
                history = STATE.shared_history if STATE.shared_history is not None else load_active_history()
                # ループは run id を返さないので、前後の差で今回の Run を特定する（idle は排他実行）
                before_ids = {r["id"] for r in list_agent_runs(limit=20)}
                try:
                    run_agent_loop_with_tools(
                        msg,
                        history,
                        on_turn=None,
                        max_turns=settings.get("ANCILLA_IDLE_MAX_TOOL_TURNS"),
                        nag_interval=3,
                        nag_message="Check and update your agent_tasks (source=self) to track progress.",
                        source="idle_reflection",
                    )
                finally:  # 成功でも失敗でも、実際にやったことを記録する
                    try:
                        _record_activity(before_ids)
                    except Exception as e:
                        logger.warning("idle activity record failed: {}", e)
                # SYSTEM_EVENT 往復は共有履歴/overflow に残さない（要約肥大化を防ぐ）
                STATE.last_idle_reflection_time = time.time()
                logger.info("idle reflection triggered after {} min idle", idle_min)
            except Exception as e:
                logger.warning("idle reflection failed: {}", e)
            finally:
                runtime.end()
        except Exception as e:
            logger.warning("idle reflection loop error: {}", e)
