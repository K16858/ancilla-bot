"""CLI: ancilla vault set|list|rm（DB と鍵を直接使う。値は引数に取らず、画面に出さない入力か標準入力で受ける）"""

from __future__ import annotations

import argparse
import getpass
import sys

from ancilla_bot import vault


def cmd_vault(args: argparse.Namespace) -> int:
    action = args.vault_command
    try:
        if action == "set":
            value = getpass.getpass(f"{args.name} の値（表示されません）: ") if sys.stdin.isatty() else sys.stdin.read().rstrip("\r\n")
            vault.put(args.name, value, args.purpose, args.destinations)
            print("保管しました")
        elif action == "rm":
            ok = vault.delete(args.name)
            print("消しました" if ok else "その項目はありません")
            return 0 if ok else 1
        else:
            for i in vault.list_items():
                print(f"{i['name']}\t{i['purpose']}\t{','.join(i['destinations'])}\tcreated={i['created_at']}\tused={i['used_at'] or '-'}")
    except vault.VaultError as e:
        print(f"Error: {e}")
        return 1
    return 0
