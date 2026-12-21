import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from ancilla_bot import discord_bot
from ancilla_bot.discord_bot import approval_view_for, extract_approval_run_id
from ancilla_bot.runtime.approval import approval_request_message

MSG = approval_request_message("abc123", "shell_run", {"cmd": "ls"})
HOMELAB = approval_request_message("hl9", "homelab_run_action", {"action": "restart", "target": "x"})


def test_extract_run_id() -> None:
    assert extract_approval_run_id(MSG) == "abc123"
    assert extract_approval_run_id(HOMELAB) == "hl9"
    assert extract_approval_run_id("ただの返事") is None


def _interaction(user_id: int):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def test_view_attached_only_with_request() -> None:
    async def run():
        view = approval_view_for(MSG, "1")
        assert [b.label for b in view.children] == ["承認", "却下"]
        assert approval_view_for("普通の返事", "1") is None

    asyncio.run(run())


def test_owner_press_calls_core_and_disables(monkeypatch) -> None:
    calls = MagicMock(return_value="承認しました")
    monkeypatch.setattr(discord_bot, "request_core_approval", calls)

    async def run():
        view = approval_view_for(MSG, "1")
        it = _interaction(1)
        await view.children[0].callback(it)
        calls.assert_called_once_with("approve", "abc123", "discord")
        assert all(b.disabled for b in view.children)
        it.followup.send.assert_awaited_once_with("承認しました")

        view2 = approval_view_for(MSG, "1")
        await view2.children[1].callback(_interaction(1))
        calls.assert_called_with("reject", "abc123", "discord")

    asyncio.run(run())


def test_non_owner_refused(monkeypatch) -> None:
    calls = MagicMock()
    monkeypatch.setattr(discord_bot, "request_core_approval", calls)

    async def run():
        view = approval_view_for(MSG, "1")
        it = _interaction(2)
        await view.children[0].callback(it)
        calls.assert_not_called()
        it.response.send_message.assert_awaited_once_with("この操作はできません", ephemeral=True)
        assert not any(b.disabled for b in view.children)

    asyncio.run(run())
