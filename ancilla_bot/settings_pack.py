"""会話から設定を見て変える道具（settings_show / settings_change）を Pack として登録する。

settings_change は、どの承認モードでも毎回カードを出す（effect ルールや許可では省けないように、policy_hook で判定する）。
変えてよい名前は settings_api の CHAT_OK / CHAT_IF_EMPTY だけ。
"""

from __future__ import annotations

import os
from typing import Any

from ancilla_bot import settings
from ancilla_bot.api import settings_api
from ancilla_bot.api.onboarding_api import _redact, redact_urls
from ancilla_bot.board_pack import _quote
from ancilla_bot.cli import envfile
from ancilla_bot.packs import Pack
from ancilla_bot.settings import BY_NAME, SETTINGS, Setting

_MAX_OUTPUT = 6000
_MAX_SHOWN = 20
_MAX_CHANGES = 10
_LLM = frozenset({"LLM_MODEL", "OLLAMA_MODEL", "OLLAMA_THINK", "LLM_MAX_TOKENS", "OLLAMA_VISION_ENABLED"})
# 空の接続先を入れると、保存済みの鍵がその先へ送られる。鍵があるときは会話で入れさせない
_SENT_TO = {
    "HA_URL": ("HA_TOKEN",),
    "SEARXNG_URL": ("SEARXNG_TOKEN", "SEARXNG_PASSWORD"),
    "STT_BASE_URL": ("STT_API_KEY",),
    "TTS_BASE_URL": ("TTS_API_KEY",),
    "PROMETHEUS_URL": ("PROMETHEUS_TOKEN",),
}
_NO_OTHER_WAY = "このことを利用者に伝えてください。bash など、ほかの方法で変えようとしないでください。"


def _has(name: str) -> bool:
    """今の環境か .env に値があるか（再起動が要る設定は、.env だけに書かれる）。"""
    return bool(os.environ.get(name, "").strip() or (envfile.read_env_map().get(name) or "").strip())


def _current(name: str) -> str | None:
    env, saved = os.environ.get(name, "").strip(), envfile.read_env_map().get(name)
    if not BY_NAME[name].live and saved is not None:  # 再起動までの os.environ は古い
        return saved
    return env or saved


def _shown(name: str, value: str | None) -> str:
    if value and value.strip():
        return _quote(redact_urls(value))
    default = BY_NAME[name].default
    return "既定（空）" if default in (None, "") else f"既定 {_quote(default)}"


def _unused(name: str) -> str | None:
    """今の LLM_PROVIDER では使わない設定なら、その旨。変えても効かないのに、変わったように見えるのを防ぐ。"""
    openai = settings.get("LLM_PROVIDER").strip().lower() == "openai"
    if name in (("OLLAMA_MODEL",) if openai else ("LLM_MODEL", "LLM_MAX_TOKENS")):
        return f"今のつなぎ方では使われません（モデルは {'LLM_MODEL' if openai else 'OLLAMA_MODEL'}）"
    return None


def _why_not(s: Setting, value: str | None) -> str | None:
    """会話で変えられない理由。変えられるなら None。"""
    if s.secret:
        return "秘密の値は会話に書かないでください。WebUI の「設定」か `ancilla setup` で入れます"
    if s.locked:
        return "Core のマシンの `.env` でだけ変えられます"
    if s.name in settings_api.CHAT_OK:
        return _unused(s.name)
    if s.name in settings_api.CHAT_IF_EMPTY:
        if value is None or not value.strip() or _has(s.name):
            return "会話では空のときに入れることだけできます。変える・消すのは Core のマシンの WebUI の「設定」です"
        if any(_has(k) for k in _SENT_TO.get(s.name, ())):
            return "保存済みの鍵がこの接続先へ送られるので、Core のマシンの WebUI の「設定」で入れてください"
        return None
    where = "Core のマシンの WebUI" if s.name in settings_api.CORE_ONLY else "WebUI"
    return f"{where} の「設定」で変えてください"


