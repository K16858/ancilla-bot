from pathlib import Path

from ancilla_bot.heartbeat import db
from ancilla_bot.memory.store import maybe_import_user_md, project_memories


def _db(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(db, "DEFAULT_CONVERSATION_DIR", tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(ws))
    return ws


def test_maybe_import_user_md_inserts_with_user_scope(tmp_path: Path, monkeypatch):
    ws = _db(tmp_path, monkeypatch)
    (ws / "USER.md").write_text(
        "# ユーザーについて\n\n## プロフィール\n- name: Alice\n",
        encoding="utf-8",
    )
    maybe_import_user_md()
    rows = db.list_memories(durable_only=True)
    assert len(rows) == 1
    assert rows[0]["kind"] == "profile"
    assert rows[0]["scope_type"] == "user"
    assert rows[0]["scope_id"] == "default"
    assert "Alice" in rows[0]["content"]
    project_memories()
    assert "Alice" in (ws / "USER.md").read_text(encoding="utf-8")
