import argparse
import asyncio
import json
import threading
from datetime import datetime, timedelta

import httpx
import pytest
from websockets.sync.client import connect

from ancilla_bot.api import server, tokens
from ancilla_bot.cli.commands import install
from ancilla_bot.heartbeat import db
from ancilla_bot.homelab import channel, store
from ancilla_bot.homelab import cli as hcli
from ancilla_bot.homelab import inventory as inv

YAML = """
hosts:
  - {id: host1, name: Host 1, os: ubuntu, node: true}
  - {id: plain, name: Plain, os: ubuntu}
"""


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    monkeypatch.setattr(inv, "load_inventory", lambda: inv.parse_inventory(YAML))
    tokens._code_fails = 0
    yield
    tokens._code_fails = 0


@pytest.fixture
def node_port():
    box: dict = {}
    ready = threading.Event()

    def main():
        async def run():
            async with channel.make_server("127.0.0.1", 0) as srv:
                box["port"] = srv.sockets[0].getsockname()[1]
                box["stop"] = asyncio.Event()
                box["loop"] = asyncio.get_running_loop()
                ready.set()
                await box["stop"].wait()

        asyncio.run(run())

    t = threading.Thread(target=main, daemon=True)
    t.start()
    ready.wait(5)
    yield box["port"]
    box["loop"].call_soon_threadsafe(box["stop"].set)
    t.join(5)


def pair(port, code, host="host1"):
    return httpx.get(f"http://127.0.0.1:{port}/pair", params={"host": host}, headers={"Authorization": f"Pairing {code}"})


def test_pair_gives_token_that_works_for_ws(node_port):
    code = tokens.create_node_code("host1")
    r = pair(node_port, code)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body["host_id"] == "host1" and store.verify_token(body["token"]) == "host1"
    with connect(f"ws://127.0.0.1:{node_port}", additional_headers={"Authorization": f"Bearer {body['token']}"}) as ws:
        ws.send(json.dumps({"type": "hello", "host_id": "host1", "version": "1", "os": "linux", "hostname": "h"}))
        assert json.loads(ws.recv())["type"] == "config"


def test_pair_revokes_old_token_and_code_is_single_use(node_port):
    old = store.issue_token("host1")
    code = tokens.create_node_code("host1")
    assert pair(node_port, code.lower().replace("-", "")).status_code == 200
    assert store.verify_token(old) is None
    assert pair(node_port, code).status_code == 401


def test_expired_code(node_port):
    code = tokens.create_node_code("host1")
    with tokens._conn() as c:
        c.execute("UPDATE login_codes SET expires_at=?", ((datetime.now() - timedelta(seconds=1)).isoformat(timespec="seconds"),))
    assert pair(node_port, code).status_code == 401


def test_login_and_node_codes_are_not_interchangeable(node_port):
    login = tokens.create_login_code("tablet", "read")
    assert pair(node_port, login).status_code == 401
    assert tokens.redeem_login_code(login) is not None  # 失敗した /pair で使い切られていない
    api = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    threading.Thread(target=api.serve_forever, daemon=True).start()
    try:
        code = tokens.create_node_code("host1")
        r = httpx.post(f"http://127.0.0.1:{api.server_address[1]}/api/v1/login", json={"code": code})
        assert r.status_code == 401
        assert pair(node_port, code).status_code == 200  # 断られても使い切られていない
    finally:
        api.shutdown()
        api.server_close()


def test_ten_failures_void_codes_and_429(node_port):
    code = tokens.create_node_code("host1")
    codes = [pair(node_port, "AAAA-AAAA").status_code for _ in range(10)]
    assert codes == [401] * 9 + [429]
    assert pair(node_port, code).status_code == 401


def test_code_for_another_host_is_not_used(node_port):
    code = tokens.create_node_code("host1")
    assert pair(node_port, code, host="host2").status_code == 401
    assert pair(node_port, code, host="").status_code == 401
    assert pair(node_port, code).status_code == 200


def test_bearer_unchanged(node_port):
    assert httpx.get(f"http://127.0.0.1:{node_port}/", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_node_code_command(monkeypatch, capsys):
    monkeypatch.setenv("ANCILLA_NODE_HOST", "192.0.2.5")
    args = argparse.Namespace(homelab_command="node-code", host="plain")
    assert hcli.cmd_homelab(args) == 1  # node: true ではない
    capsys.readouterr()
    args.host = "host1"
    assert hcli.cmd_homelab(args) == 0
    out, err = capsys.readouterr()
    assert len(out.strip().splitlines()) == 1
    assert out.startswith("ancilla install node --core ws://192.0.2.5:8768 --host-id host1 --code ")
    code = out.split("--code ")[1].strip()
    assert len(code) == 9 and "10 分" in err and "再起動" not in err  # Core は homelab.yaml ができたら自分で始める
    assert tokens.redeem_node_code(code, "host1")
    audit = " ".join(r[0] for r in db._conn().execute("SELECT args_summary FROM audit_log").fetchall())
    assert "code issued host=host1" in audit and code not in audit


def test_node_code_loopback_note(capsys):
    args = argparse.Namespace(homelab_command="node-code", host="host1")
    assert hcli.cmd_homelab(args) == 0
    out, err = capsys.readouterr()
    assert "--core ws://127.0.0.1:" in out and "docs/homelab.md" in err


def test_install_with_code_writes_token(node_port, monkeypatch, tmp_path):
    written = {}
    monkeypatch.setattr(install, "get_root", lambda: tmp_path)
    monkeypatch.setattr(install.envfile, "ensure_env_file", lambda root: None)
    monkeypatch.setattr(install.envfile, "set_values", lambda v, path=None: written.update(v))
    monkeypatch.setattr(install.sys, "platform", "freebsd")  # 常駐登録は通らない
    code = tokens.create_node_code("host1")
    a = argparse.Namespace(core=f"ws://127.0.0.1:{node_port}", host_id="host1", token=None, code=code)
    assert install._install_node(a) == 0
    assert store.verify_token(written["ANCILLA_NODE_TOKEN"]) == "host1"
    audit = " ".join(r[0] for r in db._conn().execute("SELECT args_summary FROM audit_log").fetchall())
    assert code not in audit and written["ANCILLA_NODE_TOKEN"] not in audit


def test_install_with_bad_code_or_args_fails(node_port, monkeypatch, tmp_path, capsys):
    written = {}
    monkeypatch.setattr(install, "get_root", lambda: tmp_path)
    monkeypatch.setattr(install.envfile, "set_values", lambda v, path=None: written.update(v))
    core = f"ws://127.0.0.1:{node_port}"
    assert install._install_node(argparse.Namespace(core=core, host_id="host1", token=None, code="ZZZZ-ZZZZ")) == 1
    assert "違う" in capsys.readouterr().out
    running = store.issue_token("other")  # 別の Host で動いている Node
    other = tokens.create_node_code("other")  # --host-id と違う Host のコード
    assert install._install_node(argparse.Namespace(core=core, host_id="host1", token=None, code=other)) == 1
    assert store.verify_token(running) == "other"  # 打ち間違いで、動いている Node のトークンを失効させない
    assert pair(node_port, other, host="other").status_code == 200  # コードは使われずに残っている
    assert install._install_node(argparse.Namespace(core=core, host_id="host1", token="t", code="X")) == 1
    assert install._install_node(argparse.Namespace(core=core, host_id="host1", token=None, code=None)) == 1
    assert install._install_node(argparse.Namespace(core="ws://127.0.0.1:1", host_id="host1", token=None, code="AAAA-AAAA")) == 1
    assert written == {}
