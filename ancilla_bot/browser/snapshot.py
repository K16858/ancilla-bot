"""アクセシビリティの木（CDP の Accessibility.getFullAXTree）を、読むための文章にする。"""

from __future__ import annotations

from typing import Callable
from urllib.parse import urlsplit

from ancilla_bot import vault

# 保管庫の値は、長さで切る前に伏せる（切った後では一致せず、前半が残る）

_ACT = frozenset({
    "button", "link", "textbox", "searchbox", "combobox", "checkbox", "radio", "switch", "tab", "menuitem",
    "menuitemcheckbox", "menuitemradio", "option", "slider", "spinbutton", "listbox", "treeitem", "DisclosureTriangle",
})
# 日付と時刻の欄は、中の「年」「月」の部品ではなく欄そのものを 1 つの欄として出す
_FIELDS = frozenset({"textbox", "searchbox", "spinbutton", "Date", "DateTime", "InputTime"})
_SHOW_VALUE = frozenset({"combobox", "slider", "meter", "progressbar"})  # 文字を打てないものだけ
_SKIP = frozenset({"RootWebArea", "InlineTextBox", "LineBreak", "none", "generic", "ListMarker"})


def _text(node: dict, key: str) -> str:
    return " ".join(str(node.get(key, {}).get("value") or "").split())


def _props(node: dict) -> dict:
    return {p["name"]: p["value"].get("value") for p in node.get("properties", [])}


def _is_field(node: dict) -> bool:
    """文字を打てる欄か。contenteditable は role ではなく editable で分かる。"""
    return _text(node, "role") in _FIELDS or bool(_props(node).get("editable"))


def _field_text(node: dict, nodes: dict, mine: str | None) -> str:
    """欄の中身は出さない。エージェント自身が打った文字がそのまま残っているときだけ見せる。"""
    if value := _text(node, "value"):
        if mine and value == " ".join(mine.split()):
            return f' = "{vault.scrub(value)[:200]}"'
        return " （入力あり）"
    if _text(node, "role") in _FIELDS:
        return ""  # 空の入力欄の子は、プレースホルダの文字のことがある
    stack = list(node.get("childIds", []))  # contenteditable
    while stack:
        child = nodes.get(stack.pop(), {})
        if _text(child, "role") == "StaticText" and _text(child, "name"):
            return " （入力あり）"
        stack += child.get("childIds", [])
    return ""


def title_of(tree: list[dict]) -> str:
    return vault.scrub(_text(tree[0], "name")) if tree else ""


def _namer(tree: list[dict]) -> Callable[[dict], str]:
    """画面に出す名前を作る関数。"""
    # 欄の値は、ラベルなどの名前に取り込まれることがあるので、名前からも消す
    # ponytail: 4 文字未満は、ふつうの言葉を壊すので消さない
    typed = sorted((v for n in tree if _is_field(n) and len(v := vault.scrub(_text(n, "value"))) >= 4), key=len, reverse=True)

    def name_of(node: dict) -> str:
        name = vault.scrub(_text(node, "name"))  # 欄の値で置き換える前に（先だと値の一部が残る）
        for v in typed:
            name = name.replace(v, "（入力値）")
        return name[:300]

    return name_of


def element(tree: list[dict], backend_id: int) -> tuple[str, str, str] | None:
    """(role, 画面に出す名前, そのままの名前)。画面に出ない要素は None。"""
    for n in tree:
        if n.get("backendDOMNodeId") == backend_id and not n.get("ignored"):
            return _text(n, "role"), _namer(tree)(n), _text(n, "name")
    return None


def render(tree: list[dict], ref_of: Callable[[int], int], mine: Callable[[int], str | None] = lambda b: None) -> list[str]:
    """1 つのフレームの木を行にする。ref_of は backendDOMNodeId を ref の番号にする。mine はエージェントがその欄に打った文字。"""
    nodes = {n["nodeId"]: n for n in tree}
    name_of = _namer(tree)
    out: list[str] = []

    def walk(node_id: str, depth: int, named: bool) -> None:
        node = nodes.get(node_id)
        if node is None:
            return
        role = _text(node, "role")
        ignored = node.get("ignored")
        if _is_field(node):  # 中には入らない
            if not ignored:
                ref = f" [ref={ref_of(node['backendDOMNodeId'])}]" if "backendDOMNodeId" in node else ""
                text = _field_text(node, nodes, mine(node.get("backendDOMNodeId")))
                out.append(f'{"  " * depth}{role} "{name_of(node)}"{ref}{text}')
            return
        show = False
        if not ignored and role not in _SKIP:
            if role == "StaticText":
                if not named and _text(node, "name"):
                    out.append("  " * depth + vault.scrub(_text(node, "name")))
                return
            name = name_of(node)
            show = bool(name) or role in _ACT
            if show:
                line = f'{"  " * depth}{role} "{name}"'
                if role in _ACT and "backendDOMNodeId" in node:
                    line += f" [ref={ref_of(node['backendDOMNodeId'])}]"
                if role in _SHOW_VALUE and (value := _text(node, "value")):
                    line += f" = {vault.scrub(value)[:200]}"
                props = _props(node)
                line += "".join(f" {k}" for k in ("checked", "disabled", "expanded", "selected", "focused")
                                if props.get(k) not in (None, False, "false"))
                out.append(line)
                named = named or (bool(name) and (role in _ACT or role == "heading"))  # 名前にした文字は繰り返さない
        for child in node.get("childIds", []):
            walk(child, depth + show, named)

    if tree:
        walk(tree[0]["nodeId"], 0, False)
    return out


def show_url(url: str) -> str:
    """スキーム・ホスト・パスだけ。クエリと # の中身、ユーザー名は出さない。"""
    u = urlsplit(url)
    if u.scheme not in ("http", "https"):
        return f"{u.scheme}:"
    out = f"{u.scheme}://{u.netloc.rsplit('@', 1)[-1]}{u.path}"[:500]
    return out + ("?…" if u.query else "") + ("#…" if u.fragment else "")
