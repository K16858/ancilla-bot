"""はじめにガイドの API（GET /onboarding・POST /llm/test・PUT /profile/name）。"""

from __future__ import annotations

import os
import re
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

from ancilla_bot import settings
from ancilla_bot.heartbeat import db

NAME_MAX = 40


def _llm_configured() -> bool:
    if settings.get("LLM_PROVIDER").strip().lower() == "openai":
        return bool(settings.get("LLM_BASE_URL").strip() and settings.get("LLM_MODEL").strip())
    return bool(settings.get("OLLAMA_BASE_URL").strip() and settings.get("OLLAMA_MODEL").strip())


def _names() -> list[dict]:
    return [r for r in db.list_active_memories(kind="profile") if str(r["subject"]).strip().lower() == "name"]


def onboarding() -> dict:
    from ancilla_bot.runtime.policy import approval_mode

    names = _names()
    return {
        "llm": {"provider": settings.get("LLM_PROVIDER").strip().lower() or "ollama", "configured": _llm_configured()},
        "name": names[0]["content"] if names else None,  # 新しい順
        "approval_mode": approval_mode(),
        "channels": {
            "discord": bool(settings.get("DISCORD_BOT_TOKEN").strip() and settings.get("DISCORD_OWNER_ID").strip()),
            "slack": bool(
                settings.get("SLACK_BOT_TOKEN").strip()
                and settings.get("SLACK_APP_TOKEN").strip()
                and settings.get("SLACK_OWNER_ID").strip()
            ),
        },
    }


_URL = re.compile(r"\b[a-zA-Z][\w+.-]*://[^\s'\"<>]+")


def _redact_url(m: re.Match) -> str:
    try:
        p = urlsplit(m.group(0))
    except ValueError:
        return "***"
    host = p.netloc.rsplit("@", 1)[-1]
    return urlunsplit((p.scheme, ("***@" if "@" in p.netloc else "") + host, p.path, "***" if p.query else "", ""))


def redact_urls(text: str) -> str:
    """文中の URL の user:pass@ とクエリを伏せる（URL に鍵を書く接続先がある）。"""
    return _URL.sub(_redact_url, text)


def _redact(msg: str) -> str:
    key = os.environ.get("LLM_API_KEY", "").strip()
    if key:
        msg = msg.replace(key, "***")
    return redact_urls(msg)[:300]


def llm_test(start_loops: Callable[[], bool] | None) -> tuple[int, dict]:
    """起動時と同じ確認。通ったら、起動時の失敗で止めていたループをここで始める。"""
    from ancilla_bot.cli import preflight

    try:
        err = preflight.run_preflight()
    except Exception as e:
        err = f"LLM check failed: {type(e).__name__}"
    if err:
        return 200, {"ok": False, "error": _redact(err)}
    return 200, {"ok": True, "loops_started": bool(start_loops and start_loops())}


def put_name(data: dict) -> tuple[int, dict]:
    raw = data.get("name")
    name = raw.strip() if isinstance(raw, str) else ""
    if not 1 <= len(name) <= NAME_MAX:
        return 400, {"error": f"name は 1〜{NAME_MAX} 文字の文字列で指定してください"}
    old = _names()
    if old:  # 重複を作らず置き換える（新しい版が古い版を置き換え、USER.md も作り直される）
        db.correct_memory(int(old[0]["id"]), name)
        for r in old[1:]:
            db.forget_memory(int(r["id"]))
    else:
        res = db.manage_state(
            "memories",
            "insert",
            {"kind": "profile", "subject": "name", "content": name, "scope_type": "user", "scope_id": "default",
             "memory_key": "profile.name"},
            trusted_user=True,
        )
        if res.startswith("Error"):
            return 500, {"error": res}
    db.append_audit_log("profile", "name set")  # 名前は残さない
    return 200, {"name": name}
