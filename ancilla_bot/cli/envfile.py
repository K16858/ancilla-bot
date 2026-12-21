""".env の読み書き（コメント保持・atomic・秘密マスク）。"""

from __future__ import annotations

import io
import os
import re
import tempfile
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream

from ancilla_bot.cli.paths import get_root
from ancilla_bot.settings import DOTENV_KEYS, SETTINGS

SECRET_KEYS = {s.name for s in SETTINGS if s.secret}

_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def _reads_as(text: str) -> str | None:
    """python-dotenv が `K=text` の右辺をどう読むか（読めなければ None。${...} の展開はここでは見ない）。"""
    b = next(parse_stream(io.StringIO(f"K={text}\n")), None)
    return None if b is None or b.error else b.value


def format_value(value: str) -> str:
    """値を .env の右辺の書き方にする。起動のとき python-dotenv が同じ値に読み戻せる形を返し、できなければ ValueError。"""
    if any(c in value for c in "\r\n\0"):
        raise ValueError("値に改行は使えません")
    if "${" in value:  # python-dotenv は引用符の中でも ${...} を展開する
        raise ValueError("値に ${ は使えません")
    for text in (value, f"'{value}'"):
        if _reads_as(text) == value:
            return text
    raise ValueError("この値は .env に書けません（' と # を一緒に含む値など）")


def env_path(root: Path | None = None) -> Path:
    return (root or get_root()) / ".env"


def example_path(root: Path | None = None) -> Path:
    return (root or get_root()) / ".env.example"


def ensure_env_file(root: Path | None = None) -> Path:
    path = env_path(root)
    if path.is_file():
        return path
    ex = example_path(root)
    if ex.is_file():
        path.write_text(ex.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        path.write_text("", encoding="utf-8")
    _chmod_private(path)
    return path


def read_env_map(path: Path | None = None) -> dict[str, str]:
    """起動のとき（settings.load_env）と同じく python-dotenv で読む。"""
    p = path or env_path()
    if not p.is_file():
        return {}
    return {k: v for k, v in dotenv_values(p, encoding="utf-8").items() if v is not None}


def get_value(key: str, *, path: Path | None = None) -> str | None:
    env_val = os.getenv(key)
    if env_val is not None and env_val != "":
        return env_val
    return read_env_map(path).get(key)


def value_source(key: str, *, path: Path | None = None) -> str:
    file_map = read_env_map(path)
    # .env から載せた値は実環境ではない（動いている間に .env を直すと食い違うが、それでも .env の値）
    env_val = None if key in DOTENV_KEYS else os.environ.get(key)
    file_val = file_map.get(key)
    # settings.load_env 後は .env も environ に載るので、ファイルと不一致のときだけ environment
    if env_val is not None and env_val != "" and env_val != file_val:
        return "environment"
    if file_val is not None:
        return ".env"
    if env_val is not None and env_val != "":
        return "environment"
    return "default"


def mask_secret(value: str, *, keep: int = 4) -> str:
    if not value:
        return "(empty)"
    if len(value) <= keep:
        return "*" * len(value)
    return f"{value[:2]}{'*' * max(4, len(value) - keep - 2)}{value[-keep:]}"


def is_secret_key(key: str) -> bool:
    if key in SECRET_KEYS:
        return True
    upper = key.upper()
    return upper.endswith("_TOKEN") or upper.endswith("_KEY") or upper.endswith("_PASSWORD")


def set_values(updates: dict[str, str | None], *, path: Path | None = None) -> list[str]:
    """
    キーを更新/追記/削除する。
    値が None ならキー行を削除。
    戻り値は変更されたキー一覧。書けない値（format_value）が1つでもあれば何も書かずに ValueError。
    """
    formatted = {k: format_value(v) for k, v in updates.items() if v is not None}
    p = path or ensure_env_file()
    original = p.read_text(encoding="utf-8") if p.is_file() else ""
    lines = original.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        # normalize for rewrite
        pass

    changed: list[str] = []
    seen: set[str] = set()
    new_lines: list[str] = []

    for line in lines:
        raw = line.rstrip("\r\n")
        m = _LINE_RE.match(raw.strip()) if raw.strip() and not raw.strip().startswith("#") else None
        if not m:
            new_lines.append(line if line.endswith("\n") else line + "\n")
            continue
        key = m.group(1)
        if key not in updates:
            new_lines.append(line if line.endswith("\n") else line + "\n")
            continue
        seen.add(key)
        new_val = updates[key]
        if new_val is None:
            if key not in changed:
                changed.append(key)
            continue
        if _reads_as(m.group(2).strip()) != new_val:
            changed.append(key)
        new_lines.append(f"{key}={formatted[key]}\n")

    for key, new_val in updates.items():
        if key in seen:
            continue
        if new_val is None:
            continue
        changed.append(key)
        new_lines.append(f"{key}={formatted[key]}\n")

    text = "".join(new_lines)
    _atomic_write(p, text)
    _chmod_private(p)
    return changed


def _atomic_write(path: Path, text: str) -> None:
    path = path.resolve()  # .env がリンク（コンテナでは data/.env へ）なら、リンクを残して先を書き換える
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _chmod_private(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
