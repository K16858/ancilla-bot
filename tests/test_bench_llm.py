import importlib.util
from pathlib import Path

import pytest

from ancilla_bot.llm.tool_adapter import ToolCallResult

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_llm.py"


@pytest.fixture
def bench(monkeypatch):
    spec = importlib.util.spec_from_file_location("bench_llm", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _r(action=None, args=None, answer=None):
    msg = {"role": "assistant", "content": answer or ""}
    if action:
        msg["tool_calls"] = [{"id": "c1", "function": {"name": action, "arguments": "{}"}}]
    return ToolCallResult(action, args, "", answer, None, answer or "raw", msg)


class Fake:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def call(self, messages, images=None):
        self.calls += 1
        return self.results.pop(0)


def test_tools_bench_scores(bench):
    # 8 ケースのうち: 1 件目は妥当、2 件目は不正な引数、3 件目は不適切、6 件目は直接回答 (None 許容)
    results = [
        _r("timer_set", {"seconds": 180}),
        _r("manage_state", {"bogus_key": 1}),
        _r("web_search", {"query": "x"}),
        _r("web_search", {"query": "AI news"}),
        _r("list_workspace", {}),
        _r(None, None, "こんにちは"),
        _r("search_memory", {"query": "旅行"}),
        _r("search_arxiv", {"query": "fast llm inference"}),
    ]
    res = bench.run_tools_bench(Fake(results), reps=1)
    assert res["total"] == 8
    assert res["acceptable"] == 7
    rows = res["rows"]
    assert rows[1]["acceptable"] and rows[1]["args_valid"] is False
    assert not rows[2]["acceptable"]
    assert rows[5]["acceptable"] and rows[5]["args_valid"] is None


def test_idle_bench_stops_on_notify(bench):
    results = [
        _r("web_search", {"query": "ふるさと納税"}),
        _r("fetch_page", {"url": "https://example.invalid/a"}),
        _r("write_file", {"path": "workspace/notes/furusato.md", "content": "x"}),
        _r("notify_user", {"message": "まとめたよ"}),
        _r("web_search", {"query": "unreachable"}),
    ]
    fake = Fake(results)
    res = bench.run_idle_bench(fake, reps=1, max_steps=10)
    row = res["rows"][0]
    assert row["steps"] == 4 and fake.calls == 4
    assert row["file_written"] and row["finished"] and row["greeting_notify"]
    assert res["files_written"] == 1 and res["finished"] == 1


def test_tools_bench_follows_load_skill(bench, monkeypatch):
    # 先に load_skill で手順を読んだら、その次のツールで採点する
    monkeypatch.setattr("ancilla_bot.tools.registry.load_skill", lambda name: f"skill:{name}")
    first = [_r("load_skill", {"name": "timers"}), _r("timer_set", {"duration_sec": 180})]
    rest = [_r(None, None, "ok")] * 7
    res = bench.run_tools_bench(Fake(first + rest), reps=1)
    row = res["rows"][0]
    assert row["path"] == ["load_skill(timers)", "timer_set"]
    assert row["acceptable"] and row["action_input"] == {"duration_sec": 180}
    assert res["skill_first"] == 1
