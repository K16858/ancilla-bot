"""利用者が WebUI から、同じヘッドレスブラウザを見て操作する。静止画を 1 枚ずつ返し、入力は 1 つずつ受ける。

全部 SESSION.lock を通すので、保管庫の値を入れている最中や、エージェントの操作の途中の画面は撮れない。
画像・URL・題名・打った文字は、保存もログもしない。
"""

from __future__ import annotations

import math
import secrets
from urllib.parse import urlsplit

from ancilla_bot import vault
from ancilla_bot.browser.session import NAVIGATE_TIMEOUT, SESSION, SETTLE_TIMEOUT, Busy, BrowserError, is_web_url
from ancilla_bot.heartbeat.db import append_audit_log

WATCH_LOCK_TIMEOUT = 1.0
SHOT_TIMEOUT = 3.0  # 画像のための CDP の呼び出し全部で
ACT_LOCK_TIMEOUT = 30.0
INPUT_TIMEOUT = 10.0
MAX_PATH = 200
MAX_TEXT = 4000
MAX_COORD = 10000

# key -> (code, windowsVirtualKeyCode)
_KEYS = {
    "Enter": ("Enter", 13), "Tab": ("Tab", 9), "Backspace": ("Backspace", 8), "Delete": ("Delete", 46),
    "Escape": ("Escape", 27), "ArrowUp": ("ArrowUp", 38), "ArrowDown": ("ArrowDown", 40), "ArrowLeft": ("ArrowLeft", 37),
    "ArrowRight": ("ArrowRight", 39), "Home": ("Home", 36), "End": ("End", 35), "PageUp": ("PageUp", 33),
    "PageDown": ("PageDown", 34),
}

# 選択欄や日付の一覧は別の窓に描かれる。画像には写るが、クリックは下のページに届く（CDP では一覧を押せない）。
# :open を知らない古い Chrome では、入力先が一覧を持つ欄なら開いているとみなす。
# ponytail: closed な shadow root の中の欄は見えない
_JS_PICKER = """(() => {
  const get = (proto, name, of) => Object.getOwnPropertyDescriptor(proto, name).get.call(of);
  const active = r => get((r.nodeType === 9 ? Document : ShadowRoot).prototype, 'activeElement', r);
  let e = active(document);
  while (e && get(Element.prototype, 'shadowRoot', e) && active(get(Element.prototype, 'shadowRoot', e)))
    e = active(get(Element.prototype, 'shadowRoot', e));
  if (!e || !(e.localName === 'select' && !e.multiple && e.size <= 1 ||
      e.localName === 'input' && ['color', 'date', 'datetime-local', 'month', 'time', 'week'].includes(e.type))) return false;
  return !CSS.supports('selector(:open)') || Element.prototype.matches.call(e, ':open');
})()"""
_PICKER = "一覧が開いています。一覧は押せないので（押すと下のページに届きます）、↑↓ と Enter で選ぶか、Esc で閉じてください"
_CLOSED = "ブラウザが閉じています。「引き継ぐ」を押し直してください"
_BUSY = "ブラウザが応答していません。少し待ってからやり直してください"


def screen(holder_id: str) -> dict:
    """今の画面。持ち主でない相手には何も変えず、ほかのタブが持っていれば中身も返さない。"""
    if not SESSION.lock.acquire(timeout=WATCH_LOCK_TIMEOUT):
        return {"busy": True}
    try:
        mine = SESSION.is_holder(holder_id)
        state = {"running": SESSION.running(), "held": bool(SESSION.holder), "mine": mine}
        if not state["running"] or (state["held"] and not mine):
            return state
        if mine:
            SESSION.touch()
        try:
            with SESSION.gently(SHOT_TIMEOUT):
                if mine:
                    SESSION._follow_tabs()
                    SESSION.call("Page.bringToFront", SESSION.page)  # 後ろのタブは撮るのに時間がかかる
                state.update(_picture())
        except (Busy, BrowserError):
            return {"busy": True}
        if mine:
            # ponytail: ダイアログは自動で閉じる（confirm はキャンセル）。利用者が選べるようにするなら、開いたまま持つ
            state["dialogs"] = [m[:500] for _, m in SESSION.dialogs[:10]]
            SESSION.dialogs.clear()
        return state
    finally:
        SESSION.lock.release()


def _picture() -> dict:
    page = SESSION.page
    info = next((p for p in SESSION._pages() if p["targetId"] == SESSION.target), {})
    frame = SESSION.call("Page.getFrameTree", page)["frameTree"]["frame"]["id"]
    ctx = SESSION.call("Page.createIsolatedWorld", page, frameId=frame, worldName="ancilla")["executionContextId"]
    # 画像はスクロールバーを含む幅（innerWidth）。getLayoutMetrics の幅は含まないので、座標がずれる
    width, height = SESSION.call("Runtime.evaluate", page, contextId=ctx, returnByValue=True,
                                 expression="[innerWidth, innerHeight]")["result"]["value"]
    image = SESSION.call("Page.captureScreenshot", page, format="jpeg", quality=60)["data"]
    return {"url": info.get("url", ""), "title": info.get("title", ""), "width": width, "height": height, "image": image}


def _number(v: object, low: float, high: float) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and low <= v <= high


def _point(p: object) -> bool:
    return isinstance(p, list) and len(p) == 2 and all(_number(v, 0, MAX_COORD) for v in p)


