import json
from pathlib import Path

import pytest

from ancilla_bot.memory.conversation_store import (
    append_overflow,
    load_active_history,
    load_history,
    save_active_history,
    save_history,
)


def test_save_and_load_active_history(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    save_active_history(
        [{"role": "user", "content": "hi", "ts": "2026-01-01 00:00"}]
    )
    assert load_active_history() == [
        {"role": "user", "content": "hi", "ts": "2026-01-01 00:00"}
    ]


def test_load_skips_broken_jsonl(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    (tmp_path / "active_history.jsonl").write_text(
        '{"role":"user","content":"ok"}\nnot-json\n',
        encoding="utf-8",
    )
    assert load_active_history() == [{"role": "user", "content": "ok"}]


def test_overflow_skips_system_events(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    append_overflow(
        [
            {"role": "user", "content": "[SYSTEM_EVENT idle]"},
            {"role": "assistant", "content": "pong"},
            {"role": "user", "content": "keep"},
        ]
    )
    rows = [json.loads(line) for line in (tmp_path / "overflow.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [m["content"] for m in rows] == ["keep"]


def test_save_failure_keeps_previous_file(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    save_active_history([{"role": "user", "content": "old", "ts": "t"}])
    before = (tmp_path / "active_history.jsonl").read_bytes()

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr("ancilla_bot.memory.conversation_store.json.dumps", boom)
    try:
        save_active_history([{"role": "user", "content": "new"}])
    except RuntimeError:
        pass
    assert (tmp_path / "active_history.jsonl").read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["active_history.jsonl"]


MSG = [{"role": "user", "content": "hi", "ts": "2026-01-01 00:00"}]


def test_main_thread_uses_active_file(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    save_history(MSG)
    assert (tmp_path / "active_history.jsonl").exists()
    assert load_active_history() == MSG == load_history(1)
    save_active_history([])
    assert load_history() == []


def test_topic_thread_is_separate(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    assert load_history(2) == []
    save_history(MSG, 2)
    assert (tmp_path / "threads" / "2.jsonl").exists()
    assert load_history(2) == MSG
    assert not (tmp_path / "active_history.jsonl").exists()
    assert load_active_history() == []


def test_topic_overflow_path(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    append_overflow([{"role": "user", "content": "x"}], thread_id=3)
    assert (tmp_path / "threads" / "3.overflow.jsonl").exists()
    assert not (tmp_path / "overflow.jsonl").exists()


@pytest.mark.parametrize("bad", [0, -1, "1", True, "../x"])
def test_invalid_thread_id(tmp_path: Path, monkeypatch, bad):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        load_history(bad)
    with pytest.raises(ValueError):
        save_history(MSG, bad)
    with pytest.raises(ValueError):
        append_overflow(MSG, thread_id=bad)
