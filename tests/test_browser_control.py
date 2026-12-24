"""WebUI からブラウザを引き継ぐ: エージェントを締め出す・画像は邪魔をしない・打った文字はどこにも残さない。"""

from __future__ import annotations

import base64
import json
import logging
import struct
import threading
import time

import httpx
import pytest
from loguru import logger

from ancilla_bot import vault
from ancilla_bot.api import server, tokens
from ancilla_bot.browser import control
from ancilla_bot.browser import session as bs
from ancilla_bot.browser import tools as bt
from ancilla_bot.core import agent_loop
from ancilla_bot.heartbeat import db
from ancilla_bot.llm.tool_adapter import ToolCallResult
from ancilla_bot.runtime import approval
from test_browser_pack import (  # noqa: F401  acting / filling / web は fixture
    LOGIN, SECRET, Caller, acting, all_audit, approve, audit, browser, call, clicks, filling, js, permits, ref,
    used, value_of, waiting, web,
)

FORM = """<style>body{margin:0}input,button,select{position:absolute;left:10px;width:200px;height:30px}</style>
<input id=t aria-label=Text style=top:10px><input id=p type=password aria-label=Pw style=top:50px>
<script>var n = 0</script><button onclick='n++' style=top:90px>Next</button>
<a href=/other target=_blank style='position:absolute;top:130px;left:10px'>NewTab</a>
<select id=s style=top:170px><option>one</option><option>two</option><option>three</option></select>
<button onclick='n += 100' style=top:225px>Under</button>
<button id=al onclick="alert('hello ' + t.value)" style=top:300px>Alert</button>
<div id=d style='position:absolute;top:350px;left:10px;width:300px;height:60px;background:#ccc'>drag</div>
<div style='position:absolute;top:3000px'>bottom</div>
<script>var drag = [], down = false, enters = 0;
d.onmousedown = e => { down = true; drag = [e.clientX] }; onmousemove = e => { if (down) drag.push(e.clientX) };
onmouseup = () => down = false; t.onkeydown = e => { if (e.key === 'Enter') enters++ }</script>"""


@pytest.fixture(autouse=True)
def _released():
    yield
    bs.SESSION.close()


def do(action, holder="", **kwargs):
    return control.act({"action": action, "id": holder, **kwargs})


def take():
    status, body = do("take")
    assert status == 200
    return body["id"]


def ok(action, holder, **kwargs):
    status, body = do(action, holder, **kwargs)
    assert status == 200, body


def center(selector):
    x, y = json.loads(js(f"(r => JSON.stringify([r.x + r.width / 2, r.y + r.height / 2]))"
                         f"(document.querySelector('{selector}').getBoundingClientRect())"))
    return [x, y]


def click_at(holder, selector):
    ok("mouse", holder, path=[center(selector)])


def until(check, timeout=8):
    end = time.monotonic() + timeout
    while not (value := check()):
        assert time.monotonic() < end, "時間切れ"
        time.sleep(0.1)
    return value


def jpeg_size(image):
    data = base64.b64decode(image)
    at = data.find(b"\xff\xc0")
    at = at if at >= 0 else data.find(b"\xff\xc2")
    height, width = struct.unpack(">HH", data[at + 5:at + 9])
    return width, height


def elsewhere(fn):
    """別のスレッドで呼ぶ（SESSION.lock は RLock なので、同じスレッドでは待たされない）。"""
    out = []
    t = threading.Thread(target=lambda: out.append(fn()), daemon=True)
    t.start()
    t.join(20)
    return out[0]


def open_form(web):
    web.pages["/form"] = FORM
    web.pages["/other"] = "<p>other tab</p>"
    assert "Next" in bt.browser_open(web.url("/form"))


# ---- 入力の検査（ブラウザは要らない）----


