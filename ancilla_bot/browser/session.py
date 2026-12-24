"""専用のヘッドレス Chromium を 1 つ動かし、CDP（ブラウザ全体の接続 1 本）で操る。

通信はすべて手元のプロキシ（proxy.py）を通る。ツールは別々のスレッドから呼ばれるので、全体を 1 つの鍵で守る。
"""

from __future__ import annotations

import atexit
import itertools
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from loguru import logger
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from ancilla_bot import settings, vault
from ancilla_bot.browser import snapshot
from ancilla_bot.browser.proxy import Proxy, norm_host

PAGE_CHARS = 8000
IDLE_SEC = 600.0
MAX_TABS = 3
LAUNCH_TIMEOUT = 20.0
COMMAND_TIMEOUT = 20.0
NAVIGATE_TIMEOUT = 45.0
SETTLE_TIMEOUT = 8.0

_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "microsoft-edge", "microsoft-edge-stable", "msedge")
_PATHS = (
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser", "/snap/bin/chromium", "/opt/google/chrome/chrome", "/usr/bin/microsoft-edge",
    r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe", r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe", r"%LOCALAPPDATA%\Chromium\Application\chrome.exe",
    r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe", r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)
_FLAGS = (
    "--headless=new", "--remote-debugging-port=0", "--window-size=1280,900", "--mute-audio",
    "--proxy-bypass-list=<-loopback>",  # これが無いと localhost はプロキシを通らない
    "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic",
    "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
    "--disable-sync", "--disable-default-apps", "--disable-extensions", "--disable-breakpad", "--no-pings",
    "--disable-features=MediaRouter,OptimizationHints,Translate", "--password-store=basic", "--use-mock-keychain",
)


_SECRETS = {s.name for s in settings.SETTINGS if s.secret}


class BrowserError(Exception):
    """利用者にそのまま見せてよい日本語のメッセージを持つ。"""


def find_browser() -> str | None:
    """使うブラウザの実行ファイル。ANCILLA_BROWSER_PATH を指定したときは、それだけを見る。"""
    explicit = (settings.get("ANCILLA_BROWSER_PATH") or "").strip()
    if explicit:
        path = os.path.expanduser(explicit)
        return path if os.path.isfile(path) else None
    for name in _NAMES:
        if found := shutil.which(name):
            return found
    return next((p for p in map(os.path.expandvars, _PATHS) if os.path.isfile(p)), None)


def profile_dir() -> Path:
    return vault.key_path().with_name("browser-profile")


def _launch_error(exe: str, stderr: str) -> BrowserError:
    low = stderr.lower()
    if "as root without --no-sandbox" in low:
        why = "root では起動できません。Ancilla を一般ユーザーで動かしてください"
    elif "error while loading shared libraries" in low:
        why = "ブラウザの実行に必要なライブラリがありません。ディストリビューションの chromium パッケージを入れてください"
    elif "no usable sandbox" in low:
        why = "サンドボックスを使えません。ユーザー名前空間の制限（AppArmor など）を確認してください"
    else:
        why = f"起動できません。パスを確認してください: {exe}"
    tail = stderr.strip()[-500:]
    return BrowserError(f"ブラウザを起動できませんでした。{why}" + (f"\n{tail}" if tail else ""))


def _ws(port: str, path: str):
    sock = socket.create_connection(("127.0.0.1", int(port)), timeout=5)  # sock を渡すと環境のプロキシを使わない
    sock.settimeout(None)  # 残すと、この秒数なにも届かないだけで接続が切れる
    try:
        return connect(f"ws://127.0.0.1:{port}{path}", sock=sock, open_timeout=5, close_timeout=2,
                       max_size=None, max_queue=None, ping_interval=None).__enter__()  # 閉じるのは close()
    except BaseException:
        sock.close()
        raise


def _read_port(prof: Path) -> list[str]:
    try:
        lines = (prof / "DevToolsActivePort").read_text(encoding="utf-8").split()
    except OSError:
        return []
    return lines if len(lines) == 2 else []


def _close_stale(prof: Path) -> None:
    """前の Core が残したブラウザは、プロキシがもう無いので閉じる。"""
    if found := _read_port(prof):
        try:
            with _ws(*found) as ws:
                ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
                end = time.monotonic() + 10
                while True:  # ブラウザが終わると接続が閉じる
                    ws.recv(timeout=max(end - time.monotonic(), 0))
        except (OSError, WebSocketException):  # TimeoutError は OSError
            pass
        time.sleep(0.5)  # プロファイルの鍵が外れるまで
    (prof / "DevToolsActivePort").unlink(missing_ok=True)


class _Session:
    # ponytail: タブは全部の会話で 1 つを共有する。会話ごとに分けるなら、ここを会話の数だけ持つ

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.proc: subprocess.Popen | None = None
        self.proxy: Proxy | None = None
        self.ws = None
        self.timer: threading.Timer | None = None
        self._ids = itertools.count(1)
        self._ref_numbers = itertools.count(1)  # 使った番号は二度と使わない
        self.refs: dict[tuple[str, int], int] = {}  # (session, backendDOMNodeId) -> ref
        self.target = self.page = ""  # 今のタブの targetId と sessionId
        self.loader = ""
        self.tabs: list[str] = []
        self.sessions: dict[str, str] = {}  # タブの targetId -> session
        self.frames: dict[str, str] = {}  # 別プロセスの iframe の session -> 親の session

    # ---- 起動と終了 ----

    def running(self) -> bool:
        return self.ws is not None and self.proc is not None and self.proc.poll() is None

    def ensure(self) -> None:
        if self.running():
            return
        self.close()
        exe = find_browser()
        if not exe:
            raise BrowserError("Chrome / Chromium が見つかりません。インストールするか、ANCILLA_BROWSER_PATH を指定してください")
        prof = profile_dir()
        prof.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            prof.chmod(0o700)
        _close_stale(prof)
        self.proxy = Proxy()
        log = prof / "ancilla-chrome.log"
        try:
            with log.open("wb") as err:
                self.proc = subprocess.Popen(
                    [exe, *_FLAGS, f"--user-data-dir={prof}", f"--proxy-server=http://127.0.0.1:{self.proxy.port}", "about:blank"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                    env={k: v for k, v in os.environ.items() if k not in _SECRETS},  # API キーやトークンは渡さない
                )
            end = time.monotonic() + LAUNCH_TIMEOUT
            while not (found := _read_port(prof)):
                if self.proc.poll() is not None or time.monotonic() > end:
                    raise _launch_error(exe, log.read_text(encoding="utf-8", errors="replace"))
                time.sleep(0.1)
            self.ws = _ws(*found)
            self.call("Browser.setDownloadBehavior", behavior="deny")
            # 新しいタブは止めた状態で受け取り、備えてから動かす（_on_event）。動いてからでは、先に出たダイアログを閉じられない
            self.call("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=True, flatten=True, filter=[{"type": "page"}])
            pages = self._pages()
            self._attach(pages[0]["targetId"] if pages else self.call("Target.createTarget", url="about:blank")["targetId"])
        except (OSError, WebSocketException) as e:
            self.close()
            raise BrowserError(f"ブラウザを起動できませんでした。パスを確認してください: {exe} ({type(e).__name__})") from None
        except BrowserError:
            self.close()
            raise

    def close(self) -> None:
        with self.lock:
            if self.timer:
                self.timer.cancel()
            if self.ws is not None:
                try:
                    self.ws.send(json.dumps({"id": next(self._ids), "method": "Browser.close"}))
                    if self.proc:
                        self.proc.wait(5)
                except (OSError, WebSocketException, subprocess.TimeoutExpired):
                    pass
                try:
                    self.ws.close()
                except (OSError, WebSocketException):
                    pass
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    logger.warning("browser: プロセスを終了できません pid={}", self.proc.pid)
            if self.proxy:
                self.proxy.close()
            self.proc = self.proxy = self.ws = self.timer = None
            self.target = self.page = self.loader = ""
            self.tabs, self.sessions, self.frames, self.refs = [], {}, {}, {}

    def touch(self) -> None:
        """使うたびに呼ぶ。しばらく使わなければ閉じる。"""
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(IDLE_SEC, self.close)
        self.timer.daemon = True
        self.timer.start()

    # ---- CDP ----

    def _send(self, method: str, session: str | None = None, **params) -> int:
        i = next(self._ids)
        msg = {"id": i, "method": method, "params": params}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        return i

    def call(self, method: str, session: str | None = None, *, timeout: float = COMMAND_TIMEOUT, **params) -> dict:
        if self.ws is None:
            raise BrowserError("ブラウザとの接続が切れました。もう一度開いてください")
        try:
            i = self._send(method, session, **params)
            end = time.monotonic() + timeout
            while True:
                msg = json.loads(self.ws.recv(timeout=max(end - time.monotonic(), 0)))
                if msg.get("id") == i:
                    if "error" in msg:
                        raise BrowserError(f"ブラウザの操作に失敗しました（{method}: {msg['error'].get('message')}）")
                    return msg["result"]
                if "method" in msg:
                    self._on_event(msg["method"], msg.get("params", {}), msg.get("sessionId"))
        except TimeoutError:
            self.close()  # 固まったページを引きずらないように作り直す
            raise BrowserError("ブラウザが時間内に応答しないので閉じました。もう一度開いてください") from None
        except (OSError, WebSocketException):
            self.close()
            raise BrowserError("ブラウザとの接続が切れました。もう一度開いてください") from None

    def _on_event(self, method: str, params: dict, session: str | None) -> None:
        if method == "Page.javascriptDialogOpening":
            # 閉じる。ページを離れる確認だけは承諾する（断ると移れない）
            self._send("Page.handleJavaScriptDialog", session, accept=params.get("type") == "beforeunload")
        elif method == "Target.attachedToTarget" and params["targetInfo"]["type"] in ("page", "iframe"):
            child, info = params["sessionId"], params["targetInfo"]
            if info["type"] == "page":
                self.sessions[info["targetId"]] = child
            else:
                self.frames[child] = session or ""
            self._send("Page.enable", child)
            self._send("Target.setAutoAttach", child, autoAttach=True, waitForDebuggerOnStart=False, flatten=True)
            self._send("Runtime.runIfWaitingForDebugger", child)
        elif method == "Target.detachedFromTarget":
            gone = params.get("sessionId")
            self.frames.pop(gone, None)
            self.sessions = {t: s for t, s in self.sessions.items() if s != gone}

    # ---- タブ ----

    def _pages(self) -> list[dict]:
        return [t for t in self.call("Target.getTargets")["targetInfos"] if t["type"] == "page"]

    def _attach(self, target: str) -> None:
        end = time.monotonic() + 5
        while target not in self.sessions:  # 知らせは call() が読む
            if time.monotonic() > end:
                raise BrowserError("新しいタブに移れませんでした。もう一度開いてください")
            time.sleep(0.05)
            self._pages()
        self.target, self.page = target, self.sessions[target]
        self.loader, self.refs = "", {}
        if target not in self.tabs:
            self.tabs.append(target)

    def _follow_tabs(self) -> None:
        """今のタブが新しいタブを開いていたら、そちらに移る。"""
        pages = self._pages()
        alive = [p["targetId"] for p in pages]
        new = [p["targetId"] for p in pages if p.get("openerId") == self.target and p["targetId"] not in self.tabs]
        self.tabs = [t for t in self.tabs if t in alive]
        if new:
            self.tabs += new[:-1]
            self._attach(new[-1])
        elif self.target not in alive:
            self._attach(alive[-1] if alive else self.call("Target.createTarget", url="about:blank")["targetId"])
        while len(self.tabs) > MAX_TABS:
            old = next(t for t in self.tabs if t != self.target)
            self.tabs.remove(old)
            self.call("Target.closeTarget", targetId=old)

    def settle(self) -> None:
        """読み込みが終わって、要素の数が変わらなくなるまで少し待つ。"""
        end, last = time.monotonic() + SETTLE_TIMEOUT, None
        while time.monotonic() < end:
            time.sleep(0.25)
            self._follow_tabs()
            try:
                current = self.call("Runtime.evaluate", self.page, returnByValue=True,
                                    expression="document.readyState+location.href+document.getElementsByTagName('*').length")
            except BrowserError:
                if not self.running():
                    raise
                current = None  # 移動の途中
            value = (current or {}).get("result", {}).get("value")
            if value and value == last and value.startswith("complete"):
                return
            last = value

    # ---- 読む ----

    def navigate(self, url: str) -> None:
        self.ensure()
        self._follow_tabs()
        self.proxy.refused.clear()
        self.proxy.failed.clear()
        error = self.call("Page.navigate", self.page, url=url, timeout=NAVIGATE_TIMEOUT).get("errorText")
        self.settle()
        self._check_reached()
        if error:
            raise BrowserError(f"ページを開けませんでした（{error}）")

    def _check_reached(self) -> dict:
        """今のページがプロキシに断られた（つなげなかった）ものなら、その旨を伝える。今のフレームの情報を返す。"""
        frame = self.call("Page.getFrameTree", self.page)["frameTree"]["frame"]
        host = norm_host(urlsplit(frame.get("unreachableUrl") or frame["url"]).hostname or "")
        if host in self.proxy.refused:
            raise BrowserError("内側のアドレスなので開けません（許可されていない行き先です）")
        if frame["url"] in self.proxy.failed:
            raise BrowserError("ページを開けませんでした（接続できません）")
        return frame

    def _ref(self, session: str, backend_id: int) -> int:
        key = (session, backend_id)
        if key not in self.refs:
            self.refs[key] = next(self._ref_numbers)
        return self.refs[key]

    def _ax_trees(self):
        """(session, AX の木) を、今のページ、その中の iframe の順に返す。"""
        sessions = [self.page]
        for session in sessions:  # 途中で増える（入れ子の iframe）
            try:
                stack = [self.call("Page.getFrameTree", session)["frameTree"]]
            except BrowserError:
                if session == self.page:
                    raise
                continue  # 消えた iframe
            sessions += [s for s, parent in self.frames.items() if parent == session and s not in sessions]
            while stack:
                node = stack.pop(0)
                stack[:0] = node.get("childFrames", [])
                try:
                    yield session, self.call("Accessibility.getFullAXTree", session, frameId=node["frame"]["id"])["nodes"]
                except BrowserError:
                    if not self.running():
                        raise

    def read(self, find: str = "", part: int = 1) -> str:
        if not self.running():
            raise BrowserError("開いているページがありません。browser_open で開いてください")
        self._follow_tabs()
        frame = self._check_reached()
        if frame["url"] == "about:blank":
            raise BrowserError("開いているページがありません。browser_open で開いてください")
        if frame["loaderId"] != self.loader:
            self.loader, self.refs = frame["loaderId"], {}
        title, lines = "", []
        for n, (session, tree) in enumerate(self._ax_trees()):
            body = snapshot.render(tree, lambda b: self._ref(session, b))
            if n == 0:
                title = snapshot.title_of(tree)
            elif body:
                lines.append("--- 埋め込みフレーム ---")
            lines += body
        if find:
            lines = [x.strip() for x in lines if find.lower() in x.lower()]
        head = vault.scrub(f"URL: {snapshot.show_url(frame.get('unreachableUrl') or frame['url'] + frame.get('urlFragment', ''))}\nタイトル: {title[:200]}\n")
        text = vault.scrub("\n".join(lines) or ("（一致する行はありません）" if find else "（読める内容がありません）"))  # 分ける前に伏せる
        size = PAGE_CHARS - len(head) - 20
        total = -(-len(text) // size) or 1
        part = min(max(part, 1), total)
        return f"{head}({part}/{total})\n{text[(part - 1) * size: part * size]}"


SESSION = _Session()


def close_leftover() -> None:
    """強制終了した Core が残したブラウザがあれば閉じる（Core の起動時と、ancilla stop の後）。"""
    with SESSION.lock:
        if not SESSION.running():
            _close_stale(profile_dir())


atexit.register(SESSION.close)  # Core が終わるときに閉じる
