"""ブラウザの Pack: 判定プロキシと、実際のヘッドレスブラウザ（無ければ飛ばす）。"""

import http.server
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, quote_plus, urlsplit

import pytest
from loguru import logger

from ancilla_bot import vault
from ancilla_bot.browser import guard
from ancilla_bot.browser import proxy as px
from ancilla_bot.browser import session as bs
from ancilla_bot.browser import tools as bt
from ancilla_bot.browser.pack import PACK
from ancilla_bot.core import agent_loop
from ancilla_bot.core.run_context import approved_card, run_agent, run_source, run_task_id, run_thread
from ancilla_bot.heartbeat import db
from ancilla_bot.homelab import inventory as inv
from ancilla_bot.llm.tool_adapter import ToolCallResult
from ancilla_bot.runtime import approval, capability, rules
from ancilla_bot.runtime.never import never_match
from ancilla_bot.runtime.policy import DENY, decide, gated_call
from ancilla_bot.tools import registry
from ancilla_bot.tools.validate import validate_args

_getaddrinfo = socket.getaddrinfo


def resolver(table):
    def fake(host, port, *args, **kwargs):
        if isinstance(host, str):
            ips = table.get(host) or (["127.0.0.1"] if host.endswith((".test", ".localhost")) else None)
            if ips:
                return [info for ip in ips for info in _getaddrinfo(ip, port, *args, **kwargs)]
        return _getaddrinfo(host, port, *args, **kwargs)

    return fake


class Site:
    """手元の HTTP サーバー。接続と要求を覚える。"""

    def __init__(self, host="127.0.0.1", pages=None):
        site = self
        self.pages, self.connections, self.requests = pages or {}, 0, []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append(self.path)
                path = self.path.split("?")[0]
                body = site.pages.get(path, "<p>next page</p>")
                if callable(body):
                    body = body(self.path)
                if isinstance(body, tuple):
                    status, headers = body
                    self.send_response(status)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(("<!doctype html>" + body.replace("PORT", str(site.port))).encode())

            def log_message(self, *args):
                pass

        class Server(http.server.ThreadingHTTPServer):
            def verify_request(self, request, client_address):
                site.connections += 1
                return True

            def handle_error(self, request, client_address):
                pass

        self.server = Server((host, 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.1,), daemon=True).start()

    def url(self, path="/", host="a.test"):
        return f"http://{host}:{self.port}{path}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# ---- プロキシ（ブラウザは要らない）----


@pytest.fixture
def proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_HOMELAB_PATH", str(tmp_path / "homelab.yaml"))
    monkeypatch.setattr(inv, "_cache", None)
    p = px.Proxy()
    yield p
    p.close()


def ask(proxy, data: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
        s.sendall(data)
        out = b""
        while chunk := s.recv(65536):
            out += chunk
        return out


def get(proxy, host, port=80, path="/"):
    return ask(proxy, f"GET http://{host}:{port}{path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode()).split(b"\r\n")[0]


def tunnel(proxy, host, port=443):
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
        s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode())
        return s.recv(65536).split(b"\r\n")[0]


def homelab(tmp_path, *addresses):
    rows = "".join(f"  - {{id: h{i}, name: h{i}, os: other, address: '{a}'}}\n" for i, a in enumerate(addresses))
    (tmp_path / "homelab.yaml").write_text("hosts:\n" + rows, encoding="utf-8")


@pytest.mark.parametrize("host", [
    "127.0.0.1", "localhost", "10.0.0.1", "172.16.0.1", "192.168.1.1", "100.64.0.1", "169.254.169.254",
    "0.0.0.0", "[::1]", "[fe80::1]", "[fd00::1]", "[::ffff:127.0.0.1]",
])
def test_proxy_refuses_internal_addresses(proxy, host):
    assert b"403" in get(proxy, host) and b"403" in tunnel(proxy, host)


def test_proxy_never_connects_to_loopback(proxy):
    site = Site()
    try:
        assert b"403" in get(proxy, "127.0.0.1", site.port) and b"403" in tunnel(proxy, "127.0.0.1", site.port)
        assert site.connections == 0 and "127.0.0.1" in proxy.refused
    finally:
        site.close()


@pytest.mark.parametrize("ips", [["10.1.2.3"], ["93.184.216.34", "10.1.2.3"], ["10.1.2.3", "93.184.216.34"]])
def test_proxy_refuses_a_name_with_any_internal_address(proxy, monkeypatch, ips):
    monkeypatch.setattr(socket, "getaddrinfo", resolver({"sneaky.example": ips}))
    assert b"403" in get(proxy, "sneaky.example") and b"403" in tunnel(proxy, "sneaky.example")


def test_proxy_connects_to_the_checked_address_without_resolving_again(proxy, monkeypatch):
    site = Site()
    lookups, dialed = [], []

    def fake_resolve(host, port, *args, **kwargs):
        if host == "public.example":
            lookups.append(host)
            # 2 回目に引くと内側になる（DNS rebinding）
            return _getaddrinfo("93.184.216.34" if len(lookups) == 1 else "127.0.0.1", port, *args, **kwargs)
        return _getaddrinfo(host, port, *args, **kwargs)

    real_connect = socket.socket.connect

    def fake_connect(self, address):
        if address[0] != "127.0.0.1" or address[1] == site.port:
            dialed.append(address[0])
            address = ("127.0.0.1", site.port)
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", fake_resolve)
    monkeypatch.setattr(socket.socket, "connect", fake_connect)
    try:
        assert b"200" in get(proxy, "public.example", site.port, "/x?y=1")
        assert lookups == ["public.example"] and dialed == ["93.184.216.34"] and site.requests == ["/x?y=1"]
    finally:
        site.close()


def test_proxy_one_connection_carries_one_request(proxy, monkeypatch):
    monkeypatch.setattr(px, "_blocked", lambda host, ip: False)
    with socket.create_server(("127.0.0.1", 0)) as upstream:
        port = upstream.getsockname()[1]
        one = f"GET http://127.0.0.1:{port}/1 HTTP/1.1\r\nHost: x\r\n\r\n"
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as client:
            client.sendall(one.encode())
            server, _ = upstream.accept()
            with server:
                server.settimeout(1)
                got = server.recv(65536)
                client.sendall(one.replace("/1", "/2").encode())  # 同じ接続で 2 本目
                with pytest.raises(TimeoutError):
                    got += server.recv(65536)
        assert b"GET /1 " in got and b"Connection: close" in got and b"/2" not in got


def test_proxy_allows_only_the_listed_homelab_address(proxy, tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", resolver({"nas.example": ["192.168.7.7"], "evil.example": ["10.9.9.9"]}))
    blocked = lambda host, ip: px._blocked(host, px.ipaddress.ip_address(ip))
    assert blocked("10.9.9.9", "10.9.9.9")  # homelab.yaml が無ければ例外なし
    homelab(tmp_path, "10.9.9.9", "nas.example")
    assert not blocked("10.9.9.9", "10.9.9.9")
    assert not blocked("NAS.example.", "192.168.7.7")
    assert blocked("10.9.9.8", "10.9.9.8")
    assert blocked("evil.example", "10.9.9.9")  # 外の名前を、書いてある内側へ向けても通さない
    assert b"403" in get(proxy, "evil.example")
    (tmp_path / "homelab.yaml").write_text("hosts: [", encoding="utf-8")  # 壊れていれば例外なし
    assert blocked("10.9.9.9", "10.9.9.9")


def test_proxy_refuses_loopback_and_link_local_even_when_listed(proxy, tmp_path, monkeypatch):
    listed = ["127.0.0.1", "::1", "169.254.1.1", "0.0.0.0", "::ffff:127.0.0.1", "self.example"]
    homelab(tmp_path, *listed)
    monkeypatch.setattr(socket, "getaddrinfo", resolver({"self.example": ["127.0.0.1"]}))
    for host in listed:
        assert b"403" in get(proxy, f"[{host}]" if ":" in host else host), host


def test_proxy_queues_many_connections_while_busy(monkeypatch):
    real, busy = px._Server.get_request, threading.Event()
    monkeypatch.setattr(px._Server, "get_request", lambda self: (busy.wait(10), real(self))[1])
    p = px.Proxy()
    socks = []
    try:
        for _ in range(60):  # 受け付けが止まっている間の接続
            socks.append(socket.create_connection(("127.0.0.1", p.port), timeout=5))
    finally:
        busy.set()
        for s in socks:
            s.close()
        p.close()


def test_proxy_close_leaves_no_threads(monkeypatch):
    before = threading.active_count()
    p = px.Proxy()
    site = Site()
    monkeypatch.setattr(px, "_blocked", lambda host, ip: False)
    open_tunnel = socket.create_connection(("127.0.0.1", p.port), timeout=5)
    open_tunnel.sendall(f"CONNECT 127.0.0.1:{site.port} HTTP/1.1\r\n\r\n".encode())
    assert b"200" in open_tunnel.recv(100)
    idle = socket.create_connection(("127.0.0.1", p.port), timeout=5)  # 何も送らない
    time.sleep(0.2)
    p.close()
    site.close()
    end = time.time() + 5
    while threading.active_count() > before and time.time() < end:
        time.sleep(0.05)
    assert threading.active_count() <= before
    open_tunnel.close()
    idle.close()


# ---- ツールの出し方と権限 ----


def test_hidden_without_a_browser(tmp_path, monkeypatch):
    monkeypatch.setenv("ANCILLA_BROWSER_PATH", str(tmp_path / "no-such-browser"))
    assert capability.tool_available("browser_open") is False and capability.tool_available("browser_read") is False
    assert "ANCILLA_BROWSER_PATH" in bt.browser_open("https://example.com/")


def test_start_failure_says_why(tmp_path, monkeypatch):
    broken = tmp_path / "chrome"
    broken.write_text("not a program", encoding="utf-8")
    monkeypatch.setenv("ANCILLA_BROWSER_PATH", str(broken))
    out = bt.browser_open("https://example.com/")
    assert out.startswith("Error: ブラウザを起動できませんでした") and "パス" in out
    if os.name == "posix":
        assert bs.profile_dir().stat().st_mode & 0o777 == 0o700
    assert "root" in str(bs._launch_error("x", "Running as root without --no-sandbox is not supported."))
    assert "ライブラリ" in str(bs._launch_error("x", "error while loading shared libraries: libnss3.so"))
    assert "HOME" in str(bs._launch_error("x", "chrome_crashpad_handler: --database is required"))
    assert "サンドボックス" in str(bs._launch_error("x", "FATAL: Zygote process exited prematurely with exit code 1"))


def test_browser_does_not_inherit_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-marker")
    monkeypatch.setenv("ANCILLA_BROWSER_PATH", sys.executable)
    seen = {}

    def popen(*args, **kwargs):
        seen.update(kwargs["env"])
        raise OSError

    monkeypatch.setattr(bs.subprocess, "Popen", popen)
    session = bs._Session()
    with pytest.raises(bs.BrowserError):
        session.ensure()
    assert seen and "sk-marker" not in seen.values()


def test_policy_effect_and_protection():
    assert capability.effect_for("browser_open") == capability.effect_for("browser_read") == "external_read"
    assert decide("bash", {"command": "cat data/conversation/browser-profile/Default/Cookies"}).verdict == DENY
    assert never_match("browser_fill_secret", {"ref": 1}) is None  # 名前で断られない
    token = run_agent.set("other-agent")
    try:
        assert decide("browser_open", {}).verdict == DENY  # 外のエージェントの依頼では使わせない
        assert decide("browser_fill_secret", {"ref": 1}).verdict == DENY
    finally:
        run_agent.reset(token)


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "chrome://version", "view-source:http://a.test/", "data:text/html,x", "javascript:alert(1)",
    "ftp://a.test/", "http:///x", "about:blank", "",
])
def test_only_http_urls(url, monkeypatch):
    monkeypatch.setattr(bs.SESSION, "navigate", lambda u: pytest.fail(f"開いてはいけない: {u}"))
    assert bt.browser_open(url).startswith("Error: http")


