"""エージェントが書くページ。本体は workspace/pages/<slug>.md|html、一覧は pages 表。WebUI は読むだけ。"""

from __future__ import annotations

import json
import re
from contextlib import closing
from datetime import datetime

from ancilla_bot.core.run_context import current_run_id, run_source
from ancilla_bot.heartbeat import db
from ancilla_bot.tools import workspace_io as w

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_BYTES = 200 * 1024
EXT = {"markdown": "md", "html": "html"}
COLS = "slug, title, format, path, created_by, run_id, created_at, updated_at"


def _row(r) -> dict:
    return dict(zip(COLS.split(", "), r))


def _find(c, slug: str) -> dict | None:
    r = c.execute(f"SELECT {COLS} FROM pages WHERE slug = ?", (slug,)).fetchone()
    return _row(r) if r else None


def publish(slug: str, title: str, content: str, format: str = "markdown") -> str:
    slug, title, content = str(slug), str(title).strip(), str(content)
    if not SLUG_RE.fullmatch(slug):
        return "Error: slug は英小文字・数字・ハイフンで 64 文字以内（先頭は英数字）にしてください。"
    if format not in EXT:
        return "Error: format は markdown か html を指定してください。"
    if not title:
        return "Error: title を指定してください。"
    if len(content.encode("utf-8")) > MAX_BYTES:
        return f"Error: content は {MAX_BYTES // 1024} KB 以内にしてください。"
    path = f"pages/{slug}.{EXT[format]}"
    out = w.write_file(path, content)
    if out.startswith("Error"):
        return out
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.ensure_schema()
    with closing(db._conn()) as c, c:
        old = _find(c, slug)
        if old:
            c.execute(
                "UPDATE pages SET title=?, format=?, path=?, run_id=?, updated_at=? WHERE slug=?",
                (title, format, path, current_run_id.get() or None, now, slug),
            )
            if old["path"] != path and (p := w._resolve(old["path"])) is not None:
                p.unlink(missing_ok=True)
        else:
            c.execute(
                "INSERT INTO pages (slug, title, format, path, created_by, run_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (slug, title, format, path, run_source.get(), current_run_id.get() or None, now, now),
            )
    return f"ページを保存しました: {slug}（WebUI の「ページ」で見られます）"


def list_pages() -> list[dict]:
    db.ensure_schema()
    with closing(db._conn()) as c:
        rows = c.execute(f"SELECT {COLS} FROM pages ORDER BY updated_at DESC, id DESC").fetchall()
    return [_row(r) for r in rows]


def get_page(slug: str) -> dict | None:
    """行 + content。行かファイルが無ければ None。"""
    db.ensure_schema()
    with closing(db._conn()) as c:
        row = _find(c, slug)
    p = w._resolve(row["path"]) if row else None
    if p is None or not p.is_file():
        return None
    return {**row, "content": p.read_text(encoding="utf-8")}


def delete_page(slug: str) -> bool:
    db.ensure_schema()
    with closing(db._conn()) as c, c:
        row = _find(c, slug)
        if not row:
            return False
        c.execute("DELETE FROM pages WHERE slug = ?", (slug,))
    w.trash_file(row["path"])
    db.append_audit_log("pages", f"delete {slug}")
    return True


def tool_page_list(**_: object) -> str:
    return json.dumps([{k: p[k] for k in ("slug", "title", "updated_at")} for p in list_pages()], ensure_ascii=False)
