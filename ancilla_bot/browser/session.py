"""専用のヘッドレス Chromium を 1 つ動かし、CDP（ブラウザ全体の接続 1 本）で操る。

通信はすべて手元のプロキシ（proxy.py）を通る。ツールは別々のスレッドから呼ばれるので、全体を 1 つの鍵で守る。
"""

from __future__ import annotations

import atexit
import contextlib
import hmac
import itertools
import json
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import psutil
from loguru import logger
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from ancilla_bot import settings, vault
from ancilla_bot.browser import snapshot
from ancilla_bot.browser.proxy import Proxy, norm_host
from ancilla_bot.core.run_context import current_run_id

PAGE_CHARS = 8000
IDLE_SEC = 600.0
MAX_TABS = 3
LAUNCH_TIMEOUT = 20.0
COMMAND_TIMEOUT = 20.0
EXIT_TIMEOUT = 15.0  # 混んだ機械の Windows では、接続を閉じてから終わるまで 10 秒を超えることがある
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
    "--enable-automation",  # Chrome 自身のパスワード保存の仕組みを動かさない（保管庫の外に残さない）
    "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
    "--disable-sync", "--disable-default-apps", "--disable-extensions", "--disable-breakpad", "--no-pings",
    "--disable-features=MediaRouter,OptimizationHints,Translate", "--password-store=basic", "--use-mock-keychain",
)


_SECRETS = {s.name for s in settings.SETTINGS if s.secret}

STALE = "その番号は古くなっています。browser_read で読み直してください"
HELD = ("利用者がブラウザを操作中です。同じ操作を繰り返さず、会話では利用者に終わったか聞き、"
        "仕事では task_update で waiting_input にしてください")
_DATE_TYPES = ("date", "time", "datetime-local", "month", "week")

# ページの中で動かす JS。ページのスクリプトに差し替えられないよう、専用の world で動かす。
# フォームや document は、name を付けた要素で自分のメソッドを隠せる（DOM clobbering）ので、prototype から呼ぶ
_JS_INFO = """function(){
  if (!(this instanceof Element)) return null;
  const attr = n => (Element.prototype.getAttribute.call(this, n) || '');
  const tag = this.localName, type = tag === 'input' ? this.type : '';
  const ac = attr('autocomplete').toLowerCase().split(/\\s+/);
  const secret = type === 'password' || ac.some(a => a.startsWith('cc-') || ['current-password', 'new-password', 'one-time-code'].includes(a));
  let kind = 'other';
  if (tag === 'textarea') kind = 'multiline';
  else if (tag === 'select') kind = 'select';
  else if (%s.includes(type)) kind = 'date';
  else if (['text', 'search', 'email', 'url', 'tel', 'number', 'password'].includes(type)) kind = 'text';
  else if (tag !== 'input' && this.isContentEditable) kind = 'multiline';
  const fill = type === 'password' && !ac.some(a => a.startsWith('cc-') || a === 'new-password' || a === 'one-time-code');
  return {kind, secret, fill};
}""" % list(_DATE_TYPES)

_JS_SUBMIT = """function(){
  const f = this.form;
  if (!f) return null;
  const root = Node.prototype.getRootNode.call(this);
  const proto = root.nodeType === 9 ? Document.prototype : DocumentFragment.prototype;
  for (const b of proto.querySelectorAll.call(root, 'button,input'))
    if (b.form === f && (b.type === 'submit' || b.type === 'image')) return b;
  return null;
}"""

_JS_LABEL = """function(){
  return [Element.prototype.getAttribute.call(this, 'aria-label'), this.value, this.textContent, this.title, this.alt]
    .find(v => typeof v === 'string' && v.trim()) || '';
}"""

