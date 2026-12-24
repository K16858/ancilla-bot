"""ブラウザの通信を必ず通す、手元の判定つき HTTP プロキシ。

名前はここで引き、引いたアドレスがすべて許されるときだけ、確かめたアドレスそのものにつなぐ（引き直さない）。
内側のアドレスは断る。例外は homelab.yaml の host の address に書いた名前・アドレス（ループバックなどは書いても断る）。
"""

from __future__ import annotations

import ipaddress
import selectors
import socket
import socketserver
import threading
import time
from urllib.parse import urlsplit

from ancilla_bot.homelab.inventory import load_inventory

CONNECT_TIMEOUT = 10.0
HEAD_TIMEOUT = 30.0
IDLE_TIMEOUT = 120.0
MAX_HEAD = 64 * 1024


class _Refused(Exception):
    pass


def norm_host(host: str) -> str:
    """比べるための書き方にそろえる。"""
    host = (host or "").strip().strip("[]").lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def _listed() -> set[str]:
    try:
        return {norm_host(h.address) for h in load_inventory().hosts if h.address.strip()}
    except Exception:  # homelab.yaml が無い・壊れているときは例外なし
        return set()


def _blocked(host: str, ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    from ancilla_bot.tools.fetch_page import _ip_blocked  # ツールの登録中に読み込まれるので、ここで

    ip = getattr(ip, "ipv4_mapped", None) or ip  # Python の版によっては ::ffff:127.0.0.1 をループバックと見ない
    if not _ip_blocked(ip):
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return True
    # 引いた先ではなく、頼まれた名前・アドレスが書いてあるときだけ通す（外の名前を内側へ向ける手口を通さない）
    return norm_host(host) not in _listed()


def _open_upstream(host: str, port: int) -> socket.socket:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos or any(_blocked(host, ipaddress.ip_address(i[4][0])) for i in infos):
        raise _Refused
    error: OSError = OSError("no address")
    for family, type_, proto, _, address in infos:
        s = socket.socket(family, type_, proto)
        s.settimeout(CONNECT_TIMEOUT)
        try:
            s.connect(address)
            return s
        except OSError as e:
            s.close()
            error = e
    raise error


def _relay(client: socket.socket, upstream: socket.socket, both: bool) -> None:
    """どちらかが閉じるか、しばらく何も流れなくなるまで中継する。both=False は相手からの返事だけ流す。"""
    with selectors.DefaultSelector() as sel:
        sel.register(client, selectors.EVENT_READ, upstream if both else None)
        sel.register(upstream, selectors.EVENT_READ, client)
        while events := sel.select(IDLE_TIMEOUT):
            for key, _ in events:
                data = key.fileobj.recv(65536)
                if not data:
                    return
                if key.data is not None:  # None: 2 本目の要求は流さない（行き先を確かめていない）
                    key.data.sendall(data)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        proxy: Proxy = self.server.proxy
        client: socket.socket = self.request
        upstream = None
        proxy._track(client)
        try:
            client.settimeout(HEAD_TIMEOUT)
            buf = b""
            while b"\r\n\r\n" not in buf:
                data = client.recv(65536)
                if not data or len(buf) > MAX_HEAD:
                    return
                buf += data
            head, rest = buf.split(b"\r\n\r\n", 1)
            lines = head.decode("latin-1").split("\r\n")
            try:
                method, target, _ = lines[0].split(" ", 2)
                connect = method == "CONNECT"
                url = urlsplit("//" + target if connect else target)
                host, port = url.hostname, url.port or (443 if connect else 80)
                if not host or not (connect or url.scheme == "http"):
                    raise ValueError(target)
                headers = [tuple(x.strip() for x in line.split(":", 1)) for line in lines[1:]]
                fields = {k.lower(): v for k, v in headers}
                length = int(fields.get("content-length") or 0)
            except ValueError:
                return self._reply("400 Bad Request")
            if not connect and "transfer-encoding" in fields:
                return self._reply("411 Length Required")
            try:
                upstream = _open_upstream(host, port)
            except _Refused:
                proxy.refused.add(norm_host(host))
                return self._reply("403 Forbidden")
            except (OSError, UnicodeError):
                proxy.failed.add(target)  # 同じ名前の一部の取得の失敗と区別するため、URL ごと
                return self._reply("502 Bad Gateway")
            proxy._track(upstream)
            client.settimeout(IDLE_TIMEOUT)
            upstream.settimeout(IDLE_TIMEOUT)
            if connect:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                upstream.sendall(rest)
            else:
                path = (url.path or "/") + (f"?{url.query}" if url.query else "")
                out = [f"{method} {path} HTTP/1.1", f"Host: {url.netloc.rsplit('@', 1)[-1]}"]
                out += [f"{k}: {v}" for k, v in headers
                        if k.lower() not in ("host", "connection", "keep-alive") and not k.lower().startswith("proxy-")]
                out.append("Connection: close")  # 1 接続で 1 つの行き先
                body = rest[:length]
                upstream.sendall(("\r\n".join(out) + "\r\n\r\n").encode("latin-1") + body)
                left = length - len(body)
                while left > 0:
                    data = client.recv(min(left, 65536))
                    if not data:
                        return
                    upstream.sendall(data)
                    left -= len(data)
            _relay(client, upstream, both=connect)
        except (OSError, ValueError):  # ValueError: close() が中継中のソケットを閉じた
            pass
        finally:
            proxy._untrack(client)
            if upstream is not None:
                proxy._untrack(upstream)
                upstream.close()

    def _reply(self, status: str) -> None:
        body = status.encode()
        self.request.sendall(
            f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
        )


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 128  # 標準の 5 では、画像の多いページや混んだ機械で接続が断られる
    proxy: "Proxy"

    def handle_error(self, request, client_address) -> None:  # 通信の失敗は標準エラーに出さない
        pass


class Proxy:
    """127.0.0.1 の空いているポートで待つ。断った行き先の名前と、つなげなかった URL を覚える。"""

    def __init__(self) -> None:
        self.refused: set[str] = set()
        self.failed: set[str] = set()
        self._socks: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.proxy = self
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.1,), daemon=True, name="browser-proxy")
        self._thread.start()

    def _track(self, s: socket.socket) -> None:
        with self._lock:
            self._socks.add(s)

    def _untrack(self, s: socket.socket) -> None:
        with self._lock:
            self._socks.discard(s)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(2)
        with self._lock:
            socks = list(self._socks)
        for s in socks:  # 中継中のスレッドを終わらせる
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        # スレッドが気づいて自分で閉じるのを待つ。すぐ閉じると、Linux では待っている側に知らせが届かない
        end = time.monotonic() + 1
        while self._socks and time.monotonic() < end:
            time.sleep(0.02)
        for s in socks:  # Windows には、閉じないと戻らない待ちがある
            s.close()