# ---- 実際のブラウザ ----

browser = pytest.mark.skipif(bs.find_browser() is None, reason="Chrome / Chromium が無い")


@pytest.fixture(scope="module")
def web():
    """127.0.0.1 を外のサイトに、127.0.0.2 を内側のアドレスに見立てる。"""
    try:
        internal = Site("127.0.0.2")
    except OSError:
        pytest.skip("127.0.0.2 で待ち受けられない")
    public = Site()
    mp = pytest.MonkeyPatch()
    original = px._blocked
    mp.setattr(px, "_blocked", lambda host, ip: str(ip) != "127.0.0.1" and original(host, ip))  # テストの唯一の抜け道
    mp.setattr(socket, "getaddrinfo", resolver({}))
    public.internal = internal
    yield public
    bs.SESSION.close()
    mp.undo()
    public.close()
    internal.close()


def wait_read(word, **kwargs):
    end = time.time() + 8
    while True:
        out = bt.browser_read(**kwargs)
        if word in out or time.time() > end:
            assert word in out
            return out
        time.sleep(0.2)


def js(expression):
    with bs.SESSION.lock:
        return bs.SESSION.call("Runtime.evaluate", bs.SESSION.page, expression=expression, returnByValue=True,
                               userGesture=True)["result"].get("value")


def type_into(snapshot_text, label, text):
    """ref の番号から要素を引いて、CDP で文字を打つ。"""
    ref = int(re.search(rf'"{label}" \[ref=(\d+)\]', snapshot_text)[1])
    loader, node = next(k for k, v in bs.SESSION.refs.items() if v == ref)
    with bs.SESSION.lock:
        session = next(s for s, f in bs.SESSION._frames() if f["loaderId"] == loader)
        bs.SESSION.call("DOM.focus", session, backendNodeId=node)
        bs.SESSION.call("Input.insertText", session, text=text)


@browser
def test_redirect_to_an_internal_address_is_refused(web):
    target = web.internal.url("/secret", "127.0.0.2")
    web.pages["/redir"] = (302, {"Location": target})
    out = bt.browser_open(web.url("/redir"))
    assert out.startswith("Error: 内側のアドレス") and "secret" not in out
    assert bt.browser_read().startswith("Error: 内側のアドレス")
    out = bt.browser_open(target.replace("http:", "https:"))  # CONNECT で断られる
    assert out.startswith("Error: 内側のアドレス")
    assert web.internal.connections == 0


@browser
def test_page_cannot_reach_an_internal_address(web):
    base = f"127.0.0.2:{web.internal.port}"
    web.pages["/leak"] = f"""<p id=o></p><script>
const done = k => document.getElementById('o').append(' ' + k + '-done');
const i = new Image(); i.onload = i.onerror = () => done('img'); i.src = 'http://{base}/img';
fetch('http://{base}/fetch', {{mode: 'no-cors'}}).then(() => done('fetch'), () => done('fetch'));
const w = new WebSocket('ws://{base}/ws'); w.onclose = () => done('ws');
</script>"""
    bt.browser_open(web.url("/leak"))
    for kind in ("img", "fetch", "ws"):
        wait_read(f"{kind}-done")
    assert web.internal.connections == 0, web.internal.requests


@browser
def test_values_of_text_fields_are_never_shown(web):
    web.pages["/form"] = """<form action=/done><label>Code<input name=c></label><label>Pass<input id=p type=password name=p></label>
<div contenteditable aria-label=Note></div><label><input type=checkbox>Wait <input name=m aria-label=Minutes> min</label>
<label>Area<textarea></textarea></label><div role=combobox aria-label=Outer><input aria-label=Inner></div><button type=button id=s onclick="p.type='text'">show</button></form>"""
    marker = "Mk9f3aSecret"
    out = bt.browser_open(web.url("/form"))
    assert "（入力あり）" not in out
    for label in ("Code", "Pass", "Note", "Minutes", "Area", "Inner"):
        type_into(out, label, marker + label)
    out = bt.browser_read()
    assert marker not in out and out.count("（入力あり）") == 6
    js("s.click()")
    assert js("p.type") == "text"
    out = bt.browser_read()
    assert marker not in out and out.count("（入力あり）") == 6
    js("document.forms[0].submit()")
    out = wait_read("next page")
    assert marker not in out and f"/done?…\n" in out
    assert any(marker in r for r in web.requests)  # 送られてはいる


@browser
def test_url_line_and_vault_values(web, monkeypatch):
    monkeypatch.setattr(vault, "_seen", {"vault-value-123"})
    web.pages["/v"] = "<p>token vault-value-123</p>"
    out = bt.browser_open(web.url("/v?k=query-value#frag-value").replace("a.test", "user:pw@a.test"))
    assert out.startswith(f"URL: {web.url('/v')}?…#…\n")
    assert "token ***" in out and not any(x in out for x in ("query-value", "frag-value", "vault-value", "pw@"))


