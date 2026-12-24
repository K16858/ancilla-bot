"""CLI: ancilla api token create|revoke|list / ancilla api code"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from ancilla_bot.api import tokens


def cmd_api(args: argparse.Namespace) -> int:
    if getattr(args, "api_command", "") == "code":
        try:
            print(tokens.create_login_code(args.name or datetime.now().strftime("device-%Y%m%d-%H%M%S"), args.role))
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        print("10 分以内に WebUI か Companion のログイン画面で入力してください（1 回だけ使えます）", file=sys.stderr)
        from ancilla_bot.cli.health import lan_urls

        for url in lan_urls("/companion/"):  # LAN を開いていれば、タブレットで開く先
            print(f"  {url}", file=sys.stderr)
        return 0
    action = args.token_command
    if action == "create":
        try:
            print(tokens.create_api_token(args.name, args.role))
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        print("(このトークンは再表示できません。同名で再発行すると古いトークンは失効します)", file=sys.stderr)
    elif action == "revoke":
        ok = tokens.revoke_api_token(args.name)
        print("失効しました" if ok else "有効なトークンがありません")
        return 0 if ok else 1
    else:
        for t in tokens.list_api_tokens():
            print(f"{t['name']}\t{t['role']}\t{'revoked' if t['revoked_at'] else 'active'}\tcreated={t['created_at']}")
    return 0
