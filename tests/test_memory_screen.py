"""記憶の画面: 忘れた記憶は、モデルに届くどの経路にも出ない。"""

import json
import threading
from datetime import datetime, timedelta

import httpx
import pytest

from ancilla_bot.api import server
from ancilla_bot.autonomy import idle
from ancilla_bot.cli.paths import get_workspace
from ancilla_bot.heartbeat import db
from ancilla_bot.homelab import store
from ancilla_bot.memory.core import build_core_memory
from ancilla_bot.memory.router import MemoryContext, retrieve_context
from ancilla_bot.personal_model import load as load_personal_model
from ancilla_bot.tools.defs.memory_state import search_memory


def mem(kind="fact", subject="", content="c", status="user", expires=None, scope=("user", "default")):
    db.ensure_schema()
    now = "2026-01-01 00:00:00"
    with db._conn() as c:
        cur = c.execute(
            "INSERT INTO memories (kind, subject, content, status, source_type, expires_at, scope_type, scope_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'user', ?, ?, ?, ?, ?)",
            (kind, subject, content, status, expires, scope[0], scope[1], now, now),
        )
        i = cur.lastrowid
    db._reproject()
    return i


def every_path():
    """モデルに記憶が届く経路を全部通った結果を、ひとつの文字列にまとめる。"""
    ws = get_workspace()
    return "\n".join([
        json.dumps(db.list_memories(), ensure_ascii=False),  # 一覧
        (ws / "USER.md").read_text(encoding="utf-8") if (ws / "USER.md").exists() else "",  # projection
        build_core_memory(""),  # システムプロンプトの主記憶（USER.md 読み込み）
        retrieve_context("ZEBRA", MemoryContext()),  # 会話ごとの Relevant Memory
        search_memory("ZEBRA", "semantic", "user", "default"),  # search_memory ツール
        db.manage_state("memories", "select", {"scope_type": "user", "scope_id": "default", "limit": 50}),
        db.manage_state("memories", "select", {"scope_type": "user", "scope_id": "default", "lifecycle": "forgotten"}),
        json.dumps(load_personal_model(), ensure_ascii=False),  # 個人モデル
        "\n".join(idle._goal_lines()),  # 待機中の目標
    ])


def test_forget_removes_from_every_path(character_prompts):
    future = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
    a = mem("profile", "name", "ZEBRA-name")
    g = mem("goal", "short", "ZEBRA-goal", expires=future)
    keep = mem("fact", "", "keepme ZEBRA2")
    assert "ZEBRA-name" in every_path() and "ZEBRA-goal" in every_path()
    assert "ZEBRA-goal" in "\n".join(idle._goal_lines())
    for i in (a, g):
        assert db.forget_memory(i) is True
    out = every_path()
    assert "ZEBRA-name" not in out and "ZEBRA-goal" not in out
    assert "keepme" in out  # 他は残る
    assert db.forget_memory(a) is False  # 二度目は無い
    # モデルは忘れた行を直せない・生き返らせられない
    assert "not found" in db.manage_state("memories", "update", {"id": a, "lifecycle": "active"})
    assert "ZEBRA-name" not in every_path()
    assert keep


def test_forget_takes_superseded_ancestors(character_prompts):
    old = mem("fact", "", "OLDFACT")
    db.manage_state("memories", "insert", {"kind": "fact", "content": "NEWFACT", "scope_type": "user", "scope_id": "default", "supersedes": old})
    with db._conn() as c:
        new = c.execute("SELECT id FROM memories WHERE content='NEWFACT'").fetchone()[0]
    db.forget_memory(new)
    with db._conn() as c:
        assert c.execute("SELECT lifecycle FROM memories WHERE id=?", (old,)).fetchone()[0] == "forgotten"
    assert "OLDFACT" not in db.manage_state("memories", "select", {"scope_type": "user", "scope_id": "default", "lifecycle": "superseded"})


def test_correct_replaces_and_old_content_unreachable(character_prompts):
    i = mem("profile", "name", "ZEBRA-wrong", status="hypothesis")
    new = db.correct_memory(i, "ZEBRA-right", "name")
    assert new["status"] == "user" and new["source_type"] == "user" and new["supersedes"] == i and new["kind"] == "profile"
    out = every_path()
    assert "ZEBRA-wrong" not in out and "ZEBRA-right" in out
    assert [r["content"] for r in db.list_active_memories()] == ["ZEBRA-right"]
    assert db.correct_memory(i, "again") is None


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "x")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    h = lambda role: {"Authorization": f"Bearer {store.create_api_token(role, role)}"}  # noqa: E731
    yield base, h("read"), h("operate")
    srv.shutdown()
    srv.server_close()


def audit():
    with db._conn() as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name='memories' ORDER BY id")]


def test_api_list_filters_and_roles(api, character_prompts):
    base, r, o = api
    a = mem("fact", "pet", "Cat named Tama")
    b = mem("profile", "name", "Taro")
    mem("note", "", "expired", expires="2020-01-01 00:00:00")
    rows = httpx.get(base + "/api/v1/memories", headers=r).json()
    assert [x["id"] for x in rows] == [b, a]  # 新しい順・期限切れは出ない
    assert {"id", "kind", "subject", "predicate", "content", "status", "source_type", "confidence", "importance", "expires_at", "created_at", "updated_at"} <= set(rows[0])
    assert [x["id"] for x in httpx.get(base + "/api/v1/memories?q=TAMA", headers=r).json()] == [a]
    assert [x["id"] for x in httpx.get(base + "/api/v1/memories?kind=profile", headers=r).json()] == [b]
    assert httpx.patch(f"{base}/api/v1/memories/{a}", headers=r, json={"content": "x"}).status_code == 403
    assert httpx.delete(f"{base}/api/v1/memories/{a}", headers=r).status_code == 403
    assert httpx.get(base + "/api/v1/memories").status_code == 401
    assert audit() == []


def test_api_patch_delete(api, character_prompts):
    base, _, o = api
    a = mem("fact", "pet", "SECRETCONTENT old")
    for bad in ({}, {"content": ""}, {"content": "  "}, {"content": "x" * 2001}, {"content": 5}, {"content": "ok", "subject": 3}):
        assert httpx.patch(f"{base}/api/v1/memories/{a}", headers=o, json=bad).status_code == 400
    assert httpx.patch(f"{base}/api/v1/memories/999", headers=o, json={"content": "x"}).status_code == 404
    res = httpx.patch(f"{base}/api/v1/memories/{a}", headers=o, json={"content": "SECRETCONTENT new", "subject": "dog"})
    assert res.status_code == 200 and res.json()["content"] == "SECRETCONTENT new" and res.json()["subject"] == "dog"
    new = res.json()["id"]
    assert httpx.patch(f"{base}/api/v1/memories/{a}", headers=o, json={"content": "x"}).status_code == 404  # 古い版は直せない
    assert httpx.delete(f"{base}/api/v1/memories/999", headers=o).status_code == 404
    assert httpx.delete(f"{base}/api/v1/memories/{new}", headers=o).status_code == 200
    assert httpx.delete(f"{base}/api/v1/memories/{new}", headers=o).status_code == 404
    assert httpx.get(f"{base}/api/v1/memories", headers=o).json() == []
    assert "SECRETCONTENT" not in every_path()
    assert audit() == [f"edit id={a}", f"forget id={new}"]
