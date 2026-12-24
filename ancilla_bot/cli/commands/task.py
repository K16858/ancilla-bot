"""CLI: ancilla task list [--all] | show <id>"""

from __future__ import annotations

import argparse
import json

from ancilla_bot.heartbeat import db


def _list(include_closed: bool) -> list[dict]:
    db.ensure_schema()
    where = "" if include_closed else " WHERE completed = 0"
    with db._conn() as c:
        cur = c.execute(f"SELECT * FROM user_tasks{where} ORDER BY id")
        return [db._row_to_dict(cur, r) for r in cur.fetchall()]


def cmd_task(args: argparse.Namespace) -> int:
    action = getattr(args, "task_command", None)
    if action == "list":
        rows = _list(bool(getattr(args, "all", False)))
        if not rows:
            print("(タスクなし)")
            return 0
        for r in rows:
            head = " ".join(r["content"].split())[:40]
            print(f"{r['id']}\t{r['kind']}\t{r['status']}\t{r['scheduled_at']}\t{head}")
        return 0
    if action == "show":
        t = db.get_user_task(args.id)
        if t is None:
            print(f"Error: タスク #{args.id} が見つかりません")
            return 1
        arts = json.loads(t["artifacts"] or "[]")
        run = ""
        if t["last_run_id"]:
            with db._conn() as c:
                r = c.execute("SELECT status FROM agent_runs WHERE id = ?", (t["last_run_id"],)).fetchone()
            run = f"{t['last_run_id']} ({r[0] if r else '記録なし'})"
        for k in ("id", "kind", "status", "scheduled_at", "notified_at", "owner", "source", "created_at"):
            print(f"{k}: {t[k]}")
        if t["kind"] == "handoff":
            print(f"assignee: {t['assignee']}")
            print(f"claimed_by: {t['claimed_by'] or '(なし)'}")
        print(f"content: {t['content']}")
        print(f"progress: {t['progress']}")
        print("artifacts: " + (", ".join(arts) if arts else "(なし)"))
        print(f"last_run: {run or '(なし)'}")
        return 0
    print(f"Error: unknown task command: {action}")
    return 1
