"""Slack Bot integration for Ancilla-Bot.

必要な環境変数:
  SLACK_BOT_TOKEN  ... xoxb-... (Bot User OAuth Token)
  SLACK_APP_TOKEN  ... xapp-... (App-Level Token, connections:write スコープ, Socket Mode 用)

任意:
  SLACK_NOTIFY_CHANNEL_ID ... 通知送信先チャンネル ID
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from typing import Any

import httpx
from slack_bolt import App

from ancilla_bot import settings
from ancilla_bot.channels import common
from ancilla_bot.notifications.pending_take import requeue_pending_jsonl_lines, take_pending_jsonl_lines
from ancilla_bot.notifications.attention import with_reason
from ancilla_bot.runtime.approval import parse_approval_command, request_core_approval
from slack_bolt.adapter.socket_mode import SocketModeHandler

MAX_RESPONSE_CHARS = 3000
NOTIFY_POLL_INTERVAL = 30
NOTIFY_MAX_MESSAGE_CHARS = 3000


def _handle_approval(text: str) -> str | None:
    """approve / reject は Core に頼む（承認したツールは Core 内で動く）。承認コマンドでなければ None。"""
    parsed = parse_approval_command(text)
    return None if parsed is None else request_core_approval(*parsed, "slack")


def _parent_title(app: App, channel_id: str, thread_ts: str) -> str:
    """スレッドの最初の発言の頭 40 文字（取れなければ既定の題）。"""
    try:
        parent = app.client.conversations_replies(channel=channel_id, ts=thread_ts, limit=1)["messages"][0]
        text = re.sub(r"<@[A-Z0-9]+>", "", parent.get("text") or "").strip()
    except Exception:
        text = ""
    return text[:40] or "Slack のスレッド"


def _download_images(files: list[dict[str, Any]], bot_token: str) -> list[str]:
    """Slack のファイルオブジェクトから画像を base64 でダウンロードする。"""
    out: list[str] = []
    headers = {"Authorization": f"Bearer {bot_token}"}
    with httpx.Client(timeout=30.0) as client:
        for f in files:
            mimetype = f.get("mimetype", "")
            if not mimetype.startswith("image/") or int(f.get("size") or 0) > common.MAX_IMAGE_BYTES:
                continue
            url = f.get("url_private_download") or f.get("url_private", "")
            if not url:
                continue
            try:
                r = client.get(url, headers=headers)
                r.raise_for_status()
                if len(r.content) <= common.MAX_IMAGE_BYTES:
                    out.append(base64.b64encode(r.content).decode("ascii"))
            except Exception:
                continue
            if len(out) >= 4:
                break
    return out


def _notify_loop(app: App, channel_id: str) -> None:
    """pending.jsonl をポーリングして Slack チャンネルに通知を送る。"""
    path = common.pending_path()
    while True:
        time.sleep(NOTIFY_POLL_INTERVAL)
        lines = take_pending_jsonl_lines(path)
        if not lines:
            continue
        for i, line in enumerate(lines):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = common.notification_text(rec, "*")  # Slack は *bold*
            if not msg:
                continue
            msg = with_reason(msg, rec.get("reason"), NOTIFY_MAX_MESSAGE_CHARS)
            try:
                app.client.chat_postMessage(channel=channel_id, text=msg)
            except Exception:
                requeue_pending_jsonl_lines(lines[i:], path)
                break


def run_bot() -> None:
    bot_token = settings.get("SLACK_BOT_TOKEN").strip()
    app_token = settings.get("SLACK_APP_TOKEN").strip()
    if not bot_token:
        raise SystemExit("SLACK_BOT_TOKEN を設定してください。")
    if not app_token:
        raise SystemExit(
            "SLACK_APP_TOKEN を設定してください（xapp-... ）。"
            " Slack アプリの Settings → Socket Mode → Enable Socket Mode を ON にして"
            " App-Level Token (connections:write) を発行してください。"
        )

    owner_id = settings.get("SLACK_OWNER_ID").strip()
    if not owner_id:
        raise SystemExit("SLACK_OWNER_ID を設定してください。操作を許可する自分の Slack ユーザー ID（U...）です。")

    app = App(token=bot_token)

    def _handle_event(body: dict[str, Any], say: Any, is_mention: bool) -> None:
        event = body.get("event", {})
        if event.get("bot_id"):
            return  # 自分自身のメッセージは無視
        if event.get("user") != owner_id:
            return  # オーナー以外は会話も承認も不可
        text = (event.get("text") or "").strip()
        if is_mention:
            text = re.sub(r"<@[A-Z0-9]+>", "", text).strip()
        files = event.get("files", [])
        images = _download_images(files, bot_token) if files else []
        if not text and not images:
            return
        # Slack のスレッド = Ancilla の話題スレッド。トップレベルはメインで、返事もトップレベルに出す
        in_thread = event.get("thread_ts") if event.get("thread_ts") != event.get("ts") else None
        handled = _handle_approval(text)
        if handled is not None:
            response = handled
        else:
            thread_id = None
            if in_thread:
                channel_id = event.get("channel") or ""
                try:
                    thread_id = common.thread_for(
                        "slack", f"{channel_id}:{in_thread}", lambda: _parent_title(app, channel_id, in_thread)
                    )
                except common.CoreError as e:
                    say(text=str(e), thread_ts=in_thread)
                    return
            response = common.chat(text, channel="slack", thread_id=thread_id, images=images or None)
        kw = {"thread_ts": in_thread} if in_thread else {}
        for chunk in common.split_text(response, MAX_RESPONSE_CHARS):
            say(text=chunk, **kw)

    @app.event("app_mention")
    def handle_mention(body: dict[str, Any], say: Any) -> None:
        _handle_event(body, say, is_mention=True)

    @app.event("message")
    def handle_dm(body: dict[str, Any], say: Any) -> None:
        event = body.get("event", {})
        # DM チャンネル（channel_type == "im"）のみ処理。チャンネル投稿は app_mention で拾う
        if event.get("channel_type") != "im":
            return
        _handle_event(body, say, is_mention=False)

    notify_channel = settings.get("SLACK_NOTIFY_CHANNEL_ID").strip()
    if notify_channel:
        t = threading.Thread(
            target=_notify_loop,
            args=(app, notify_channel),
            daemon=True,
            name="slack_notify",
        )
        t.start()

    handler = SocketModeHandler(app, app_token)
    print("Slack Socket Mode で起動しています...")
    handler.start()


def main() -> None:
    run_bot()
