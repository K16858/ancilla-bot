"""ancilla mail preset|owner|owner-confirm: Ancilla 自身のメールアドレスの設定と、持ち主アドレスの確認。"""

from __future__ import annotations

import argparse
from typing import Any

from ancilla_bot.mail import agent
from ancilla_bot.mail.tools import MailError


def add_parsers(subparsers: Any) -> None:
    p = subparsers.add_parser("mail", help="Ancilla 自身のメールアドレス（設定の下書き・持ち主アドレスの確認）")
    sub = p.add_subparsers(dest="mail_command", required=True)
    pr = sub.add_parser("preset", help="主な提供元の IMAP / SMTP の設定を入れる（名前を省略すると一覧）")
    pr.add_argument("name", nargs="?", default="", choices=["", *agent.PRESETS])
    pr.add_argument("--address", default="", help="Ancilla のメールアドレス（ログイン名にもなる）")
    ow = sub.add_parser("owner", help="持ち主のアドレスに確認コードを送る（省略すると今の状態）")
    ow.add_argument("address", nargs="?", default="")
    sub.add_parser("owner-confirm", help="届いた確認コードで持ち主のアドレスを確定する").add_argument("code")


def cmd_mail(args: argparse.Namespace) -> int:
    cmd = args.mail_command
    try:
        if cmd == "preset":
            if not args.name:
                for n, (imap, smtp, aid) in agent.PRESETS.items():
                    print(f"{n}\tIMAP {imap}\tSMTP {smtp}" + (f"\t受け取り側 {aid}" if aid else ""))
                return 0
            if "@" not in args.address:
                print("Error: --address に Ancilla のメールアドレスを指定してください。")
                return 1
            imap, smtp, aid = agent.PRESETS[args.name]
            from ancilla_bot.cli.commands.setup import _setup_set

            pairs = [f"ANCILLA_AGENT_MAIL_ADDRESS={args.address}", f"ANCILLA_AGENT_MAIL_IMAP={imap}", f"ANCILLA_AGENT_MAIL_SMTP={smtp}"]
            rc = _setup_set(pairs + ([f"ANCILLA_AGENT_MAIL_AUTHSERV_ID={aid}"] if aid else []))
            if not aid:
                print("（この提供元では、メールでの依頼に使う受け取り側の名前を確かめられていません。docs/mail.md の「メールで頼む」を見てください）")
            h, p = imap.split(":")
            sh, sp = smtp.split(":")
            print(f"\n次にパスワードを保管庫に入れてください（Gmail・Outlook.com はアプリパスワードが要ることがあります。提供元の今の規則を確認してください）:\n  ancilla vault set agent-mail --for imap://{h}:{p} --for smtp://{sh}:{sp}")
            return rc
        if cmd == "owner":
            if not args.address:
                st = agent.owner_status()
                print(f"持ち主: {st['address'] or '(未設定)'}" + ("（確認済み）" if st["verified"] else "（未確認）" if st["address"] else ""))
                return 0
            addr = agent.request_owner(args.address)
            print(f"{addr} に確認コードを送りました（15 分以内）。届いたら `ancilla mail owner-confirm <コード>` を実行してください。")
        else:
            print(f"持ち主を {agent.confirm_owner(args.code)} に確定しました。")
    except MailError as e:
        print(f"Error: {e}")
        return 1
    except OSError:
        print("Error: メールの操作に失敗しました。")
        return 1
    return 0