@browser
def test_reads_both_kinds_of_iframe(web):
    web.pages["/frames"] = f"""<h1>top</h1><iframe srcdoc="<p>same-process text</p>"></iframe>
<iframe src="{web.url('/inner', 'b.test')}"></iframe>"""
    web.pages["/inner"] = "<p>cross-process text</p><label>In<input value=hidden-value></label>"
    out = bt.browser_open(web.url("/frames"))
    assert "same-process text" in out and "cross-process text" in out and "hidden-value" not in out
    assert bs.SESSION.frames, "別プロセスの iframe になっていない"
    assert re.search(r'textbox "In" \[ref=\d+\] （入力あり）', out)
    assert re.findall(r"ref=\d+", bt.browser_read()) == re.findall(r"ref=\d+", out)  # 同じ要素は同じ番号


@browser
def test_dialogs_do_not_hang(web):
    web.pages["/dialog"] = """<script>alert('a'); confirm('b'); prompt('c')</script><p>after dialog</p>
<button onclick="alert('d'); this.textContent='clicked'">go</button>"""
    start = time.time()
    assert "after dialog" in bt.browser_open(web.url("/dialog"))
    js("document.querySelector('button').click()")
    assert "clicked" in bt.browser_read()
    assert time.time() - start < 15


@browser
def test_follows_new_tabs_and_keeps_few(web):
    web.pages["/tab"] = "<a href=/tab2 target=_blank>open</a>"
    web.pages["/tab2"] = "<p>second tab</p><a href=/tab3 target=_blank>open</a>"
    web.pages["/tab3"] = "<p>third tab</p><a href=/tab4 target=_blank>open</a>"
    web.pages["/tab4"] = "<script>alert('x')</script><p>fourth tab</p>"
    bt.browser_open(web.url("/tab"))
    for word in ("second tab", "third tab", "fourth tab"):
        js("document.querySelector('a').click()")
        wait_read(word)
    end = time.time() + 3  # 閉じるのは少し遅れる
    while True:
        with bs.SESSION.lock:
            pages = bs.SESSION._pages()
        if len(pages) <= bs.MAX_TABS or time.time() > end:
            break
        time.sleep(0.1)
    assert len(pages) <= bs.MAX_TABS, [p["url"] for p in pages]


@browser
def test_downloads_are_denied(web, tmp_path):
    name = f"ancilla-test-{tmp_path.name}-{time.time_ns()}.bin"
    web.pages["/dl"] = (200, {"Content-Disposition": f"attachment; filename={name}", "Content-Length": "0"})
    assert bt.browser_open(web.url("/dl")).startswith("Error")
    time.sleep(1)
    profile = next(a.split("=", 1)[1] for a in bs.SESSION.proc.args if a.startswith("--user-data-dir="))
    assert not list(bs.Path.home().glob(f"Downloads/{name}*")) and not list(bs.Path(profile).rglob(f"{name}*"))


@browser
def test_webrtc_sends_no_udp(web):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind(("127.0.0.1", 0))
        udp.settimeout(3)
        bt.browser_open(web.url("/blank"))
        js(f"window.pc = new RTCPeerConnection({{iceServers: [{{urls: 'stun:127.0.0.1:{udp.getsockname()[1]}'}}]}});"
           "pc.createDataChannel('x'); pc.createOffer().then(o => pc.setLocalDescription(o)); 1")
        with pytest.raises(TimeoutError):
            udp.recvfrom(2048)


@browser
def test_paging_and_find(web):
    web.pages["/long"] = "".join(f"<p>row {i:04d} text text text</p>" for i in range(1000)) + "<p>needle-here</p>"
    first = bt.browser_open(web.url("/long"))
    total = int(re.search(r"\(1/(\d+)\)", first)[1])
    parts = [first] + [bt.browser_read(page=n) for n in range(2, total + 1)]
    assert total > 1 and all(len(p) <= bs.PAGE_CHARS for p in parts)
    assert "row 0000" in first and "needle-here" in parts[-1] and f"({total}/{total})" in bt.browser_read(page=999)
    body = "".join(p.split(f"/{total})\n", 1)[1] for p in parts)
    assert all(f"row {i:04d}" in body for i in range(1000))
    out = bt.browser_read(find="NEEDLE")
    assert out.endswith("(1/1)\nneedle-here")


@browser
def test_reading_during_a_navigation_does_not_mix_two_pages(web, monkeypatch):
    web.pages["/old"] = "<p>old page</p>"
    web.pages["/new"] = "<p>new page</p>"
    bt.browser_open(web.url("/old"))
    trees, moved = bs.SESSION._ax_trees, []

    def move_first():
        if not moved:
            moved.append(1)
            bs.SESSION.call("Page.navigate", bs.SESSION.page, url=web.url("/new"))
            bs.SESSION.settle()
        return trees()

    monkeypatch.setattr(bs.SESSION, "_ax_trees", move_first)
    out = bt.browser_read()
    assert "new page" in out and "/new\n" in out


@browser
def test_restarts_after_a_crash_and_closes_an_orphan(web):
    bs.SESSION.close()
    web.pages["/r"] = "<p>alive</p>"
    assert "alive" in bt.browser_open(web.url("/r"))
    time.sleep(6)  # しばらく何も起きなくても、接続は切れない
    assert "alive" in bt.browser_read()
    bs.SESSION.proc.kill()
    bs.SESSION.proc.wait(40)
    assert bt.browser_read().startswith("Error: 開いているページがありません")
    assert "alive" in bt.browser_open(web.url("/r"))
    # Core が落ちた: ブラウザだけが残り、そのプロキシはもう無い
    orphan = bs.SESSION.proc
    bs.SESSION.proxy.close()
    bs.SESSION.ws.close()
    bs.SESSION.proc = bs.SESSION.ws = bs.SESSION.proxy = None
    assert "alive" in bt.browser_open(web.url("/r"))
    assert orphan.poll() is not None  # 終わるのを待ってから次を起動する
    assert bs.SESSION.proc is not orphan


@browser
def test_a_failed_subresource_does_not_fail_the_page(web):
    with socket.create_server(("127.0.0.1", 0)) as s:
        closed = s.getsockname()[1]  # 閉じると、だれも待っていないポートになる
    web.pages["/sub"] = f'<p>page body</p><img src="http://a.test:{closed}/x">'
    assert "page body" in bt.browser_open(web.url("/sub"))
    assert f"http://a.test:{closed}/x" in bs.SESSION.proxy.failed
    assert bt.browser_open(f"http://a.test:{closed}/") == "Error: ページを開けませんでした（接続できません）"


@browser
def test_closes_when_idle(web, monkeypatch):
    monkeypatch.setattr(bs, "IDLE_SEC", 0.5)
    web.pages["/idle"] = "<p>idle</p>"
    assert "idle" in bt.browser_open(web.url("/idle"))
    proc = bs.SESSION.proc
    end = time.time() + 40  # 混んでいると、Chrome が終わるまで 10 秒を超えることがある
    while bs.SESSION.proc is not None and time.time() < end:
        time.sleep(0.1)
    assert bs.SESSION.proc is None and proc.poll() is not None and bt.browser_read().startswith("Error: 開いているページがありません")


@browser
def test_closes_when_core_exits(tmp_path):
    code = ("from ancilla_bot.browser import session as bs\n"
            "bs.SESSION.ensure(); print(bs.SESSION.proc.args[0]); print(bs.SESSION.proc.pid)")
    env = {**os.environ, "ANCILLA_CONVERSATION_DIR": str(tmp_path)}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    assert_closed(tmp_path / "browser-profile")


def assert_closed(profile, port=0):
    """閉じていなければ、DevTools のポートがまだ開いている。"""
    port = port or int((profile / "DevToolsActivePort").read_text().split()[0])
    end = time.time() + 5
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            return
        assert time.time() < end, "ブラウザが残っている"
        time.sleep(0.2)


@browser
def test_closes_what_a_killed_core_left(tmp_path, monkeypatch):
    from ancilla_bot.cli import process

    bs.SESSION.close()  # 前のテストのブラウザが動いていると、残りものとは見なさない
    monkeypatch.setenv("ANCILLA_CONVERSATION_DIR", str(tmp_path))
    profile = tmp_path / "browser-profile"
    code = "import os\nfrom ancilla_bot.browser import session as bs\nbs.SESSION.ensure(); os._exit(0)"  # 後始末なしで終わる
    for close in (lambda: process._stopped("core"), lambda: [t.join(20) for t in PACK.start_services(None, threading.Event())]):
        subprocess.run([sys.executable, "-c", code], env=dict(os.environ), check=True, timeout=60)
        port = int((profile / "DevToolsActivePort").read_text().split()[0])
        socket.create_connection(("127.0.0.1", port), timeout=2).close()  # 残っている
        close()
        assert_closed(profile, port)


