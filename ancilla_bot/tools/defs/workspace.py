"""workspace・bash・スキル・ペルソナのツール。"""

from __future__ import annotations

from typing import Any

from ancilla_bot.runtime.persona import set_persona as set_persona_impl
from ancilla_bot.skills.loader import read_skill as load_skill_impl
from ancilla_bot.tools.bash import bash as bash_impl
from ancilla_bot.tools.sandbox import sandbox_run as sandbox_run_impl
from ancilla_bot.tools.schemas import _schema
from ancilla_bot.tools.spec import ToolSpec, register
from ancilla_bot.tools.workspace_io import edit_file_safe as workspace_edit_file_safe
from ancilla_bot.tools.workspace_io import list_workspace as workspace_list_workspace
from ancilla_bot.tools.workspace_io import move_file as workspace_move_file
from ancilla_bot.tools.workspace_io import read_file as workspace_read_file
from ancilla_bot.tools.workspace_io import trash_file as workspace_trash_file
from ancilla_bot.tools.workspace_io import write_file as workspace_write_file


def list_workspace(
    path: str = "",
    max_entries: int = 100,
    max_depth: int = 4,
    **kwargs: Any,
) -> str:
    """workspace 内のファイル・ディレクトリ一覧を返す。"""
    return workspace_list_workspace(
        path=path,
        max_entries=max_entries,
        max_depth=max_depth,
        **kwargs,
    )


def read_file(path: str, max_lines: int | None = None, **kwargs: Any) -> str:
    """workspace 内のファイルを読み込む。max_lines で行数制限（省略時 2000）。"""
    return workspace_read_file(path=path, max_lines=max_lines, **kwargs)


def write_file(path: str, content: str, **kwargs: Any) -> str:
    """workspace 内のファイルに書き込む。"""
    return workspace_write_file(path=path, content=content, **kwargs)


def edit_file_safe(
    path: str,
    operation: str,
    content: str | None = None,
    old: str | None = None,
    new: str | None = None,
    start_line: int | None = None,
    end_line: int | None = None,
    **kwargs: Any,
) -> str:
    """workspace 内のファイルに追記または置換（全上書きは禁止）。"""
    return workspace_edit_file_safe(
        path=path,
        operation=operation,
        content=content,
        old=old,
        new=new,
        start_line=start_line,
        end_line=end_line,
        **kwargs,
    )


def trash_file(path: str, **kwargs: Any) -> str:
    return workspace_trash_file(path=path, **kwargs)


def move_file(src: str, dest: str, **kwargs: Any) -> str:
    return workspace_move_file(src=src, dest=dest, **kwargs)


def bash(
    command: str,
    timeout_sec: int = 60,
    stdin_text: str | None = None,
    **kwargs: Any,
) -> str:
    """シェルコマンドを workspace をカレントディレクトリとして実行する。"""
    return bash_impl(command=command, timeout_sec=timeout_sec, stdin_text=stdin_text, **kwargs)


def sandbox_run(
    command: str,
    timeout_sec: int = 60,
    stdin_text: str | None = None,
    **kwargs: Any,
) -> str:
    """Docker コンテナ内でコマンドを実行する（ホストでは実行しない）。"""
    return sandbox_run_impl(command=command, timeout_sec=timeout_sec, stdin_text=stdin_text, **kwargs)


def load_skill(name: str, **kwargs: Any) -> str:
    """SKILL.md の本文を返す。"""
    return load_skill_impl(name=name, **kwargs)


def set_persona(name: str, **kwargs: Any) -> str:
    return set_persona_impl(name=name, **kwargs)


register(ToolSpec(
    "list_workspace",
    "List files and directories inside workspace. Returns relative paths usable as-is in read_file.",
    _schema(
        {
            "path": {"type": "string", "description": "Relative path inside workspace"},
            "max_entries": {"type": "integer", "description": "Max entries (default 100)"},
            "max_depth": {"type": "integer", "description": "Max directory depth (default 4)"},
        },
    ),
    "local_read", "workspace",
    list_workspace,
))


register(ToolSpec(
    "read_file",
    "Read a file inside workspace. Output is truncated at max_lines.",
    _schema(
        {
            "path": {"type": "string", "description": "File path relative to workspace"},
            "max_lines": {"type": "integer", "description": "Max lines to read"},
        },
        required=["path"],
    ),
    "local_read", "workspace",
    read_file,
))


register(ToolSpec(
    "write_file",
    "Overwrite a file inside workspace. Replaces the entire file. Use edit_file_safe for partial edits.",
    _schema(
        {
            "path": {"type": "string", "description": "File path relative to workspace"},
            "content": {"type": "string", "description": "Full file content"},
        },
        required=["path", "content"],
    ),
    "local_write", "workspace",
    write_file,
))