@pytest.mark.parametrize("data", [
    {}, {"action": 1}, {"action": "quit"}, {"action": "open", "url": "file:///etc/passwd"}, {"action": "open", "url": 1},
    {"action": "mouse", "path": []}, {"action": "mouse", "path": [[1, 1]] * 201}, {"action": "mouse", "path": [[1]]},
    {"action": "mouse", "path": [[True, 1]]}, {"action": "mouse", "path": [[float("nan"), 1]]},
    {"action": "mouse", "path": [[float("inf"), 1]]}, {"action": "mouse", "path": [[-1, 1]]}, {"action": "mouse", "path": [["1", 1]]},
    {"action": "wheel", "x": 1, "y": 1, "dx": 0}, {"action": "wheel", "x": 1, "y": 1, "dx": 0, "dy": float("-inf")},
    {"action": "text", "text": ""}, {"action": "text", "text": "a" * 4001}, {"action": "text", "text": 1},
    {"action": "key", "key": "F5"}, {"action": "key", "key": ["Enter"]}, {"action": "key", "key": "Enter", "shift": True},
    {"action": "key", "key": "Tab", "shift": 1},
])
def test_bad_input_is_refused(data):
    assert control.act(data)[0] == 400 and not bs.SESSION.running()


def test_only_the_holder_may_act():
    for holder in (None, "", "x", "日本語", 1):
        assert control.act({"action": "reload", "id": holder})[0] == 409
        assert control.act({"action": "release", "id": holder})[0] == 409
    assert control.screen("") == {"running": False, "held": False, "mine": False}


# ---- 実際のブラウザ ----


@browser
def test_the_agent_is_refused_while_the_user_holds_the_browser(filling, monkeypatch):
    web = filling
    vault.put("pw", SECRET, "", [web.url("")])
    web.pages["/form"] = FORM
    bt.browser_open(web.url("/form"))
    old = {"Next": ref("Next"), "Text": ref("Text"), "Pw": ref("Pw")}
    run_id, _, caller = waiting(monkeypatch, "browser_click", ref=old["Next"])  # 引き継ぐ前の承認カード
    later, _, caller2 = waiting(monkeypatch, "browser_click", ref=old["Next"])

    holder = take()
    timer, requests, pending = bs.SESSION.timer, len(web.requests), len(db.list_pending_approvals())
    refused = [
        bt.browser_open(web.url("/form?again")), bt.browser_read(),
        call("browser_click", ref=old["Next"]), call("browser_type", ref=old["Text"], text="agent"),
        call("browser_fill_secret", ref=old["Pw"]),
        bt.browser_click(old["Next"]), bt.browser_type(old["Text"], "agent"), bt.browser_fill_secret(old["Pw"]),
    ]
    for out in refused:
        assert "利用者がブラウザを操作中です" in str(out) and "waiting_input" in str(out), out
    assert bs.SESSION.timer is timer and len(web.requests) == requests
    assert len(db.list_pending_approvals()) == pending and not permits() and not used()
    assert "利用者がブラウザを操作中" in approve(run_id, caller)  # 引き継いでいる間の承認
    assert clicks() == 0 and value_of("#t") == "" and value_of() == "" and not permits()

    ok("release", holder)
    assert "古くなっています" in str(call("browser_click", ref=old["Next"]))  # 引き継ぐ前の番号
    assert "画面の内容が変わった" in approve(later, caller2) and clicks() == 0  # 引き継ぐ前のカードでも操作しない
    assert "Next" in bt.browser_read()
    assert "押しました" in str(call("browser_click", ref=ref("Next"))) and clicks() == 1  # 承認で作った許可は残る


@browser
def test_one_holder_at_a_time_and_others_change_nothing(acting):
    open_form(acting)
    first = take()
    second = take()
    assert first != second and do("reload", first)[0] == 409 and do("release", first)[0] == 409
    for holder in ("", first):
        assert control.screen(holder) == {"running": True, "held": True, "mine": False}
    assert control.screen(second)["image"]
    ok("release", second)

    bt.browser_read()
    bs.SESSION.dialogs.append(("alert", "kept"))
    js("void window.open('/other')")
    time.sleep(0.5)
    before = (dict(bs.SESSION.refs), list(bs.SESSION.dialogs), list(bs.SESSION.tabs), bs.SESSION.page, bs.SESSION.timer)
    seen = control.screen("")  # 前のタブは後ろに回っているので、撮れないことがある（それでも何も変えない）
    assert seen.get("busy") or (not seen["held"] and "dialogs" not in seen)
    assert before == (bs.SESSION.refs, bs.SESSION.dialogs, bs.SESSION.tabs, bs.SESSION.page, bs.SESSION.timer)
    assert bs.SESSION.running()