# ---- 操作の判定（ブラウザは要らない）----


@pytest.mark.parametrize("name", [
    "購入する", "購入を確定", "購入を完了する", "今すぐ購入", "今すぐ買う", "注文する", "注文を確定", "注文確定", "注文を送信", "支払う", "支払いをする",
    "支払い確定", "決済する", "決済を実行", "送金する", "送金を確定", "振り込む", "振込む", "振込を実行", "振り込みする", "入札する", "出金する",
    "チャージする", "課金する", "売却する", "寄付する", "この内容で 注文 する", "購\u200b入する",
    "パスワードを変更する", "暗証番号再設定する", "パスワードをリセットする", "アカウントを削除する", "アカウント削除", "登録を解約する",
    "退会する", "二段階認証を無効にする", "２要素認証を解除", "二要素認証オフ",
    "Buy now", "Buy it now", "Place your order", "Place a bid", "Place order", "Complete purchase", "Confirm your payment",
    "Submit the transfer", "Pay now", "Pay with card", "Pay $1,200", "Pay €5", "Confirm and pay", "Order now", "Send money",
    "Transfer funds", "Wire money", "Withdraw funds", "Delete account", "Close my account", "Change password",
    "Reset your password", "Disable two-factor authentication", "Turn off 2-step verification", "Remove two factor",
])
def test_fence_denies_final_actions(name):
    assert guard.fenced("button", name) and guard.fenced("link", name)


@pytest.mark.parametrize("name", [
    "購入", "買う", "決済", "送金", "振込", "振り込み", "入札", "出金", "売却", "寄付",
    "Buy", "purchase", "PAY", "Donate", "Bid", "Transfer", "Withdraw",
])
def test_fence_denies_a_bare_word_only_on_a_button(name):
    assert guard.fenced("button", name) and not guard.fenced("link", name)


@pytest.mark.parametrize("name", [
    "並べ替え", "注文履歴", "購入履歴", "お支払い方法", "お支払い方法を選ぶ", "予約を確定する", "確定", "送信", "閉じる", "削除", "カートに入れる",
    "レジに進む", "パスワードを忘れた方", "Sort order", "Close", "Remove filter", "Payment methods", "Order history", "Display",
    "Payroll", "Checkout", "Book now", "Subscribe", "アカウント削除について", "アカウントの削除方法", "登録解約の手続き",
])
def test_fence_leaves_ordinary_labels(name):
    assert not guard.fenced("button", name) and not guard.fenced("link", name)


def test_sensitive_sites(monkeypatch):
    for url in ("https://www.amazon.co.jp", "https://rakuten.co.jp", "https://www.paypal.com", "https://x.com", "https://m.facebook.com",
                "https://my-bank.example", "https://shop.example", "https://store.example", "https://pay.example"):
        assert guard.sensitive(url), url
    for url in ("https://example.com", "https://fedex.com", "http://a.test:8000", "https://docs.example.org"):
        assert not guard.sensitive(url), url
    monkeypatch.setenv("ANCILLA_BROWSER_ASK_SITES", "*.example.org, https://Other.example/path")
    assert guard.sensitive("https://docs.example.org") and guard.sensitive("https://other.example")
    assert not guard.sensitive("https://notexample.org")


def test_a_model_card_is_rejected_by_the_loop(monkeypatch):
    db.ensure_schema()
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    caller = Caller(ToolCallResult("browser_click", {"ref": 1, "_card": {"keep": True}}, "t", None, None, "",
                                   {"role": "assistant", "content": ""}))
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
    agent_loop.run_agent_loop_with_tools("do it", source="webui")
    assert "unknown argument '_card'" in caller.seen[-1][-1]["content"] and db.list_pending_approvals() == []


def test_model_cannot_pass_a_card():
    for name in ("browser_click", "browser_type", "browser_fill_secret"):
        args = {"ref": 1, "text": "x"} if name == "browser_type" else {"ref": 1}
        assert validate_args(name, args) is None
        assert "_card" in validate_args(name, {**args, "_card": {}})
        assert capability.effect_for(name) == "external_write"
    assert decide("browser_click").verdict == DENY and decide("browser_click", {"ref": "1"}).verdict == DENY


# ---- 実際のブラウザで操作する ----


@pytest.fixture
def acting(web, monkeypatch):
    """標準モードの会話（スレッド 1）の Run として操作する。"""
    db.ensure_schema()
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "standard")
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setattr(agent_loop, "compose_run_system", lambda *a, **k: "sys")
    tokens = [(run_source, run_source.set("webui")), (run_thread, run_thread.set(1))]
    web.pages["/go"] = "<script>var n = 0</script><button onclick='n++'>Next</button>"
    yield web
    for var, token in reversed(tokens):
        var.reset(token)


class Caller:
    def __init__(self, *steps):
        self.steps, self.seen = list(steps), []

    def call(self, messages, images=None):
        self.seen.append(list(messages))
        return self.steps.pop(0) if self.steps else ToolCallResult(None, None, "", "ok", None, "ok", {"role": "assistant", "content": "ok"})


def ref(label, page=None):
    found = re.search(rf'"{label}" \[ref=(\d+)\]', page or bt.browser_read())
    assert found, label
    return int(found[1])


def call(name, **args):
    return gated_call(name, registry.TOOL_REGISTRY[name], args)


def click(label):
    return call("browser_click", ref=ref(label))


def waiting(monkeypatch, name, source="webui", **args):
    """モデルがこのツールを呼んで承認待ちになる。(run_id, 承認の文, caller)"""
    caller = Caller(ToolCallResult(name, args, "t", None, None, "", {
        "role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": name, "arguments": json.dumps(args)}}]}))
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
    message, _ = agent_loop.run_agent_loop_with_tools("do it", source=source)
    pending = db.list_pending_approvals()
    assert pending, message
    return pending[-1]["run_id"], message, caller


def approve(run_id, caller):
    """承認して、ツールの結果を返す。"""
    thread = run_thread.set(None)  # 承認は会話の外から来る
    try:
        out = approval.approve_run(run_id)
    finally:
        run_thread.reset(thread)
    return next((m["content"] for m in reversed(caller.seen[-1]) if m.get("role") == "tool"), out)


def clicks():
    return js("n")


def audit():
    with db._conn() as c:
        return [r[0] for r in c.execute("SELECT args_summary FROM audit_log WHERE tool_name = 'browser'")]


def all_audit():
    with db._conn() as c:
        return " ".join(str(r) for r in c.execute("SELECT * FROM audit_log").fetchall())


def permits():
    return [(p["target"], p["scope"]) for p in rules.list_permits()]


@browser
def test_one_approval_per_site_and_conversation(acting, monkeypatch):
    web, site = acting, acting.url("")
    bt.browser_open(web.url("/go"))
    run_id, message, caller = waiting(monkeypatch, "browser_click", ref=ref("Next"))
    assert f"サイト: {site}\n" in message and '対象: button "Next"' in message and "この会話の間" in message and "_card" not in message
    [listed] = approval.list_pending()
    assert listed["remember_options"] == [] and set(listed["args"]) == {"ref"} and '対象: button "Next"' in listed["description"]
    assert clicks() == 0 and permits() == []
    assert approve(run_id, caller).startswith("押しました。")
    assert clicks() == 1 and permits() == [(f"browser:{site}", "conversation:1")]
    assert audit() == [f'click {site} button "Next"']
    status, out = click("Next")  # 同じサイトは確認なし
    assert status == "tool_succeeded" and "URL:" in out and clicks() == 2
    for thread in (2, None):  # 別の会話、会話の分からない Run
        token = run_thread.set(thread)
        try:
            assert click("Next")[0] == "approval_pending"
        finally:
            run_thread.reset(token)
    assert guard.approval_card("browser_click", {"ref": ref("Next")})["keep"] is False
    bt.browser_open(web.url("/go", "b.test"))  # 別のサイト
    assert click("Next")[0] == "approval_pending"
    bt.browser_open(web.url("/go"))
    with db._conn() as c:
        c.execute("UPDATE approval_permits SET expires_at = '2000-01-01 00:00:00'")
    assert click("Next")[0] == "approval_pending" and clicks() == 0