register(ToolSpec(
    "edit_file_safe",
    "Append or partially replace a file (no full overwrite). "
    "operation=\"append\": {\"path\": \"...\", \"content\": \"...\"}. "
    "operation=\"replace\" (string): {\"path\": \"...\", \"old\": \"...\", \"new\": \"...\"}. "
    "operation=\"replace\" (lines): {\"path\": \"...\", \"start_line\": N, \"end_line\": M, \"new\": \"...\"} (1-based).",
    _schema(
        {
            "path": {"type": "string", "description": "File path relative to workspace"},
            "operation": {
                "type": "string",
                "enum": ["append", "replace"],
                "description": "append or replace",
            },
            "content": {"type": "string", "description": "Content for append"},
            "old": {"type": "string", "description": "String to replace (replace mode)"},
            "new": {"type": "string", "description": "Replacement text"},
            "start_line": {"type": "integer", "description": "Start line for line replace (1-based)"},
            "end_line": {"type": "integer", "description": "End line for line replace (1-based)"},
        },
        required=["path", "operation"],
    ),
    "local_write", "workspace",
    edit_file_safe,
))


register(ToolSpec(
    "trash_file",
    "Move a workspace file or directory to .trash/.",
    _schema(
        {"path": {"type": "string", "description": "Path to move into .trash/"}},
        required=["path"],
    ),
    "destructive", "workspace",
    trash_file,
))


register(ToolSpec(
    "move_file",
    "Move a file or directory inside workspace.",
    _schema(
        {
            "src": {"type": "string", "description": "Source path inside workspace"},
            "dest": {"type": "string", "description": "Destination path inside workspace"},
        },
        required=["src", "dest"],
    ),
    "local_write", "workspace",
    move_file,
))


register(ToolSpec(
    "bash",
    "Run a shell command (cwd=workspace root). Returns stdout+stderr. timeout_sec default 60, max 300. Python also works (e.g. command \"python script.py\").",
    _schema(
        {
            "command": {"type": "string", "description": "Shell command to run"},
            "timeout_sec": {"type": "integer", "description": "Timeout in seconds (default 60)"},
            "stdin_text": {"type": "string", "description": "Optional stdin input"},
        },
        required=["command"],
    ),
    "privileged", "os",
    bash,
))


register(ToolSpec(
    "sandbox_run",
    "Run a shell command in an isolated container (no network). Can read the workspace but write only under sandbox/ "
    "(relative paths start there). No confirmation needed; prefer it over bash for running code. "
    "Python works (e.g. command \"python script.py\"). timeout_sec default 60, max 300.",
    _schema(
        {
            "command": {"type": "string", "description": "Shell command to run"},
            "timeout_sec": {"type": "integer", "description": "Timeout in seconds (default 60)"},
            "stdin_text": {"type": "string", "description": "Optional stdin input"},
        },
        required=["command"],
    ),
    "local_write", "sandbox",
    sandbox_run,
))


register(ToolSpec(
    "load_skill",
    "Load a skill's instructions by name. Call when a listed skill matches the current task.",
    _schema(
        {"name": {"type": "string", "description": "Skill name from the catalog"}},
        required=["name"],
    ),
    "local_read", "memory",
    load_skill,
))


register(ToolSpec(
    "set_persona",
    "Switch the active runtime persona (does not change character voice). "
    "Names: general|researcher|developer|operator. "
    "Use temporary=true for a run-scoped switch that does not change the saved persona. "
    "Omit temporary only to persist the persona.",
    _schema(
        {
            "name": {"type": "string", "description": "Persona name"},
            "temporary": {
                "type": "boolean",
                "description": "If true, switch only for this run; do not change the saved persona",
            },
        },
        required=["name"],
    ),
    "local_read", "memory",
    set_persona,
))


def page_publish(slug: str, title: str, content: str, format: str = "markdown", **kwargs: Any) -> str:
    from ancilla_bot import pages  # 循環 import を避けて遅延

    return pages.publish(slug=slug, title=title, content=content, format=format)


def page_list(**kwargs: Any) -> str:
    from ancilla_bot import pages

    return pages.tool_page_list()


register(ToolSpec(
    "page_publish",
    "Publish or update a page the user will come back to (trackers, plans, comparison tables). "
    "It is shown read-only in the WebUI. Same slug = update in place; routines must update their existing slug "
    "instead of making new pages. format: markdown (default, shown as plain text) or html (sandboxed, no scripts). "
    "Max 200 KB.",
    _schema(
        {
            "slug": {"type": "string", "description": "a-z, 0-9, hyphen; up to 64 chars"},
            "title": {"type": "string", "description": "Page title"},
            "content": {"type": "string", "description": "Full page content"},
            "format": {"type": "string", "enum": ["markdown", "html"], "description": "Default markdown"},
        },
        required=["slug", "title", "content"],
    ),
    "local_write", "workspace",
    page_publish,
))


register(ToolSpec(
    "page_list",
    "List published pages (slug, title, updated_at).",
    _schema({}),
    "local_read", "workspace",
    page_list,
))
