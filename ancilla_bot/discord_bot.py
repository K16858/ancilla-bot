from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re

import discord
import httpx

from ancilla_bot import settings
from ancilla_bot.channels import common
from ancilla_bot.notifications.pending_take import requeue_pending_jsonl_lines, take_pending_jsonl_lines
from ancilla_bot.notifications.attention import request_core_feedback, with_reason
from ancilla_bot.runtime.approval import parse_approval_command, request_core_approval

MAX_RESPONSE_CHARS = 1900
NOTIFY_POLL_INTERVAL = 30
NOTIFY_MAX_MESSAGE_CHARS = 1900
_APPROVAL_RE = re.compile(r"承認が必要です \(run_id=([^)\s]+)\)")


async def _handle_approval(text: str) -> str | None:
    """approve / reject は Core に頼む（承認したツールは Core 内で動く）。承認コマンドでなければ None。"""
    parsed = parse_approval_command(text)
    if parsed is None:
        return None
    return await asyncio.to_thread(request_core_approval, *parsed, "discord")


def extract_approval_run_id(text: str) -> str | None:
    """承認依頼の文面から最初の run_id を取り出す。無ければ None。"""
    m = _APPROVAL_RE.search(text or "")
    return m.group(1) if m else None


class ApprovalView(discord.ui.View):
    """承認依頼のメッセージに付ける 承認 / 却下 ボタン。オーナーだけ押せる。"""

    def __init__(self, run_id: str, owner_id: str, timeout: float | None = None) -> None:
        super().__init__(timeout=timeout)
        self.run_id = run_id
        self.owner_id = owner_id
        self.message: discord.Message | None = None
        for label, style, action in (
            ("承認", discord.ButtonStyle.success, "approve"),
            ("却下", discord.ButtonStyle.danger, "reject"),
        ):
            button = discord.ui.Button(label=label, style=style)
            button.callback = self._make_callback(action)
            self.add_item(button)

    def _make_callback(self, action: str):
        async def callback(interaction: discord.Interaction) -> None:
            if str(interaction.user.id) != self.owner_id:
                await interaction.response.send_message("この操作はできません", ephemeral=True)
                return
            for item in self.children:
                item.disabled = True
            await interaction.response.edit_message(view=self)
            self.stop()
            try:
                result = await asyncio.to_thread(request_core_approval, action, self.run_id, "discord")
            except Exception as e:
                result = f"承認の依頼に失敗しました: {e}"
            await interaction.followup.send((result or "完了しました")[:MAX_RESPONSE_CHARS])

        return callback

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            with contextlib.suppress(discord.HTTPException):
                await self.message.edit(view=self)


class FeedbackView(discord.ui.View):
    """通知に付ける「この種類は減らす」ボタン。オーナーだけ押せる。"""

    def __init__(self, notification_id: int, owner_id: str, timeout: float | None = 24 * 3600) -> None:
        super().__init__(timeout=timeout)
        self.notification_id = notification_id
        self.owner_id = owner_id
        self.message: discord.Message | None = None
        button = discord.ui.Button(label="この種類は減らす", style=discord.ButtonStyle.secondary)
        button.callback = self._callback
        self.add_item(button)

    async def _callback(self, interaction: discord.Interaction) -> None:
        if str(interaction.user.id) != self.owner_id:
            await interaction.response.send_message("この操作はできません", ephemeral=True)
            return
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()
        try:
            result = await asyncio.to_thread(request_core_feedback, self.notification_id, "less")
        except Exception as e:
            result = f"反応の記録に失敗しました: {e}"
        await interaction.followup.send(result[:MAX_RESPONSE_CHARS])

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            with contextlib.suppress(discord.HTTPException):
                await self.message.edit(view=self)


def approval_view_for(text: str, owner_id: str) -> ApprovalView | None:
    """文面に承認依頼があればボタン付き View を返す（複数あっても先頭の1件だけ。残りは approve / reject コマンドで）。"""
    run_id = extract_approval_run_id(text)
    if run_id is None:
        return None
    ttl = float(settings.get("ANCILLA_APPROVAL_TTL_HOURS") or 0)
    return ApprovalView(run_id, owner_id, timeout=ttl * 3600 if ttl > 0 else None)


def reply_parts(response: str, owner_id: str) -> list[tuple[str, ApprovalView | None]]:
    """返事を送れる長さに分ける。ボタンは最後の1通に付ける（番号は分ける前の全文の先頭から取る。途中の本文に似た文があっても使わない）。"""
    chunks = common.split_text(response, MAX_RESPONSE_CHARS)
    return [(c, approval_view_for(response, owner_id) if i == len(chunks) - 1 else None) for i, c in enumerate(chunks)]


def _stop_reply(cancelled: bool | None) -> str:
    if cancelled is None:
        return "キャンセルに失敗しました。デーモンが起動しているか確認してください。"
    return "会話の処理を止めました。" if cancelled else "止める会話の処理はありませんでした。"


async def _download_images(attachments: list[discord.Attachment]) -> list[str]:
    out: list[str] = []
    async with httpx.AsyncClient(timeout=30.0) as client:
        for att in attachments:
            if not att.content_type or not att.content_type.startswith("image/") or att.size > common.MAX_IMAGE_BYTES:
                continue
            try:
                r = await client.get(att.url)
                r.raise_for_status()
                if len(r.content) <= common.MAX_IMAGE_BYTES:
                    out.append(base64.b64encode(r.content).decode("ascii"))
            except Exception:
                continue
    return out[:4]