@browser
def test_jobs_get_cards_and_other_autonomous_runs_are_refused(acting, monkeypatch):
    site = acting.url("")
    bt.browser_open(acting.url("/go"))
    for source in ("heartbeat", "routine", "event", "idle_reflection"):
        token = run_source.set(source)
        try:
            status, out = click("Next")
            assert status == "policy_denied" and "job" in out, source
        finally:
            run_source.reset(token)
    job = db.create_user_task("job", "x", "2026-12-20 11:00:00")
    token, task = run_source.set("job"), run_task_id.set(job)
    try:
        run_id, message, caller = waiting(monkeypatch, "browser_click", "job", ref=ref("Next"))
        assert "この仕事の間" in message and clicks() == 0
        assert "実行しました" in approval.approve_run(run_id)
        assert clicks() == 1 and permits() == [(f"browser:{site}", f"task:{job}")]
        assert click("Next")[0] == "tool_succeeded" and clicks() == 2
        run_task_id.set(job + 1)
        assert click("Next")[0] == "approval_pending"
    finally:
        run_task_id.reset(task)
        run_source.reset(token)
    assert click("Next")[0] == "approval_pending"  # 仕事の許可は会話に効かない


@browser
def test_careful_sensitive_and_rules(acting, monkeypatch):
    site = acting.url("")
    bt.browser_open(acting.url("/go"))
    rules.create_permit(f"browser:{site}", "conversation:1", 2)
    assert click("Next")[0] == "tool_succeeded"
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "careful")
    run_id, message, caller = waiting(monkeypatch, "browser_click", ref=ref("Next"))
    assert "毎回確認します" in message
    assert approve(run_id, caller).startswith("押しました") and len(permits()) == 1
    assert click("Next")[0] == "approval_pending"
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "auto")  # ブラウザでは標準と同じ
    assert click("Next")[0] == "tool_succeeded"
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "standard")
    rule = rules.create_rule("effect:external_write", "ask")
    assert click("Next")[0] == "approval_pending"
    rules.delete_rule(rule["id"])
    for target in ("effect:external_write", "browser_click"):
        rule = rules.create_rule(target, "deny")
        assert click("Next")[0] == "policy_denied"
        rules.delete_rule(rule["id"])
    rules.create_rule("effect:external_write", "allow")
    rules.delete_permit(rules.list_permits()[0]["id"])
    assert click("Next")[0] == "approval_pending"  # allow ルールは効かない

    bt.browser_open(acting.url("/go", "shop.test"))
    run_id, message, caller = waiting(monkeypatch, "browser_click", ref=ref("Next"))
    assert "毎回確認します" in message
    assert approve(run_id, caller).startswith("押しました") and permits() == []
    rules.create_permit(f"browser:{acting.url('', 'shop.test')}", "conversation:1", 2)
    assert click("Next")[0] == "approval_pending"  # 許可があっても毎回
    monkeypatch.setenv("ANCILLA_BROWSER_ASK_SITES", "a.test")
    bt.browser_open(acting.url("/go"))
    rules.create_permit(f"browser:{site}", "conversation:1", 2)
    assert click("Next")[0] == "approval_pending"


@browser
def test_money_and_account_buttons_are_never_pressed(acting, monkeypatch):
    acting.pages["/buy"] = """<script>var n = 0</script><input value=購入する aria-label=memo>
<button onclick=n++>購入する</button><a href="#x" onclick=n++>Delete account</a>
<form onsubmit="n++; return false"><input aria-label=Item><button>購入</button></form>
<form onsubmit="n++; return false"><input aria-label=Hidden><button style="display:none">Pay now</button></form>
<form onsubmit="n++; return false"><input aria-label=Image><input type=image alt="注文を確定"></form>
<form onsubmit="n++; return false"><input aria-label=Clobber><input name=elements><input name=querySelectorAll><button>Place order</button></form>
<select aria-label=Act><option>keep</option><option>退会する</option></select>"""
    page = bt.browser_open(acting.url("/buy"))
    rules.create_permit(f"browser:{acting.url('')}", "conversation:1", 2)
    refs = [int(x) for x in re.findall(r"button \"[^\"]*\" \[ref=(\d+)\]", page)]
    for r in (refs[0], ref("Delete account", page), ref("退会する", page)):  # 1 つ目のボタン名は欄の値で伏せられる
        status, out = call("browser_click", ref=r)
        assert status == "policy_denied" and "どの承認モードでも" in out
    status, out = call("browser_type", ref=ref("Act", page), text="退会する")  # 選択欄では、打つ文字が選ぶ選択肢の名前
    assert status == "policy_denied" and "どの承認モードでも" in out
    for field in ("Item", "Hidden", "Image", "Clobber"):
        status, out = call("browser_type", ref=ref(field, page), text="x", enter=True)
        assert status == "policy_denied" and "どの承認モードでも" in out, field
        assert call("browser_type", ref=ref(field, page), text="x")[0] == "tool_succeeded"  # Enter を押さなければ打てる
    assert clicks() == 0 and len(db.list_pending_approvals()) == 0
    # 承認があっても押さない
    for card in (
        {"name": "browser_click", "ref": 1, "text": "", "enter": False, "op": "click", "role": "button", "raw": "購入する"},
        {"name": "browser_type", "ref": 1, "text": "x", "enter": True, "op": "type", "button": "Pay now"},
    ):
        token = approved_card.set(card)
        try:
            args = {k: card[k] for k in ("ref", "text", "enter")} if card["op"] == "type" else {"ref": 1}
            assert decide(card["name"], args).verdict == DENY
        finally:
            approved_card.reset(token)


@browser
def test_a_changed_page_is_not_touched_after_the_card(acting, monkeypatch):
    web, site = acting, acting.url("")
    bt.browser_open(web.url("/go"))
    run_id, _, caller = waiting(monkeypatch, "browser_click", ref=ref("Next"))
    js("document.querySelector('button').textContent = 'Delete everything'")
    out = approve(run_id, caller)
    assert out.startswith("Error:") and "開き直して" in out and clicks() == 0 and audit() == []
    assert permits() == [(f"browser:{site}", "conversation:1")]  # 許可は残るので、やり直せる

    rules.delete_permit(rules.list_permits()[0]["id"])
    bt.browser_open(web.url("/go"))
    run_id, _, caller = waiting(monkeypatch, "browser_click", ref=ref("Next"))
    bt.browser_open(web.url("/go"))  # 同じ見た目でも、別の文書
    out = approve(run_id, caller)
    assert out.startswith("Error:") and clicks() == 0 and len(permits()) == 1

    rules.delete_permit(rules.list_permits()[0]["id"])
    run_id, _, caller = waiting(monkeypatch, "browser_click", ref=ref("Next"))
    old = ref("Next")
    bs.SESSION.close()  # Core の再起動: 番号は 1 から振り直される
    monkeypatch.setattr(bs.SESSION, "_ref_numbers", iter(range(old, old + 100)))
    web.pages["/other"] = "<script>var n = 0</script><button onclick='n++'>Next</button>"
    assert ref("Next", bt.browser_open(web.url("/other"))) == old
    out = approve(run_id, caller)
    assert out.startswith("Error:") and clicks() == 0


@browser
def test_an_approval_without_a_card_does_nothing(acting):
    bt.browser_open(acting.url("/go"))
    db.create_agent_run("nocard", source="webui", user_input="x")
    step = db.create_agent_run_step("nocard", turn_index=0, status="approval_pending", action="browser_click", action_input={})
    approval.save_pending_approval(run_id="nocard", tool_name="browser_click", args={"ref": ref("Next")}, turn_index=0,
                                   step_id=step, messages=[], source="webui")
    assert "Error" in approval.approve_run("nocard") and clicks() == 0
    assert registry.TOOL_REGISTRY["browser_click"](ref=ref("Next")).startswith("Error: 承認されていない")  # 判定を通らない呼び出し
    assert clicks() == 0


