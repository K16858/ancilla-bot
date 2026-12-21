"""ノートのツール。vault（ANCILLA_NOTES_DIR）の中の *.md だけを扱い、追記しかしない（消さない・上書きしない）。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from ancilla_bot import settings
from ancilla_bot.tools.schemas import _schema
from ancilla_bot.tools.spec import ToolSpec, register

MAX_FILES = 5000  # ponytail: 走査するファイル数の上限。vault が巨大なら本物の索引にする
MAX_FILE_BYTES = 1_000_000
MAX_APPEND_BYTES = 20_000
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def vault_root() -> Path | None:
    raw = settings.get("ANCILLA_NOTES_DIR")
    if not raw:
        return None
    p = Path(raw).expanduser()
    return p.resolve() if p.is_dir() else None


def _resolve(rel: str, root: Path) -> Path | None:
    """vault 内の .md に正規化する。外へ出る・隠しフォルダ・.md 以外は None。"""
    rel = (rel or "").strip().replace("\\", "/")
    if not rel or Path(rel).is_absolute() or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return None
    parts = rel.split("/")
    if any(x in ("", "..") or x.startswith(".") for x in parts) or not rel.lower().endswith(".md"):
        return None
    p = (root / rel).resolve()
    try:
        p.relative_to(root)
    except ValueError:
        return None  # シンボリックリンクで外へ出る場合も含む
    return p


def _title(text: str, p: Path) -> str:
    for line in text.splitlines():
        if m := _HEADING.match(line):
            return m.group(2)
    return p.stem


def _snippet(text: str, i: int, n: int) -> str:
    a, b = max(0, i - 40), min(len(text), i + n + 80)
    return ("…" if a else "") + " ".join(text[a:b].split()) + ("…" if b < len(text) else "")


def notes_search(query: str = "", limit: int = 10, **_: object) -> str:
    root = vault_root()
    q = (query or "").strip().lower()
    if root is None:
        return "Error: ノートのフォルダが設定されていません。"
    if not q:
        return "Error: query が空です。"
    limit = min(max(int(limit or 10), 1), 50)
    hits: list[tuple[int, str, dict]] = []
    scanned, capped = 0, False
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for f in sorted(files):
            if f.startswith(".") or not f.lower().endswith(".md"):
                continue
            p = Path(dirpath, f)
            try:
                if p.stat().st_size > MAX_FILE_BYTES or root not in p.resolve().parents:
                    continue
                if scanned >= MAX_FILES:
                    capped = True
                    break
                scanned += 1
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = p.relative_to(root).as_posix()
            i = text.lower().find(q)
            if q in p.stem.lower():
                rank = 0
            elif any((m := _HEADING.match(x)) and q in m.group(2).lower() for x in text.splitlines()):
                rank = 1
            elif i >= 0:
                rank = 2
            else:
                continue
            snip = _snippet(text, i, len(q)) if i >= 0 else ""
            hits.append((rank, rel, {"path": rel, "title": _title(text, p), "snippet": snip}))
        if capped:
            break
    hits.sort(key=lambda h: (h[0], h[1]))
    out: dict = {"results": [h[2] for h in hits[:limit]]}
    if capped:
        out["note"] = f"走査を {MAX_FILES} ファイルで打ち切りました。語を絞ってください。"
    return json.dumps(out, ensure_ascii=False)


def notes_read(path: str = "", max_chars: int = 20000, **_: object) -> str:
    root = vault_root()
    if root is None:
        return "Error: ノートのフォルダが設定されていません。"
    p = _resolve(path, root)
    if p is None:
        return "Error: path は vault 内の .md ファイルの相対パスで指定してください。"
    if not p.is_file():
        return f"Error: ノートが存在しません: {path}"
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"Error: 読み込みに失敗しました: {e}"
    n = min(max(int(max_chars or 20000), 1), 100_000)
    return text if len(text) <= n else text[:n] + f"\n... (truncated, max_chars={n})"


def _insert_under(body: str, heading: str, text: str) -> str:
    """heading の節の末尾へ text を入れる。見出しが無ければ末尾に作る。body / text は \\n 区切り。"""
    m = re.match(r"^(#{1,6})\s+(.*)$", heading.strip())
    level, name = (len(m.group(1)), m.group(2).strip()) if m else (2, heading.strip())
    lines = body.split("\n")
    start = end = None
    fence = False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            fence = not fence
        if fence or not (h := _HEADING.match(line)):
            continue
        if start is None:
            if len(h.group(1)) == level and h.group(2) == name:
                start = i
        elif len(h.group(1)) <= level:
            end = i
            break
    if start is None:
        return body.rstrip("\n") + ("\n\n" if body.strip() else "") + f"{'#' * level} {name}\n\n{text}\n"
    eof = end is None
    end = len(lines) if eof else end
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    after = [] if eof else lines[end:]
    return "\n".join(lines[:end] + ["", *text.split("\n")] + ([""] if after else []) + after) + ("" if after else "\n")


def notes_append(path: str = "", text: str = "", heading: str | None = None, **_: object) -> str:
    root = vault_root()
    if root is None:
        return "Error: ノートのフォルダが設定されていません。"
    p = _resolve(path, root)
    if p is None:
        return "Error: path は vault 内の .md ファイルの相対パスで指定してください。"
    if not (text or "").strip():
        return "Error: text が空です。"
    if len(text.encode("utf-8")) > MAX_APPEND_BYTES:
        return f"Error: text は {MAX_APPEND_BYTES // 1000} KB までです。"
    raw = ""
    if p.exists():
        if not p.is_file():
            return f"Error: ファイルではありません: {path}"
        try:
            raw = p.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return f"Error: 既存ノートを読めません: {e}"
    crlf = "\r\n" in raw
    body, text = raw.replace("\r\n", "\n"), text.replace("\r\n", "\n").strip("\n")
    if heading and heading.strip():
        new = _insert_under(body, heading, text)
    else:
        new = body.rstrip("\n") + ("\n\n" if body.strip() else "") + text + "\n"
    if crlf:
        new = new.replace("\n", "\r\n")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".ancilla-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(new.encode("utf-8"))
            os.replace(tmp, p)  # 同期やObsidianに書きかけを見せない
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError as e:
        return f"Error: 書き込みに失敗しました: {e}"
    return f"{'追記しました' if raw else '新規作成しました'}: {p.relative_to(root).as_posix()}"


_NOTE = "The user's own Obsidian vault (notes). Tasks/reminders go to the task tools, not notes. "
register(ToolSpec(
    "notes_search", _NOTE + "Case-insensitive search over note titles, headings and body. Returns path, title, snippet.",
    _schema({"query": {"type": "string"}, "limit": {"type": "integer", "description": "default 10, max 50"}},
            required=["query"]),
    "local_read", "notes", notes_search))
register(ToolSpec(
    "notes_read", _NOTE + "Read one note by vault-relative path (e.g. Projects/idea.md).",
    _schema({"path": {"type": "string"}, "max_chars": {"type": "integer", "description": "default 20000"}},
            required=["path"]),
    "local_read", "notes", notes_read))
register(ToolSpec(
    "notes_append", _NOTE + "Append text to a note (created if missing). With heading, adds at the end of that "
    "section. Never edits or deletes existing content. Max 20 KB.",
    _schema({"path": {"type": "string", "description": "vault-relative .md path"}, "text": {"type": "string"},
             "heading": {"type": "string", "description": "optional section heading, e.g. '## Log'"}},
            required=["path", "text"]),
    "local_write", "notes", notes_append))
