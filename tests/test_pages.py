import threading
import time

import httpx
import pytest

from ancilla_bot import pages
from ancilla_bot.api import server
from ancilla_bot.core.run_context import run_source, run_task_id
from ancilla_bot.heartbeat import db
from ancilla_bot.homelab import store
from ancilla_bot.runtime.capability import effect_for
from ancilla_bot.runtime.policy import ALLOW, decide
from ancilla_bot.tools.defs.workspace import page_publish


@pytest.fixture(autouse=True)
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(tmp_path / "ws"))
    return tmp_path / "ws"


@pytest.fixture
def api():
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/v1/pages"
    srv.shutdown()
    srv.server_close()


def H(role):
    return {"Authorization": "Bearer " + store.create_api_token(f"t-{role}", role)}


def test_slug_validation_and_traversal(ws):
    for bad in ("", "A", "-a", "a_b", "../x", "a/b", "a.b", "a" * 65):
        assert pages.publish(bad, "t", "x").startswith("Error")
    assert pages.publish("ok", "t", "x", "pdf").startswith("Error")
    assert pages.list_pages() == []
    assert pages.publish("a" * 64, "t", "x").startswith("ページ")
    assert not (ws.parent / "x.md").exists()


def test_size_cap():
    assert pages.publish("big", "t", "a" * (200 * 1024 + 1)).startswith("Error")
    assert pages.publish("big", "t", "a" * (200 * 1024)).startswith("ページ")


def test_create_update_keeps_created_by(ws):
    with_src = run_source.set("routine")
    try:
        pages.publish("plan", "v1", "one")
    finally:
        run_source.reset(with_src)
    first = pages.list_pages()[0]
    assert (ws / "pages" / "plan.md").read_text(encoding="utf-8") == "one"
    time.sleep(1.1)
    pages.publish("plan", "v2", "two")
    [row] = pages.list_pages()
    assert row["created_by"] == "routine" and row["title"] == "v2" and row["created_at"] == first["created_at"]
    assert row["updated_at"] > first["updated_at"]
    assert pages.get_page("plan")["content"] == "two"


def test_format_change_removes_old_file(ws):
    pages.publish("p", "t", "# a")
    pages.publish("p", "t", "<b>a</b>", "html")
    assert not (ws / "pages" / "p.md").exists() and (ws / "pages" / "p.html").exists()
    [row] = pages.list_pages()
    assert row["format"] == "html" and row["path"] == "pages/p.html"


def test_tool_effect_and_routine_allowed(monkeypatch):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "standard")
    assert effect_for("page_publish") == "local_write" and effect_for("page_list") == "local_read"
    t1, t2 = run_source.set("routine"), run_task_id.set(1)
    try:
        assert decide("page_publish", {"slug": "a", "title": "t", "content": "c"}).verdict == ALLOW
    finally:
        run_task_id.reset(t2)
        run_source.reset(t1)
    assert page_publish("a", "t", "c").startswith("ページ")


def test_not_reachable_via_manage_state():
    assert "pages" not in db.ALLOWED_TABLES
    assert db.manage_state("pages", "select", {}).startswith("Error")


def test_api(api, ws):
    pages.publish("a", "A", "body")
    assert httpx.get(api).status_code == 401
    [row] = httpx.get(api, headers=H("read")).json()
    assert row["slug"] == "a" and "content" not in row
    assert httpx.get(f"{api}/a", headers=H("read")).json()["content"] == "body"
    assert httpx.get(f"{api}/nope", headers=H("read")).status_code == 404
    (ws / "pages" / "a.md").unlink()
    assert httpx.get(f"{api}/a", headers=H("read")).status_code == 404  # ファイルが無い
    pages.publish("a", "A", "body")
    assert httpx.delete(f"{api}/a", headers=H("read")).status_code == 403
    o = H("operate")
    assert httpx.delete(f"{api}/nope", headers=o).status_code == 404
    assert httpx.delete(f"{api}/a", headers=o).status_code == 200
    assert pages.list_pages() == [] and not (ws / "pages" / "a.md").exists()
    assert any((ws / ".trash").glob("*_a.md"))
    with db._conn() as c:
        assert c.execute("SELECT args_summary FROM audit_log WHERE tool_name='pages'").fetchall() == [("delete a",)]
