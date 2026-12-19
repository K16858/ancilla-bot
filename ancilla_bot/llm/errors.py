"""LLM 呼び出しの失敗を、ユーザーが直す場所のわかる文面に分類する。"""

from __future__ import annotations

import httpx

# 解析失敗（parse）以外の文面はすべてこれで始まる。失敗判定の接頭辞に使う。
LLM_ERROR_PREFIX = "LLM の呼び出しに失敗"

_CONNECT = f"{LLM_ERROR_PREFIX}しました（接続できません）。LLM の URL とサーバーが動いているかを確かめてください。"


def describe_llm_error(exc: BaseException) -> tuple[str, str]:
    """例外を (kind, ユーザー向けメッセージ) に変換する。"""
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "connect", _CONNECT
    if isinstance(exc, httpx.TimeoutException):
        return "timeout", f"{LLM_ERROR_PREFIX}しました（時間切れ）。モデルの応答が間に合いませんでした。"
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in (401, 403):
            return "auth", f"{LLM_ERROR_PREFIX}しました（認証エラー）。API キーを確かめてください。"
        body = exc.response.text.lower()
        # ツール呼び出しに対応していないモデル・サーバーの応答（例: "does not support tools"、
        # "tools param requires --jinja"、"tool choice requires ..."）。本文に model を含むこともあるので先に見る
        if status in (400, 422, 500) and "tool" in body:
            return "tools", (
                f"{LLM_ERROR_PREFIX}しました（ツール呼び出しに未対応）。"
                "モデルとサーバーがツール呼び出し（tools）に対応しているかを確かめてください（docs/models.md）。"
            )
        if status == 404 or (status in (400, 422) and "model" in body):
            return "model", f"{LLM_ERROR_PREFIX}しました（モデル名の誤り）。設定したモデル名を確かめてください。"
        return "http", f"{LLM_ERROR_PREFIX}しました（HTTP {status}）。"
    if isinstance(exc, ValueError) and "接続できません" in str(exc):
        return "connect", _CONNECT
    return "parse", "応答の解析に失敗しました。もう一度試してください。"
