import pytest

from ancilla_bot import settings
from ancilla_bot.api import server
from ancilla_bot.cli import health
from ancilla_bot.homelab.channel import node_bind


@pytest.mark.parametrize("host,ok", [
    ("192.168.1.2", True), ("10.0.0.5", True), ("172.16.3.4", True), ("100.100.1.1", True), ("127.0.0.1", True),
    ("::1", True), ("fe80::1%eth0", True), ("::ffff:192.168.1.2", True), ("fd00::2", True),
    ("8.8.8.8", False), ("::ffff:8.8.8.8", False), ("2001:4860:4860::8888", False), ("not-an-ip", False),
])
def test_lan_peer(host, ok):
    assert health.lan_peer(host) is ok


@pytest.fixture
def clean(monkeypatch):
    for k in ("ANCILLA_LAN", "ANCILLA_API_BIND_HOST", "ANCILLA_MCP_HTTP_HOST", "ANCILLA_NODE_HOST", "ANCILLA_NODE_TLS_CERT", "ANCILLA_NODE_TLS_KEY"):
        monkeypatch.delenv(k, raising=False)


def test_lan_opens_only_the_api(clean, monkeypatch):
    assert health.api_bind_host() == "127.0.0.1" and health.lan_urls() == []
    monkeypatch.setenv("ANCILLA_LAN", "1")
    assert health.api_bind_host() == "0.0.0.0"
    assert health.core_url().startswith("http://127.0.0.1:")  # CLI と窓口は今まで通りループバックでつなぐ
    assert settings.get("ANCILLA_MCP_HTTP_HOST") == "127.0.0.1" and node_bind()[0] == "127.0.0.1"  # MCP と Node は開かない
    assert all(not u.startswith(("http://127.", "http://[::1]")) for u in health.lan_urls("/companion/"))
    monkeypatch.setenv("ANCILLA_API_BIND_HOST", "192.168.1.10")  # 決まったアドレスはそのまま
    assert health.api_bind_host() == "192.168.1.10"


def test_lan_server_drops_public_peers(clean, monkeypatch):
    monkeypatch.setenv("ANCILLA_LAN", "1")
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    try:
        assert srv.verify_request(None, ("8.8.8.8", 1)) is False
        assert srv.verify_request(None, ("192.168.1.2", 1)) is True and srv.verify_request(None, ("127.0.0.1", 1)) is True
    finally:
        srv.server_close()
    monkeypatch.delenv("ANCILLA_LAN")
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    try:
        assert srv.verify_request(None, ("8.8.8.8", 1)) is True  # 開いていなければ今まで通り（手で 0.0.0.0 にした人を壊さない）
    finally:
        srv.server_close()