def _parse(args: Any) -> dict[str, str | None]:
    """settings_change の引数を確かめる（カードを出す前と、承認の後の実行で同じもの）。断るときは ValueError。"""
    values = args.get("values") if isinstance(args, dict) else None
    if not isinstance(values, dict) or not 1 <= len(values) <= _MAX_CHANGES:
        raise ValueError(f'values に {{"名前": "値"}} を1〜{_MAX_CHANGES}件指定してください')
    out: dict[str, str | None] = {}
    for name, value in values.items():
        s = BY_NAME.get(name)
        if s is None:  # 名前の欄に秘密を入れてくることもあるので、繰り返さない
            raise ValueError("知らない設定の名前があります。settings_show で名前を確かめてください")
        if isinstance(value, bool):
            value = "true" if value else "false"
        elif isinstance(value, (int, float)):
            value = str(value)
        elif value is not None and not isinstance(value, str):
            raise ValueError(f"{name}: 値は文字列・数・true/false・null のどれかにしてください")
        if why := _why_not(s, value):
            raise ValueError(f"{name}: {why}。")
        out[name] = value
    if err := settings_api.check_values(out, local=True):
        raise ValueError(f"{err[1]['name']}: {err[1]['error']}。")
    return out


def _how(s: Setting) -> str:
    if s.secret:
        return "秘密: WebUI の「設定」か `ancilla setup` で入れる（会話には書かない）"
    if s.locked:
        return "`.env` だけ"
    if s.name in settings_api.CHAT_OK:
        return _unused(s.name) or "会話で変えられる"
    if s.name in settings_api.CHAT_IF_EMPTY:
        return "会話では空のときだけ" + ("（今は Core のマシンの WebUI の「設定」）" if _has(s.name) else "")
    return ("Core のマシンの " if s.name in settings_api.CORE_ONLY else "") + "WebUI の「設定」"


def _overview() -> str:
    lines = ["会話で変えられる設定（詳しくは settings_show に言葉を渡す）:"]
    for group in dict.fromkeys(s.group for s in SETTINGS):
        if names := [s.name for s in SETTINGS if s.group == group and s.name in settings_api.CHAT_OK]:
            lines.append(f"{group}: {' '.join(names)}")
    lines.append(f"空のときだけ: {' '.join(sorted(settings_api.CHAT_IF_EMPTY))}")
    return "\n".join(lines)


def settings_show(query: str = "", **_: Any) -> str:
    words = str(query or "").lower().split()
    score = {s.name: sum(w in f"{s.name} {s.group} {s.help}".lower() for w in words) for s in SETTINGS}
    hits = [s for s in SETTINGS if score[s.name]]
    if not hits:
        return _overview()
    # 言葉が多く当たったものを先に。同じなら、会話で変えられるものを先に
    hits.sort(key=lambda s: (-score[s.name], s.name not in settings_api.CHAT_OK | settings_api.CHAT_IF_EMPTY))
    items = {i["name"]: i for i in settings_api.list_settings()}
    out: list[str] = []
    used = 0
    for s in hits[:_MAX_SHOWN]:
        if s.secret:
            value = "入っている" if items[s.name]["set"] else "空"
        else:
            value = _shown(s.name, _current(s.name))[:200]
        line = f"- {s.name} = {value}: {s.help}\n  変え方: {_how(s)}"
        used += len(line) + 1
        if out and used > _MAX_OUTPUT - 100:
            break
        out.append(line)
    if rest := len(hits) - len(out):
        out.append(f"ほかに{rest}件は省略。言葉を絞ってください")
    return "\n".join(out)


def _restore(old: dict[str, str], names: list[str]) -> list[str]:
    """前の .env の値へ戻す。戻せなかった名前を返す（1件の失敗でほかを残さないよう、1件ずつ）。"""
    return [n for n in names if settings_api.patch({"values": {n: old.get(n)}}, local=True)[0] != 200]


def _missing(name: str) -> str | None:
    """入れた設定に対の秘密がまだ無いときの、入れ方の1行。"""
    if name == "HA_URL" and not _has("HA_TOKEN"):
        return "HA_TOKEN がまだ空です。WebUI の「設定」で入れてください（会話には書かない）。"
    if name == "ANCILLA_MAIL_HOST":
        from ancilla_bot import vault

        if not any(i["name"] == "mail-imap" for i in vault.list_items()):
            return "メールのパスワードがまだありません。Core のマシンで `ancilla vault set mail-imap --for imap://<サーバー>:993`（docs/mail.md）。"
    return None


