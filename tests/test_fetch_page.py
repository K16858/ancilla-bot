from ancilla_bot.tools.fetch_page import _is_forbidden_host, fetch_page


def test_forbidden_literal_hosts():
    assert _is_forbidden_host("127.0.0.1")
    assert _is_forbidden_host("localhost")
    assert _is_forbidden_host("10.0.0.1")
    assert _is_forbidden_host("192.168.1.1")
    assert _is_forbidden_host("172.16.0.1")
    assert _is_forbidden_host("169.254.169.254")
    assert _is_forbidden_host("::1")
    assert _is_forbidden_host("[::1]")
    assert _is_forbidden_host("0.0.0.0")


def test_public_ipv4_allowed():
    assert not _is_forbidden_host("8.8.8.8")


def test_fetch_page_rejects_localhost():
    assert fetch_page("http://127.0.0.1/") == "Error: その URL は許可されていません。"
    assert fetch_page("http://localhost/") == "Error: その URL は許可されていません。"


def test_cgnat_blocked(monkeypatch):
    assert fetch_page("http://100.64.0.1/") == "Error: その URL は許可されていません。"
    assert fetch_page("http://100.127.255.254/") == "Error: その URL は許可されていません。"
    assert _is_forbidden_host("::ffff:100.64.0.1")
    monkeypatch.setattr(
        "socket.getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("100.100.100.100", 0))]
    )
    assert _is_forbidden_host("tailnet.example")


def test_cgnat_boundaries_not_blocked():
    assert not _is_forbidden_host("100.63.255.255")
    assert not _is_forbidden_host("100.128.0.1")
