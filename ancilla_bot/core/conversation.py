"""会話の入口。どのチャネルのメッセージも handle_chat を通る。"""

from __future__ import annotations

import functools
import re
import threading
import time
from datetime import datetime
from dataclasses import dataclass
from typing import Any

from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.run_context import run_thread
from ancilla_bot.core.execution import ConversationBusy, AgentRuntime, first_reply_sec, get_runtime
from ancilla_bot.core.state import STATE
from ancilla_bot.llm.context_window import resolve_max_history_chars
from ancilla_bot.heartbeat import db
from ancilla_bot import settings
from ancilla_bot.memory.compress import compress_once, should_compress
from ancilla_bot.memory.conversation_store import (
    MAIN_THREAD_ID,
    append_overflow,
    filter_system_event_messages,
    load_active_history,
    load_history,
    save_history,
)
from ancilla_bot.memory.short_term import append_and_trim
from ancilla_bot.notifications import append_notification

TEXT_CHANNELS = ("api", "cli", "discord", "slack", "webui")
VOICE_HISTORY_MESSAGES = 12  # 音声チャネルがループに渡す直近メッセージ数

_END_MARKER = "[END_CONVERSATION]"
_TRAILING_PUNCT_RE = re.compile(r"[\s。．.!！?？、,〜～~]+$")
_END_PHRASES = frozenset(
    {
        "終了",
        "終わり",
        "おわり",
        "会話終了",
        "バイバイ",
        "ばいばい",
        "さようなら",
        "さよなら",
        "じゃあね",
        "またね",
        "またあとで",
        "また後で",
        "おやすみ",
        "おやすみなさい",
        "もういい",
        "もういいよ",
        "もういいです",
        "もう大丈夫",
        "もう大丈夫です",
        "それで大丈夫",
        "それで大丈夫です",
        "それでいい",
        "それでいいよ",
        "それでいいです",
        "以上",
        "以上です",
        "ありがとう",
        "ありがとうございます",
        "ありがとうございました",
        "どうもありがとう",
        "サンキュー",
    }
)
_RESET_PENDING_NOTE = (
    "前の会話セッションは一度終了しています。"
    "直前の未完了の聞き返しや確認待ちはキャンセル済みなので引き継がず、"
    "今回の発話を新しい依頼として扱ってください。"
    "完了済みの直近の文脈が必要な場合のみ直前の履歴を参照してください。"
)


def is_end_conversation_phrase(text: str) -> bool:
    """Return True when the user utterance explicitly closes the conversation."""
    normalized = _TRAILING_PUNCT_RE.sub("", (text or "").strip())
    return normalized in _END_PHRASES


def _extract_end_marker(reply: str | None) -> tuple[str, bool]:
    text = reply or ""
    if _END_MARKER not in text:
        return text.strip(), False
    return text.replace(_END_MARKER, "").strip(), True


@dataclass(frozen=True)
class Channel:
    """チャネルごとの振る舞いの違い。"""

    approval_commands: bool = True  # テキストの承認コマンドを解釈する（音声はしない）
    closes_session: bool = False  # 終了フレーズ/マーカーで会話を「終了」にし、次のターンにリセット注意書きを入れる
    voice: bool = False  # ループには直近 VOICE_HISTORY_MESSAGES 件だけ渡す（保存は全履歴）
    detach: bool = True  # 50 秒で最初の返信を返し、最終回答は通知で届ける。False なら同期で返す


@dataclass(frozen=True)
class ChatReply:
    text: str
    emotion: str | None = None
    end_conversation: bool = False


CHANNELS: dict[str, Channel] = {
    **{name: Channel() for name in TEXT_CHANNELS},
    "companion": Channel(approval_commands=False, closes_session=True, voice=True, detach=False),
    "mcp": Channel(approval_commands=False, detach=False),  # 外のエージェントの話題スレッド。承認コマンドなし・同期で返す
}

# 終了済みスレッドの印。再起動で消えてよい（次の1ターンの注意書きが無くなるだけ）
_ended: set[int] = set()
_ended_lock = threading.Lock()


class UnknownThread(ValueError):
    """存在しない（またはメインでない話題として使えない）スレッド ID。"""


# 話題スレッドの履歴キャッシュ。メインは STATE.shared_history
_topic_histories: dict[int, list[dict[str, str]]] = {}
_topic_lock = threading.Lock()


def _thread_history(thread_id: int) -> list[dict[str, str]]:
    """スレッドの履歴リスト（共有）。話題は存在確認のうえ初回だけ読み込む。"""
    if thread_id == MAIN_THREAD_ID:
        if STATE.shared_history is None:
            STATE.shared_history = load_active_history()
        return STATE.shared_history
    t = db.get_thread(thread_id)
    if t is None or t["kind"] == "main":
        raise UnknownThread(f"thread not found: {thread_id!r}")
    with _topic_lock:
        if thread_id not in _topic_histories:
            _topic_histories[thread_id] = load_history(thread_id)
        return _topic_histories[thread_id]


def thread_messages(thread_id: int = MAIN_THREAD_ID) -> list[dict[str, str]]:
    """表示用のメッセージ一覧（コピー）。"""
    msgs = filter_system_event_messages(_thread_history(thread_id))
    return [{"role": m.get("role", ""), "content": m.get("content", ""), "ts": m.get("ts", "")} for m in msgs]


def end_session(thread_id: int = MAIN_THREAD_ID) -> bool:
    """スレッドを終了済みにする。次のターンに RESET 注意書きが入る。履歴が空・スレッドが無いなら何もせず False。"""
    try:
        history = _thread_history(thread_id)
    except UnknownThread:
        return False
    if not history:
        return False
    with _ended_lock:
        _ended.add(thread_id)
    return True


