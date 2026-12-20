import json
from pathlib import Path

from ancilla_bot.memory.conversation_store import (
    append_overflow,
    load_active_history,
    save_active_history,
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
