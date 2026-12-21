"""
sandbox_run: Docker コンテナ内でコマンドを実行する。ネットワーク無し、workspace は読み取り専用、
書けるのは workspace/sandbox/ だけ。Docker が無いときはホストでは決して実行しない。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time

from ancilla_bot import settings
from ancilla_bot.tools.bash import (
    DEFAULT_TIMEOUT_SEC,
    MAX_TIMEOUT_SEC,
    _format_output,
)
from ancilla_bot.tools.workspace_io import get_workspace_root

NO_DOCKER_ERROR = (
    "Error: Docker が見つからないため sandbox_run は使えません。"
    "ホストで実行するなら bash（承認が要る）を使ってください。"
)
_CACHE_SEC = 60
_PROBE_TIMEOUT_SEC = 10
_PULL_TIMEOUT_SEC = 300

_cache: tuple[float, bool] | None = None


def docker_available() -> bool:
    """docker コマンドがあり `docker info` が通るか。結果は 60 秒だけ覚える。"""
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < _CACHE_SEC:
        return _cache[1]
    ok = False
    if shutil.which("docker"):
        try:
            ok = subprocess.run(
                ["docker", "info"], capture_output=True, timeout=_PROBE_TIMEOUT_SEC
            ).returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            ok = False
    _cache = (now, ok)
    return ok


def _docker_cmd(command: str, workspace: str, image: str) -> list[str]:
    cmd = [
        "docker", "run", "--rm",
        "--network=none",
        "--memory=512m",
        "--cpus=1.0",
        "--pids-limit=256",
        "--read-only",
        "--tmpfs", "/tmp",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "-v", f"{workspace}:/workspace:ro",
        "-v", f"{workspace}/sandbox:/workspace/sandbox:rw",
        "-w", "/workspace/sandbox",
    ]
    if hasattr(os, "getuid"):
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
    return cmd + [image, "sh", "-c", command]


def _ensure_image(image: str) -> str | None:
    """無ければ 1 回だけ pull する。戻り値は出力の先頭に付ける一文、失敗は Error。"""
    if subprocess.run(
        ["docker", "image", "inspect", image], capture_output=True, timeout=_PROBE_TIMEOUT_SEC
    ).returncode == 0:
        return None
    pulled = subprocess.run(
        ["docker", "pull", image], capture_output=True, text=True, timeout=_PULL_TIMEOUT_SEC
    )
    if pulled.returncode != 0:
        detail = ((pulled.stderr or "") + (pulled.stdout or "")).strip()[:500]
        return f"Error: イメージ {image} の取得に失敗しました: {detail}"
    return f"(初回のため Docker イメージ {image} を取得しました)"


def sandbox_run(
    command: str,
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    stdin_text: str | None = None,
    **kwargs: object,
) -> str:
    _ = kwargs
    command = (command or "").strip()
    if not command:
        return "Error: command を指定してください。"
    if not docker_available():
        return NO_DOCKER_ERROR

    timeout_sec = min(max(int(timeout_sec), 1), MAX_TIMEOUT_SEC)
    workspace = str(get_workspace_root().resolve())
    image = settings.get("ANCILLA_SANDBOX_IMAGE")
    try:
        os.makedirs(os.path.join(workspace, "sandbox"), exist_ok=True)
        note = _ensure_image(image)
        if note and note.startswith("Error:"):
            return note
        result = subprocess.run(
            _docker_cmd(command, workspace, image),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            input=stdin_text,
        )
        out = _format_output(result)
        return f"{note}\n{out}" if note else out
    except subprocess.TimeoutExpired:
        return f"Error: タイムアウト（{timeout_sec} 秒）しました。"
    except OSError as e:
        return f"Error: 実行に失敗しました: {e}"