def companion_chat(
    message: str,
    *,
    session_id: str = "default",
    reset_pending: bool = False,
    runtime: AgentRuntime | None = None,
) -> dict[str, Any]:
    """Companion（音声）の1ターン。メインスレッドに入る。session_id は受け取るが履歴には使わない。"""
    if not (message or "").strip():
        raise ValueError("message must not be empty")
    if reset_pending:
        end_session()
    r = handle_chat(message.strip(), channel="companion", runtime=runtime)
    return {
        "reply": r.text,
        "emotion": r.emotion,
        "end_conversation": r.end_conversation,
        "session_id": (session_id or "").strip() or "default",
    }


# 履歴最大文字数（未設定時は LLM の n_ctx から自動算出）。
# n_ctx 取得は LLM が無いと遅いので import 時ではなく初回使用時に行う（ancilla node 等に影響させない）
@functools.cache
def _max_history_chars() -> int:
    return resolve_max_history_chars()


def handle_chat(
    message: str,
    *,
    channel: str = "api",
    images: list[str] | None = None,
    runtime: AgentRuntime | None = None,
    on_turn: Any = None,
    parent_run_id: str | None = None,
    thread_id: int = MAIN_THREAD_ID,
) -> ChatReply:
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel: {channel!r}")
    ch = CHANNELS[channel]
    history = _thread_history(thread_id)
    max_chars = _max_history_chars()

    STATE.last_user_input_time = time.time()

    if not (message or "").strip() and not images:
        return ChatReply("メッセージが空です。")

    runtime = runtime or get_runtime()
    if runtime.current_kind() == "interactive":
        raise ConversationBusy

    runtime.preempt_for_interactive()
    result_holder: list[ChatReply] = []

    def work() -> None:
        try:
            result = _process(
                message,
                history,
                ch,
                max_chars=max_chars,
                on_turn=on_turn,
                images=images,
                source=channel,
                parent_run_id=parent_run_id,
                thread_id=thread_id,
            )
            result_holder.append(result)
            runtime.offer_first_reply(result.text)
            if runtime._returned_early and result.text.strip():
                append_notification(
                    result.text.strip(),
                    source="system",
                    level="info",
                    detail="final",
                    category="reply",
                )
        finally:
            runtime.end()
            threading.Thread(
                target=_run_compress_with_lock,
                args=(history, max_chars, runtime),
                daemon=True,
                name="compress",
            ).start()

    if not ch.detach:
        work()
        return result_holder[0]
    t = threading.Thread(target=work, daemon=True, name="interactive")
    t.start()
    text = runtime.wait_first_reply(first_reply_sec())
    return result_holder[0] if result_holder else ChatReply(text or "")


def _process(
    user_input: str,
    conversation_history: list[dict[str, str]],
    ch: Channel,
    *,
    max_chars: int,
    on_turn: Any,
    images: list[str] | None,
    source: str,
    parent_run_id: str | None,
    thread_id: int = MAIN_THREAD_ID,
) -> ChatReply:
    """Lock を取得済みであることを前提に、1 メッセージ分の処理を行う。"""
    from ancilla_bot.runtime.approval import try_handle_approval_command

    if ch.approval_commands:
        handled = try_handle_approval_command(user_input, source)
        if handled is not None:
            return ChatReply(handled)
    if images and not settings.get("OLLAMA_VISION_ENABLED"):
        return ChatReply("画像処理は無効です。.env で OLLAMA_VISION_ENABLED=true にしてください（メインモデルが視覚対応の場合）。")

    with _ended_lock:
        was_ended = thread_id in _ended
        _ended.discard(thread_id)
    loop_history = conversation_history
    if ch.voice:
        loop_history = conversation_history[-VOICE_HISTORY_MESSAGES:]
    if was_ended and conversation_history:
        loop_history = [*loop_history, {"role": "system", "content": _RESET_PENDING_NOTE}]  # 保存はしない

    thread_token = run_thread.set(thread_id)
    try:
        raw, emotion = run_agent_loop_with_tools(
            user_input,
            loop_history,
            on_turn=on_turn,
            images=images,
            source=source,
            parent_run_id=parent_run_id,
        )
    finally:
        run_thread.reset(thread_token)
    response, has_marker = _extract_end_marker(raw)
    ended = ch.closes_session and (has_marker or is_end_conversation_phrase(user_input))
    if ended:
        with _ended_lock:
            _ended.add(thread_id)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")  # 保存の形と同じ。メモリの中の履歴にも時刻を持たせる
    user_msg = {"role": "user", "content": user_input, "ts": ts}
    assistant_msg = {"role": "assistant", "content": response, "ts": ts}
    dropped = append_and_trim(
        conversation_history,
        [user_msg, assistant_msg],
        max_chars=max_chars,
    )
    if dropped:
        append_overflow(dropped, thread_id)
    save_history(conversation_history, thread_id)
    db.touch_thread(thread_id)
    return ChatReply(response, emotion, ended)


def _run_compress_loop(history: list[dict[str, str]], max_chars: int) -> None:
    """会話履歴が閾値を超えていれば古い部分を要約に置き換えることを繰り返す。"""
    while should_compress(history, max_chars):
        compress_once(history, max_chars)


def _run_compress_with_lock(
    history: list[dict[str, str]], max_chars: int, runtime: AgentRuntime
) -> None:
    """maintenance として圧縮する。"""
    runtime.begin("maintenance")
    try:
        _run_compress_loop(history, max_chars)
    finally:
        runtime.end()
