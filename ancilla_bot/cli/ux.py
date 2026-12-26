"""失敗メッセージの定型（原因 + 次コマンド）と、入力の行の編集。"""

from __future__ import annotations


def line_editing() -> None:
    """input() の行の編集を readline に任せる。

    無いと、端末によっては Backspace が全角文字を1バイトずつ消し、残った半端なバイトで input() が落ちる。
    """
    try:
        import readline  # noqa: F401
    except ImportError:  # Windows には無い（Windows の端末は1文字ずつ消す）
        pass


def fail(message: str, *, cause: str | None = None, next_cmds: list[str] | None = None) -> int:
    """標準エラーに失敗内容を出し、常に非ゼロを返す。"""
    print(message, flush=True)
    if cause:
        print(flush=True)
        print(cause, flush=True)
    if next_cmds:
        print(flush=True)
        if len(next_cmds) == 1:
            print("Next:", flush=True)
        else:
            print("Next:", flush=True)
        for cmd in next_cmds:
            print(f"  {cmd}", flush=True)
    return 1
