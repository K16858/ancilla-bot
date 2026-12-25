"""設定 API の中身（GET/PATCH /api/v1/settings）。.env を書き、live な設定は今の環境にも反映する。"""

from __future__ import annotations

import os
import threading

from ancilla_bot.cli import envfile
from ancilla_bot.heartbeat.db import append_audit_log
from ancilla_bot.notifications.attention import parse_quiet_hours
from ancilla_bot.settings import BY_NAME, DOTENV_KEYS, SETTINGS, _convert

_lock = threading.Lock()
# 再起動まで効かない（.env には書いたが os.environ は古いまま）設定名
_pending: set[str] = set()
# Core のマシンからだけ変えられる設定。URL は鍵や会話を送る先なので、ほかの機械の operate トークンで差し替えられると秘密が抜ける。
# ノートのフォルダは、ほかの機械から好きなフォルダを読ませないため
CORE_ONLY = frozenset({
    "LLM_BASE_URL", "OLLAMA_BASE_URL", "TTS_BASE_URL", "STT_BASE_URL", "SEARXNG_URL", "HA_URL", "PROMETHEUS_URL", "ANCILLA_NOTES_DIR",
    "ANCILLA_AGENT_MAIL_SEND_OTHERS",  # 持ち主以外へ送れるようにする
    "ANCILLA_AGENT_MAIL_AUTHSERV_ID",  # メールの依頼をどのヘッダで信じるか
    "ANCILLA_LAN",  # 待ち受けを LAN に開く
})
# 会話（settings_change。承認つき）で変えてよい設定。載せるまで変えられない。
# 載せる基準: 間違った値でも、今あるデータや資格情報をよそへ送らない・指示や承認をできる人を変えない・秘密を持たない・ポートを開けない。
CHAT_OK = frozenset("""
    LLM_MODEL OLLAMA_MODEL OLLAMA_THINK OLLAMA_VISION_ENABLED LLM_MAX_TOKENS
    ANCILLA_VERIFY_ANSWER ANCILLA_VERIFY_ONLY_AFTER_TOOL ANCILLA_IDLE_THRESHOLD_MIN ANCILLA_IDLE_COOLDOWN_MIN
    ANCILLA_IDLE_MAX_TOOL_TURNS ANCILLA_NOTIFY_DEDUP_MINUTES ANCILLA_QUIET_HOURS ANCILLA_FIRST_REPLY_SEC
    WEB_SEARCH_PROVIDER FETCH_PAGE_TIMEOUT FETCH_PAGE_MAX_CHARS ANCILLA_MCP_TIMEOUT_SEC HA_EVENT_ENTITIES
    ANCILLA_MAIL_HOST ANCILLA_MAIL_USER ANCILLA_MAIL_DRAFTS
    STT_MODEL STT_LANGUAGE TTS_PROVIDER TTS_SPEAKER_UUID TTS_STYLE_ID TTS_IRODORI_VOICE_CAPTION
    TTS_IRODORI_STYLE_CAPTION TTS_IRODORI_SEED TTS_MODEL TTS_VOICE
    ANCILLA_HOMELAB_INTERVAL ANCILLA_INSTANCE_NAME
""".split())
# 差し替えるとデータや資格情報の送り先が変わるので CORE_ONLY。会話では、空のとき（最初の設定）だけ入れられる
CHAT_IF_EMPTY = frozenset({"HA_URL", "SEARXNG_URL", "STT_BASE_URL", "TTS_BASE_URL", "PROMETHEUS_URL", "ANCILLA_NOTES_DIR"})
# 型は合っても、黙って効かない・Core が空回りする値を断る
_FORMAT = {
    "ANCILLA_QUIET_HOURS": (parse_quiet_hours, "23:00-07:00 の形にしてください"),
    "ANCILLA_HOMELAB_INTERVAL": (lambda v: float(v) >= 1, "1 秒以上にしてください"),
}
CORE_ONLY_MSG = "Core のマシンからだけ変えられます（Docker なら .env か docker compose exec の ancilla setup set で変えてください）"


def list_settings() -> list[dict]:
    file_map = envfile.read_env_map()
    out = []
    for s in SETTINGS:
        env_val = os.environ.get(s.name, "")
        file_val = file_map.get(s.name)
        item = {
            "name": s.name,
            "group": s.group,
            "type": s.type.__name__,
            "default": s.default,
            "help": s.help,
            "secret": s.secret,
            "live": s.live,
            "locked": s.locked,
            "core_only": s.name in CORE_ONLY,
            "source": envfile.value_source(s.name),
            "set": bool(env_val.strip() or (file_val or "").strip()),
            "restart_required": s.name in _pending,
        }
        if not s.secret:  # 秘密は値を返さない（set だけ）
            item["value"] = env_val if env_val.strip() else file_val
        out.append(item)
    return out


def _fail(status: int, msg: str, name: str | None = None) -> tuple[int, dict]:
    return status, {"error": msg, "name": name}


def check_values(values: dict, *, local: bool) -> tuple[int, dict] | None:
    """patch の前の確認だけ（書かない）。問題が無ければ None。"""
    for name, value in values.items():
        s = BY_NAME.get(name)
        if s is None:
            return _fail(400, "未登録の設定です", name)
        if s.locked:
            return _fail(403, "画面からは変えられない設定です", name)
        if name in CORE_ONLY and not local:
            return _fail(403, CORE_ONLY_MSG, name)
        if value is not None and not isinstance(value, str):
            return _fail(400, "値は文字列か null にしてください", name)
        if value is not None:
            try:
                envfile.format_value(value)  # 再起動で読み戻すと別の値になるものは断る
            except ValueError as e:
                return _fail(400, str(e), name)  # 文言に値は入れない
        if value and value.strip():
            try:
                _convert(s.type, value.strip())
            except ValueError:
                return _fail(400, f"{s.type.__name__} として読めません", name)
            ok, hint = _FORMAT.get(name, (None, ""))
            if ok and not ok(value):
                return _fail(400, hint, name)
        # ponytail: 外部の環境変数が .env の値と同じ文字列だと区別できず 409 にならない
        if name not in _pending and envfile.value_source(name) == "environment":
            return _fail(409, "環境変数で決まっているので .env を書いても効きません", name)
    return None


def patch(body: dict, *, local: bool = False) -> tuple[int, dict]:
    """local: Core のマシンからの直の要求か（CORE_ONLY を変えてよいか）。"""
    values = body.get("values")
    if not isinstance(values, dict) or not values:
        return _fail(400, "values に {名前: 値} を指定してください")
    with _lock:
        if (err := check_values(values, local=local)) is not None:
            return err
        changed = envfile.set_values(dict(values))
        applied, restart = [], []
        for name, value in values.items():
            if BY_NAME[name].live:
                if value:
                    os.environ[name] = value
                    DOTENV_KEYS.add(name)  # .env から載せた値（あとで .env を直されても実環境と見なさない）
                else:
                    os.environ.pop(name, None)
                    DOTENV_KEYS.discard(name)
                applied.append(name)
            else:
                _pending.add(name)
                restart.append(name)
    append_audit_log("api.settings", ",".join(values))  # 失敗は中で握りつぶす。名前だけで値は残さない
    return 200, {"changed": changed, "applied": applied, "restart_required": restart}