@browser
def test_the_picture_and_clicks_use_css_pixels(acting):
    acting.pages["/small"] = ("<script>var n = 0</script><button onclick='n++' style='position:fixed;right:2px;top:200px;"
                              "width:8px;height:8px;padding:0'></button><div style=height:3000px>tall</div>")
    bt.browser_open(acting.url("/small"))
    bs.SESSION.call("Emulation.setDeviceMetricsOverride", bs.SESSION.page, width=800, height=600, deviceScaleFactor=2, mobile=False)
    holder = take()
    shown = control.screen(holder)
    assert (shown["width"], shown["height"]) == (800, 600)  # スクロールバーも画像に入る
    assert jpeg_size(shown["image"]) == (1600, 1200)
    click_at(holder, "button")
    until(lambda: clicks() == 1)


@browser
def test_the_user_can_do_everything(acting):
    web = acting
    open_form(web)
    holder = take()
    shown = control.screen(holder)
    assert shown["url"] == web.url("/form") and shown["dialogs"] == [] and shown["mine"]

    click_at(holder, "button")
    until(lambda: clicks() == 1)
    click_at(holder, "#t")
    ok("text", holder, text="日本語の入力")
    assert value_of("#t") == "日本語の入力"
    ok("key", holder, key="Backspace")
    ok("key", holder, key="Enter")
    assert value_of("#t") == "日本語の入" and js("enters") == 1
    ok("key", holder, key="Tab")
    assert js("document.activeElement.id") == "p"
    ok("key", holder, key="Tab", shift=True)
    assert js("document.activeElement.id") == "t"

    ok("mouse", holder, path=[[20, 380], [60, 380], [120, 380]])
    assert until(lambda: js("drag.length >= 3 && drag[drag.length - 1] - drag[0]")) == 100
    ok("wheel", holder, x=600, y=400, dx=0, dy=500)
    until(lambda: js("scrollY") > 0)
    js("scrollTo(0, 0)")

    # ドロップダウン: 押すと開いて画像に出る。一覧の行は押せない（下のボタンに届いてしまうので断る）。キーで選ぶ
    closed = control.screen(holder)["image"]
    click_at(holder, "#s")
    time.sleep(0.5)
    assert control.screen(holder)["image"] != closed
    status, body = do("mouse", holder, path=[[110, 237]])
    assert status == 409 and "一覧が開いています" in body["error"] and clicks() == 1
    ok("key", holder, key="ArrowDown")
    ok("key", holder, key="Enter")
    assert until(lambda: value_of("#s") == "two")
    click_at(holder, "#d")  # 閉じた後は、また押せる

    click_at(holder, "#al")
    assert until(lambda: control.screen(holder).get("dialogs")) == ["hello 日本語の入"]
    assert control.screen(holder)["dialogs"] == []

    click_at(holder, "a")
    until(lambda: control.screen(holder).get("url") == web.url("/other"))
    ok("open", holder, url=web.url("/form?q=1"))
    ok("back", holder)
    until(lambda: control.screen(holder).get("url") == web.url("/other"))
    ok("reload", holder)


@browser
def test_the_user_can_type_into_a_frame_of_another_site(acting):
    acting.pages["/in"] = "<input id=j style='position:absolute;top:0;left:0;width:200px;height:50px'>"
    acting.pages["/framed"] = "<iframe src='http://b.test:PORT/in' style='position:absolute;top:0;left:0'></iframe>"
    bt.browser_open(acting.url("/framed"))
    holder = take()
    ok("mouse", holder, path=[[30, 20]])
    ok("text", holder, text="4242")
    frame = until(lambda: next(iter(bs.SESSION.frames), None))
    assert bs.SESSION.call("Runtime.evaluate", frame, expression="j.value", returnByValue=True)["result"]["value"] == "4242"


@browser
def test_open_refuses_internal_addresses_and_take_starts_the_browser(acting, monkeypatch):
    bs.SESSION.close()
    monkeypatch.setattr(bs, "IDLE_SEC", 3.0)
    holder = take()
    assert bs.SESSION.running()
    status, body = do("open", holder, url=acting.internal.url("/secret", "127.0.0.2"))
    assert status == 400 and "内側のアドレス" in body["error"] and acting.internal.connections == 0
    until(lambda: not bs.SESSION.running() and not bs.SESSION.holder, 30)  # 持ち主は close() の最後に消える
    assert bs.SESSION.holder == "" and do("reload", holder)[0] == 409
    assert control.screen(holder) == {"running": False, "held": False, "mine": False}


