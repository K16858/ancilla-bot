"""mail を Pack として登録する。ANCILLA_MAIL_HOST・ANCILLA_MAIL_USER・保管庫の mail-imap がそろうまでツールを見せない。"""

from __future__ import annotations

from ancilla_bot import settings
from ancilla_bot.packs import Pack


def _register_tools() -> None:
    from ancilla_bot.mail import tools  # noqa: F401  import するだけで ToolSpec が登録される


def _tool_available(name: str) -> bool | None:
    if name not in ("mail_list", "mail_read", "mail_draft"):
        return None
    from ancilla_bot.mail.tools import configured

    return configured() and (name != "mail_draft" or bool(settings.get("ANCILLA_MAIL_DRAFTS")))


PACK = Pack(name="mail", register_tools=_register_tools, tool_available=_tool_available)