def settings_change(values: Any = None, **_: Any) -> str:
    try:
        new = _parse({"values": values})  # カードの後で状態が変わっていないか、もう一度確かめる
    except ValueError as e:
        return f"Error: {e}\n{_NO_OTHER_WAY}"
    saved = envfile.read_env_map()
    before = {n: _current(n) for n in new}
    # local=True: 名前は上の _parse が CHAT_OK / CHAT_IF_EMPTY に絞り、利用者がカードを承認している
    code, got = settings_api.patch({"values": new}, local=True)
    if code != 200:
        return f"Error: {got['name']}: {got['error']}"
    if new.keys() & _LLM:  # 使えないモデルにすると、直すための会話もできなくなる
        from ancilla_bot.cli import preflight

        try:
            err = preflight.run_preflight()
        except Exception as e:
            err = f"LLM check failed: {type(e).__name__}"
        if err:
            if failed := _restore(saved, list(new)):
                return f"Error: LLM を確かめられず、{', '.join(failed)} を前の値に戻せませんでした。WebUI の「設定」で直してください: {_redact(err)}"
            return f"Error: LLM を確かめられなかったので、前の値に戻しました: {_redact(err)}"
    lines = ["設定を変えました。"]
    for name, value in new.items():
        when = "今から効きます" if BY_NAME[name].live else "`ancilla restart` のあとで効きます"
        lines.append(f"- {name}: {_shown(name, before[name])} → {_shown(name, value)}（{when}）")
    lines += [hint for name, value in new.items() if value and (hint := _missing(name))]
    return "\n".join(lines)


def _register_tools() -> None:
    from ancilla_bot.tools.schemas import _schema
    from ancilla_bot.tools.spec import ToolSpec, register

    register(ToolSpec(
        "settings_show",
        # モデルに常に見えるのは最初の1文だけ（tool_adapter._one_liner）
        "Show Ancilla's own settings, {\"query\": \"通知\"}; call this for 静かにして, 通知は夜は止めて, Home Assistant をつなぎたい, 設定を変えたい. "
        "query: words matched against setting names and Japanese descriptions (e.g. 静か 通知). Secret values are never shown.",
        _schema({"query": {"type": "string", "description": "words separated by spaces; empty = list of names"}}),
        "local_read", "settings", settings_show,
    ))
    register(ToolSpec(
        "settings_change",
        'Change Ancilla\'s settings after the user approves: {"values": {"NAME": "value"}}, names from settings_show. '
        "null restores the default. Never ask the user to type a password or token in chat.",
        _schema({"values": {"type": "object", "description": "1-10 settings: {NAME: value or null}"}}, required=["values"]),
        "privileged", "settings", settings_change,
    ))


def _policy_hook(name: str, args: dict[str, Any], autonomous: bool) -> tuple[str, str]:
    from ancilla_bot.runtime import policy

    if autonomous:
        return policy.DENY, f"Error: capability '{name}' is denied for autonomous runs."
    try:
        _parse(args)
    except ValueError as e:
        return policy.DENY, f"Error: {e}\n{_NO_OTHER_WAY}"
    return policy.REQUIRE_APPROVAL, f"Error: capability '{name}' (privileged) requires approval."


def _approval_detail(name: str, args: dict[str, Any], created: Any = None) -> str | None:
    if name != "settings_change":
        return None
    try:
        new = _parse(args)
    except ValueError as e:
        return f"このまま承認しても変えられません: {e}\n"
    lines = []
    for n, value in new.items():
        s = BY_NAME[n]
        # 新しい値は承認するものそのものなので、伏せずに出す。JSON の文字列にして、行を偽れないようにする
        after = _shown(n, None) if not value or not value.strip() else _quote(value)
        lines += [f"- {n}: {s.help}", f"  今の値: {_shown(n, _current(n))} → 新しい値: {after}（{'すぐ効く' if s.live else '再起動のあと'}）"]
    return "\n".join(lines) + "\n"


PACK = Pack(
    name="settings", register_tools=_register_tools,
    args_tools=frozenset({"settings_change"}), policy_hook=_policy_hook, approval_detail=_approval_detail,
)
