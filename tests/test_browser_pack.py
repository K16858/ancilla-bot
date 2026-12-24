"""browser_open / browser_read: 判定プロキシと、実際のヘッドレスブラウザ（無ければ飛ばす）。"""

import http.server
import os
import re
import socket
import subprocess
import sys
import threading
import time

import pytest

from ancilla_bot import vault
from ancilla_bot.browser import proxy as px
from ancilla_bot.browser import session as bs
from ancilla_bot.browser import tools as bt
from ancilla_bot.browser.pack import PACK
from ancilla_bot.core.run_context import run_agent
from ancilla_bot.homelab import inventory as inv
from ancilla_bot.runtime import capability
from ancilla_bot.runtime.policy import DENY, decide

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
    token = run_agent.set("other-agent")
    try:
        assert decide("browser_open", {}).verdict == DENY  # 外のエージェントの依頼では使わせない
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
    session, node = next(k for k, v in bs.SESSION.refs.items() if v == ref)
    with bs.SESSION.lock:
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
def test_restarts_after_a_crash_and_closes_an_orphan(web):
    bs.SESSION.close()
    web.pages["/r"] = "<p>alive</p>"
    assert "alive" in bt.browser_open(web.url("/r"))
    time.sleep(6)  # しばらく何も起きなくても、接続は切れない
    assert "alive" in bt.browser_read()
    bs.SESSION.proc.kill()
    bs.SESSION.proc.wait(5)
    assert bt.browser_read().startswith("Error: 開いているページがありません")
    assert "alive" in bt.browser_open(web.url("/r"))
    # Core が落ちた: ブラウザだけが残り、そのプロキシはもう無い
    orphan = bs.SESSION.proc
    bs.SESSION.proxy.close()
    bs.SESSION.ws.close()
    bs.SESSION.proc = bs.SESSION.ws = bs.SESSION.proxy = None
    assert "alive" in bt.browser_open(web.url("/r"))
    orphan.wait(5)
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
    end = time.time() + 15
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