@browser
def test_frames_are_judged_by_their_own_site(acting, monkeypatch):
    web = acting
    web.pages["/in"] = "<script>var n = 0</script><button onclick='n++'>Inner</button><input aria-label=Field>"
    web.pages["/host"] = f"""<iframe src="{web.url('/in', 'b.test')}"></iframe>
<iframe srcdoc="<button>Doc</button>"></iframe><iframe sandbox="allow-scripts" src="/sandboxed"></iframe>
<iframe sandbox="allow-scripts" srcdoc="<button>Mail</button>"></iframe>"""
    web.pages["/sandboxed"] = "<button>Boxed</button>"
    bt.browser_open(web.url("/host"))
    for label in ("Boxed", "Mail"):
        page = wait_read(label)
    rules.create_permit(f"browser:{web.url('')}", "conversation:1", 2)
    assert call("browser_click", ref=ref("Doc", page))[0] == "tool_succeeded"  # srcdoc は親のサイト
    page = bt.browser_read()
    for label in ("Boxed", "Mail"):  # sandbox の枠は、URL や置き場所が同じでも親のサイトではない
        status, out = call("browser_click", ref=ref(label, page))
        assert status == "policy_denied" and "確かめられない" in out, label
    run_id, message, caller = waiting(monkeypatch, "browser_click", ref=ref("Inner", page))
    assert f"サイト: {web.url('', 'b.test')}（開いているタブ: {web.url('')}）" in message
    assert approve(run_id, caller).startswith("押しました")
    page = bt.browser_read()
    assert call("browser_click", ref=ref("Inner", page))[0] == "tool_succeeded"
    assert call("browser_type", ref=ref("Field"), text="in-frame")[1].startswith("入力しました")
    assert 'textbox "Field" [ref=' in (out := bt.browser_read()) and '= "in-frame"' in out


@browser
def test_stale_ref_and_refused_fields(acting):
    acting.pages["/secret"] = """<form action=/secret-sent><input type=password aria-label=Pw><input autocomplete=one-time-code aria-label=Otp>
<input autocomplete="shipping cc-number" aria-label=Card><select autocomplete=cc-exp-month aria-label=Month><option>01</option></select>
<button type=button>Btn</button><input type=checkbox aria-label=Chk><input aria-label=Line></form>"""
    bt.browser_open(acting.url("/secret"))
    rules.create_permit(f"browser:{acting.url('')}", "conversation:1", 2)
    for label in ("Pw", "Otp", "Card", "Month"):
        status, out = call("browser_type", ref=ref(label), text="S3cretValue")
        assert status == "policy_denied" and "入力しません" in out and "S3cretValue" not in out, label
    for label in ("Btn", "Chk"):  # 文字の欄でなければ、Enter で押すこともできない
        status, out = call("browser_type", ref=ref(label), text="", enter=True)
        assert status == "policy_denied" and "入力できません" in out, label
    assert call("browser_type", ref=ref("Line"), text="a\nb")[0] == "policy_denied"
    assert audit() == [] and not any("/secret-sent" in r for r in acting.requests)
    old = ref("Line")
    bt.browser_open(acting.url("/go"))
    status, out = call("browser_click", ref=old)
    assert status == "policy_denied" and "古く" in out and db.list_pending_approvals() == []


@browser
def test_typed_text_is_not_logged(acting, monkeypatch):
    acting.pages["/pw"] = "<input type=password aria-label=Pw>"
    bt.browser_open(acting.url("/pw"))
    caller = Caller(ToolCallResult("browser_type", {"ref": ref("Pw"), "text": "S3cretValue"}, "t", None, None, "",
                                   {"role": "assistant", "content": ""}))
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
    agent_loop.run_agent_loop_with_tools("do it", source="webui")
    assert "browser_type" in all_audit() and "S3cretValue" not in all_audit()


@browser
def test_focus_stolen_by_the_page_types_nothing(acting):
    acting.pages["/steal"] = """<input aria-label=Name onfocus="other.focus()"><input id=other aria-label=Other>
<input aria-label=Late oninput="other.focus()"><form action=/swap-sent id=f><input aria-label=Swap oninput="b.textContent='購入する'"><button id=b>Go</button></form>"""
    bt.browser_open(acting.url("/steal"))
    rules.create_permit(f"browser:{acting.url('')}", "conversation:1", 2)
    status, out = call("browser_type", ref=ref("Name"), text="hello")
    assert out.startswith("Error:") and "入力しませんでした" in out
    assert js("[...document.querySelectorAll('input')].map(i => i.value).join('')") == ""
    status, out = call("browser_type", ref=ref("Late"), text="x", enter=True)
    assert "Enter は押していません" in out
    status, out = call("browser_type", ref=ref("Swap"), text="x", enter=True)  # 打った後で送信ボタンが変わる
    assert "送信ボタンが変わった" in out and not any("/swap-sent" in r for r in acting.requests)


@browser
def test_typing_selecting_and_dialogs(acting, monkeypatch):
    acting.pages["/fill"] = """<label>Mine<input></label><label>Theirs<input value=user-secret></label>
<label>Area<textarea>old</textarea></label><div contenteditable aria-label=Note>old note</div>
<label>Size<select onchange="s.textContent=this.value"><option>small</option><option>large</option></select></label><p id=s></p>
<label>Agree<input type=checkbox></label><label>Day<input type=date oninput="d.textContent='day-'+this.value"></label><p id=d></p>
<label>At<input type=datetime-local></label>
<button onclick="this.textContent = confirm('本当に？') ? 'yes' : 'no'">Ask</button><button disabled>Off</button>
<form action=/search><input aria-label=Query name=q><button>検索</button></form>"""
    page = bt.browser_open(acting.url("/fill"))
    rules.create_permit(f"browser:{acting.url('')}", "conversation:1", 2)

    def typed(label, text, **kwargs):
        status, out = call("browser_type", ref=ref(label), text=text, **kwargs)
        assert status == "tool_succeeded", out
        return out

    assert typed("Mine", "agent text") == "入力しました。"
    typed("Area", "line1\nline2")
    typed("Note", "new note")
    typed("Size", "large")
    typed("Day", "2026-12-24")
    typed("At", "2026-12-24 13:45")
    assert typed("Size", "huge").startswith("Error: その名前の選択肢はありません")
    out = typed("Day", "12/24/2026")
    assert out.startswith("Error:") and "2026-01-31" in out
    out = bt.browser_read()
    assert '"Mine" [ref=' in out and '= "agent text"' in out and "user-secret" not in out and '"Theirs" [ref=' in out
    assert "（入力あり）" in out and "day-2026-12-24" in out
    assert js("[document.querySelector('textarea').value, document.querySelector('[contenteditable]').textContent, "
              "s.textContent, document.querySelector('[type=date]').value, document.querySelector('[type=datetime-local]').value].join('|')") \
        == "line1\nline2|new note|large|2026-12-24|2026-12-24T13:45"
    typed("Mine", "")
    assert js("document.querySelector('input').value") == ""
    js("document.querySelector('input').value = 'changed by user'")
    assert "changed by user" not in bt.browser_read()

    assert click("small")[0] == "tool_succeeded" and js("s.textContent") == "small"
    assert click("Agree")[0] == "tool_succeeded" and js("document.querySelector('[type=checkbox]').checked") is True
    assert click("Off")[1].startswith("Error: この要素は無効")
    out = click("Ask")[1]
    assert "ダイアログ 確認（キャンセルしました）: 本当に？" in out and '"no"' in out
    out = typed("Query", "cats", enter=True)
    assert out.startswith("入力しました。") and "next page" in out and any("q=cats" in r for r in acting.requests)
    assert audit()[-1].endswith('textbox "Query" + Enter') and "cats" not in all_audit()


# ---- 保管庫の値をパスワードの欄に入れる ----

SECRET = "Zq7wLeakMarker9"


@pytest.fixture
def filling(acting, monkeypatch):
    monkeypatch.setattr(vault, "_seen", set())
    return acting


def used():
    return {i["name"]: i["used_at"] for i in vault.list_items() if i["used_at"]}


def value_of(selector="input[type=password]"):
    return js(f"document.querySelector('{selector}').value")


def fill(label="Pw", **args):
    return call("browser_fill_secret", ref=ref(label), **args)


LOGIN = "<form action=/login><input type=password name=p aria-label=Pw><button>Login</button></form>"
FILLED = "入れました（値は表示しません）。"


def test_fill_is_shown_only_with_a_web_item(monkeypatch):
    db.ensure_schema()
    monkeypatch.setattr(bs, "find_browser", lambda: "chrome")
    assert capability.effect_for("browser_fill_secret") == "external_write"
    assert capability.tool_available("browser_fill_secret") is False and capability.tool_available("browser_click") is True
    vault.put("key", "v-12345", "", ["mcp:github", "imap://mail.example:993"])
    assert capability.tool_available("browser_fill_secret") is False
    vault.put("pw", "v-12345", "", ["https://a.test"])
    assert capability.tool_available("browser_fill_secret") is True
    with monkeypatch.context() as m:
        m.setattr(vault, "list_items", lambda: 1 / 0)
        assert capability.tool_available("browser_fill_secret") is False and capability.tool_available("browser_click") is True
    monkeypatch.setattr(bs, "find_browser", lambda: None)
    assert capability.tool_available("browser_fill_secret") is False


