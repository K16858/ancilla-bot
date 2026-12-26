"""CLI の会話の入力: 壊れた文字で終わらない。全角文字を Backspace で1文字ずつ消せる。"""

import os
import subprocess
import sys
import time

import pytest

from ancilla_bot.cli import health, main


def test_chat_survives_a_broken_character(monkeypatch, capsys):
    lines = iter([UnicodeDecodeError("utf-8", b"\xe3", 0, 1, "invalid continuation byte"), "exit"])

    def fake_input(_prompt):
        line = next(lines)
        if isinstance(line, Exception):
            raise line
        return line

    monkeypatch.setattr(health, "check_health", lambda: True)
    monkeypatch.setattr("builtins.input", fake_input)

    assert main._run_client(None) == 0
    assert "もう一度入力" in capsys.readouterr().out


# 本物の会話のループを、送信だけ差し替えて動かす。送るはずの文を SENT[...]END で出す
_CHILD = """
import ancilla_bot.cli.health as h, ancilla_bot.cli.main as m
h.check_health = lambda: True
class R:
    status_code = 200
    def raise_for_status(self): pass
    def json(self): return {"response": ""}
def post(url, json, **kw):
    print(f"SENT[{json['message']}]END", flush=True)
    return R()
m.httpx.post = post
m._run_client(None)
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux の端末（pty）で確かめる")
def test_backspace_erases_a_whole_wide_character():
    """端末が1バイトずつ消す設定（iutf8 なし。SSH 越しなどで起きる）でも、全角文字を1回で消せる。"""
    import pty
    import select
    import termios

    master, slave = pty.openpty()
    attrs = termios.tcgetattr(slave)
    attrs[0] &= ~0x4000  # IUTF8（termios に定数が無い版がある）
    termios.tcsetattr(slave, termios.TCSANOW, attrs)
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD],
        stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
        env={**os.environ, "LC_ALL": "C.UTF-8"},
    )
    os.close(slave)
    out = b""

    def wait_for(marker: bytes) -> bool:
        nonlocal out
        end = time.time() + 60
        while marker not in out and time.time() < end:
            if select.select([master], [], [], 0.2)[0]:
                try:
                    out += os.read(master, 4096)
                except OSError:  # 子が終わった
                    break
        return marker in out

    try:
        assert wait_for(b"Ancilla CLI > "), out
        os.write(master, "aあ".encode() + b"\x7f" + "い\n".encode())
        assert wait_for(b"]END"), out
        os.write(master, b"exit\n")
        child.wait(timeout=30)
    finally:
        child.kill()
        child.wait()
        os.close(master)
    # 例外が出ないことではなく、届いた文で確かめる（ロケールによっては、壊れた文字のまま届くだけで落ちない）
    assert "SENT[aい]END" in out.decode("utf-8", "replace")
