"""コードが読む設定（環境変数）の一覧。名前・型・既定値・グループ・説明をここに集める。

get(name) は呼び出し時に os.environ を読む。未設定・空白は既定値、変換できなければ警告して既定値。
default が None のものはコード側で計算する（ルート相対のパスなど）か、未設定を区別する。
locked は設定 API/UI から書き換えさせない（実行権限・公開範囲・パスに効くもの）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from loguru import logger

GROUPS = ("llm", "agent", "tools", "paths", "server", "channels", "voice", "mail", "homelab", "plugins", "logging")


@dataclass(frozen=True)
class Setting:
    name: str
    type: type
    default: Any
    group: str
    help: str
    secret: bool = False
    live: bool = False
    locked: bool = False


def _s(name, type_, default, group, help_, *flags: str) -> Setting:
    return Setting(name, type_, default, group, help_, **{f: True for f in flags})


SETTINGS: tuple[Setting, ...] = (
    # llm
    _s("LLM_PROVIDER", str, "ollama", "llm", "LLM プロバイダ: ollama | openai（OpenAI 互換）", "live"),
    _s("OLLAMA_BASE_URL", str, "http://localhost:11434", "llm", "Ollama 接続先", "live"),
    _s("OLLAMA_MODEL", str, "", "llm", "使用するモデル名（auto はモデルが1件のときそれを使う）", "live"),
    _s("LLM_BASE_URL", str, "", "llm", "OpenAI 互換（llama.cpp 等）の接続先", "live"),
    _s("LLM_MODEL", str, "", "llm", "OpenAI 互換のモデル名（auto 可）", "live"),
    _s("LLM_TIMEOUT", float, None, "llm", "OpenAI 互換のタイムアウト（秒）。未設定なら OLLAMA_TIMEOUT", "live"),
    _s("LLM_MAX_TOKENS", int, None, "llm", "OpenAI 互換の最大出力トークン数。未設定なら指定しない", "live"),
    _s("LLM_API_KEY", str, "", "llm", "ホスト型 API の Bearer 認証キー（不要なら空）", "secret", "live"),
    _s("OLLAMA_VISION_ENABLED", bool, True, "llm", "メインモデルが視覚対応なら true（画像付きメッセージを扱う）", "live"),
    _s("OLLAMA_TIMEOUT", float, 60.0, "llm", "リクエストタイムアウト（秒）", "live"),
    _s("OLLAMA_THINK", str, "", "llm", "thinking モードの強制指定（true/false）。空なら自動（既定 ON）", "live"),
    _s("ANCILLA_MAX_HISTORY_CHARS", int, None, "llm", "短期記憶の最大文字数。未設定なら LLM の n_ctx から自動算出"),
    _s("ANCILLA_CHARS_PER_TOKEN", float, 2.0, "llm", "自動算出時の 1トークンあたり文字数換算"),
    _s("ANCILLA_TIER2_TRIGGER_RATIO", float, 0.8, "llm", "会話履歴圧縮の発火比率（active 上限に対する割合）", "live"),
    # agent
    _s("ANCILLA_VERIFY_ANSWER", bool, True, "agent", "回答を返す前に LLM で 1 回だけ検証する", "live"),
    _s("ANCILLA_VERIFY_ONLY_AFTER_TOOL", bool, True, "agent", "検証を「ツールを 1 回以上呼んだときだけ」行う", "live"),
    _s("ANCILLA_VERIFY_MODEL", str, None, "agent", "回答検証用の軽量モデル（未設定なら OLLAMA_MODEL）", "live"),
    _s("ANCILLA_MAX_TOOL_TURNS", int, 60, "agent", "ReAct の最大ツール呼び出しターン数", "live"),
    _s("ANCILLA_IDLE_THRESHOLD_MIN", int, 30, "agent", "最終入力からこの分数で idle reflection を発動", "live"),
    _s("ANCILLA_IDLE_COOLDOWN_MIN", int, 60, "agent", "idle reflection の最小間隔（分）", "live"),
    _s("ANCILLA_IDLE_MAX_TOOL_TURNS", int, 8, "agent", "idle reflection 1 回あたりの最大ツール呼び出しターン数", "live"),
    _s("ANCILLA_APPROVAL_MODE", str, "standard", "agent", "承認モード: careful（慎重）| standard（標準）| auto（おまかせ）", "live"),
    _s("ANCILLA_APPROVAL_TTL_HOURS", float, 24.0, "agent", "承認待ちの有効期限（時間）", "live"),
    _s("ANCILLA_FIRST_REPLY_SEC", float, 50.0, "agent", "最初の返答を待つ秒数（下限 5）。超えても処理は続く", "live"),
    # tools
    _s("ANCILLA_BASH_ALLOWLIST", str, "", "tools", "bash ツールの許可コマンド先頭トークン（カンマ区切り）。空なら全許可", "locked", "live"),
    _s("ANCILLA_SANDBOX_IMAGE", str, "python:3.12-alpine", "tools", "sandbox_run の Docker イメージ", "locked", "live"),
    _s("FETCH_PAGE_TIMEOUT", float, 15.0, "tools", "fetch_page のタイムアウト（秒）", "live"),
    _s("FETCH_PAGE_MAX_BYTES", int, 1000000, "tools", "fetch_page が取得する最大バイト数", "live"),
    _s("FETCH_PAGE_MAX_CHARS", int, 8000, "tools", "fetch_page が返す最大文字数", "live"),
    _s("WEB_SEARCH_PROVIDER", str, "", "tools", "Web 検索メインプロバイダ（brave/tavily/searxng/ddgs）。空なら順に試す", "live"),
    _s("BRAVE_API_KEY", str, "", "tools", "Brave Search API キー", "secret", "live"),
    _s("TAVILY_API_KEY", str, "", "tools", "Tavily Search API キー", "secret", "live"),
    _s("SEARXNG_URL", str, "", "tools", "SearXNG 接続先（未設定なら使わない）", "live"),
    _s("SEARXNG_TOKEN", str, "", "tools", "SearXNG の Bearer トークン", "secret", "live"),
    _s("SEARXNG_USER", str, "", "tools", "SearXNG の Basic 認証ユーザー", "live"),
    _s("SEARXNG_PASSWORD", str, "", "tools", "SearXNG の Basic 認証パスワード", "secret", "live"),
    _s("BRAVE_TIMEOUT", float, 10.0, "tools", "Brave 検索のタイムアウト（秒）", "live"),
    _s("TAVILY_TIMEOUT", float, 10.0, "tools", "Tavily 検索のタイムアウト（秒）", "live"),
    _s("SEARXNG_TIMEOUT", float, 10.0, "tools", "SearXNG 検索のタイムアウト（秒）", "live"),
    _s("ANCILLA_NOTES_DIR", str, "", "tools", "ノート（Obsidian の vault）のフォルダ。空なら notes ツールは使わない。検索・読み取り・追記だけ行う", "live"),
    _s("ANCILLA_CALENDAR_URLS", str, "", "tools", "カレンダーの秘密の共有 URL（iCal / ICS 形式）。複数はスペースか改行で区切る。webcal:// も可。空なら calendar ツールは使わない。読むだけ", "secret", "live"),
    # mail
    _s("ANCILLA_MAIL_HOST", str, "", "mail", "メールの IMAP サーバー（例: imap.example.com、ポートを変えるときは imap.example.com:993）。TLS（993）だけ。空ならメールのツールは使わない。パスワードは `ancilla vault set mail-imap --for imap://host:993` で保管庫に入れる", "live"),
    _s("ANCILLA_MAIL_USER", str, "", "mail", "IMAP のログイン名（多くは自分のメールアドレス）", "live"),
    _s("ANCILLA_MAIL_DRAFTS", bool, False, "mail", "返信などの下書きを Drafts フォルダに置くツール（mail_draft）を使う。送りはしない", "live"),
    _s("ANCILLA_AGENT_MAIL_ADDRESS", str, "", "mail", "Ancilla 自身のメールアドレス（ログイン名にもなる）。空なら Ancilla のメールは使わない。`ancilla mail preset` で主な提供元の設定を入れられる", "live"),
    _s("ANCILLA_AGENT_MAIL_IMAP", str, "", "mail", "Ancilla のメールの IMAP サーバー（imap.example.com、ポートを変えるときは imap.example.com:993）。TLS（993）だけ", "live"),
    _s("ANCILLA_AGENT_MAIL_SMTP", str, "", "mail", "Ancilla のメールの SMTP サーバー（smtp.example.com、既定ポート 465 は TLS。587 などは STARTTLS が必須）。パスワードは `ancilla vault set agent-mail --for imap://host:993 --for smtp://host:465`", "live"),
    _s("ANCILLA_AGENT_MAIL_SEND_OTHERS", bool, False, "mail", "Ancilla が持ち主以外にもメールを送ってよい（承認つき。自律の実行では送れない）。オフなら持ち主にだけ送る", "live"),
    _s("ANCILLA_AGENT_MAIL_MAX_RECIPIENTS", int, 5, "mail", "Ancilla が 1 通で送れる宛先（To と Cc）の最大数", "live"),
    _s("ANCILLA_AGENT_MAIL_DAILY_LIMIT", int, 20, "mail", "Ancilla が 1 日（暦日）に送れるメールの最大数", "live"),
    _s("ANCILLA_AGENT_MAIL_POLL_SEC", int, 120, "mail", "Ancilla の受信箱を見に行く間隔（秒、30 以上）。持ち主からの依頼のメールを仕事にする", "live"),
    _s("ANCILLA_AGENT_MAIL_AUTHSERV_ID", str, "", "mail", "Ancilla のメールの提供元が Authentication-Results の先頭に書く名前（Gmail なら mx.google.com）。いちばん上のそのヘッダで DKIM・SPF・DMARC が通った持ち主のメールだけを仕事にする。空なら仕事にしない", "live"),
    _s("HA_URL", str, "", "tools", "Home Assistant の URL（例: http://homeassistant.local:8123）。空なら ha ツールは使わない", "live"),
    _s("HA_TOKEN", str, "", "tools", "Home Assistant の長期アクセストークン（プロフィール画面で作る）", "secret", "live"),
    _s("HA_EVENT_ENTITIES", str, "", "tools", "状態の変化をルーチンの引き金にする機器。entity_id か binary_sensor.*_door のような * 付きの指定を、スペースかカンマで区切る。空なら引き金にしない。常駐の受信は起動時に決まるので、空から設定したときは再起動が要る（接続先やトークンの変更は再接続で反映）", "live"),
    _s("ANCILLA_BROWSER_PATH", str, "", "tools", "browser ツールが使う Chrome / Chromium / Edge の実行ファイル。空なら自動で探す", "locked", "live"),
    _s("ANCILLA_BROWSER_ASK_SITES", str, "", "tools", "browser の操作を毎回確認するドメイン（カンマ区切り。サブドメインも含む）。買い物・支払い・金融・SNS らしいサイトは指定しなくても毎回確認する", "locked", "live"),
    _s("ANCILLA_MCP_CONFIG", str, "mcp.json", "tools", "MCP 設定ファイルのパス", "locked"),
    _s("ANCILLA_MCP_TIMEOUT_SEC", float, 60.0, "tools", "外部 MCP サーバー呼び出しの読み取りタイムアウト（秒）", "live"),
    # paths
    _s("ANCILLA_ROOT", str, None, "paths", "インストール先のルート（省略時はカレントディレクトリ）", "locked"),
    _s("ANCILLA_HOME", str, None, "paths", "ホームディレクトリ（省略時は <ROOT>/data/home）", "locked"),
    _s("ANCILLA_WORKSPACE_DIR", str, None, "paths", "エージェントの作業範囲（省略時は <HOME>/workspace）", "locked"),
    _s("ANCILLA_CONVERSATION_DIR", str, "data/conversation", "paths", "会話履歴の保存先", "locked"),
    _s("ANCILLA_NOTIFICATIONS_DIR", str, "data/notifications", "paths", "能動通知キューの保存先", "locked"),
    _s("ANCILLA_NOTIFY_DEDUP_MINUTES", int, 60, "agent", "同じ通知をこの分数以内に繰り返さない（0 で無効）", "live"),
    _s("ANCILLA_QUIET_HOURS", str, "", "agent", "静かな時間（例 23:00-07:00。日をまたげる）。急ぎ・タイマー・リマインダー以外の通知はまとめに回す。空で無効", "live"),
    _s("ANCILLA_PROMPTS_DIR", str, "data/prompts", "paths", "主記憶（システムプロンプト）の Markdown ディレクトリ", "locked"),
    _s("ANCILLA_SKILLS_DIR", str, "skills", "paths", "同梱スキルを置くディレクトリ", "locked"),
    _s("ANCILLA_PERSONAS_DIR", str, "personas", "paths", "ペルソナを置くディレクトリ", "locked"),
    _s("ANCILLA_ACTIVE_PERSONA_PATH", str, None, "paths", "有効なペルソナ名の保存先（省略時は <ROOT>/data/active_persona.txt）", "locked"),
    _s("ANCILLA_WEBUI_DIR", str, None, "paths", "WebUI のビルド成果物（省略時は <ROOT>/webui/dist）", "locked"),
    _s("ANCILLA_COMPANION_DIR", str, None, "paths", "Companion のビルド成果物（省略時は <ROOT>/companion/dist）", "locked"),
    # server
    _s("ANCILLA_API_BIND_HOST", str, "127.0.0.1", "server", "Core が bind するアドレス", "locked"),
    _s("ANCILLA_LAN", bool, False, "server", "家の LAN の端末（タブレットなど）から WebUI と Companion を使う（1）。API をすべてのアドレスで待ち受け、プライベートなアドレスからの接続だけを受け付ける。MCP と Node は変えない。平文の HTTP なので、トークンは LAN を平文で流れる。再起動で効く"),
    _s("ANCILLA_API_PORT", int, 8765, "server", "Core API のポート", "locked"),
    _s("ANCILLA_CORE_URL", str, None, "server", "Client/Adapter が接続する Core URL（未設定なら bind から組み立てる）"),
    _s("ANCILLA_INSTANCE_NAME", str, "", "server", "インスタンス表示名（CLI 接続先表示用）"),
    _s("ANCILLA_INSECURE_BIND", bool, False, "server", "ループバック以外で平文の待ち受け（MCP と Node）を許す（1）", "locked"),
    _s("ANCILLA_MCP_HTTP_HOST", str, "127.0.0.1", "server", "MCP HTTP の待ち受けホスト", "locked"),
    _s("ANCILLA_MCP_PUBLIC_HOST", str, "", "server", "プロキシやトンネルが /mcp を公開するホスト名（例: ancilla.example.com）。空なら足さない", "locked"),
    _s("ANCILLA_MCP_HTTP_PORT", int, 8767, "server", "MCP HTTP の待ち受けポート", "locked"),
    # channels
    _s("DISCORD_BOT_TOKEN", str, "", "channels", "Discord Bot トークン", "secret"),
    _s("DISCORD_NOTIFY_CHANNEL_ID", str, "", "channels", "Discord 能動通知の送り先チャンネル ID"),
    _s("DISCORD_NOTIFY_USER_ID", str, "", "channels", "Discord 能動通知の送り先ユーザー ID"),
    _s("DISCORD_OWNER_ID", str, "", "channels", "Discord で操作を許可するユーザー ID（必須）"),
    _s("SLACK_BOT_TOKEN", str, "", "channels", "Slack Bot User OAuth Token（xoxb-...）", "secret"),
    _s("SLACK_APP_TOKEN", str, "", "channels", "Slack App-Level Token（xapp-...）", "secret"),
    _s("SLACK_NOTIFY_CHANNEL_ID", str, "", "channels", "Slack 能動通知の送り先チャンネル ID"),
    _s("SLACK_OWNER_ID", str, "", "channels", "Slack で操作を許可するユーザー ID（必須）"),
    # voice
    _s("STT_BASE_URL", str, "", "voice", "STT のベース URL（OpenAI 互換の /v1/audio/transcriptions）。未設定なら STT しない", "live"),
    _s("STT_MODEL", str, "", "voice", "STT のモデル名。空なら送らない（OpenAI など必須のサーバーでは指定する）", "live"),
    _s("STT_API_KEY", str, "", "voice", "STT の Bearer 認証キー（不要なら空）", "secret", "live"),
    _s("STT_LANGUAGE", str, "ja", "voice", "STT の言語コード。auto なら送らず自動判定", "live"),
    _s("TTS_PROVIDER", str, "coeiroink", "voice", "TTS の種類: coeiroink | irodori | openai（OpenAI 互換の /v1/audio/speech）", "live"),
    _s("TTS_BASE_URL", str, "", "voice", "TTS のベース URL（TTS_PROVIDER の接続先）。未設定なら音声を返さない", "live"),
    _s("TTS_SPEAKER_UUID", str, "3c37646f-3881-5374-2a83-149267990abc", "voice", "TTS の話者 UUID（coeiroink 用）", "live"),
    _s("TTS_STYLE_ID", int, 0, "voice", "TTS のスタイル ID（coeiroink 用）", "live"),
    _s("TTS_IRODORI_VOICE_CAPTION", str, "", "voice", "声の説明文（irodori 用）。空ならサーバーの既定", "live"),
    _s("TTS_IRODORI_STYLE_CAPTION", str, "", "voice", "話し方の説明文（irodori 用）。空ならサーバーの既定", "live"),
    _s("TTS_IRODORI_SEED", int, None, "voice", "乱数シード（irodori 用）。空なら送らない", "live"),
    _s("TTS_MODEL", str, "", "voice", "TTS のモデル名（openai 用）。空なら送らない", "live"),
    _s("TTS_VOICE", str, "", "voice", "TTS の声の名前（openai 用）。空なら送らない", "live"),
    _s("TTS_API_KEY", str, "", "voice", "TTS の Bearer 認証キー（openai 用。不要なら空）", "secret", "live"),
    # homelab
    _s("ANCILLA_NODE_HOST", str, "127.0.0.1", "homelab", "Node 用 WebSocket の待ち受けホスト", "locked"),
    _s("ANCILLA_NODE_PORT", int, 8768, "homelab", "Node 用 WebSocket の待ち受けポート", "locked"),
    _s("ANCILLA_NODE_TLS_CERT", str, "", "homelab", "Node 用 WebSocket の TLS 証明書（KEY と両方で wss://）", "locked"),
    _s("ANCILLA_NODE_TLS_KEY", str, "", "homelab", "Node 用 WebSocket の TLS 秘密鍵", "locked"),
    _s("ANCILLA_HOMELAB_PATH", str, None, "homelab", "HomeLab Inventory のパス（省略時は <ROOT>/data/homelab.yaml）", "locked", "live"),
    _s("ANCILLA_HOMELAB_INTERVAL", float, 30.0, "homelab", "HomeLab の報告・ヘルスチェック・判定の間隔（秒）"),
    _s("ANCILLA_NODE_CORE_URL", str, "", "homelab", "Node が繋ぐ Core の WS URL"),
    _s("ANCILLA_NODE_HOST_ID", str, "", "homelab", "この Node の Host ID"),
    _s("ANCILLA_NODE_TOKEN", str, "", "homelab", "Node 認証トークン", "secret"),
    _s("ANCILLA_NODE_CA_FILE", str, "", "homelab", "自己署名 Core に wss:// で繋ぐときの CA 証明書", "locked"),
    _s("ANCILLA_NODE_ALLOW_RESTART", str, "", "homelab", "Node が再起動を許可するサービス名（カンマ区切り）", "locked"),
    _s("ANCILLA_NODE_ALLOW_LOGS", str, "", "homelab", "Node がログ取得を許可するサービス名（カンマ区切り）", "locked"),
    # plugins
    _s("PROMETHEUS_URL", str, "", "plugins", "Prometheus の URL（未設定だと使えない）"),
    _s("PROMETHEUS_TOKEN", str, "", "plugins", "Prometheus の Bearer トークン", "secret"),
    _s("PROMETHEUS_VERIFY_TLS", bool, True, "plugins", "Prometheus の TLS 証明書を検証する"),
    _s("WAZUH_INDEXER_URL", str, "", "plugins", "Wazuh indexer の URL"),
    _s("WAZUH_INDEXER_USER", str, "", "plugins", "Wazuh indexer のユーザー"),
    _s("WAZUH_INDEXER_PASSWORD", str, "", "plugins", "Wazuh indexer のパスワード", "secret"),
    _s("WAZUH_API_URL", str, "", "plugins", "Wazuh server API の URL"),
    _s("WAZUH_API_USER", str, "", "plugins", "Wazuh server API のユーザー"),
    _s("WAZUH_API_PASSWORD", str, "", "plugins", "Wazuh server API のパスワード", "secret"),
    _s("WAZUH_VERIFY_TLS", bool, True, "plugins", "Wazuh の TLS 証明書を検証する"),
    # logging
    _s("ANCILLA_LOG_LEVEL", str, "INFO", "logging", "ログレベル"),
    _s("ANCILLA_LOG_FILE", str, None, "logging", "ログファイルのパス（未設定ならファイルに書かない）", "locked"),
)

BY_NAME: dict[str, Setting] = {s.name: s for s in SETTINGS}

_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")


def _convert(type_: type, raw: str) -> Any:
    if type_ is bool:
        v = raw.lower()
        if v in _TRUE:
            return True
        if v in _FALSE:
            return False
        raise ValueError(f"not a bool: {raw!r}")
    return type_(raw)


def get(name: str) -> Any:
    """設定値を今の環境から読む。未登録の名前は KeyError。"""
    s = BY_NAME[name]
    raw = os.environ.get(name, "").strip()
    if not raw:
        return s.default
    try:
        return _convert(s.type, raw)
    except ValueError:
        logger.warning("{}={!r} は {} として読めないので既定値 {!r} を使う", name, raw, s.type.__name__, s.default)
        return s.default


_env_loaded = False
DOTENV_KEYS: set[str] = set()  # load_env が .env から os.environ に載せた名前（実環境の値ではない）


def load_env(root: Path | None = None) -> Path | None:
    """`<root>/.env` を os.environ へ1回だけ読む。実環境の値が優先だが、空の値は未設定とみなす
    （get() と同じ。compose の `${X:-}` は空を渡すので、それで .env の値が隠れないように）。

    root は引数、無ければ実環境の ANCILLA_ROOT、無ければ cwd。読んだパスを返す（無ければ None）。
    起動の入口（main など）が設定を読む前に呼ぶ。2回目以降は何もしない。
    """
    global _env_loaded
    if _env_loaded:
        return None
    _env_loaded = True
    base = root or Path(os.environ.get("ANCILLA_ROOT", "").strip() or Path.cwd()).expanduser()
    path = base / ".env"
    if not path.is_file():
        return None
    for k, v in dotenv_values(path, encoding="utf-8").items():
        if v is not None and not os.environ.get(k, "").strip():
            os.environ[k] = v
            DOTENV_KEYS.add(k)
    return path