# 座標ではなく要素そのものに送る（座標だと、上に重ねた別の出どころの画面が受け取れる）
# ponytail: 本物の操作かを調べる（isTrusted）サイトは反応しない
_JS_CLICK = """function(){
  const changed = el => ['input', 'change'].forEach(t => EventTarget.prototype.dispatchEvent.call(el, new Event(t, {bubbles: true, composed: true})));
  if (Element.prototype.matches.call(this, ':disabled') || Element.prototype.getAttribute.call(this, 'aria-disabled') === 'true') return 'disabled';
  if (this.localName === 'option') {
    const s = Element.prototype.closest.call(this, 'select');
    if (s) { if (s.disabled) return 'disabled'; this.selected = true; changed(s); return 'ok'; }
  }
  Element.prototype.scrollIntoView.call(this, {block: 'center', inline: 'center'});
  const fire = (C, t) => EventTarget.prototype.dispatchEvent.call(this, new C(t, {bubbles: true, cancelable: true, composed: true, button: 0}));
  fire(PointerEvent, 'pointerdown'); fire(MouseEvent, 'mousedown'); fire(PointerEvent, 'pointerup'); fire(MouseEvent, 'mouseup');
  if (this instanceof HTMLElement) HTMLElement.prototype.click.call(this); else fire(MouseEvent, 'click');
  return 'ok';
}"""

_JS_SELECT = """function(t){
  if (this.disabled) return 'disabled';
  const o = Array.from(this.options).find(o => o.label.trim() === t.trim() || o.text.trim() === t.trim());
  if (!o) return 'missing';
  if (o.disabled) return 'disabled';
  o.selected = true;
  for (const n of ['input', 'change']) EventTarget.prototype.dispatchEvent.call(this, new Event(n, {bubbles: true, composed: true}));
  return 'ok';
}"""

_JS_DATE = """function(v){
  if (this.disabled || this.readOnly) return 'disabled';
  const old = this.value;
  this.value = v;
  if (v !== '' && this.value !== v && this.value !== v.replace(' ', 'T')) { this.value = old; return 'bad'; }
  for (const n of ['input', 'change']) EventTarget.prototype.dispatchEvent.call(this, new Event(n, {bubbles: true, composed: true}));
  return 'ok';
}"""

# 保管庫の値をこの要素に入れる。フォーカスは使わない（奪った別の欄や別の出どころに入らないように）。
# 同じ呼び出しの中で、出どころと欄の種類を確かめてから入れる。返すのは状態の語だけ
_JS_FILL = """function(value, site){
  if (self.origin !== site || this.ownerDocument !== document || !this.isConnected) return 'changed';
  const ac = (Element.prototype.getAttribute.call(this, 'autocomplete') || '').toLowerCase().split(/\\s+/);
  if (this.localName !== 'input' || this.type !== 'password' || ac.some(a => a.startsWith('cc-') || a === 'new-password' || a === 'one-time-code')) return 'changed';
  if (Element.prototype.matches.call(this, ':disabled') || this.readOnly) return 'disabled';
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(this, value);
  for (const n of ['input', 'change']) EventTarget.prototype.dispatchEvent.call(this, new Event(n, {bubbles: true, composed: true}));
  return 'ok';
}"""

# いま入力先がこの要素か。select が真なら中身を選ぶ（次の入力で置き換わる）
_JS_ACTIVE = """function(select){
  const root = Node.prototype.getRootNode.call(this);
  const get = Object.getOwnPropertyDescriptor((root.nodeType === 9 ? Document : ShadowRoot).prototype, 'activeElement').get;
  const active = () => get.call(root) === this && Document.prototype.hasFocus.call(this.ownerDocument);
  if (!active()) return false;
  if (select) {
    if (this.select) this.select(); else getSelection().selectAllChildren(this);
  }
  return active();
}"""

_JS_ERASE = "function(){ Document.prototype.execCommand.call(this.ownerDocument, 'delete'); }"
_DATE_FORMATS = "date は 2026-01-31、time は 13:45、datetime-local は 2026-01-31T13:45、month は 2026-01、week は 2026-W05"


