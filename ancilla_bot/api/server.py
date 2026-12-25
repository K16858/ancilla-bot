from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qsl, unquote, urlsplit

from loguru import logger

from ancilla_bot import pages
from ancilla_bot import packs, vault
from ancilla_bot.api.voice_common import VoiceError
from ancilla_bot.api import activity_api, agent_api, board_api, connections_api, inbox_api, onboarding_api, settings_api, stt_client, tokens, tts_client, v1, webui
from ancilla_bot.assistant import timers
from ancilla_bot.core import conversation
from ancilla_bot.core.cancel import request_cancel
from ancilla_bot.core.conversation import TEXT_CHANNELS
from ancilla_bot.core.conversation import UnknownThread
from ancilla_bot.core.execution import ConversationBusy, get_runtime
from ancilla_bot.heartbeat import db
from ancilla_bot.notifications import store as notif_store
from ancilla_bot.runtime import approval, rules
from ancilla_bot.runtime.capability import effect_for
from ancilla_bot.runtime.policy import approval_mode

SSE_POLL_SEC = 2.0
SSE_HEARTBEAT_SEC = 15.0
MAX_VOICE_AUDIO_BYTES = 10 * 1024 * 1024
MAX_BODY_BYTES = 64 * 1024 * 1024  # 認証の後に読む本文の上限。画像4枚つきのチャット（base64）が入る大きさ
DRAIN_ON_REJECT_BYTES = 64 * 1024  # 断るとき、これ以下の本文は読み捨ててから答える（読まずに閉じると RST で答えが届かないことがある）
MAX_TTS_TEXT_CHARS = 1000
VAULT_BODY_LIMIT = 16 * 1024  # 値の上限（8 KiB）に JSON の分を足した大きさ
AGENT_BODY_LIMIT = 64 * 1024  # 外のエージェントの本文（4000 文字まで）には十分な大きさ
BROWSER_BODY_LIMIT = 32 * 1024  # 打つ文字（4000 文字まで）には十分な大きさ

_stream_cond = threading.Condition()
_stream_gen = 0


def notify_stream_change(*_args) -> None:
    global _stream_gen
    with _stream_cond:
        _stream_gen += 1
        _stream_cond.notify_all()


def _peer(handler: BaseHTTPRequestHandler) -> str:
    return handler.client_address[0]


