"""Core health チェックと待機。"""

from __future__ import annotations

import ipaddress
import time

import httpx
from loguru import logger

from ancilla_bot import settings
from ancilla_bot.llm.openai_client import _auth_headers


def core_url() -> str:
    """Client/Adapter が接続する Core URL。"""
    raw = (settings.get("ANCILLA_CORE_URL") or "").strip()
    if raw:
        return raw.rstrip("/")
    host = api_bind_host()
    if host in {"0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
    port = api_bind_port()
    return f"http://{host}:{port}"


def core_headers() -> dict[str, str]:
    """従来パスに付ける認証。毎回読む（ボットは別プロセスで、Core がファイルを作るのは後かもしれない）。無ければ空。"""
    from ancilla_bot.api import tokens

    t = tokens.read_local_token()
    return {"Authorization": f"Bearer {t}"} if t else {}


AUTH_FAILED_MSG = "Core に認証されませんでした（ローカルトークンを読めないか、Core に拒否されました）。Core と同じデータ置き場（ANCILLA_ROOT）で動かしているか確認してください。"


def lan_enabled() -> bool:
    return bool(settings.get("ANCILLA_LAN"))


def api_bind_host() -> str:
    """Core が listen するホスト。LAN を開いていて、決まったアドレスを指定していなければ全部のアドレス。"""
    host = settings.get("ANCILLA_API_BIND_HOST").strip() or "127.0.0.1"
    if lan_enabled() and host in ("127.0.0.1", "localhost", "::1"):
        return "0.0.0.0"
    return host


_CGNAT = ipaddress.ip_network("100.64.0.0/10")  # Tailscale などが使う


def lan_peer(host: str) -> bool:
    """LAN を開いたときに受け付ける相手か（ループバック、プライベート、リンクローカル、CGNAT）。"""
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local or (ip.version == 4 and ip in _CGNAT)


def lan_urls(path: str = "/") -> list[str]:
    """LAN を開いているとき、この機械の LAN の URL（タブレットで開く先の案内）。開いていなければ空。"""
    if not lan_enabled():
        return []
    import socket

    try:
        addrs = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return []
    port = api_bind_port()
    return [f"http://{a}:{port}{path}" for a in dict.fromkeys(addrs) if lan_peer(a) and not ipaddress.ip_address(a).is_loopback]


def check_bind_hosts(hosts: dict[str, str]) -> None:
    """ループバック以外の待ち受けは ANCILLA_INSECURE_BIND=1 が無ければ起動を拒否する。"""
    bad = []
    for name, host in hosts.items():
        h = host.strip().strip("[]")
        try:
            ok = h.lower() == "localhost" or ipaddress.ip_address(h).is_loopback
        except ValueError:
            ok = False
        if not ok:
            bad.append(f"{name}={host}")
    if not bad:
        return
    if not settings.get("ANCILLA_INSECURE_BIND"):
        raise SystemExit(
            f"ループバック以外では待ち受けできません（{', '.join(bad)}）。"
            " 通信が平文なので、意図的に公開する場合のみ ANCILLA_INSECURE_BIND=1 を設定してください。"
        )
    logger.warning("平文のままループバック以外に待ち受けます: {}", ", ".join(bad))


def api_bind_port() -> int:
    return settings.get("ANCILLA_API_PORT")


def health_url(base: str | None = None) -> str:
    return f"{(base or core_url()).rstrip('/')}/health"


def check_health(base: str | None = None, *, timeout: float = 2.0) -> bool:
    url = health_url(base)
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(url)
            return resp.status_code == 200
    except Exception:
        return False


def wait_healthy(
    base: str | None = None,
    *,
    timeout_sec: float = 30.0,
    interval_sec: float = 0.5,
) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if check_health(base):
            return True
        time.sleep(interval_sec)
    return False


def display_endpoint(base: str | None = None) -> str:
    return (base or core_url()).rstrip("/")


def ollama_models(base_url: str | None = None, *, timeout: float = 3.0) -> list[str] | None:
    """Ollama の /api/tags のモデル名一覧。到達不能なら None、0 件なら空リスト。"""
    base = (base_url or settings.get("OLLAMA_BASE_URL")).rstrip("/")
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(f"{base}/api/tags")
            if resp.status_code != 200:
                return None
            return [m.get("name", "") for m in (resp.json().get("models") or [])]
    except Exception:
        return None


def ollama_has_model(models: list[str], model: str) -> bool:
    """タグ省略（llama3 で llama3:8b にマッチ）を許容した存在判定。"""
    stem = model.split(":")[0]
    return any(n == model or n.startswith(f"{stem}:") for n in models)


def openai_models(base_url: str | None = None, *, timeout: float = 3.0) -> list[str] | None:
    """OpenAI 互換 /v1/models の id 一覧。到達不能または URL なしなら None。"""
    base = (base_url if base_url is not None else settings.get("LLM_BASE_URL")).strip().rstrip("/")
    if not base:
        return None
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(f"{base}/v1/models", headers=_auth_headers())
            if resp.status_code != 200:
                return None
            return [str(m.get("id")) for m in (resp.json().get("data") or []) if m.get("id")]
    except Exception:
        return None