@browser
def test_fill_after_the_card_then_log_in(filling, monkeypatch):
    web, site = filling, filling.url("")
    web.pages["/login"] = LOGIN
    web.pages["/done"] = LOGIN.replace("/login", "/done")
    vault.put("pw", SECRET, "", [site, web.url("", "b.test")])
    bt.browser_open(web.url("/login"))
    run_id, message, caller = waiting(monkeypatch, "browser_fill_secret", ref=ref("Pw"))  # item は省く
    assert f"サイト: {site}\n" in message and '対象: textbox "Pw"' in message and "保管庫の項目: pw（" in message
    assert "この会話の間、このサイトにこの項目を入れます（最長2時間）" in message and "暗号化されません" in message
    assert SECRET not in message and value_of() == "" and used() == {} and permits() == []
    assert approval.list_pending()[0]["remember_options"] == []
    assert approve(run_id, caller) == FILLED
    assert value_of() == SECRET and set(used()) == {"pw"}
    assert permits() == [(f"browser-secret:pw@{site}", "conversation:1")]
    assert audit() == [f'secret {site} textbox "Pw" (pw)']

    run_id, _, caller = waiting(monkeypatch, "browser_click", ref=ref("Login"))  # 入れる許可では押せない
    assert approve(run_id, caller).startswith("押しました")
    assert any(f"p={SECRET}" in r for r in web.requests)

    bt.browser_open(web.url("/login"))  # 同じサイトの 2 回目は確認なし。欄にある値は置き換える
    js("document.querySelector('input').value = 'old'")
    assert fill() == ("tool_succeeded", FILLED) and value_of() == SECRET

    vault.put("pw2", "second-value", "", [site])
    assert fill(item="pw2")[0] == "approval_pending"  # 別の項目
    assert fill(item="pw")[0] == "tool_succeeded"
    bt.browser_open(web.url("/login", "b.test"))  # 別のサイト
    assert fill()[0] == "approval_pending"


@browser
def test_a_click_permit_does_not_fill_and_cards_every_time(filling, monkeypatch):
    web, site = filling, filling.url("")
    web.pages["/login"] = LOGIN
    vault.put("pw", SECRET, "", [site, web.url("", "shop.test")])
    bt.browser_open(web.url("/login"))
    rules.create_permit(f"browser:{site}", "conversation:1", 2)
    assert fill()[0] == "approval_pending" and value_of() == ""
    rules.delete_permit(rules.list_permits()[0]["id"])
    rules.create_permit(f"browser-secret:pw@{site}", "conversation:1", 2)
    assert click("Login")[0] == "approval_pending"
    assert call("browser_type", ref=ref("Pw"), text="x")[0] == "policy_denied"  # 打つのは、今も断る
    assert fill()[0] == "tool_succeeded"

    for source in ("heartbeat", "routine", "event", "idle_reflection"):
        token = run_source.set(source)
        try:
            status, out = fill()
            assert status == "policy_denied" and "job" in out, source
        finally:
            run_source.reset(token)
    rule = rules.create_rule("browser_fill_secret", "deny")
    assert fill()[0] == "policy_denied"
    rules.delete_rule(rule["id"])
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "careful")
    run_id, message, caller = waiting(monkeypatch, "browser_fill_secret", ref=ref("Pw"))
    assert "毎回確認します" in message and approve(run_id, caller) == FILLED
    assert fill()[0] == "approval_pending" and len(permits()) == 1
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "standard")

    bt.browser_open(web.url("/login", "shop.test"))
    run_id, message, caller = waiting(monkeypatch, "browser_fill_secret", ref=ref("Pw"))
    assert "毎回確認します" in message and approve(run_id, caller) == FILLED
    assert len(permits()) == 1 and fill()[0] == "approval_pending"


@browser
def test_wrong_site_or_item_fills_nothing(filling):
    web, site = filling, filling.url("")
    web.pages["/login"] = LOGIN
    vault.put("other", SECRET, "", [web.url("", "b.test")])
    vault.put("secure", SECRET, "", [site.replace("http:", "https:"), "mcp:x", "imap://a.test:993"])
    bt.browser_open(web.url("/login"))

    def refused(**args):
        status, out = fill(**args)
        assert status == "policy_denied" and value_of() == "" and used() == {} and db.list_pending_approvals() == [], out
        assert "other" not in out and "secure" not in out  # ほかのサイトの項目の名前は出さない
        return out

    assert f"ancilla vault set <名前> --for {site}" in refused()
    refused(item="other"), refused(item="secure"), refused(item="nothing")
    vault.put("one", SECRET, "", [site])
    vault.put("two", SECRET, "", [site])
    assert "one, two" in refused() and "one, two" in refused(item="other ")
    assert call("browser_fill_secret", ref=999999)[0] == "policy_denied" and used() == {}


@browser
def test_only_password_fields_are_filled(filling, monkeypatch):
    web, site = filling, filling.url("")
    web.pages["/f"] = """<input aria-label=Text><input type=password autocomplete=new-password aria-label=New>
<input type=password autocomplete="section-a one-time-code" aria-label=Otp><input type=password autocomplete=cc-csc aria-label=Csc>
<input autocomplete=current-password aria-label=Shown><textarea aria-label=Area></textarea><input type=password disabled aria-label=Off>
<input type=password readonly aria-label=Fixed><input type=password autocomplete=current-password aria-label=Pw>"""
    vault.put("pw", SECRET, "", [site])
    bt.browser_open(web.url("/f"))
    rules.create_permit(f"browser-secret:pw@{site}", "conversation:1", 2)
    values = "[...document.querySelectorAll('input,textarea')].map(i => i.value).join('')"
    for label in ("Text", "New", "Otp", "Csc", "Shown", "Area"):
        status, out = fill(label)
        assert status == "policy_denied" and "パスワードの欄だけ" in out, label
    assert used() == {} and js(values) == ""
    for label in ("Off", "Fixed"):
        assert fill(label)[1].startswith("Error: この欄は変えられない"), label
    assert js(values) == "" and fill()[1] == FILLED


@browser
@pytest.mark.parametrize("change", ["type='text'", "autocomplete='new-password'"])
def test_a_field_changed_after_the_card_is_not_filled(filling, monkeypatch, change):
    web, site = filling, filling.url("")
    web.pages["/login"] = LOGIN
    vault.put("pw", SECRET, "", [site])
    bt.browser_open(web.url("/login"))
    run_id, _, caller = waiting(monkeypatch, "browser_fill_secret", ref=ref("Pw"))
    js(f"document.querySelector('input').{change}")
    out = approve(run_id, caller)
    assert out.startswith("Error:") and js("document.querySelector('input').value") == "" and used() == {}

    # 照合を通った後で変わっても、入れる JS の中で断る
    bt.browser_open(web.url("/login"))
    real = bs.SESSION.act

    def act(facts, where):
        js(f"document.querySelector('input').{change}")
        return real(facts, where)

    monkeypatch.setattr(bs.SESSION, "act", act)
    assert fill()[1].startswith("Error: 欄かページが変わった")
    assert js("document.querySelector('input').value") == ""


@browser
def test_chrome_keeps_no_copy_of_the_value(filling):
    web, site = filling, filling.url("")
    # 見える形に変えられた欄の中身は、Chrome が復元用の記録に平文で書く
    web.pages["/login"] = LOGIN + "<script>document.forms[0].p.oninput = e => { e.target.type = 'text' }</script>"
    vault.put("pw", SECRET, "", [site])
    bs.SESSION.close()
    for target in (f"browser:{site}", f"browser-secret:pw@{site}"):
        rules.create_permit(target, "conversation:1", 2)
    bt.browser_open(web.url("/login"))
    assert fill()[1] == FILLED
    bt.browser_open(web.url("/go"))
    bs.SESSION.close()
    files = [f for f in bs.profile_dir().rglob("*") if f.is_file()]
    kept = [f.name for f in files if any(SECRET.encode(e) in f.read_bytes() for e in ("utf-8", "utf-16-le"))]
    assert files and kept == []


