"""外部の内容を読んだ実行が書いた skill / ルーチンは下書き。利用者が承認するまで使わない。

承認は skill の内容の sha256 で持つ（skill_hashes）。確認は読み込む側（skills/loader.py）でする。
下書きの記録は、読んだ実行が workspace の skills/<name>/SKILL.md を書いたときだけ付く。
利用者が置いた・直したファイルは記録が無いので、そのまま使える。承認・却下はツールから呼べない（API / CLI だけ）。
"""

from __future__ import annotations

import hashlib
from contextlib import closing
from datetime import datetime
from pathlib import Path

from ancilla_bot.autonomy.steps import host_scripts, needs_approval
from ancilla_bot.cli.paths import get_workspace
from ancilla_bot.core.run_context import current_run_id, has_read_external
from ancilla_bot.heartbeat import db

REASON = "外部の内容を読んだ実行で書いたため、承認するまで使わない"
SCRIPT_REASON = "ホストで動かすスクリプトは、利用者が承認するまで動かさない"


def _path(name: str) -> Path | None:
    """workspace の skills/<name>/SKILL.md。name がディレクトリ名として不正なら None。"""
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return None
    return get_workspace() / "skills" / name / "SKILL.md"


def _sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _states(name: str, sha: str) -> set[str]:
    db.ensure_schema()
    with closing(db._conn()) as c:
        rows = c.execute("SELECT state FROM skill_hashes WHERE name = ? AND sha256 = ?", (name, sha))
        return {r[0] for r in rows}


def _latest_is_draft(name: str) -> bool:
    db.ensure_schema()
    with closing(db._conn()) as c:
        row = c.execute("SELECT state FROM skill_hashes WHERE name = ? ORDER BY id DESC LIMIT 1", (name,)).fetchone()
    return row is not None and row[0] == "draft"


def is_hidden(skill_md: Path) -> bool:
    """この workspace skill は下書きのまま（読み込まない）か。"""
    sha = _sha(skill_md)
    return sha is not None and (s := _states(skill_md.parent.name, sha)) >= {"draft"} and "approved" not in s


def note_write(resolved: Path) -> None:
    """書いた先が workspace の SKILL.md で、この実行が外部を読んでいたら、その内容を下書きに記録して知らせる。"""
    if resolved.is_dir():  # ディレクトリごと動かしたとき
        resolved = resolved / "SKILL.md"
    if resolved.name != "SKILL.md":
        return
    try:
        rel = resolved.resolve().relative_to((get_workspace() / "skills").resolve())
    except ValueError:
        return
    if len(rel.parts) != 2:
        return
    name, sha = rel.parts[0], _sha(resolved)
    # 下書きのままの skill を、外を読んでいない実行が少し直しても、下書きの中身が残るので下書きのまま
    if sha is None or not (has_read_external() or _latest_is_draft(name)):
        return
    db.ensure_schema()
    with closing(db._conn()) as c, c:
        c.execute(
            "INSERT INTO skill_hashes (name, sha256, state, run_id, created_at) VALUES (?, ?, 'draft', ?, ?)",
            (name, sha, current_run_id.get() or None, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
    notify(f"skill「{name}」を下書きとして保存しました")


def notify(message: str, reason: str = REASON) -> None:
    from ancilla_bot.notifications.store import append_notification

    append_notification(message, title="下書き", category="draft", reason=reason)


def _audit(action: str, kind: str, key: str) -> None:
    db.append_audit_log("drafts", f"{action} {kind} {key}")


def _pending_sha(name: str) -> str:
    """承認待ちの skill の hash。無ければ LookupError、ファイルが下書きの内容と違えば ValueError。"""
    p = _path(name)
    sha = _sha(p) if p else None
    if sha is None:
        raise LookupError(f"skill が見つかりません: {name}")
    states = _states(name, sha)
    if "draft" in states and "approved" not in states:
        return sha
    with closing(db._conn()) as c:
        any_draft = c.execute("SELECT 1 FROM skill_hashes WHERE name = ? AND state = 'draft'", (name,)).fetchone()
    if any_draft and not states:
        raise ValueError("下書きのあと skill が書き換えられています（今の内容は下書きではないため、そのまま使えます）")
    raise LookupError(f"承認待ちの skill ではありません: {name}")


def list_drafts() -> dict:
    from ancilla_bot.autonomy import routines

    db.ensure_schema()
    with closing(db._conn()) as c:
        names = [r[0] for r in c.execute("SELECT DISTINCT name FROM skill_hashes WHERE state = 'draft' ORDER BY name")]
        skills = []
        for name in names:
            try:
                sha = _pending_sha(name)
            except (LookupError, ValueError):
                continue
            r = c.execute(
                "SELECT created_at, run_id FROM skill_hashes WHERE name = ? AND sha256 = ? AND state = 'draft' "
                "ORDER BY id DESC LIMIT 1",
                (name, sha),
            ).fetchone()
            text = _path(name).read_text(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
            skills.append({"name": name, "sha256": sha, "created_at": r[0], "run_id": r[1], "preview": text[:500]})
    rs = routines.list_routines()
    scripts = [
        {"id": r["id"], "title": r["title"], "schedule_text": r["schedule_text"], "script": "\n\n".join(host_scripts(r["steps"]))}
        for r in rs
        if r["enabled"] and not r["draft"] and needs_approval(r)
    ]
    return {"skills": skills, "routines": [routines._public(r) for r in rs if r["draft"]], "scripts": scripts}


def approve_skill(name: str) -> None:
    sha = _pending_sha(name)
    with closing(db._conn()) as c, c:
        c.execute(
            "INSERT INTO skill_hashes (name, sha256, state, run_id, created_at) VALUES (?, ?, 'approved', NULL, ?)",
            (name, sha, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
    _audit("approve", "skill", name)


def reject_skill(name: str) -> None:
    _pending_sha(name)
    from ancilla_bot.tools.workspace_io import trash_file

    out = trash_file(f"skills/{name}")
    if out.startswith("Error"):
        raise LookupError(out)
    _audit("reject", "skill", name)


def approve_routine(routine_id: int) -> None:
    from ancilla_bot.autonomy import routines

    r = routines.get_routine(routine_id)
    if r is None or not r["draft"]:
        raise LookupError(f"承認待ちのルーチンではありません: #{routine_id}")
    routines.clear_draft(routine_id)
    _audit("approve", "routine", str(routine_id))


def reject_routine(routine_id: int) -> None:
    from ancilla_bot.autonomy import routines

    r = routines.get_routine(routine_id)
    if r is None or not r["draft"]:
        raise LookupError(f"承認待ちのルーチンではありません: #{routine_id}")
    routines.delete_routine(routine_id)
    _audit("reject", "routine", str(routine_id))


def _pending_script(routine_id: int) -> dict:
    from ancilla_bot.autonomy import routines

    r = routines.get_routine(routine_id)
    if r is None or not r["enabled"] or r["draft"] or not needs_approval(r):
        raise LookupError(f"承認待ちのスクリプトではありません: #{routine_id}")
    return r


def approve_script(routine_id: int) -> None:
    from ancilla_bot.autonomy import routines

    _pending_script(routine_id)
    routines.approve_scripts(routine_id)
    _audit("approve", "script", str(routine_id))


def reject_script(routine_id: int) -> None:
    from ancilla_bot.autonomy import routines

    _pending_script(routine_id)
    routines.set_enabled(routine_id, False)
    _audit("reject", "script", str(routine_id))
