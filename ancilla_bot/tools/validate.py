"""ツールの引数をJSON Schemaの一部（type/required/enum/additionalProperties/items）で検証する。"""

from __future__ import annotations

from typing import Any

from ancilla_bot.tools.spec import TOOL_PARAMETERS

# 文字列から数値への変換はしない（誤りをそのままモデルに返す）。anyOf/$ref などは見ずに通す。
_TYPES: dict[str, Any] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def _kind(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    names = {str: "string", int: "integer", float: "number", list: "array", dict: "object"}
    return names.get(type(v), type(v).__name__)


def _check(value: Any, schema: dict[str, Any], path: str) -> str | None:
    want = schema.get("type")
    if want is not None:
        wants = want if isinstance(want, list) else [want]
        if not any(_TYPES.get(t, lambda v: True)(value) for t in wants):
            return f"argument '{path}' must be {' or '.join(wants)}, got {_kind(value)}"
    if "enum" in schema and value not in schema["enum"]:
        return f"argument '{path}' must be one of {schema['enum']}, got {value!r}"
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        required = schema.get("required") or []
        for key in required:
            if key not in value:
                return f"missing required argument '{path + '.' if path else ''}{key}'"
        for key, v in value.items():
            sub = f"{path}.{key}" if path else key
            if v is None and key in props and key not in required:
                continue  # 任意の引数の null は、省いたのと同じに扱う（モデルがよく送る）
            if key in props:
                err = _check(v, props[key], sub)
                if err:
                    return err
            elif schema.get("additionalProperties") is False:
                return f"unknown argument '{sub}'"
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, v in enumerate(value):
            err = _check(v, schema["items"], f"{path}[{i}]")
            if err:
                return err
    return None


# 旧名の引数を新名へ直す（ツール名 -> {旧名: 新名}）
_ALIASES = {"web_search": {"unknown": "query"}}


def normalize_args(tool_name: str, args: Any) -> Any:
    """旧名の引数を新名に直す。新名がすでにあれば旧名は捨てる。"""
    aliases = _ALIASES.get(tool_name)
    if not aliases or not isinstance(args, dict):
        return args
    out = dict(args)
    for old, new in aliases.items():
        if old in out:
            value = out.pop(old)
            out.setdefault(new, value)
    return out


def invalid_args_message(tool_name: str, error: str) -> str:
    """引数エラーをモデルに返す文。ツールの完全なスキーマを添え、次のターンで直せるようにする。"""
    from ancilla_bot.tools.schemas import describe_tool

    return f"Error: invalid arguments for {tool_name}: {error}\n{describe_tool(tool_name)}"


def validate_args(tool_name: str, args: Any) -> str | None:
    """誤りがあれば引数名を含む説明を返す。スキーマが無い/引数なしの定義ならNone。"""
    schema = TOOL_PARAMETERS.get(tool_name)
    if not schema or not (schema.get("properties") or schema.get("required")):
        return None
    if not isinstance(args, dict):
        return f"arguments must be a JSON object, got {_kind(args)}"
    return _check(args, schema, "")
