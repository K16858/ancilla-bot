"""
LLM プロバイダ切替（ollama / openai 互換）。呼び出しのたびに LLM_PROVIDER を読む。
"""

from dotenv import load_dotenv

from ancilla_bot import settings

load_dotenv()


def _provider_module():
    provider = settings.get("LLM_PROVIDER").lower()
    if provider == "openai":
        from ancilla_bot.llm import openai_client as mod
    elif provider == "ollama":
        from ancilla_bot.llm import ollama_client as mod
    else:
        raise ValueError(f"未対応の LLM_PROVIDER: {provider}（ollama または openai）")
    return mod


def send_chat(*args, **kwargs):
    return _provider_module().send_chat(*args, **kwargs)


def send_chat_message(*args, **kwargs):
    return _provider_module().send_chat_message(*args, **kwargs)


__all__ = ["send_chat", "send_chat_message"]