async def _call_daemon_with_typing(
    channel: discord.abc.Messageable,
    message: str,
    images: list[str] | None = None,
    thread_id: int | None = None,
) -> str:
    """HTTP 待機中も typing インジケーターを維持する。"""
    stop = asyncio.Event()

    async def _typing_loop() -> None:
        while not stop.is_set():
            async with channel.typing():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=8.0)
                except asyncio.TimeoutError:
                    continue

    typing_task = asyncio.create_task(_typing_loop())
    try:
        return await asyncio.to_thread(
            common.chat, message, channel="discord", thread_id=thread_id, images=images
        )
    finally:
        stop.set()
        typing_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await typing_task


async def _notify_loop(client: discord.Client) -> None:
    """
    pending.jsonl をポーリングし、通知を送信してからファイルを空にする。
    届け先は DISCORD_NOTIFY_CHANNEL_ID または DISCORD_NOTIFY_USER_ID のどちらか。
    """
    channel_id = settings.get("DISCORD_NOTIFY_CHANNEL_ID").strip()
    user_id = settings.get("DISCORD_NOTIFY_USER_ID").strip()
    if not channel_id and not user_id:
        return
    destination = None
    if channel_id:
        try:
            ch = await client.fetch_channel(int(channel_id))
            destination = ("channel", ch)
        except (ValueError, discord.NotFound, discord.Forbidden):
            pass
    if destination is None and user_id:
        try:
            user = await client.fetch_user(int(user_id))
            destination = ("user", user)
        except (ValueError, discord.NotFound):
            pass
    if destination is None:
        return

    path = common.pending_path()
    while True:
        await asyncio.sleep(NOTIFY_POLL_INTERVAL)
        lines = take_pending_jsonl_lines(path)
        if not lines:
            continue
        for i, line in enumerate(lines):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = common.notification_text(rec, "**")
            if not msg:
                continue
            owner = settings.get("DISCORD_OWNER_ID").strip()
            view = approval_view_for(msg, owner)  # 承認依頼は理由を足す前の文面から探す
            msg = with_reason(msg, rec.get("reason"), NOTIFY_MAX_MESSAGE_CHARS)
            if view is None and isinstance(rec.get("id"), int):
                view = FeedbackView(rec["id"], owner)
            try:
                if destination[1]:
                    sent = await destination[1].send(msg, view=view) if view else await destination[1].send(msg)
                    if view:
                        view.message = sent
            except (discord.Forbidden, discord.HTTPException):
                requeue_pending_jsonl_lines(lines[i:], path)
                break


def run_bot() -> None:
    intents = discord.Intents.default()
    intents.message_content = True

    owner_id = settings.get("DISCORD_OWNER_ID").strip()
    if not owner_id:
        raise SystemExit(
            "DISCORD_OWNER_ID を設定してください。操作を許可する自分の Discord ユーザー ID です"
            "（通知先の DISCORD_NOTIFY_USER_ID とは別）。"
        )

    client = discord.Client(intents=intents)
    tree = discord.app_commands.CommandTree(client)

    @tree.command(name="stop", description="進行中の会話の処理をキャンセルする")
    async def stop_command(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            _stop_reply(await asyncio.to_thread(common.cancel)),
            ephemeral=True,
        )

    @client.event
    async def on_ready():
        print(f"Discord にログイン: {client.user}")
        await tree.sync()
        if settings.get("DISCORD_NOTIFY_CHANNEL_ID") or settings.get("DISCORD_NOTIFY_USER_ID"):
            if getattr(client, "_ancilla_notify_loop_started", False):
                return
            setattr(client, "_ancilla_notify_loop_started", True)
            asyncio.create_task(_notify_loop(client))

    @client.event
    async def on_message(message: discord.Message):
        if message.author == client.user or str(message.author.id) != owner_id:
            return
        text = message.content.strip() if message.content else ""
        is_dm = message.guild is None
        is_mention = client.user and client.user.mentioned_in(message)
        if not (is_dm or is_mention):
            return
        if is_mention and client.user:
            for m in (f"<@{client.user.id}>", f"<@!{client.user.id}>"):
                text = text.replace(m, "")
            text = text.strip()
        images = await _download_images(message.attachments)
        if not text and not images:
            return
        handled = await _handle_approval(text)
        if handled is not None:
            response = handled
        else:
            thread_id = None
            ch = message.channel
            if isinstance(ch, discord.Thread):  # Discord のスレッド = Ancilla の話題スレッド。それ以外はメイン
                try:
                    thread_id = await asyncio.to_thread(common.thread_for, "discord", str(ch.id), ch.name)
                except common.CoreError as e:
                    await message.reply(str(e), mention_author=False)
                    return
            response = await _call_daemon_with_typing(ch, text, images if images else None, thread_id)
        for chunk, view in reply_parts(response, owner_id):
            if view:
                view.message = await message.reply(chunk, mention_author=False, view=view)
            else:
                await message.reply(chunk, mention_author=False)

    token = settings.get("DISCORD_BOT_TOKEN").strip()
    if not token:
        raise SystemExit("DISCORD_BOT_TOKEN を設定してください。.env に Bot トークンを書いてください。")
    try:
        client.run(token)
    except discord.LoginFailure:
        raise SystemExit(
            "Discord ログインに失敗しました（401）。DISCORD_BOT_TOKEN が正しいか確認してください。"
            " Discord 開発者ポータル → アプリ → Bot → Reset Token で再発行できます。"
        )


def main() -> None:
    run_bot()
