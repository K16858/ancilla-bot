"""起動前の LLM endpoint / モデル確認。失敗時は heartbeat を回さない。"""

from __future__ import annotations


from loguru import logger

from ancilla_bot import settings


def run_preflight() -> str | None:
    """問題があれば理由文字列。問題なければ None。"""
    from ancilla_bot.llm.auto_model import is_auto, pick_auto

    provider = settings.get("LLM_PROVIDER").lower()
    if provider == "openai":
        base = settings.get("LLM_BASE_URL")
        model = settings.get("LLM_MODEL")
        if not base or not model:
            return "LLM_BASE_URL and LLM_MODEL are required for openai."
        if is_auto(model):
            from ancilla_bot.cli.health import openai_models

            names = openai_models(base)
            if names is None:
                return f"LLM endpoint unreachable: {base}"
            try:
                pick_auto(names, setting="LLM_MODEL")
            except ValueError as exc:
                return str(exc)
        return _probe_inference()
    from ancilla_bot.cli import health

    base = settings.get("OLLAMA_BASE_URL").rstrip("/")
    models = health.ollama_models(base)
    if models is None:
        return f"LLM endpoint unreachable: {base}"
    model = settings.get("OLLAMA_MODEL")
    if not model:
        return "OLLAMA_MODEL is not set."
    if is_auto(model):
        try:
            pick_auto(models, setting="OLLAMA_MODEL")
        except ValueError as exc:
            return str(exc)
    elif not health.ollama_has_model(models, model):
        return f"Ollama model not found: {model}"
    return _probe_inference()


def _probe_inference() -> str | None:
    from ancilla_bot.llm import send_chat

    try:
        raw = send_chat([{"role": "user", "content": "ping"}], think=False)
    except Exception as e:
        return f"LLM inference failed: {e}"
    if not (raw or "").strip():
        return "LLM inference returned empty output."
    logger.info("preflight inference ok")
    return None