def _invalid(action: object, data: dict) -> bool:
    if action in ("take", "release", "back", "reload"):
        return False
    if action == "open":
        url = data.get("url")
        return not (isinstance(url, str) and len(url) <= MAX_TEXT and is_web_url(url.strip()))
    if action == "mouse":
        path = data.get("path")
        return not (isinstance(path, list) and 1 <= len(path) <= MAX_PATH and all(map(_point, path)))
    if action == "wheel":
        return not (_point([data.get("x"), data.get("y")])
                    and all(_number(data.get(k), -MAX_COORD, MAX_COORD) for k in ("dx", "dy")))
    if action == "text":
        text = data.get("text")
        return not (isinstance(text, str) and 1 <= len(text) <= MAX_TEXT)
    if action == "key":
        key, shift = data.get("key"), data.get("shift", False)
        return not (isinstance(key, str) and key in _KEYS and isinstance(shift, bool) and (not shift or key == "Tab"))
    return True


def act(data: dict) -> tuple[int, dict]:
    """(HTTP の status, 本文)。take 以外は、引き継いだ id が要る。"""
    action = data.get("action")
    if not isinstance(action, str) or _invalid(action, data):
        return 400, {"error": "操作の指定が不正です"}
    if not SESSION.lock.acquire(timeout=ACT_LOCK_TIMEOUT):
        return 409, {"error": "ブラウザがほかの操作の途中です。少し待ってからやり直してください"}
    try:
        if action == "take":
            return _take()
        holder_id = data.get("id")
        if not isinstance(holder_id, str) or not SESSION.is_holder(holder_id):
            return 409, {"error": "この画面は引き継いでいません（別の画面に移ったか、閉じました）"}
        if action == "release":
            SESSION.forget()
            SESSION.holder = ""
            if SESSION.running():
                SESSION.touch()
            append_audit_log("browser", "release")
            return 200, {"ok": True}
        if not SESSION.running():  # navigate() は起動し直して持ち主を消すので、先に断る
            return 409, {"error": _CLOSED}
        SESSION.touch()
        return _input(action, data)
    finally:
        SESSION.lock.release()


def _take() -> tuple[int, dict]:
    try:
        SESSION.ensure()  # 起動し直すと close() が持ち主を消すので、id はこの後で入れる
    except BrowserError as e:
        return 503, {"error": str(e)}
    SESSION.forget()
    SESSION.holder = secrets.token_urlsafe(24)
    SESSION.takes += 1
    SESSION.touch()
    append_audit_log("browser", "take")
    return 200, {"ok": True, "id": SESSION.holder}


def _input(action: str, data: dict) -> tuple[int, dict]:
    """打った文字を含みうるので、例外の文は返さず、ログにも出さない（open だけは、開けない理由を返す）。"""
    try:
        with SESSION.gently(NAVIGATE_TIMEOUT + SETTLE_TIMEOUT if action == "open" else INPUT_TIMEOUT):
            if action == "open":
                url = data["url"].strip()
                u = urlsplit(url)
                append_audit_log("browser", vault.scrub(f"open {u.scheme}://{u.netloc.rsplit('@', 1)[-1]}"))
                SESSION.navigate(url)
            elif action == "back":
                history = SESSION.call("Page.getNavigationHistory", SESSION.page)
                if history["currentIndex"] > 0:
                    entry = history["entries"][history["currentIndex"] - 1]["id"]
                    SESSION.call("Page.navigateToHistoryEntry", SESSION.page, entryId=entry)
            elif action == "reload":
                SESSION.call("Page.reload", SESSION.page)
            elif action == "mouse":
                if _picker_open():
                    return 409, {"error": _PICKER}
                _mouse(data["path"])
            elif action == "wheel":
                SESSION.call("Input.dispatchMouseEvent", SESSION.page, type="mouseWheel", x=data["x"], y=data["y"],
                             deltaX=data["dx"], deltaY=data["dy"])
            elif action == "text":
                SESSION.call("Input.insertText", SESSION.page, text=data["text"])
            else:
                _key(data["key"], data.get("shift", False))
    except Busy:
        return 409, {"error": _BUSY}
    except BrowserError as e:
        return 400, {"error": str(e) if action == "open" else "操作できませんでした。画面を確かめてください"}
    except Exception as e:
        return 500, {"error": f"操作できませんでした（{type(e).__name__}）"}
    return 200, {"ok": True}


def _picker_open() -> bool:
    for session, frame in SESSION._frames():
        ctx = SESSION.call("Page.createIsolatedWorld", session, frameId=frame["id"], worldName="ancilla")["executionContextId"]
        r = SESSION.call("Runtime.evaluate", session, contextId=ctx, returnByValue=True, expression=_JS_PICKER)
        if r["result"].get("value") is not False:  # 調べられなければ押さない
            return True
    return False


def _mouse(path: list) -> None:
    def send(kind: str, point: list, **extra) -> None:
        SESSION.call("Input.dispatchMouseEvent", SESSION.page, type=kind, x=point[0], y=point[1], **extra)

    send("mouseMoved", path[0])
    try:
        send("mousePressed", path[0], button="left", buttons=1, clickCount=1)
        for point in path[1:]:
            send("mouseMoved", point, button="left", buttons=1)
    finally:
        if SESSION.ws is not None:  # 途中で失敗しても、ボタンを押したままにしない
            send("mouseReleased", path[-1], button="left", clickCount=1)


def _key(key: str, shift: bool) -> None:
    code, number = _KEYS[key]
    for kind in ("keyDown", "keyUp"):
        SESSION.call("Input.dispatchKeyEvent", SESSION.page, type=kind, key=key, code=code, windowsVirtualKeyCode=number,
                     modifiers=8 if shift else 0, **({"text": "\r"} if key == "Enter" and kind == "keyDown" else {}))
