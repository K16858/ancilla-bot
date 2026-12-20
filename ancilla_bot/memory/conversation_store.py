"""
会話履歴の保存・読み込み
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Iterable

Message = dict[str, str]

DEFAULT_CONVERSATION_DIR = Path(os.getenv("ANCILLA_CONVERSATION_DIR", "data/conversation"))
ACTIVE_FILE = "active_history.jsonl"
OVERFLOW_FILE = "overflow.jsonl"
THREADS_DIR = "threads"
MAIN_THREAD_ID = 1  # メイン会話。active_history.jsonl をそのまま使う


def is_system_event_content(content: str | None) -> bool:
    return (content or "").strip().startswith("[SYSTEM_EVENT")


def filter_system_event_messages(messages: Iterable[Message]) -> list[Message]:
    """
    [SYSTEM_EVENT ...] の user 発話と、直後の assistant 応答を除く。
    idle / heartbeat 等が長期記憶や要約を肥大化させないためのフィルタ。
    """
    items = list(messages)
    out: list[Message] = []
    i = 0
    while i < len(items):
        msg = items[i]
        if msg.get("role") == "user" and is_system_event_content(msg.get("content")):
            i += 1
            if i < len(items) and items[i].get("role") == "assistant":
                i += 1
            continue
        out.append(msg)
        i += 1
    return out


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _path(filename: str) -> Path:
    base = Path(os.getenv("ANCILLA_CONVERSATION_DIR", str(DEFAULT_CONVERSATION_DIR)))
    return base / filename


def _check_thread_id(thread_id: int) -> int:
    # パス操作に使われないよう、正の int（bool 除く）だけ通す
    if isinstance(thread_id, bool) or not isinstance(thread_id, int) or thread_id < 1:
        raise ValueError(f"invalid thread_id: {thread_id!r}")
    return thread_id


def _thread_file(thread_id: int) -> Path:
    """スレッドの履歴ファイル。メインは active_history.jsonl、話題は threads/<id>.jsonl。"""
    if _check_thread_id(thread_id) == MAIN_THREAD_ID:
        return _path(ACTIVE_FILE)
    return _path(f"{THREADS_DIR}/{thread_id}.jsonl")


def _thread_overflow_file(thread_id: int) -> Path:
    if _check_thread_id(thread_id) == MAIN_THREAD_ID:
        return _path(OVERFLOW_FILE)
    return _path(f"{THREADS_DIR}/{thread_id}.overflow.jsonl")


def _now_str() -> str:
    """
    タイムスタンプ文字列（YYYY-MM-DD HH:MM）を返す。
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def append_overflow(messages: Iterable[Message], thread_id: int = MAIN_THREAD_ID) -> None:
    """
    アクティブ履歴から溢れたメッセージを overflow.jsonl に追記する（退避した記録）。
    今は読み出す処理は無く、会話の記録を失わないために残している。
    各行には role, content とあわせてタイムスタンプも保存する。
    SYSTEM_EVENT 由来の往復は保存しない。
    """
    msgs = filter_system_event_messages(messages)
    if not msgs:
        return
    p = _thread_overflow_file(thread_id)
    _ensure_dir(p.parent)
    with p.open("a", encoding="utf-8") as f:
        ts = _now_str()
        for m in msgs:
            record = {
                "role": m.get("role", ""),
                "content": m.get("content", ""),
                "ts": m.get("ts", ts),
            }
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def save_active_history(history: list[Message]) -> None:
    """メイン会話の履歴を保存する。"""
    save_history(history)


def load_active_history() -> list[Message]:
    """メイン会話の履歴を読み込む。"""
    return load_history()


def save_history(history: list[Message], thread_id: int = MAIN_THREAD_ID) -> None:
    """
    スレッドの会話履歴を保存する（上書き）。メインは active_history.jsonl。
    各行には role, content とあわせてタイムスタンプも保存する。
    既存メッセージに ts があればそれを優先し、無ければ現在時刻を付与する。
    """
    p = _thread_file(thread_id)
    _ensure_dir(p.parent)
    # 書き込み途中で落ちても履歴が壊れないよう、同じ場所の一時ファイルに書いてから置き換える
    now_str = _now_str()
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=p.parent, prefix=p.name + ".", suffix=".tmp", delete=False
        ) as f:
            tmp = f.name
            for m in history:
                record = {
                    "role": m.get("role", ""),
                    "content": m.get("content", ""),
                    "ts": m.get("ts", now_str),
                }
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        os.replace(tmp, p)
    except BaseException:
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        raise


def load_history(thread_id: int = MAIN_THREAD_ID) -> list[Message]:
    """
    スレッドの会話履歴を読み込む。ファイルが無ければ空リスト。
    """
    p = _thread_file(thread_id)
    if not p.exists():
        return []
    result: list[Message] = []
    with p.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                msg: Message = {
                    "role": rec.get("role", ""),
                    "content": rec.get("content", ""),
                }
                ts = rec.get("ts")
                if isinstance(ts, str) and ts:
                    msg["ts"] = ts
                result.append(msg)
            except json.JSONDecodeError:
                continue
    return result


