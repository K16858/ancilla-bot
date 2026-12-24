"""ancilla doctor — 診断のみ（自動修復なし）。"""

from __future__ import annotations

import argparse
import shutil
import sys

from ancilla_bot.cli import envfile, health, process
from ancilla_bot.cli.paths import get_root, get_workspace


def collect_checks(*, include_core: bool = True) -> list[dict]:
    """診断項目を [{id, label, ok, detail, next, optional}] で返す。

    include_core=False は Core 自身から呼ぶとき用（機能の状態の API）。動いている Core には意味の無い
    導入の検査（root / Python / Git / .env。Docker の image には Git も .env も無い）と Core の生存確認を外す。
    """
    root = get_root()
    out: list[dict] = []

    def check(id: str, label: str, ok: bool, detail: str = "", *, next_cmd: str | None = None, optional: bool = False) -> None:
        out.append({"id": id, "label": label, "ok": ok, "detail": detail, "next": next_cmd, "optional": optional})

    if include_core:
        check("root", "Installation root", root.is_dir(), str(root))
        check("python", "Python", sys.version_info >= (3, 11), f"{sys.version.split()[0]}", next_cmd=None)
        check("git", "Git", shutil.which("git") is not None, shutil.which("git") or "not found")

        env_p = envfile.env_path(root)
        check("env", ".env", env_p.is_file(), str(env_p) if env_p.is_file() else "missing", next_cmd="ancilla install core")

    ws = get_workspace()
    writable = False
    try:
        ws.mkdir(parents=True, exist_ok=True)
        probe = ws / ".ancilla_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except OSError:
        writable = False
    check("workspace", "Workspace writable", writable, str(ws), next_cmd="ancilla install core")

    if include_core:
        core_pid = process.get_running_pid("core")
        check("core_process", "Core process", core_pid is not None, f"pid={core_pid}" if core_pid else "not running", next_cmd="ancilla start")

        healthy = health.check_health()
        check("core_health", "Core health", healthy, health.health_url(), next_cmd="ancilla logs core")

    from ancilla_bot.llm.auto_model import is_auto, pick_auto

    provider = (envfile.get_value("LLM_PROVIDER") or "ollama").strip().lower()
    if provider == "openai":
        base = (envfile.get_value("LLM_BASE_URL") or "").strip()
        model = (envfile.get_value("LLM_MODEL") or "").strip()
        if is_auto(model) and base:
            names = health.openai_models(base)
            try:
                if names is None:
                    raise ValueError(f"endpoint unreachable: {base}")
                resolved = pick_auto(names, setting="LLM_MODEL")
                check("llm", "LLM provider", True, f"openai base={base} model=auto -> {resolved}", next_cmd="ancilla setup provider")
            except ValueError as exc:
                check("llm", "LLM provider", False, str(exc), next_cmd="ancilla setup provider")
        else:
            check("llm", "LLM provider", bool(base and model), f"openai base={base or '?'} model={model or '?'}", next_cmd="ancilla setup provider")
    else:
        ollama = (envfile.get_value("OLLAMA_BASE_URL") or "http://localhost:11434").rstrip("/")
        models = health.ollama_models(ollama)
        check("ollama", "Ollama reachable", models is not None, ollama, next_cmd="ancilla setup provider")
        model = (envfile.get_value("OLLAMA_MODEL") or "").strip()
        if is_auto(model):
            try:
                if models is None:
                    raise ValueError("auto")
                resolved = pick_auto(models, setting="OLLAMA_MODEL")
                check("ollama_model", "Ollama model", True, f"auto -> {resolved}")
            except ValueError as exc:
                check("ollama_model", "Ollama model", False, str(exc), next_cmd="ancilla setup provider")
        else:
            model_ok = bool(model) and models is not None and health.ollama_has_model(models, model)
            check("ollama_model", "Ollama model", model_ok, model or "not set", next_cmd="ancilla setup provider")

    search = (envfile.get_value("WEB_SEARCH_PROVIDER") or "").strip().lower()
    search_ok = True
    search_detail = search or "ddgs (fallback only)"
    if search == "brave" and not envfile.get_value("BRAVE_API_KEY"):
        search_ok = False
        search_detail = "brave (missing BRAVE_API_KEY)"
    elif search == "tavily" and not envfile.get_value("TAVILY_API_KEY"):
        search_ok = False
        search_detail = "tavily (missing TAVILY_API_KEY)"
    check("web_search", "Web Search provider", search_ok, search_detail, next_cmd="ancilla setup keys")

    discord_tok = bool(envfile.get_value("DISCORD_BOT_TOKEN"))
    slack_ok = bool(envfile.get_value("SLACK_BOT_TOKEN") and envfile.get_value("SLACK_APP_TOKEN"))
    check("discord", "Discord configured", discord_tok, "token set" if discord_tok else "not configured", next_cmd="ancilla setup keys", optional=True)
    check("slack", "Slack configured", slack_ok, "tokens set" if slack_ok else "not configured", next_cmd="ancilla setup keys", optional=True)

    from ancilla_bot.browser.session import find_browser

    browser = find_browser()
    check(
        "browser", "Browser", browser is not None,
        browser or "Chrome / Chromium が見つかりません。インストールすると browser ツールを使えます（場所の指定は ANCILLA_BROWSER_PATH）",
        optional=True,
    )

    from ancilla_bot.tools.sandbox import docker_available

    sandbox_ok = docker_available()
    check(
        "sandbox", "Code sandbox", sandbox_ok,
        "Docker で隔離して実行します（sandbox_run）" if sandbox_ok
        else "Docker が見つかりません。コードの実行は bash（ホストでの実行、承認が要る）になります",
        optional=True,
    )

    return out


def cmd_doctor(_args: argparse.Namespace) -> int:
    print("Ancilla Doctor")
    print()
    failures = 0
    for c in collect_checks():
        line = f"{'[ok]' if c['ok'] else '[x]'} {c['label']}"
        if c["detail"]:
            line = f"{line}: {c['detail']}"
        print(line)
        if not c["ok"]:
            failures += 1
            if c["next"]:
                print(f"    -> {c['next']}")

    print()
    if failures:
        print(f"{failures} check(s) failed.")
        return 1
    print("All checks passed.")
    return 0
