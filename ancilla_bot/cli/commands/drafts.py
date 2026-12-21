"""CLI: ancilla drafts [list] | approve|reject skill <name> | approve|reject routine|script <id>"""

from __future__ import annotations

import argparse

from ancilla_bot.skills import drafts


def cmd_drafts(args: argparse.Namespace) -> int:
    action = getattr(args, "drafts_command", None) or "list"
    if action == "list":
        d = drafts.list_drafts()
        if not d["skills"] and not d["routines"] and not d["scripts"]:
            print("(下書きなし)")
        for s in d["skills"]:
            print(f"skill\t{s['name']}\t{s['created_at']}\t{s['preview'][:60]!r}")
        for r in d["routines"]:
            print(f"routine\t{r['id']}\t{r['schedule_text']}\t{r['title']}")
        for s in d["scripts"]:
            print(f"script\t{s['id']}\t{s['schedule_text']}\t{s['title']}\n{s['script']}")
        return 0
    kind, key = args.kind, args.key
    try:
        if kind in ("routine", "script"):
            key = int(key)
        getattr(drafts, f"{action}_{kind}")(key)
    except (LookupError, ValueError) as e:
        print(f"Error: {e}")
        return 1
    print(f"{key} を{'承認' if action == 'approve' else '却下'}しました")
    return 0