@browser
def test_a_dead_browser_stays_held_and_open_does_not_restart_it(acting):
    holder = take()
    bs.SESSION.proc.kill()
    bs.SESSION.proc.wait(10)
    assert do("open", holder, url=acting.url("/go"))[0] == 409 and not bs.SESSION.running()
    assert "利用者がブラウザを操作中" in bt.browser_open(acting.url("/go"))
    ok("release", holder)
    assert "Next" in bt.browser_open(acting.url("/go"))


@browser
def test_screen_is_busy_while_the_agent_works_or_fills(filling, monkeypatch):
    web = filling
    web.pages["/login"] = LOGIN
    vault.put("pw", SECRET, "", [web.url("")])
    bt.browser_open(web.url("/login"))
    with bs.SESSION.lock:
        start = time.monotonic()
        assert elsewhere(lambda: control.screen("")) == {"busy": True}
        assert time.monotonic() - start < 2.0

    seen = []
    real = vault.resolve

    def resolve(*args, **kwargs):
        seen.append(elsewhere(lambda: control.screen("")))  # 値を入れている最中
        return real(*args, **kwargs)

    monkeypatch.setattr(vault, "resolve", resolve)
    run_id, _, caller = waiting(monkeypatch, "browser_fill_secret", ref=ref("Pw"))
    approve(run_id, caller)
    assert seen == [{"busy": True}] and value_of() == SECRET


@browser
@pytest.mark.parametrize("held", [False, True])
def test_a_busy_page_never_closes_the_browser(acting, monkeypatch, held):
    monkeypatch.setattr(control, "INPUT_TIMEOUT", 1.0)
    bt.browser_open(acting.url("/go"))
    holder = take() if held else ""
    proc = bs.SESSION.proc
    js("setTimeout(() => { const end = Date.now() + 8000; while (Date.now() < end) {} }, 100)")
    time.sleep(0.3)
    start = time.monotonic()
    assert control.screen(holder) == {"busy": True}
    assert time.monotonic() - start < control.SHOT_TIMEOUT + 1.5
    if held:
        assert do("mouse", holder, path=[[5, 5]])[0] == 409  # 入力も、閉じずに断る
    assert control.screen(holder) == {"busy": True} or bs.SESSION.running()
    time.sleep(max(0, 8.5 - (time.monotonic() - start)))
    assert bs.SESSION.running() and bs.SESSION.proc is proc
    if held:
        assert control.screen(holder)["image"]
        ok("release", holder)
    assert "Next" in bt.browser_read()


