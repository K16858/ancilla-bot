"""承認モードに関係なく実行しない操作の一覧。該当したら decide() が常に DENY（承認カードも出さない）。"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ancilla_bot.runtime.capability import Capability, get_capability

# ponytail: コマンド文字列の照合なので、書き方を変えれば回避できる（`.e""nv` など）。bash はもともと毎回カードなので、
# これは見落としを止める柵。確実に止めるには、Core のファイルを bash から見えない所（別のユーザー、サンドボックス）に置く。
_PROTECTED = re.compile(
    r"(?<!\w)\.env(?!\w)|ancilla\.db|vault\.key|local_api_token|mcp\.json|homelab\.yaml|browser-profile|active_persona|personas/"
    # 設定・トークン・保管庫・持ち主を変える CLI と、承認の代行（ancilla / ancilla.exe / python -m ancilla_bot.cli。間のオプションも含む）
    r"|\bancilla(?:\.exe|_bot\.cli(?:\.main)?)?[\"']?(?:\s+-\S+(?:\s+[^-\s]\S*)?)*\s+(?:setup|api|vault|approve|mail\s+owner)\b",
    re.IGNORECASE,
)
_RISKY_EFFECTS = {"external_write", "send", "destructive"}
_MONEY = {
    "transfer", "payment", "pay", "purchase", "checkout", "buy", "sell", "trade",
    "invest", "remit", "wire",
}
_CRED = {"password", "passwd", "2fa", "mfa", "otp", "totp", "recovery"}
_ACCOUNT_OPS = {"delete", "close", "remove"}


def _words(tool_name: str) -> set[str]:
    name = tool_name.split("__", 1)[-1]
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return {w for w in re.split(r"[^A-Za-z0-9]+", name.lower()) if w}


def _protected_state(tool_name: str, args: dict[str, Any], cap: Capability) -> bool:
    # ファイル系ツールは workspace_io._resolve で workspace 内に閉じているのでここでは見ない
    if tool_name != "bash":
        return False
    return bool(_PROTECTED.search(str(args.get("command") or "")))


def _money(tool_name: str, args: dict[str, Any], cap: Capability) -> bool:
    return cap.effect in _RISKY_EFFECTS and bool(_words(tool_name) & _MONEY)


def _credentials(tool_name: str, args: dict[str, Any], cap: Capability) -> bool:
    if cap.effect not in _RISKY_EFFECTS:
        return False
    w = _words(tool_name)
    return bool(w & _CRED) or ("account" in w and bool(w & _ACCOUNT_OPS))


# なりすましは、それを扱うツールを入れるとき（3-5）に足す。
# ブラウザのクリックと入力は、押す相手を見ないと分からないので browser/guard.py が止める。
# (id, 理由, matcher(tool_name, args, capability) -> bool)
NEVER_LIST: list[tuple[str, str, Callable[[str, dict[str, Any], Capability], bool]]] = [
    ("protected_state", "承認モード・規則・資格情報・監査ログを変えたり読んだりさせない", _protected_state),
    ("money", "送金・振込・売買・決済", _money),
    ("credentials", "パスワードや二段階認証の変更・アカウントの削除", _credentials),
]


def never_match(tool_name: str, args: dict[str, Any] | None = None) -> tuple[str, str] | None:
    cap = get_capability(tool_name)
    if cap is None:
        return None
    a = args if isinstance(args, dict) else {}
    for id_, reason, matcher in NEVER_LIST:
        if matcher(tool_name, a, cap):
            return id_, reason
    return None


def never_reason(tool_name: str, args: dict[str, Any] | None = None) -> str | None:
    m = never_match(tool_name, args)
    return f"{m[0]}: {m[1]}" if m else None
