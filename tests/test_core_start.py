"""LLM の返事が遅くても、Core は API を開く（待つと ancilla start が失敗とみなして止める）。"""

import http.server
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path


def _free_port():
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


def test_api_opens_while_the_llm_is_silent(tmp_path):
    asked, answer = threading.Event(), threading.Event()

    class LLM(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            asked.set()
            answer.wait(60)

        def log_message(self, *args):
            pass

    llm = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LLM)
    llm.daemon_threads = True
    threading.Thread(target=llm.serve_forever, args=(0.1,), daemon=True).start()
    root = Path(__file__).resolve().parents[1]
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANCILLA_", "LLM_", "OLLAMA_", "DISCORD_", "SLACK_"))}
    env |= {
        "ANCILLA_ROOT": str(tmp_path), "ANCILLA_CONVERSATION_DIR": str(tmp_path / "conv"), "ANCILLA_NOTIFICATIONS_DIR": str(tmp_path / "n"),
        "ANCILLA_API_PORT": str(port), "ANCILLA_MCP_HTTP_PORT": str(_free_port()), "PYTHONPATH": str(root),
        "LLM_PROVIDER": "openai", "LLM_BASE_URL": f"http://127.0.0.1:{llm.server_address[1]}", "LLM_MODEL": "m",
    }
    out = tmp_path / "out.txt"
    with out.open("wb") as f:
        core = subprocess.Popen([sys.executable, "-m", "ancilla_bot.cli", "_worker", "core"], cwd=tmp_path, env=env, stdout=f, stderr=f)
    try:
        assert asked.wait(60), out.read_text(encoding="utf-8", errors="replace")[-2000:]
        end = time.time() + 30
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                    assert r.status == 200
                    return
            except OSError:
                assert core.poll() is None and time.time() < end, out.read_text(encoding="utf-8", errors="replace")[-2000:]
                time.sleep(0.2)
    finally:
        core.terminate()
        core.wait(15)
        answer.set()
        llm.shutdown()
        llm.server_close()