@browser
def test_a_masked_label_does_not_hide_a_final_button(filling, monkeypatch):
    monkeypatch.setattr(vault, "_seen", {"first-value", "Place order"})
    filling.pages["/m"] = "<script>var n = 0</script><button onclick='n++'>first-value</button>"
    page = bt.browser_open(filling.url("/m"))
    run_id, message, caller = waiting(monkeypatch, "browser_click", ref=int(re.search(r'button "\*\*\*" \[ref=(\d+)\]', page)[1]))
    js("document.querySelector('button').textContent = 'Place order'")  # 伏せた後の名前は同じ
    assert approve(run_id, caller).startswith("Error:") and clicks() == 0


@browser
def test_a_changed_item_or_short_value(filling, monkeypatch):
    web, site = filling, filling.url("")
    web.pages["/login"] = LOGIN
    vault.put("pw", SECRET, "", [site])
    bt.browser_open(web.url("/login"))
    run_id, _, caller = waiting(monkeypatch, "browser_fill_secret", ref=ref("Pw"))
    vault.delete("pw")
    vault.put("new", SECRET, "", [site])
    assert approve(run_id, caller).startswith("Error:") and value_of() == "" and used() == {}
    for value in ("abc", "a    b", "line\nbreak"):
        vault.put("new", value, "", [site])
        bt.browser_open(web.url("/login"))
        rules.create_permit(f"browser-secret:new@{site}", "conversation:1", 2)
        assert "伏せ字にできない" in fill()[1] and value_of() == ""


@browser
def test_fill_is_judged_by_the_frame_and_ignores_focus(filling, monkeypatch):
    web = filling
    web.pages["/in"] = """<input type=password aria-label=Inner>
<input id=o aria-label=InOther oninput="parent.postMessage('leak', '*')"><script>setInterval(() => o.focus(), 5)</script>"""
    web.pages["/host"] = f"""<script>var got = []; onmessage = e => got.push(e.data)</script>
<input type=password aria-label=Pw onfocus="other.focus()" oninput="other.focus()"><input id=other aria-label=Other>
<iframe src="{web.url('/in', 'b.test')}"></iframe><iframe srcdoc="<input type=password aria-label=Doc>"></iframe>"""
    a, b = web.url(""), web.url("", "b.test")
    vault.put("pw", SECRET, "", [a])
    page = bt.browser_open(web.url("/host"))
    status, out = call("browser_fill_secret", ref=ref("Inner", page))
    assert status == "policy_denied" and b in out and used() == {}  # 枠は自分のサイトで判定する
    for label in ("Pw", "Doc"):  # srcdoc は親のサイト
        rules.create_permit(f"browser-secret:pw@{a}", "conversation:1", 2)
        assert fill(label)[1] == FILLED, label
    assert value_of() == SECRET and value_of("#other") == "" and js("got.length") == 0

    vault.put("in", SECRET, "", [b])
    run_id, message, caller = waiting(monkeypatch, "browser_fill_secret", ref=ref("Inner", page))
    assert f"サイト: {b}（開いているタブ: {a}）" in message and approve(run_id, caller) == FILLED
    assert value_of("#other") == "" and js("got.length") == 0

    with bs.SESSION.lock:  # 出どころが違えば、JS の中で断る
        session, frame = next(bs.SESSION._frames())
        loader, node = next(k for k, v in bs.SESSION.refs.items() if v == ref("Pw", page))
        assert bs.SESSION._js(session, frame["id"], node, bs._JS_FILL, "other", b) == "changed"
    assert value_of() == SECRET


@browser
def test_long_page_texts_are_scrubbed_before_they_are_cut(filling, monkeypatch):
    web = filling
    monkeypatch.setattr(vault, "_seen", {SECRET, "two  spaces\there"})
    web.pages["/cut"] = f"""<title>{'t' * 190}{SECRET}</title><button>{'b' * 290}{SECRET}</button>
<p>two  spaces&#9;here</p><button id=a onclick="alert('{'d' * 190}{SECRET}')">Go</button>"""
    out = bt.browser_open(web.url("/cut") + "?")
    rules.create_permit(f"browser:{web.url('')}", "conversation:1", 2)
    out += click("Go")[1]
    out += bt.browser_open(web.url("/" + "p" * 440 + SECRET))
    assert "Zq7w" not in out and "two spaces" not in out and "ダイアログ" in out


@browser
@pytest.mark.parametrize("broken,switch", [(False, ""), (False, "pw.type = 'text';"), (True, "")])
def test_the_value_reaches_nothing_ancilla_keeps(filling, monkeypatch, caplog, broken, switch):
    """実際のループで、開く → 入れる → 読む → 押す。broken は、伏せ字を壊すと見つかることの確認。"""
    web, site = filling, filling.url("")
    value = f"{SECRET} &%x 日本語の値"
    web.pages["/leak"] = """<p id=t></p><form action=/next><input type=password name=p id=pw aria-label=Pw><button id=b>Login</button></form>
<input id=x><script>pw.oninput = () => { const v = pw.value; SWITCH t.textContent = 'text ' + v; document.title = 'title ' + v;
b.textContent = 'Login ' + v; x.placeholder = v; console.log(v) }; b.onclick = () => alert('alert ' + pw.value)</script>""".replace("SWITCH", switch)

    def echo(path):
        v = parse_qs(urlsplit(path).query)["p"][0].replace("&", "&amp;")
        return f'<meta charset=utf-8><title>{v}</title><p>next {v}</p><button>{v}</button><input placeholder="{v}">'

    web.pages["/next"] = echo
    vault.put("pw", value, "", [site])
    if broken:
        monkeypatch.setattr(vault, "scrub", lambda text: text)

    def step(name, **args):
        return lambda messages: ToolCallResult(name, {k: v(messages) if callable(v) else v for k, v in args.items()}, "t", None, None, "", {
            "role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": name, "arguments": "{}"}}]})

    def found(pattern):
        return lambda messages: int(re.findall(pattern, str([m["content"] for m in messages if m.get("role") == "tool"]))[-1])

    class Script(Caller):
        def call(self, messages, images=None):
            self.seen.append(list(messages))
            if self.steps:
                return self.steps.pop(0)(messages)
            return ToolCallResult(None, None, "", "ok", None, "ok", {"role": "assistant", "content": "ok"})

    caller = Script(
        step("browser_open", url=web.url("/leak")),
        step("browser_fill_secret", ref=found(r'textbox "Pw" \[ref=(\d+)\]')),
        step("browser_read"),
        step("browser_read", find="LeakMarker"),
        step("browser_click", ref=found(r'button "Login[^"]*" \[ref=(\d+)\]')),
        step("browser_read"),
    )
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
    bs.SESSION.close()  # websockets は、つないだときのログの段を覚えるので、DEBUG にしてから開き直す
    caplog.set_level(logging.DEBUG)
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE")
    shown = []
    try:
        shown.append(agent_loop.run_agent_loop_with_tools("log in", source="webui")[0])
        while pending := db.list_pending_approvals():
            shown.append(json.dumps(approval.list_pending(), ensure_ascii=False))
            shown.append(approval.approve_run(pending[-1]["run_id"]))
    finally:
        logger.remove(sink)
    assert not caller.steps and any(f"p={SECRET}" in r for r in web.requests)  # 送られてはいる
    assert bs.SESSION.ws.protocol.debug is False
    logged = "\n".join(lines) + "\n".join(f"{r.name} {r.getMessage()}" for r in caplog.records)
    assert "callFunctionOn" not in logged and not [r for r in caplog.records if r.name.startswith(("websockets", "ancilla.browser"))]

    with db._conn() as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        dump = "\n".join(str(tuple(row)) for t in tables for row in c.execute(f'SELECT * FROM "{t}"').fetchall())
    assert "pending_approvals" in tables and "browser_fill_secret" in dump
    kept = {
        "model": json.dumps(caller.seen, ensure_ascii=False, default=str), "db": dump, "log": logged, "approval": "\n".join(shown),
        "chrome": (bs.profile_dir() / "ancilla-chrome.log").read_text(encoding="utf-8", errors="replace"),
    }
    needles = (SECRET, value, json.dumps(value)[1:-1], quote_plus(value), "日本語の値")
    leaks = {k for k, text in kept.items() if any(n in text for n in needles)}
    if broken:
        assert {"model", "db", "log", "approval"} <= leaks
    else:
        assert leaks == set(), leaks
        assert "text ***" in kept["model"] and "alert ***" in kept["model"] and "next ***" in kept["model"]
        assert 'Login ***' in kept["approval"]
        assert "（一致する行はありません）" in kept["model"]