def _is_loopback(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


# 逆プロキシが付ける見出し。付いていれば、つないだ相手（プロキシ）の先にいる本当の相手は見えない
_PROXY_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP", "Via")


def _from_core_machine(handler: BaseHTTPRequestHandler) -> bool:
    """Core を動かしているマシンからの直の要求か（同じマシンの逆プロキシ越しは含めない）。"""
    # ponytail: 転送の見出しを何も付けないプロキシ（nginx の proxy_pass だけ等）は見分けられない。docs/https.md に書いた
    return _is_loopback(_peer(handler)) and not any(h in handler.headers for h in _PROXY_HEADERS)


# コードの連続失敗の数え方は tokens.code_fail（Node 用コードと共通）
_LOGIN_BODY_LIMIT = 4096


def make_server(
    host: str,
    port: int,
    handler: Callable[..., str],
    *,
    cancel_handler: Callable[[], bool] | None = None,
    job_cancel_handler: Callable[[], bool] | None = None,
    start_loops_handler: Callable[[], bool] | None = None,
    companion_handler: Callable[..., dict[str, Any]] | None = None,
    companion_end_handler: Callable[[str], bool] | None = None,
) -> ThreadingHTTPServer:
    tokens.ensure_local_token()  # CLI・チャットボットが従来パスで使うトークン
    # ThreadingHTTPServer は接続ごとにスレッド（daemon）を使うので、SSE が他のリクエストを塞がない
    class ChatHandler(BaseHTTPRequestHandler):
        def _json(self, status: int, payload) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            except ConnectionError as e:  # Windows では、相手が途中でやめると ConnectionAbortedError
                logger.debug("client closed connection before response was sent: {}", e)

        def _browser(self, make) -> None:
            """make() は (status, dict)。画面の画像が入るので、どこにも残させない。"""
            from ancilla_bot.browser.session import find_browser

            if find_browser() is None:
                status, payload = 404, {"error": "この Core のマシンには Chrome / Chromium が無いので、ブラウザは使えません"}
            else:
                status, payload = make()
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8", errors="replace")
            self._serve_static((status, "application/json; charset=utf-8", body, "no-store"))

        def _auth_status(self, need: str) -> int | None:
            """Bearer トークンを検証する（答えは返さない）。足りれば None、足りなければ 401 / 403。"""
            auth = self.headers.get("Authorization", "")
            info = tokens.verify_api_token_info(auth[7:].strip()) if auth[:7].lower() == "bearer " else None
            role = info[1] if info else None
            self._token_name = info[0] if info else ""
            self._role = role
            if role is None:
                return 401
            if role not in {"read": ("read", "operate"), "operate": ("operate",), "agent": ("agent",)}.get(need, ()):
                return 403  # agent ロールは /api/v1/agent/ だけ。read / operate は agent の入口に入れない
            return None

        def _authorized(self, need: str) -> bool:
            """Bearer トークンを検証し、足りなければ 401 / 403 を返して False。"""
            status = self._auth_status(need)
            if status is not None:
                self._json(status, {"error": "unauthorized" if status == 401 else "forbidden"})
            return status is None

        def _gate(self, v1_path: bool, need: str) -> bool:
            return self._authorized(need)  # 従来のエンドポイントも v1 と同じ（同じマシンでもトークンが要る）

        def _serve_static(self, resolved: tuple[int, str, bytes, str]) -> None:
            status, ctype, body, cache = resolved
            try:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache)
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:
                pass

        def do_GET(self):
            u = urlsplit(self.path)
            is_v1 = u.path.startswith("/api/v1/")
            if u.path in ("/", "/ui", "/companion"):  # WebUI / Companion の入口
                target = "/companion/" if u.path == "/companion" else "/ui/"
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if u.path.startswith("/ui/"):  # 静的ファイル。トークン不要
                self._serve_static(webui.resolve(u.path))
                return
            if u.path.startswith("/companion/"):  # Companion 静的ファイル。トークン不要
                self._serve_static(webui.resolve_companion(u.path))
                return
            if u.path == "/health":  # 生存確認だけ（{"ok": true}）。外部の死活監視用にトークン不要
                self._json(200, {"ok": True})
                return
            if u.path.startswith("/api/v1/agent/"):  # 外のエージェント用。ほかの入口とは別の role で守る
                if self._authorized("agent"):
                    self._json(*agent_api.get(self._token_name, u.path, dict(parse_qsl(u.query))))
                return
            if not self._gate(is_v1, "read"):
                return
            if not is_v1:
                if u.path != "/health":
                    self.send_error(404)
                else:
                    self._json(200, {"ok": True})
                return
            if u.path == "/api/v1/settings":
                if self._authorized("operate"):
                    self._json(200, settings_api.list_settings())
                return
            if u.path == "/api/v1/browser":
                if self._authorized("operate"):
                    from ancilla_bot.browser import control

                    # 引き継ぎの id はクエリに置かない（逆プロキシのアクセスログに残る）
                    self._browser(lambda: (200, control.screen(self.headers.get("X-Browser-Holder", ""))))
                return
            if u.path == "/api/v1/onboarding":
                if self._authorized("operate"):
                    self._json(200, onboarding_api.onboarding())
                return
            q = dict(parse_qsl(u.query))
            if u.path == "/api/v1/me":
                auth = self.headers.get("Authorization", "")
                from ancilla_bot.browser.session import find_browser
                from ancilla_bot.homelab.inventory import inventory_path

                self._json(200, {"name": self._token_name, "role": tokens.verify_api_token(auth[7:].strip()), "approval_mode": approval_mode(),
                                 "homelab": inventory_path().is_file(),  # 画面は homelab.yaml が無ければ HomeLab の項目を出さない
                                 "browser": find_browser() is not None})
                return
            if u.path == "/api/v1/stream":
                self._stream(q)
                return
            if u.path == "/api/v1/tasks":
                self._json(*inbox_api.list_tasks(q.get("all", "").lower() in ("1", "true", "yes")))
                return
            if u.path == "/api/v1/routines":
                self._json(*inbox_api.list_routines())
                return
            if u.path == "/api/v1/board" or u.path.startswith("/api/v1/board/"):
                self._json(*board_api.get(u.path, q))
                return
            if u.path == "/api/v1/activity":
                self._json(*activity_api.activity(q.get("kind", ""), q.get("limit", "")))
                return
            if u.path == "/api/v1/connections":
                self._json(*connections_api.list_connections(self._role == "operate"))
                return
            if u.path == "/api/v1/vault":
                if self._authorized("operate"):  # 値は返さない（名前・用途・使ってよい先だけ）
                    self._json(200, vault.list_items())
                return
            if u.path == "/api/v1/mail/owner":  # {address, verified}。コードは含まない
                from ancilla_bot.mail import agent as agent_mail

                self._json(200, agent_mail.owner_status())
                return
            if u.path == "/api/v1/approval-rules":
                if self._authorized("read"):  # 見るのは read でよい（秘密ではない）。作成・削除は operate
                    self._json(200, {"rules": rules.list_rules(), "permits": rules.list_permits()})
                return
            if u.path == "/api/v1/drafts":
                if self._authorized("read"):
                    from ancilla_bot.skills import drafts

                    self._json(200, drafts.list_drafts())
                return
            if u.path == "/api/v1/memories":
                self._json(200, db.list_active_memories(q.get("q", ""), q.get("kind", "")))
                return
            if u.path == "/api/v1/pages":
                self._json(200, pages.list_pages())
                return
            m = re.fullmatch(r"/api/v1/pages/([^/]+)", u.path)
            if m:
                page = pages.get_page(unquote(m[1]))
                self._json(200 if page else 404, page or {"error": "not found"})
                return
            if u.path == "/api/v1/threads":
                self._json(200, {"threads": db.list_threads()})
                return
            m = re.fullmatch(r"/api/v1/threads/(\d+)/messages", u.path)
            if m:
                tid = int(m[1])
                try:
                    msgs = conversation.thread_messages(tid)
                except UnknownThread:
                    self._json(404, {"error": "thread not found"})
                else:
                    self._json(200, {"thread": db.get_thread(tid), "messages": msgs})
                return
            self._json(*v1.route(u.path, q))

        def _stream(self, q: dict[str, str]) -> None:
            raw = self.headers.get("Last-Event-ID") or q.get("after") or ""
            try:
                pack_polls = packs.stream_open(raw)  # Pack（HomeLab など）の SSE 源
            except ValueError as e:
                self._json(400, {"error": str(e)})
                return
            raw_notif = q.get("after_notification") or ""
            try:
                notif_cursor = int(raw_notif) if raw_notif else notif_store.last_notification_id()
            except ValueError:
                self._json(400, {"error": "after_notification は整数で指定してください"})
                return
            asig = approval.signature()
            tsig = timers.signature()
            seen_firing = {t["id"] for t in timers.list_timers() if t["status"] == "firing"}
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            last_write = time.monotonic()

            def send(text: str) -> None:
                nonlocal last_write
                self.wfile.write(text.encode("utf-8"))
                self.wfile.flush()
                last_write = time.monotonic()

            try:
                send(": connected\n\n")
                while True:
                    with _stream_cond:
                        gen = _stream_gen
                    for poll in pack_polls:
                        for chunk in poll():
                            send(chunk)
                    new_asig = approval.signature()
                    if new_asig != asig:
                        asig = new_asig
                        send("event: approvals_changed\ndata: {}\n\n")
                    for n in notif_store.notifications_after(notif_cursor):
                        notif_cursor = n["id"]
                        send(f"event: notification\ndata: {json.dumps(n, ensure_ascii=False)}\n\n")
                    new_tsig = timers.signature()
                    if new_tsig != tsig:
                        tsig = new_tsig
                        payload = timers.list_timers_payload()
                        current_firing = {t["id"] for t in payload["timers"] if t["status"] == "firing"}
                        for t in payload["timers"]:
                            if t["status"] == "firing" and t["id"] not in seen_firing:
                                send(f"event: timer_fired\ndata: {json.dumps(t, ensure_ascii=False)}\n\n")
                        seen_firing = current_firing
                        send(f"event: timers_changed\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n")
                    if time.monotonic() - last_write >= SSE_HEARTBEAT_SEC:
                        send(": heartbeat\n\n")
                    with _stream_cond:
                        if _stream_gen == gen:
                            _stream_cond.wait(timeout=SSE_POLL_SEC)
            except OSError:  # 切断（BrokenPipe / ConnectionReset / Abort）
                return

        def _read_body(self, need: str, limit: int | None = None, too_big: str = "本文が大きすぎます") -> bytes | None:
            """見出しだけで認証してから本文を読む（認証の前に大きな本文を読まない）。断ったら答えを返して None。"""
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length < 0:
                    raise ValueError
            except ValueError:
                self.close_connection = True
                self.send_error(400, "Bad Request")
                return None
            status = self._auth_status(need)
            if status is None and length > (MAX_BODY_BYTES if limit is None else limit):
                status = 413
            if status is None:
                return self.rfile.read(length)
            if length <= DRAIN_ON_REJECT_BYTES:
                self.rfile.read(length)
            else:
                self.close_connection = True  # 読まずに切る
            self._json(status, {"error": {401: "unauthorized", 403: "forbidden"}.get(status, too_big)})
            return None

        def _parse_json_dict(self, raw: bytes) -> dict | None:
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                self._json(400, {"error": "不正な JSON です"})
                return None
            if not isinstance(data, dict):
                self._json(400, {"error": "JSON object を指定してください"})
                return None
            return data

        def do_POST(self):
            u = urlsplit(self.path)
            is_v1 = u.path.startswith("/api/v1/")
            if u.path == "/api/v1/voice/stt":
                self._handle_voice_stt(u)
                return
            if u.path == "/api/v1/login":  # トークン不要（本文を読む前に認証する他の経路とは別に、小さな上限で読む）
                self._handle_login()
                return
            if u.path == "/api/v1/vault":  # 値の入力。Core のマシンの画面からだけ受ける
                raw = self._read_body("operate", VAULT_BODY_LIMIT)
                if raw is None:
                    return
                if not _from_core_machine(self):
                    self._json(403, {"error": "保管庫に値を入れられるのは、Core を動かしているマシンだけです（そこの WebUI か、ancilla vault set）"})
                    return
                data = self._parse_json_dict(raw)
                if data is not None:
                    try:
                        vault.put(*(x if isinstance(x, str) else "" for x in (data.get("name"), data.get("value"), data.get("purpose"))),
                                  data["destinations"] if isinstance(data.get("destinations"), list) else [])
                    except vault.VaultError as e:
                        self._json(400, {"error": str(e)})
                    else:
                        self._json(200, {"ok": True, "name": data["name"]})
                return
            if u.path in ("/api/v1/mail/owner", "/api/v1/mail/owner/confirm"):  # 持ち主のアドレスの確認。設定 API では変えられない
                raw = self._read_body("operate", 4096)
                if raw is None:
                    return
                if not _from_core_machine(self):
                    self._json(403, {"error": "持ち主のアドレスを確認できるのは、Core を動かしているマシンだけです"})
                    return
                data = self._parse_json_dict(raw)
                if data is not None:
                    from ancilla_bot.mail import agent as agent_mail

                    confirm = u.path.endswith("/confirm")
                    try:
                        val = data.get("code" if confirm else "address")
                        if not isinstance(val, str):
                            raise agent_mail.MailError("code か address を文字列で指定してください。")
                        addr = agent_mail.confirm_owner(val) if confirm else agent_mail.request_owner(val)
                    except (agent_mail.MailError, OSError) as e:
                        self._json(400, {"error": str(e) if isinstance(e, agent_mail.MailError) else "メールの操作に失敗しました"})
                    else:
                        self._json(200, {"ok": True, "address": addr, "verified": confirm})
                return
            if u.path.startswith("/api/v1/agent/"):
                raw = self._read_body("agent", AGENT_BODY_LIMIT)
                data = self._parse_json_dict(raw) if raw is not None else None
                if data is not None:
                    self._json(*agent_api.post(self._token_name, u.path, data, stop_running=job_cancel_handler))
                return
            if u.path == "/api/v1/browser":
                raw = self._read_body("operate", BROWSER_BODY_LIMIT)
                data = self._parse_json_dict(raw) if raw is not None else None
                if data is not None:
                    from ancilla_bot.browser import control

                    self._browser(lambda: control.act(data))
                return
            raw = self._read_body("operate")
            if raw is None:
                return
            if u.path == "/api/v1/voice/tts":
                self._handle_voice_tts(raw)
                return
            if u.path == "/api/v1/llm/test":
                self._json(*onboarding_api.llm_test(start_loops_handler))
                return

            if (u.path == "/cancel" and not is_v1) or u.path == "/api/v1/chat/cancel":
                if cancel_handler is not None:
                    cancelled = cancel_handler()
                else:
                    request_cancel()
                    cancelled = True
                self._json(200, {"ok": True, "cancelled": bool(cancelled)})
                return
            if u.path == "/api/v1/companion/chat":
                data = self._parse_json_dict(raw)
                if data is None:
                    return
                message = data.get("message")
                if not isinstance(message, str) or not message.strip():
                    self._json(400, {"error": "message は必須です"})
                    return
                session_id = str(data.get("session_id") or "").strip() or "default"
                reset_pending = bool(data.get("reset_pending", False))
                chat_fn = companion_handler or conversation.companion_chat
                try:
                    res = chat_fn(
                        message.strip(),
                        session_id=session_id,
                        reset_pending=reset_pending,
                    )
                except ConversationBusy:
                    self._json(409, {"ok": False, "error": "conversation busy"})
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                else:
                    self._json(200, res)
                return
            if u.path == "/api/v1/companion/session/end":
                data = self._parse_json_dict(raw)
                if data is None:
                    return
                session_id = str(data.get("session_id") or "").strip() or "default"
                end_fn = companion_end_handler or (lambda sid: conversation.end_session())
                ended = bool(end_fn(session_id))
                self._json(200, {"ok": True, "ended": ended, "session_id": session_id})
                return
            if u.path.startswith("/api/v1/board/"):
                data = self._parse_json_dict(raw)
                if data is not None:
                    self._json(*board_api.post(u.path, data))
                return
            m = re.fullmatch(r"/api/v1/tasks/(\d+)/(reply|cancel)", u.path)
            if m:
                if m[2] == "cancel":
                    self._json(*inbox_api.cancel(int(m[1]), stop_running=job_cancel_handler))
                else:
                    data = self._parse_json_dict(raw)
                    if data is not None:
                        self._json(*inbox_api.reply(int(m[1]), data.get("text")))
                return
            if u.path == "/api/v1/connections/codes":
                data = self._parse_json_dict(raw)
                if data is None:
                    return
                if not _from_core_machine(self):
                    self._json(403, {"error": "コードは Core のマシンからだけ出せます（ほかの機械の operate トークンで新しいトークンを作らせないため）"})
                    return
                name, role = data.get("name"), data.get("role")
                if name is None:
                    name = time.strftime("device-%Y%m%d-%H%M%S")
                try:
                    if not isinstance(name, str) or not isinstance(role, str):
                        raise ValueError("name と role は文字列で指定してください")
                    code = tokens.create_login_code(name, role)
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                    return
                db.append_audit_log("login", f"code issued name={name} role={role}")  # コード自体は残さない
                from ancilla_bot.cli.health import lan_urls

                self._json(201, {"code": code, "name": name, "expires_in": tokens.CODE_TTL_SEC, "urls": lan_urls("/companion/")})
                return
            if u.path == "/api/v1/connections/mcp":
                data = self._parse_json_dict(raw)
                if data is not None:
                    local = _from_core_machine(self)
                    self._json(*connections_api.add_mcp(data, local=local))
                return
            m = re.fullmatch(r"/api/v1/connections/mcp/([^/]+)/(enable|disable)", u.path)
            if m:
                self._json(*connections_api.set_mcp_disabled(unquote(m[1]), m[2] == "disable"))
                return
            m = re.fullmatch(r"/api/v1/connections/nodes/([^/]+)/revoke", u.path)
            if m:
                self._json(*connections_api.revoke_node(unquote(m[1])))
                return
            m = re.fullmatch(r"/api/v1/routines/(\d+)/(enable|disable)", u.path)
            if m:
                self._json(*inbox_api.set_routine_enabled(int(m[1]), m[2] == "enable"))
                return
            m = re.fullmatch(r"/api/v1/drafts/(skills|routines|scripts)/([^/]+)/(approve|reject)", u.path)
            if m:
                from ancilla_bot.skills import drafts

                key = unquote(m[2])
                fn = getattr(drafts, f"{m[3]}_{m[1][:-1]}")
                try:
                    fn(key if m[1] == "skills" else int(key))
                except (LookupError, ValueError) as e:
                    self._json(409 if "書き換え" in str(e) else 404, {"error": str(e)})
                else:
                    self._json(200, {"ok": True})
                return
            if u.path == "/api/v1/approval-rules":
                data = self._parse_json_dict(raw)
                if data is None:
                    return
                if not rules.validate_target(data.get("target")):
                    self._json(400, {"error": "target が不正です"})
                    return
                if data.get("verdict") not in rules.VERDICTS:
                    self._json(400, {"error": "verdict が不正です"})
                    return
                note = data.get("note", "")
                if not isinstance(note, str):
                    self._json(400, {"error": "note が不正です"})
                    return
                self._json(201, rules.create_rule(data["target"], data["verdict"], note[:200]))
                return
            if u.path in ("/api/v1/threads", "/threads"):  # /threads は /chat と同じ従来パス（Discord / Slack 用）
                data = self._parse_json_dict(raw)
                if data is None:
                    return
                title = data.get("title")
                if not isinstance(title, str) or not title.strip():
                    self._json(400, {"error": "title は必須です"})
                    return
                ext = data.get("external")
                if ext is None:
                    self._json(201, db.create_thread(title))
                    return
                ch, xid = (ext.get("channel"), ext.get("id")) if isinstance(ext, dict) else (None, None)
                if ch not in ("discord", "slack") or not isinstance(xid, str) or not 0 < len(xid) <= 200:
                    self._json(400, {"error": "external は {channel: discord|slack, id: 200 文字以内の文字列} で指定してください"})
                    return
                thread, created = db.thread_for_external(ch, xid, title.strip()[:100])
                self._json(201 if created else 200, thread)
                return
            if u.path == "/api/v1/timers":
                data = self._parse_json_dict(raw)
                if data is None:
                    return
                if "duration_sec" not in data or data["duration_sec"] is None:
                    self._json(400, {"error": "duration_sec は必須です"})
                    return
                try:
                    item = timers.create_timer(
                        data["duration_sec"],
                        label=data.get("label") or "",
                        source=f"api:{self._token_name}",
                    )
                except ValueError as e:
                    self._json(400, {"error": str(e)})
                    return
                self._json(201, item)
                return
            m = re.fullmatch(r"(?:/api/v1)?/notifications/(\d+)/feedback", u.path)
            if m:  # 通知への反応（Discord のボタンは従来パスで来る）。最新の反応が勝つ
                data = self._parse_json_dict(raw)
                if data is None:
                    return
                value = data.get("value")
                if value not in ("less", "more"):
                    self._json(400, {"error": "value は less か more です"})
                    return
                if not notif_store.set_feedback(int(m[1]), value):
                    self._json(404, {"error": "notification not found"})
                    return
                db.append_audit_log("notifications", f"feedback id={int(m[1])} value={value}")
                self._json(200, {"ok": True})
                return
            m = re.fullmatch(r"(?:/api/v1)?/approvals/([^/]+)/(approve|reject)", u.path)
            if m:  # 承認は常に Core 内で実行（TTL・policy の再検査もここ）。同期実行（最大 ~60s）
                fn = approval.approve_run if m[2] == "approve" else approval.reject_run
                remember = None  # 承認時の記憶（v1 のみ）: {"remember": "always"} / {"remember": "task", "hours": N}
                if is_v1 and m[2] == "approve":
                    body = self._parse_json_dict(raw)
                    if body is None:
                        return
                    kind, hours = body.get("remember"), body.get("hours")
                    if kind is not None:
                        ok = kind == "always" or (
                            kind == "task" and isinstance(hours, int) and not isinstance(hours, bool) and 1 <= hours <= 168
                        )
                        pend = db.get_pending_approval(unquote(m[1]))
                        if not ok or pend is None:
                            self._json(400, {"error": "remember が不正です" if not ok else "承認待ちが見つかりません"})
                            return
                        if kind == "always" and effect_for(pend["tool_name"]) == "privileged":
                            # ホストでの実行を1回の操作で常に許可にしない（同梱の規則を消すのは別の明示の操作）
                            self._json(400, {"error": "ホストでの実行は「いつも許可」にできません"})
                            return
                        if pend["tool_name"] in packs.args_tools():
                            self._json(400, {"error": "このツールは承認を記憶できません"})
                            return
                        remember = (pend["tool_name"], kind, hours or 0)
                if is_v1:
                    by = f"webui:{self._token_name}"
                else:  # 従来パス（Discord / Slack / CLI）: 承認者ラベルは body の via（許可リスト以外は local）
                    try:
                        via = json.loads(raw.decode("utf-8") or "{}").get("via")
                    except (ValueError, AttributeError):
                        via = None
                    by = via if via in ("discord", "slack", "cli") else "local"
                if m[2] == "approve":  # 承認後のツールと、会話の Run なら続きの LLM は会話の Run として動かす（取り消し・排他の対象にする）
                    rt = get_runtime()
                    rt.preempt_for_interactive()
                    try:
                        message = fn(unquote(m[1]), by)
                        if remember:  # 枠を返す前に残す（背景の job がすぐ続きを始める）
                            rules.remember_approval(unquote(m[1]), *remember)
                    finally:
                        rt.end()
                else:
                    message = fn(unquote(m[1]), by)
                self._json(200, {"message": message})
                return
            if u.path not in ("/chat", "/api/v1/chat"):
                self.send_error(404)
                return
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
                message = (data.get("message") or "").strip()
                images = data.get("images")
                if isinstance(images, list):
                    images = [str(x) for x in images if x][:4]
                else:
                    images = None
                channel = data.get("channel")
                if channel not in TEXT_CHANNELS:
                    channel = "api"
                thread_id = data.get("thread_id")
                if thread_id is not None and (isinstance(thread_id, bool) or not isinstance(thread_id, int)):
                    self._json(400, {"error": "thread_id は整数で指定してください"})
                    return
            except (ValueError, KeyError):  # JSONDecodeError / UnicodeDecodeError は ValueError
                self.send_error(400, "Bad Request")
                return
            try:
                kw = {} if thread_id is None else {"thread_id": thread_id}
                response_text = handler(message, images, channel=channel, **kw)
            except ConversationBusy:
                self._json(409, {"ok": False})
            except UnknownThread:
                self._json(404, {"error": "thread not found"})
            else:
                self._json(200, {"response": response_text})

        def _handle_login(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length < 0:
                    raise ValueError
            except ValueError:
                self.close_connection = True
                self.send_error(400, "Bad Request")
                return
            if length > _LOGIN_BODY_LIMIT:
                if length <= DRAIN_ON_REJECT_BYTES:
                    self.rfile.read(length)
                else:
                    self.close_connection = True  # 読まずに切る
                self._json(413, {"error": "本文が大きすぎます"})
                return
            data = self._parse_json_dict(self.rfile.read(length))
            if data is None:
                return
            code = data.get("code")
            got = tokens.redeem_login_code(code) if isinstance(code, str) else None
            if got is None:
                if tokens.code_fail():
                    self._json(429, {"error": "失敗が続いたので、出ていたコードをすべて無効にしました。新しいコードを出してください"})
                else:
                    self._json(401, {"error": "コードが違うか、期限が切れています"})
                return
            tokens.code_ok()
            name, role, token = got
            db.append_audit_log("login", f"code redeemed name={name}")
            self._json(200, {"token": token, "name": name, "role": role})

        def _handle_voice_stt(self, u) -> None:
            raw = self._read_body("operate", MAX_VOICE_AUDIO_BYTES, "音声データが大きすぎます")
            if raw is None:
                return
            if not raw:
                self._json(400, {"error": "音声データが空です"})
                return
            if not stt_client.is_configured():
                self._json(503, {"error": "STT_BASE_URL が未設定です"})
                return
            q = dict(parse_qsl(u.query))
            prompt = q.get("prompt", "")
            ctype = (self.headers.get("Content-Type") or "audio/wav").split(";")[0].strip().lower() or "audio/wav"
            try:
                text = stt_client.transcribe(raw, content_type=ctype, prompt=prompt)
            except VoiceError as e:
                self._json(502, {"error": str(e)})
                return
            self._json(200, {"text": text})

        def _handle_voice_tts(self, raw: bytes) -> None:
            data = self._parse_json_dict(raw)
            if data is None:
                return
            raw_text = data.get("text")
            text = raw_text.strip() if isinstance(raw_text, str) else ""
            if not text:
                self._json(400, {"error": "text は必須です"})
                return
            if len(text) > MAX_TTS_TEXT_CHARS:
                self._json(400, {"error": f"text は {MAX_TTS_TEXT_CHARS} 文字以内で指定してください"})
                return
            if not tts_client.is_configured():
                self._json(503, {"error": "TTS_BASE_URL が未設定です"})
                return
            try:
                wav = tts_client.synthesize(text)
            except VoiceError as e:
                self._json(502, {"error": str(e)})
                return
            self._serve_static((200, "audio/wav", wav, "no-store"))

        def do_PATCH(self):
            u = urlsplit(self.path)
            is_v1 = u.path.startswith("/api/v1/")
            raw = self._read_body("operate")
            if raw is None:
                return
            if u.path == "/api/v1/settings":
                data = self._parse_json_dict(raw)
                if data is not None:
                    status, payload = settings_api.patch(data, local=_from_core_machine(self))
                    self._json(status, payload)
                return
            m = re.fullmatch(r"/api/v1/memories/(\d+)", u.path)
            if m:
                data = self._parse_json_dict(raw)
                if data is None:
                    return
                content, subject = data.get("content"), data.get("subject")
                if not isinstance(content, str) or not 1 <= len(content.strip()) <= 2000:
                    self._json(400, {"error": "content は 1〜2000 文字の文字列で指定してください"})
                elif subject is not None and (not isinstance(subject, str) or len(subject) > 200):
                    self._json(400, {"error": "subject は 200 文字以内の文字列で指定してください"})
                else:
                    new = db.correct_memory(int(m[1]), content.strip(), subject.strip() if subject is not None else None)
                    if new:
                        db.append_audit_log("memories", f"edit id={int(m[1])}")
                    self._json(200 if new else 404, new or {"error": "not found"})
                return
            m = re.fullmatch(r"/api/v1/timers/([^/]+)", u.path)
            if not m:
                self._json(404, {"error": "not found"})
                return
            data = self._parse_json_dict(raw)
            if data is None:
                return
            tid = unquote(m[1])
            try:
                if data.get("action") == "stop":
                    items = timers.stop_timer(tid)
                    self._json(200, items[0])
                else:
                    item = timers.update_timer(
                        tid,
                        duration_sec=data.get("duration_sec"),
                        add_sec=data.get("add_sec"),
                        label=data.get("label"),
                    )
                    self._json(200, item)
            except LookupError as e:
                self._json(404, {"error": str(e)})
            except ValueError as e:
                self._json(400, {"error": str(e)})

        def do_PUT(self):
            u = urlsplit(self.path)
            is_v1 = u.path.startswith("/api/v1/")
            raw = self._read_body("operate")
            if raw is None:
                return
            if u.path == "/api/v1/profile/name":
                data = self._parse_json_dict(raw)
                if data is not None:
                    self._json(*onboarding_api.put_name(data))
                return
            self._json(404, {"error": "not found"})

        def do_DELETE(self):
            u = urlsplit(self.path)
            is_v1 = u.path.startswith("/api/v1/")
            raw = self._read_body("operate")
            if raw is None:
                return
            m = re.fullmatch(r"/api/v1/approval-(rule|permit)s/(\d+)", u.path)
            if m:
                ok = (rules.delete_rule if m[1] == "rule" else rules.delete_permit)(int(m[2]))
                self._json(200 if ok else 404, {"ok": True} if ok else {"error": "not found"})
                return
            m = re.fullmatch(r"/api/v1/vault/([^/]+)", u.path)
            if m:
                ok = vault.delete(unquote(m[1]))
                self._json(200 if ok else 404, {"ok": True} if ok else {"error": "not found"})
                return
            m = re.fullmatch(r"/api/v1/connections/mcp/([^/]+)", u.path)
            if m:
                self._json(*connections_api.remove_mcp(unquote(m[1])))
                return
            m = re.fullmatch(r"/api/v1/connections/tokens/([^/]+)", u.path)
            if m:
                self._json(*connections_api.revoke_token(unquote(m[1]), self._token_name))
                return
            m = re.fullmatch(r"/api/v1/routines/(\d+)", u.path)
            if m:
                self._json(*inbox_api.delete_routine(int(m[1])))
                return
            m = re.fullmatch(r"/api/v1/memories/(\d+)", u.path)
            if m:
                ok = db.forget_memory(int(m[1]))
                if ok:
                    db.append_audit_log("memories", f"forget id={int(m[1])}")
                self._json(200 if ok else 404, {"ok": True} if ok else {"error": "not found"})
                return
            m = re.fullmatch(r"/api/v1/pages/([^/]+)", u.path)
            if m:
                ok = pages.delete_page(unquote(m[1]))
                self._json(200 if ok else 404, {"ok": True} if ok else {"error": "not found"})
                return
            m = re.fullmatch(r"/api/v1/timers/([^/]+)", u.path)
            if not m:
                self._json(404, {"error": "not found"})
                return
            try:
                item = timers.cancel_timer(unquote(m[1]))
            except LookupError as e:
                self._json(404, {"error": str(e)})
                return
            self._json(200, item)

        def log_message(self, format, *args):
            pass

    timers.subscribe_changes(notify_stream_change)
    notif_store.subscribe_notifications(notify_stream_change)
    srv = ThreadingHTTPServer((host, port), ChatHandler)
    from ancilla_bot.cli.health import lan_enabled, lan_peer

    if lan_enabled():  # LAN を開いたときは、プライベートなアドレスの相手だけ（ほかは答えずに切る）
        srv.verify_request = lambda request, client_address: lan_peer(client_address[0])
    return srv


def run_server(
    host: str,
    port: int,
    handler: Callable[..., str],
    *,
    cancel_handler: Callable[[], bool] | None = None,
    job_cancel_handler: Callable[[], bool] | None = None,
    start_loops_handler: Callable[[], bool] | None = None,
    companion_handler: Callable[..., dict[str, Any]] | None = None,
    companion_end_handler: Callable[[str], bool] | None = None,
) -> None:
    make_server(
        host,
        port,
        handler,
        cancel_handler=cancel_handler,
        job_cancel_handler=job_cancel_handler,
        start_loops_handler=start_loops_handler,
        companion_handler=companion_handler,
        companion_end_handler=companion_end_handler,
    ).serve_forever()
