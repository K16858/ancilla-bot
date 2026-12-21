from pathlib import Path

import pytest
from dotenv import dotenv_values

from ancilla_bot.cli.envfile import read_env_map, set_values, value_source


def test_read_env_map_strips_quotes_skips_comments(tmp_path: Path):
    p = tmp_path / ".env"
    p.write_text(
        "# comment\nFOO='bar'\nBAZ=\"qux\"\nPLAIN=ok\n",
        encoding="utf-8",
    )
    assert read_env_map(p) == {"FOO": "bar", "BAZ": "qux", "PLAIN": "ok"}


def test_set_values_preserves_comment_lines(tmp_path: Path):
    p = tmp_path / ".env"
    p.write_text("# keep\nFOO=old\n", encoding="utf-8")
    changed = set_values({"FOO": "new", "BAR": "added"}, path=p)
    text = p.read_text(encoding="utf-8")
    assert changed == ["FOO", "BAR"]
    assert text.splitlines() == ["# keep", "FOO=new", "BAR=added"]


B = chr(92)  # バックスラッシュ


@pytest.mark.parametrize("value", ["a #b", "x#y", '"x', " sp", "it's", "C:" + B + "path", B + B + "srv" + B + "share", "$HOME", ""])
def test_written_value_reads_back_the_same(tmp_path: Path, value):
    """起動のとき python-dotenv が読む値と、書いた値が同じになる（引用符が要るものは付ける）。"""
    p = tmp_path / ".env"
    set_values({"K": value}, path=p)
    assert dotenv_values(p)["K"] == value
    assert read_env_map(p)["K"] == value


@pytest.mark.parametrize("value", ["${HOME}", "it's #x", "a\nb", "a\rb"])
def test_unwritable_value_writes_nothing(tmp_path: Path, value):
    p = tmp_path / ".env"
    p.write_text("K=old\n", encoding="utf-8")
    with pytest.raises(ValueError):
        set_values({"OTHER": "ok", "K": value}, path=p)
    assert p.read_text(encoding="utf-8") == "K=old\n"


def test_inline_comment_line_is_not_mistaken_for_environment(tmp_path: Path, monkeypatch):
    """手で書いた `K=v  # メモ` を load_env は v と読む。ファイルの値も v と読み、environment と取り違えない。"""
    p = tmp_path / ".env"
    p.write_text("LLM_MODEL=m1  # memo\n", encoding="utf-8")
    monkeypatch.setenv("LLM_MODEL", "m1")
    assert value_source("LLM_MODEL", path=p) == ".env"


def test_write_through_symlink_keeps_link(tmp_path: Path):
    """コンテナの /app/.env は data/.env へのリンク。書いてもリンクのまま、先のファイルが変わる。"""
    target = tmp_path / "data" / ".env"
    target.parent.mkdir()
    target.write_text("K=old\n", encoding="utf-8")
    link = tmp_path / ".env"
    try:
        link.symlink_to(Path("data") / ".env")
    except OSError:
        pytest.skip("symlink を作れない環境")
    set_values({"K": "new"}, path=link)
    assert link.is_symlink()
    assert target.read_text(encoding="utf-8") == "K=new\n"