class BrowserError(Exception):
    """利用者にそのまま見せてよい日本語のメッセージを持つ。"""


class Busy(Exception):
    """gently() の時間内に返事が無い。ブラウザは閉じていない。
    BrowserError にしない（settle などが握りつぶして待ち続けるため）。"""


def is_web_url(url: str) -> bool:
    try:
        u = urlsplit(url)
        return u.scheme in ("http", "https") and bool(u.hostname)
    except ValueError:
        return False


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
    elif "--database is required" in low:
        why = "ホームのフォルダに書き込めません。環境変数 HOME を、書き込めるフォルダにしてください"
    elif "no usable sandbox" in low or "zygote process exited prematurely" in low:
        why = "サンドボックスを使えません。ユーザー名前空間の制限（AppArmor、コンテナの seccomp など）を確認してください（docs/browser.md）"
    else:
        why = f"起動できません。パスを確認してください: {exe}"
    tail = stderr.strip()[-500:]
    return BrowserError(f"ブラウザを起動できませんでした。{why}" + (f"\n{tail}" if tail else ""))


def _ws(port: str, path: str):
    # websockets は DEBUG で送受信の中身を書く。この接続には保管庫の値が流れるので、WARNING より下は出さない
    quiet = logging.getLogger("ancilla.browser.cdp")
    quiet.setLevel(logging.WARNING)
    sock = socket.create_connection(("127.0.0.1", int(port)), timeout=5)  # sock を渡すと環境のプロキシを使わない
    sock.settimeout(None)  # 残すと、この秒数なにも届かないだけで接続が切れる
    try:
        return connect(f"ws://127.0.0.1:{port}{path}", sock=sock, open_timeout=5, close_timeout=2,
                       max_size=None, max_queue=None, ping_interval=None, logger=quiet).__enter__()  # 閉じるのは close()
    except BaseException:
        sock.close()
        raise


def _read_port(prof: Path) -> list[str]:
    try:
        lines = (prof / "DevToolsActivePort").read_text(encoding="utf-8").split()
    except OSError:
        return []
    return lines if len(lines) == 2 else []


def _drop_sessions(prof: Path) -> None:
    """Chrome の復元用の記録と、フォームの入力履歴を消す。欄の中身が平文で残る
    （復元用は、ページがパスワードの欄を見える形に変えたとき。入力履歴は、フォームを送ったときの文字の欄）。"""
    shutil.rmtree(prof / "Default" / "Sessions", ignore_errors=True)
    for name in ("Web Data", "Web Data-journal"):
        try:
            (prof / "Default" / name).unlink(missing_ok=True)
        except OSError:
            logger.warning("browser: 入力履歴を消せません {}", name)


