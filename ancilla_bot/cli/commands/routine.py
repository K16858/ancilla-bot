"""CLI: ancilla routine list|add|add-template|templates|stop|start|delete"""

from __future__ import annotations

import argparse

from ancilla_bot.autonomy import routines
from ancilla_bot.autonomy.schedule import describe

_DAYS = {n: i for i, n in enumerate(("mon", "tue", "wed", "thu", "fri", "sat", "sun"))}
_DAYS.update({c: i for i, c in enumerate("月火水木金土日")})


def _parse_days(raw: str) -> list[int]:
    out = []
    for part in raw.split(","):
        key = part.strip().lower()
        if key not in _DAYS:
            raise ValueError(f"曜日を解釈できません: {part.strip()!r}（mon〜sun または 月〜日）")
        out.append(_DAYS[key])
    return out


def _schedule(args: argparse.Namespace) -> dict:
    days = getattr(args, "days", None)
    if getattr(args, "weekly", None):
        if not days:
            raise ValueError("--weekly には --days が必要です（例: --days mon,wed,fri）")
        return {"kind": "weekly", "time": args.weekly, "weekdays": _parse_days(days)}
    if days:
        raise ValueError("--days は --weekly と一緒に指定してください")
    if getattr(args, "daily", None):
        return {"kind": "daily", "time": args.daily}
    if getattr(args, "on_event", None):
        return {"kind": "event", "event": args.on_event, "match": getattr(args, "match", None) or ""}
    return {"kind": "interval", "every_min": args.every}


def cmd_routine(args: argparse.Namespace) -> int:
    action = getattr(args, "routine_command", None)
    try:
        if action == "list":
            rows = routines.list_routines(include_disabled=bool(getattr(args, "all", False)))
            if not rows:
                print("(ルーチンなし)")
                return 0
            for r in rows:
                state = "enabled" if r["enabled"] else "stopped"
                last = f"\tlast={r['last_status']}" if r["last_status"] else ""
                print(f"{r['id']}\t{state}\t{r['schedule_text']}\tnext={r['next_run_at']}\t{r['title']}{last}")
            return 0
        if action == "add":
            steps = None
            if getattr(args, "steps", None):
                with open(args.steps, encoding="utf-8") as f:
                    steps = f.read()
            r = routines.create_routine(args.title, args.prompt, _schedule(args), steps=steps, approved=True)
            print(f"#{r['id']} を作成しました: {r['schedule_text']} / next={r['next_run_at']}")
            if steps and r["approved_script_sha"]:
                print("ホストで動かすスクリプトは、あなたが指定したので承認済みです（スクリプトを変えると、あらためて承認が要ります）")
            return 0
        if action == "templates":
            for name, t in routines.TEMPLATES.items():
                print(f"{name}	{t['title']}	{describe(t['schedule'])}")
            return 0
        if action == "add-template":
            r = routines.create_from_template(args.name, time=getattr(args, "time", None))
            print(f"#{r['id']} を作成しました: {r['title']} / {r['schedule_text']} / next={r['next_run_at']}")
            return 0
        if action in ("stop", "start"):
            r = routines.set_enabled(args.id, action == "start")
            if r is None:
                print(f"Error: ルーチン #{args.id} が見つかりません")
                return 1
            print(f"#{r['id']} を{'再開' if r['enabled'] else '停止'}しました（next={r['next_run_at']}）")
            return 0
        if action == "delete":
            if not routines.delete_routine(args.id):
                print(f"Error: ルーチン #{args.id} が見つかりません")
                return 1
            print(f"#{args.id} を削除しました")
            return 0
        print(f"Error: unknown routine command: {action}")
        return 1
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}")
        return 1