@browser
def test_typed_text_is_kept_nowhere(acting, monkeypatch, caplog):
    web, marker, second = acting, "UserMarker7Qk9", "PwMarker3Zt5"
    web.pages["/post"] = """<form method=post action=/done><input name=t id=t style='position:absolute;top:0;left:0'>
<input name=p type=password id=p style='position:absolute;top:60px;left:0'></form><button style='position:absolute;top:120px'>Next</button>"""
    bs.SESSION.close()  # websockets は、つないだときのログの段を覚えるので、DEBUG にしてから開き直す
    caplog.set_level(logging.DEBUG)
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE")
    answers = []
    try:
        bt.browser_open(web.url("/post"))
        holder = take()
        for selector, text in (("#t", marker), ("#p", second)):
            click_at(holder, selector)
            answers.append(do("text", holder, text=text))
        assert value_of("#t") == marker and value_of("#p") == second
        ok("release", holder)

        caller = Caller(ToolCallResult("browser_read", {}, "t", None, None, "", {
            "role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "browser_read", "arguments": "{}"}}]}))
        monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
        agent_loop.run_agent_loop_with_tools("read", source="webui")
        js("document.forms[0].submit()")  # 送ると、Chrome は入力の履歴を書く
        bs.SESSION.settle()
        bs.SESSION.close()
    finally:
        logger.remove(sink)
    logged = "\n".join(lines) + "\n".join(f"{r.name} {r.getMessage()}" for r in caplog.records)
    with db._conn() as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        dump = "\n".join(str(tuple(row)) for t in tables for row in c.execute(f'SELECT * FROM "{t}"').fetchall())
    model = json.dumps(caller.seen, ensure_ascii=False, default=str)
    assert "（入力あり）" in model and "take" in all_audit() and "release" in audit()
    for needle in (marker, second):
        assert not [k for k, text in {"db": dump, "log": logged, "audit": all_audit(), "model": model,
                                      "answers": str(answers), "approval": str(approval.list_pending())}.items() if needle in text]
        profile = [p.name for p in bs.profile_dir().rglob("*") if p.is_file() and needle.encode() in p.read_bytes()]
        assert not profile, profile


@browser
def test_audit_has_no_positions_text_or_full_urls(acting):
    holder = take()
    ok("open", holder, url=acting.url("/go?token=AuditMarker"))
    ok("mouse", holder, path=[[123, 45]])
    ok("text", holder, text="AuditText")
    ok("key", holder, key="Enter")
    ok("release", holder)
    assert audit() == ["take", f"open http://a.test:{acting.port}", "release"]


# ---- HTTP ----


@pytest.fixture
def api():
    db.ensure_schema()
    srv = server.make_server("127.0.0.1", 0, lambda m, i, **kw: "")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
    srv.shutdown()
    srv.server_close()


def auth(name, role):
    return {"Authorization": f"Bearer {tokens.create_api_token(name, role)}"}


def test_http_needs_the_operate_role(api):
    url = api + "/browser"
    for headers, status in (({}, 401), (auth("r", "read"), 403), (auth("a", "agent"), 403)):
        assert httpx.get(url, headers=headers).status_code == status
        assert httpx.post(url, headers=headers, json={"action": "take"}).status_code == status
    assert not bs.SESSION.running()


def test_http_without_a_browser_and_bad_bodies(api, monkeypatch):
    url, headers = api + "/browser", auth("o", "operate")
    assert httpx.post(url, headers=headers, content=b"[1]").status_code == 400
    assert httpx.post(url, headers=headers, content=b"{").status_code == 400
    assert httpx.post(url, headers=headers, content=b" " * (32 * 1024 + 1)).status_code == 413
    monkeypatch.setattr(bs, "find_browser", lambda: None)
    for r in (httpx.get(url, headers=headers), httpx.post(url, headers=headers, json={"action": "take"})):
        assert r.status_code == 404 and "Chrome" in r.json()["error"]
    assert httpx.get(api + "/me", headers=headers).json()["browser"] is False


@browser
def test_http_take_look_and_release(api, capfd, caplog):
    url, headers = api + "/browser", auth("o", "operate")
    caplog.set_level(logging.DEBUG)
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE")
    try:
        assert httpx.get(url, headers=headers).json() == {"running": False, "held": False, "mine": False}
        assert httpx.post(url, headers=headers, json={"action": "text", "text": "a"}).status_code == 409
        assert httpx.post(url, headers=headers, json={"action": "text", "text": 1}).status_code == 400
        taken = httpx.post(url, headers=headers, json={"action": "take"}, timeout=40)
        holder = taken.json()["id"]
        mine = httpx.get(url, headers=headers | {"X-Browser-Holder": holder})
        assert mine.json()["mine"] and mine.json()["image"]
        assert httpx.get(url, headers=headers).json()["mine"] is False
        released = httpx.post(url, headers=headers, json={"action": "release", "id": holder})
        assert released.status_code == 200
        for r in (taken, mine, released):
            assert r.headers["cache-control"] == "no-store"
    finally:
        logger.remove(sink)
    out = capfd.readouterr()
    assert holder not in "".join(lines) + caplog.text + out.out + out.err + all_audit()


@browser
def test_the_users_dialogs_do_not_reach_the_agent(acting):
    open_form(acting)
    holder = take()
    js("setTimeout(() => alert('typed DialogMarker'), 0)")
    time.sleep(0.3)
    ok("release", holder)
    assert bs.SESSION.dialogs == [] and "DialogMarker" not in bt.browser_click(999999) + bt.browser_read()
