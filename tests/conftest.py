import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def character_prompts(tmp_path: Path, monkeypatch) -> Path:
    """CHARACTER.md はローカル上書き（gitignore）なので、テストでは追跡済みの example を使う。"""
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    shutil.copy(ROOT / "data" / "prompts" / "CHARACTER.md.example", prompts / "CHARACTER.md")
    monkeypatch.setenv("ANCILLA_PROMPTS_DIR", str(prompts))
    return prompts


def _redirect(mp: pytest.MonkeyPatch, base: Path) -> None:
    """データの置き場をすべて base 配下へ向ける（パスはどれも呼ぶときに環境変数を読む）。"""
    for k, v in {
        "ANCILLA_ROOT": base,
        "ANCILLA_CONVERSATION_DIR": base / "conversation",
        "ANCILLA_NOTIFICATIONS_DIR": base / "notifications",
    }.items():
        mp.setenv(k, str(v))


@pytest.fixture(autouse=True, scope="session")
def _isolate_data_session(tmp_path_factory):
    """テストが実データ（DB・通知・trace など）に触れないようにする。
    テスト終了後も残るバックグラウンドスレッド（SSE など）が実データへ戻らないよう、セッション全体で一時ディレクトリを既定にする。"""
    mp = pytest.MonkeyPatch()
    _redirect(mp, tmp_path_factory.mktemp("data_session"))
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_data(tmp_path_factory, monkeypatch):
    """テストごとに空のデータ置き場へ向ける（個別テストの monkeypatch は後勝ち）。"""
    _redirect(monkeypatch, tmp_path_factory.mktemp("data"))
    # Docker の有無でツールの一覧が変わらないよう、既定は「Docker 無し」にする（CI の機械には Docker がある）。
    # 時刻を無限大にして、覚えた結果が切れないようにする。sandbox のテストは _cache を戻して確かめる
    from ancilla_bot.tools import sandbox

    monkeypatch.setattr(sandbox, "_cache", (float("inf"), False))
    # 前のテストで付いた「外の内容を読んだ」印を持ち越さない（承認の判定が変わる）
    from ancilla_bot.core.run_context import read_external

    read_external.set(False)
    from ancilla_bot import vault

    monkeypatch.setattr(vault, "_seen", set())  # 取り出した値の記憶はプロセス全体なので、テストごとに空にする
