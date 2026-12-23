"""mail を Pack として登録する。ANCILLA_MAIL_HOST・ANCILLA_MAIL_USER・保管庫の mail-imap がそろうまでツールを見せない。
Ancilla 自身のアドレスのツール（agent_mail_*）は、アドレス・IMAP・SMTP・保管庫の agent-mail がそろうまで見せない（送るのは持ち主の確認も要る）。"""

from __future__ import annotations

import threading
from typing import Any

from ancilla_bot import settings
from ancilla_bot.packs import Pack

_AGENT_TOOLS = ("agent_mail_list", "agent_mail_read", "agent_mail_send")


def _register_tools() -> None:
    from ancilla_bot.mail import agent, tools  # noqa: F401  import するだけで ToolSpec が登録される


def _tool_available(name: str) -> bool | None:
    if name in _AGENT_TOOLS:
        from ancilla_bot.mail import agent

        return agent.configured() and (name != "agent_mail_send" or agent.owner() is not None)
    if name not in ("mail_list", "mail_read", "mail_draft"):
        return None
    from ancilla_bot.mail.tools import configured

    return configured() and (name != "mail_draft" or bool(settings.get("ANCILLA_MAIL_DRAFTS")))


def _policy_hook(name: str, args: dict[str, Any], autonomous: bool) -> tuple[str, str]:
    from ancilla_bot.mail import agent

    return agent._policy_hook(name, args, autonomous)


def _approval_detail(name: str, args: dict[str, Any], created=None) -> str | None:
    from ancilla_bot.mail import agent

    return agent._approval_detail(name, args, created)


def _cli(subparsers: Any) -> None:
    from ancilla_bot.mail.cli import add_parsers

    add_parsers(subparsers)


def _run_cli(args: Any) -> int:
    from ancilla_bot.mail.cli import cmd_mail

    return cmd_mail(args)


def _start_services(runtime: Any, stop: threading.Event) -> list[threading.Thread]:
    from ancilla_bot.mail import agent, inbox

    if not agent.configured():  # 設定した後は Core の再起動で始まる
        return []
    t = threading.Thread(target=inbox.run, args=(stop,), daemon=True, name="agent-mail-inbox")
    t.start()
    return [t]


PACK = Pack(
    name="mail", register_tools=_register_tools, tool_available=_tool_available,
    args_tools=frozenset({"agent_mail_send"}), policy_hook=_policy_hook, approval_detail=_approval_detail,
    cli_command="mail", cli=_cli, run_cli=_run_cli, start_services=_start_services,
)