def _close_stale(prof: Path) -> None:
    """前の Core が残したブラウザは、プロキシがもう無いので閉じる。"""
    if found := _read_port(prof):
        try:
            with _ws(*found) as ws:
                ws.send(json.dumps({"id": 1, "method": "SystemInfo.getProcessInfo"}))
                while (msg := json.loads(ws.recv(timeout=5))).get("id") != 1:
                    pass
                proc = psutil.Process(next(p["id"] for p in msg["result"]["processInfo"] if p["type"] == "browser"))
                ws.send(json.dumps({"id": 2, "method": "Browser.close"}))
                try:
                    proc.wait(EXIT_TIMEOUT)  # 終わるまでプロファイルの鍵が外れず、次を起動できない
                except psutil.TimeoutExpired:
                    proc.kill()
                    proc.wait(EXIT_TIMEOUT)
        except (OSError, WebSocketException, psutil.Error):  # TimeoutError は OSError
            pass
    (prof / "DevToolsActivePort").unlink(missing_ok=True)
    _drop_sessions(prof)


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
        self.refs: dict[tuple[str, int], int] = {}  # (フレームの文書の loaderId, backendDOMNodeId) -> ref
        self.typed: dict[tuple[str, int], str] = {}  # 同じ鍵 -> エージェントがその欄に打った文字
        self.dialogs: list[tuple[str, str]] = []  # 操作の間に閉じたダイアログ (種類, 文)
        self.target = self.page = ""  # 今のタブの targetId と sessionId
        self.loader = ""
        self.tabs: list[str] = []
        self.sessions: dict[str, str] = {}  # タブの targetId -> session
        self.frames: dict[str, str] = {}  # 別プロセスの iframe の session -> 親の session
        self.holder = ""  # 引き継いだ WebUI のタブの id。空ならエージェントが操作してよい
        self.takes = 0  # 引き継いだ回数。引き継ぐ前の承認カードで、後から操作しないため
        self.soft_end: float | None = None  # gently() の期限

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
                        self.proc.wait(EXIT_TIMEOUT)
                except (OSError, WebSocketException, subprocess.TimeoutExpired):
                    pass
                try:
                    self.ws.close()
                except (OSError, WebSocketException):
                    pass
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
                try:
                    self.proc.wait(EXIT_TIMEOUT)
                except subprocess.TimeoutExpired:
                    logger.warning("browser: プロセスを終了できません pid={}", self.proc.pid)
            if self.proc:
                _drop_sessions(profile_dir())
            if self.proxy:
                self.proxy.close()
            self.proc = self.proxy = self.ws = self.timer = None
            self.target = self.page = self.loader = ""
            self.tabs, self.sessions, self.frames, self.refs = [], {}, {}, {}
            self.typed, self.dialogs = {}, []
            self.holder = ""

    def touch(self) -> None:
        """使うたびに呼ぶ。しばらく使わなければ閉じる。"""
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(IDLE_SEC, self.close)
        self.timer.daemon = True
        self.timer.start()

    # ---- 利用者の引き継ぎ ----（どれも lock を持って呼ぶ）

    def refuse_if_held(self) -> None:
        if self.holder:
            raise BrowserError(HELD)

    def is_holder(self, holder_id: str) -> bool:
        return bool(self.holder) and hmac.compare_digest(holder_id.encode(errors="replace"), self.holder.encode())

    def forget(self) -> None:
        """引き継ぎの前後で、番号・打った文字・ダイアログの文を次の持ち主に渡さない。"""
        if self.running():
            try:
                with self.gently(3):
                    self._pages()  # 届いているダイアログの知らせを読み切ってから消す
            except (Busy, BrowserError):
                pass
        self.refs, self.typed, self.dialogs = {}, {}, []

    # ---- CDP ----

    @contextlib.contextmanager
    def gently(self, seconds: float):
        """この間の call() は、合わせて seconds で打ち切り、ブラウザを閉じずに Busy にする。lock を持って使う。"""
        self.soft_end = time.monotonic() + seconds
        try:
            yield
        finally:
            self.soft_end = None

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
            if self.soft_end is not None:
                end = min(end, self.soft_end)
            while True:
                msg = json.loads(self.ws.recv(timeout=max(end - time.monotonic(), 0)))
                if msg.get("id") == i:
                    if "error" in msg:
                        raise BrowserError(f"ブラウザの操作に失敗しました（{method}: {msg['error'].get('message')}）")
                    return msg["result"]
                if "method" in msg:
                    self._on_event(msg["method"], msg.get("params", {}), msg.get("sessionId"))
        except TimeoutError:
            if self.soft_end is not None:
                raise Busy from None  # 遅れて届く返事は、次の call() が id で読み飛ばす
            logger.warning("browser: 応答がないので閉じます {}", method)
            self.close()  # 固まったページを引きずらないように作り直す
            raise BrowserError("ブラウザが時間内に応答しないので閉じました。もう一度開いてください") from None
        except (OSError, WebSocketException):
            self.close()
            raise BrowserError("ブラウザとの接続が切れました。もう一度開いてください") from None

    def _on_event(self, method: str, params: dict, session: str | None) -> None:
        if method == "Page.javascriptDialogOpening":
            # 閉じる。ページを離れる確認だけは承諾する（断ると移れない）
            self._send("Page.handleJavaScriptDialog", session, accept=params.get("type") == "beforeunload")
            if params.get("type") != "beforeunload":
                self.dialogs.append((params.get("type", ""), params.get("message", "")))
        elif method == "Target.attachedToTarget" and params["targetInfo"]["type"] in ("page", "iframe"):
            child, info = params["sessionId"], params["targetInfo"]
            if info["type"] == "page":
                self.sessions[info["targetId"]] = child
            else:
                self.frames[child] = session or ""
            self._send("Page.enable", child)
            self._send("Emulation.setFocusEmulationEnabled", child, enabled=True)  # hasFocus() で入力先を確かめられるようにする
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

    def _ref(self, loader: str, backend_id: int) -> int:
        key = (loader, backend_id)
        if key not in self.refs:
            self.refs[key] = next(self._ref_numbers)
        return self.refs[key]

    def _frames(self):
        """(session, フレーム) を、今のページ、その中の iframe の順に返す。"""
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
                yield session, node["frame"]

    def _tree(self, session: str, frame: dict) -> list[dict]:
        return self.call("Accessibility.getFullAXTree", session, frameId=frame["id"])["nodes"]

    def _ax_trees(self):
        """(フレームの loaderId, AX の木) を返す。"""
        for session, frame in self._frames():
            try:
                yield frame["loaderId"], self._tree(session, frame)
            except BrowserError:
                if not self.running():
                    raise

    def read(self, find: str = "", part: int = 1) -> str:
        if not self.running():
            raise BrowserError("開いているページがありません。browser_open で開いてください")
        self._follow_tabs()
        for _ in range(3):  # 読む間に別のページへ移ると、前の URL と次の本文が混ざるので読み直す
            frame = self._check_reached()
            trees = list(self._ax_trees())
            if self._check_reached()["loaderId"] == frame["loaderId"]:
                break
        if frame["url"] == "about:blank":
            raise BrowserError("開いているページがありません。browser_open で開いてください")
        if frame["loaderId"] != self.loader:
            self.loader, self.refs = frame["loaderId"], {}
        title, lines = "", []
        for n, (loader, tree) in enumerate(trees):
            body = snapshot.render(tree, lambda b: self._ref(loader, b), lambda b: self.typed.get((loader, b)))
            if n == 0:
                title = snapshot.title_of(tree)
            elif body:
                lines.append("--- 埋め込みフレーム ---")
            lines += body
        if find:
            lines = [x.strip() for x in lines if find.lower() in x.lower()]
        url = vault.scrub(frame.get("unreachableUrl") or frame["url"] + frame.get("urlFragment", ""))  # 切る前に伏せる
        head = vault.scrub(f"URL: {snapshot.show_url(url)}\nタイトル: {title[:200]}\n")
        text = vault.scrub("\n".join(lines) or ("（一致する行はありません）" if find else "（読める内容がありません）"))  # 分ける前に伏せる
        size = PAGE_CHARS - len(head) - 20
        total = -(-len(text) // size) or 1
        part = min(max(part, 1), total)
        return f"{head}({part}/{total})\n{text[(part - 1) * size: part * size]}"

    # ---- 操作する ----

    def _js(self, session: str, frame_id: str, backend_id: int, code: str, *args, by_value: bool = True):
        ctx = self.call("Page.createIsolatedWorld", session, frameId=frame_id, worldName="ancilla")["executionContextId"]
        obj = self.call("DOM.resolveNode", session, backendNodeId=backend_id, executionContextId=ctx)["object"]["objectId"]
        r = self.call("Runtime.callFunctionOn", session, objectId=obj, functionDeclaration=code,
                      arguments=[{"value": a} for a in args], returnByValue=by_value, userGesture=True)
        if "exceptionDetails" in r:
            raise BrowserError("ページの操作に失敗しました")
        return r["result"].get("value") if by_value else r["result"]

    def inspect(self, op: str, *, ref: int = 0, at: tuple[str, int] | None = None, text: str = "", enter: bool = False) -> tuple[dict, tuple]:
        """操作の相手を今のページから調べる。(判定と照合に使う事実, 操作に使う場所)。モデルやページの JS の言い分は使わない。
        ref の代わりに at=(loaderId, backendDOMNodeId) で指せる（承認の後）。扱えない相手は BrowserError。"""
        if not self.running():
            raise BrowserError(STALE)
        self._follow_tabs()
        top = self._check_reached()
        at = at or next((k for k, v in self.refs.items() if v == ref), None)
        if at is None:
            raise BrowserError(STALE)
        loader, node = at
        frames = {f["id"]: (s, f) for s, f in self._frames()}
        found = [v for v in frames.values() if v[1]["loaderId"] == loader]
        if len(found) != 1:
            raise BrowserError(STALE)
        session, frame = found[0]
        try:
            info = self._js(session, frame["id"], node, _JS_INFO)
            shown = snapshot.element(self._tree(session, frame), node)
        except BrowserError:
            if not self.running():
                raise
            raise BrowserError(STALE) from None
        if not info or not shown:
            raise BrowserError(STALE)
        role, name, raw = shown
        kind, button = info["kind"], ""
        if op == "secret" and not info["fill"]:
            raise BrowserError("保管庫の値を入れられるのはパスワードの欄だけです（新しいパスワード・確認コード・カードの欄には入れません）（WebUI の「ブラウザ」で引き継げます）")
        if op == "type":
            if info["secret"]:
                raise BrowserError("パスワード・確認コード・カードの欄には入力しません（パスワードは browser_fill_secret で保管庫から入れます。確認コードは利用者が自分で入れます）（WebUI の「ブラウザ」で引き継げます）")
            if kind == "other":
                raise BrowserError("この要素には文字を入力できません。押すなら browser_click を使ってください")
            if kind == "select" and enter:
                raise BrowserError("選択欄では enter を使えません")
            if kind != "multiline" and ("\r" in text or "\n" in text):
                raise BrowserError("この欄には改行を入力できません")
            if enter:
                button = self._submit_label(session, frame, node)
        facts = {
            "op": op, "ref": ref, "loader": loader, "node": node, "kind": kind,
            "site": self._origin(frame, frames), "top": self._origin(top, frames),
            "takes": self.takes, "element": f'{role} "{name}"', "role": role, "raw": raw, "text": text, "enter": enter, "button": button,
        }
        return facts, (session, frame, node, kind)

    def _origin(self, frame: dict, frames: dict) -> str:
        """そのフレームの出どころ。about:blank や srcdoc は親をたどる。"""
        while frame:
            origin = frame.get("securityOrigin", "")
            if origin.startswith(("http://", "https://")):
                return origin
            if not frame["url"].startswith("about:"):
                break
            frame = frames.get(frame.get("parentId"), (None, None))[1]
        raise BrowserError("この要素がどのサイトのものか確かめられないので、操作できません")

    def _submit_label(self, session: str, frame: dict, node: int) -> str:
        """Enter を押したときに働く、フォームの既定の送信ボタンの表示名。無ければ空。"""
        obj = self._js(session, frame["id"], node, _JS_SUBMIT, by_value=False).get("objectId")
        if not obj:
            return ""
        backend = self.call("DOM.describeNode", session, objectId=obj)["node"]["backendNodeId"]
        shown = snapshot.element(self._tree(session, frame), backend)
        label = shown[2] if shown else ""
        return label or " ".join(str(self._js(session, frame["id"], backend, _JS_LABEL)).split()) or "（名前の無いボタン）"

    def act(self, facts: dict, where: tuple) -> str:
        """inspect() が調べた要素そのものを操作する。戻り値は利用者に伝える一言（無ければ空）。"""
        session, frame, node, kind = where
        self.proxy.refused.clear()
        self.proxy.failed.clear()
        self.dialogs.clear()
        js = lambda code, *args: self._js(session, frame["id"], node, code, *args)
        if facts["op"] == "secret":
            self._fill(facts, js)
            return ""
        if facts["op"] == "click":
            if js(_JS_CLICK) == "disabled":
                raise BrowserError("この要素は無効になっていて押せません")
            return ""
        text = facts["text"]
        if kind in ("select", "date"):
            result = js(_JS_SELECT if kind == "select" else _JS_DATE, text)
            if result == "missing":
                raise BrowserError("その名前の選択肢はありません")
            if result == "disabled":
                raise BrowserError("この欄は変えられません")
            if result == "bad":
                raise BrowserError(f"この形式では入力できません。{_DATE_FORMATS} の形で指定してください")
            if kind == "date":
                self.typed[(facts["loader"], node)] = text
        if kind != "select":
            self.call("DOM.focus", session, backendNodeId=node)
        if kind in ("text", "multiline"):
            if not js(_JS_ACTIVE, True):
                raise BrowserError("入力欄にフォーカスを置けないので、入力しませんでした")
            if text:
                self.call("Input.insertText", session, text=text)
            else:
                js(_JS_ERASE)
            self.typed[(facts["loader"], node)] = text
        if not facts["enter"]:
            return ""
        # 打った文字でページが入力先や送信ボタンを変えることがあるので、押す直前にもう一度確かめる
        if not js(_JS_ACTIVE, False):
            return "入力欄からフォーカスが外れたので、Enter は押していません"
        if vault.scrub(self._submit_label(session, frame, node)) != facts["button"]:
            return "送信ボタンが変わったので、Enter は押していません"
        for event in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", session, type=event, key="Enter", code="Enter", windowsVirtualKeyCode=13,
                      **({"text": "\r"} if event == "keyDown" else {}))
        return ""

    def _fill(self, facts: dict, js) -> None:
        """保管庫の値は、ここで取り出して欄に渡すだけ。戻り値・例外・ログに出さない。"""
        item = facts["item"]
        try:
            value = vault.resolve(item, facts["site"], run_id=current_run_id.get() or None)
        except vault.VaultError as e:
            raise BrowserError(str(e)) from None
        if value is None:
            raise BrowserError(f"保管庫の「{item}」はこのサイトに使えないので、入れていません")
        if not vault.scrubbable(value):
            raise BrowserError(f"保管庫の「{item}」の値は、伏せ字にできない形（短すぎる・改行がある）なので入れません")
        try:
            status = js(_JS_FILL, value, facts["site"])
        except Exception:  # CDP の文は使わない（値を含むかもしれない）
            raise BrowserError("入れられたか分かりません。browser_read で確かめてください") from None
        finally:
            del value
        if status == "disabled":
            raise BrowserError("この欄は変えられないので、入れていません")
        if status != "ok":
            raise BrowserError("欄かページが変わったので、入れていません。browser_open で開き直してください")

    def take_dialogs(self) -> str:
        """操作の間に閉じたダイアログの知らせ。無ければ空。"""
        names = {"alert": "お知らせ（閉じました）", "confirm": "確認（キャンセルしました）", "prompt": "入力の確認（キャンセルしました）"}
        out = "".join(f"ダイアログ {names.get(t, t)}: {vault.scrub(' '.join(m.split()))[:200]}\n" for t, m in self.dialogs[:5])
        self.dialogs.clear()
        return vault.scrub(out)


SESSION = _Session()


def close_leftover() -> None:
    """強制終了した Core が残したブラウザがあれば閉じる（Core の起動時と、ancilla stop の後）。"""
    with SESSION.lock:
        if not SESSION.running():
            _close_stale(profile_dir())


atexit.register(SESSION.close)  # Core が終わるときに閉じる
