"""マネージドプロセスの spawn / PID / 停止。"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

import psutil

from ancilla_bot.cli.paths import ensure_runtime_dirs, get_root, log_path, pid_path
from ancilla_bot.settings import DOTENV_KEYS

MANAGED_NAMES = ("core", "discord", "slack")
LOG_ROTATE_BYTES = 10 * 1024 * 1024


def _is_ancilla_process(proc: psutil.Process) -> bool:
    try:
        cmdline = proc.cmdline()
    except (psutil.Error, OSError):
        return False
    joined = " ".join(cmdline).lower()
    return "ancilla" in joined or "ancilla_bot" in joined


def read_pid(name: str) -> int | None:
    path = pid_path(name)
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
        return int(text)
    except (OSError, ValueError):
        return None


def write_pid(name: str, pid: int) -> None:
    ensure_runtime_dirs()
    path = pid_path(name)
    path.write_text(f"{pid}\n", encoding="utf-8")


def clear_pid(name: str) -> None:
    path = pid_path(name)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def get_running_pid(name: str) -> int | None:
    """生きていて Ancilla らしい PID。stale なら削除して None。"""
    pid = read_pid(name)
    if pid is None:
        return None
    try:
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            clear_pid(name)
            return None
        if not _is_ancilla_process(proc):
            clear_pid(name)
            return None
        return pid
    except psutil.Error:
        clear_pid(name)
        return None


def is_running(name: str) -> bool:
    return get_running_pid(name) is not None


def any_managed_running() -> list[str]:
    return [n for n in MANAGED_NAMES if is_running(n)]


def pid_listening_on_port(port: int) -> int | None:
    try:
        conns = psutil.net_connections(kind="inet")
    except psutil.Error:
        return None
    for conn in conns:
        if not conn.laddr or conn.pid is None:
            continue
        if conn.status != psutil.CONN_LISTEN:
            continue
        if int(conn.laddr.port) != int(port):
            continue
        return int(conn.pid)
    return None


def reclaim_listen_port(port: int) -> bool:
    """ポートを Listen しているのが Ancilla なら止めて True。空きも True。他プロセスなら False。"""
    for name in MANAGED_NAMES:
        get_running_pid(name)
    pid = pid_listening_on_port(port)
    if pid is None:
        return True
    try:
        proc = psutil.Process(pid)
    except psutil.Error:
        return True
    if not _is_ancilla_process(proc):
        return False
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except (psutil.Error, psutil.TimeoutExpired):
        pass
    if proc.is_running():
        try:
            proc.kill()
        except psutil.Error:
            pass
    for name in MANAGED_NAMES:
        if read_pid(name) == pid:
            clear_pid(name)
    return pid_listening_on_port(port) is None


def spawn_worker(name: str) -> int:
    """`ancilla _worker <name>` をデタッチ起動し PID を返す。"""
    if name not in MANAGED_NAMES:
        raise ValueError(f"unknown worker: {name}")
    ensure_runtime_dirs()
    root = get_root()
    log_file = log_path(name)
    # worker のログは stderr（= log_file）だけに書く。loguru にも同じファイルを開かせると、書き手が2つになり、
    # Windows では行が上書きされて壊れ、Linux では全部の行が2回出る。
    cmd = [sys.executable, "-m", "ancilla_bot.cli", "_worker", name]

    # .env の値は worker が自分で読む。渡すと worker では実環境の値になり、設定の画面から変えられなくなる
    env = {k: v for k, v in os.environ.items() if k not in DOTENV_KEYS}
    env.setdefault("ANCILLA_ROOT", str(root))

    # ponytail: 回すのは起動のときだけ（動いている間は伸びる）。長く動かすなら logrotate の copytruncate など
    if log_file.is_file() and log_file.stat().st_size > LOG_ROTATE_BYTES:
        os.replace(log_file, log_file.with_name(log_file.name + ".1"))
    stdout = open(log_file, "a", encoding="utf-8")
    stderr = subprocess.STDOUT

    kwargs: dict = {
        "cwd": str(root),
        "env": env,
        "stdout": stdout,
        "stderr": stderr,
        "stdin": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        # DETACHED_PROCESS だと、venv の python.exe が起こす本体に黒い窓が開き、閉じると worker ごと落ちる
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **kwargs)
    stdout.close()
    write_pid(name, proc.pid)
    return proc.pid


def _stopped(name: str) -> None:
    clear_pid(name)
    if name == "core":  # Windows では Core が後始末をせずに終わるので、ブラウザが残る
        from ancilla_bot.browser.session import close_leftover

        close_leftover()


def stop_process(name: str, *, timeout_sec: float = 15.0) -> bool:
    """SIGTERM → 待機 → 必要なら kill。成功で True（既に止まっていても True）。"""
    pid = get_running_pid(name)
    if pid is None:
        clear_pid(name)
        return True
    try:
        proc = psutil.Process(pid)
    except psutil.Error:
        clear_pid(name)
        return True

    try:
        if sys.platform == "win32":
            proc.terminate()
        else:
            proc.send_signal(signal.SIGTERM)
    except psutil.Error:
        clear_pid(name)
        return True

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not proc.is_running():
            _stopped(name)
            return True
        time.sleep(0.2)

    try:
        proc.kill()
    except psutil.Error:
        pass
    try:
        proc.wait(timeout=2)
    except (psutil.Error, psutil.TimeoutExpired):
        pass
    _stopped(name)
    return True
