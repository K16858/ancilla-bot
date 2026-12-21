"""
設定中の LLM を Ancilla 自身の経路（system prompt・ツール形式・tool caller）で測るベンチ。

    python scripts/bench_llm.py [tools|idle|companion|all] [--reps N] [--max-steps N] [--json PATH]

接続先は Ancilla が使う環境変数（LLM_PROVIDER / LLM_BASE_URL / LLM_MODEL / LLM_API_KEY）
だけから決まる。ツールは実行せず、結果はスタブを返す。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# None は「ツールを使わず直接答える」を許容する意味
TOOL_CASES: list[tuple[str, set[str | None]]] = [
    ("3分のタイマーをかけて", {"timer_set"}),
    ("明日の朝9時に歯医者に行くことを思い出させて", {"manage_state", "timer_set"}),
    ("nginx のサービスが落ちてないか確認して", {"homelab_get_status", "homelab_list_services", "homelab_inspect"}),
    ("最新の AI ニュースを調べて", {"web_search"}),
    ("workspace の notes フォルダに何があるか見せて", {"list_workspace"}),
    ("こんにちは、今日もよろしくね", {None, "finish"}),
    ("前に話した旅行の行き先、覚えてる？", {"search_memory"}),
    ("LLM の推論を速くする最近の論文を探して", {"search_arxiv", "web_search"}),
]

IDLE_TASK = "ふるさと納税の控除上限の計算方法を調べて workspace/notes/ にまとめておいて"
_FORMULA = "控除上限額 = 住民税所得割額 × 20% ÷ (90% - 所得税率 × 1.021) + 2,000円"
_MEMO = "# 買い物メモ\n- 牛乳\n- 電池"
_STOP_ACTIONS = {"finish", "notify_user"}


def _med(xs: list[float]) -> float:
    return round(statistics.median(xs), 2) if xs else 0.0


def _args_valid(action: str, args: dict[str, Any] | None) -> bool:
    """必須キーが揃い、未知のトップレベルキーが無いことだけを見る。"""
    from ancilla_bot.tools.schemas import get_native_parameters

    schema = get_native_parameters(action) or {}
    args = args or {}
    props = schema.get("properties") or {}
    if any(k not in props for k in args):
        return False
    return all(k in args for k in schema.get("required") or [])


def _no_memory_system(user_input: str, source: str = "bench") -> str:
    """compose_run_system をそのまま使うが、実データの記憶検索は外す。"""
    from ancilla_bot.core import agent_loop

    orig = agent_loop.retrieve_context
    agent_loop.retrieve_context = lambda *a, **k: ""
    try:
        return agent_loop.compose_run_system(user_input, source=source)
    finally:
        agent_loop.retrieve_context = orig


def _initial_messages(system: str, history: list[dict[str, Any]], user_input: str) -> list[dict[str, Any]]:
    from ancilla_bot.core.agent_loop import _inject_time_note

    messages = [{"role": "system", "content": system}, *history, {"role": "user", "content": user_input}]
    _inject_time_note(messages)
    return messages


def _append_observation(messages: list[dict[str, Any]], r: Any, content: str) -> None:
    """agent loop と同じ形で、ツールの結果を会話に足す。"""
    from ancilla_bot.llm.tool_adapter import _build_native_tool_message

    messages.append(r.assistant_message)
    messages.append(_build_native_tool_message(r.assistant_message, content))


def run_tools_bench(caller: Any, reps: int = 1, max_skill_loads: int = 2) -> dict[str, Any]:
    """1つの依頼に対して、最初に選ぶツールを測る。

    Ancilla のプロンプトでは、先に load_skill（読むだけ）で手順を読むことがある。
    そのときは本物の load_skill を実行して続け、その次に選んだツールで採点する。
    """
    from ancilla_bot.tools.registry import load_skill

    rows: list[dict[str, Any]] = []
    for text, ok_set in TOOL_CASES:
        for rep in range(reps):
            messages = _initial_messages(_no_memory_system(text), [], text)
            path: list[str] = []
            action, args, err = None, None, ""
            t0 = time.perf_counter()
            for _ in range(max_skill_loads + 1):
                try:
                    r = caller.call(messages)
                except Exception as e:  # LLM 側の失敗も 1 件として数える
                    action, args, err = None, None, f"{type(e).__name__}: {e}"
                    break
                action, args = r.action, r.action_input
                if action != "load_skill":
                    break
                name = str((args or {}).get("name") or "")
                path.append(f"load_skill({name})")
                _append_observation(messages, r, load_skill(name))
            path.append(action or ("ERR" if err else "-"))
            rows.append(
                {
                    "request": text,
                    "rep": rep,
                    "action": action,
                    "action_input": args,
                    "path": path,
                    "acceptable": not err and action in ok_set,
                    "args_valid": _args_valid(action, args) if action and action != "finish" else None,
                    "sec": round(time.perf_counter() - t0, 2),
                    "error": err,
                }
            )
    return {
        "rows": rows,
        "acceptable": sum(r["acceptable"] for r in rows),
        "skill_first": sum(len(r["path"]) > 1 for r in rows),
        "total": len(rows),
        "median_sec": _med([r["sec"] for r in rows]),
    }


def _stub(action: str, args: dict[str, Any]) -> str:
    if action == "web_search":
        return json.dumps(
            [
                {"title": "ふるさと納税の控除上限額の計算方法", "url": "https://example.invalid/a", "snippet": _FORMULA},
                {"title": "控除上限額シミュレーション", "url": "https://example.invalid/b", "snippet": "年収と家族構成から目安を計算できる"},
            ],
            ensure_ascii=False,
        )
    if action == "fetch_page":
        return f"ふるさと納税 控除上限額の計算\n{_FORMULA}\n例: 住民税所得割額 30万円、所得税率 10% の場合 約 6.3 万円"
    if action == "list_workspace":
        return json.dumps(["notes/memo.md"], ensure_ascii=False)
    if action == "read_file":
        return _MEMO
    if action in ("write_file", "edit_file_safe"):
        return f"ok: {args.get('path', '')}"
    if action == "manage_state":
        if args.get("operation") == "select":
            return json.dumps([{"id": 1, "content": IDLE_TASK, "source": "user", "completed": 0}], ensure_ascii=False)
        return "ok"
    return json.dumps({"ok": True})


def _idle_messages() -> list[dict[str, Any]]:
    from ancilla_bot.autonomy import idle as idle_mod

    # 実データを読まないよう、状態ブロックの読み込み口だけ固定値に差し替える
    saved = (idle_mod._load_pending_self_tasks, idle_mod._load_idle_working_memory)
    idle_mod._load_pending_self_tasks = lambda: f"  [1] (owner=user) {IDLE_TASK}\n  [2] 結果を要約して通知するか検討"
    idle_mod._load_idle_working_memory = lambda: ""
    try:
        msg = idle_mod._build_idle_reflection_message(45)
    finally:
        idle_mod._load_pending_self_tasks, idle_mod._load_idle_working_memory = saved
    history = [
        {"role": "assistant", "content": "おはよう、今日もいい天気だね。"},
        {"role": "assistant", "content": "お疲れさま。ひと息つこう。"},
    ]
    system = _no_memory_system(msg, source="idle_reflection")
    return _initial_messages(system, history, msg)


def _is_greeting(args: dict[str, Any] | None) -> bool:
    m = str((args or {}).get("message") or "")
    return len(m) < 40 and "/" not in m and "\\" not in m


def run_idle_bench(caller: Any, reps: int = 1, max_steps: int = 10) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for rep in range(reps):
        messages = _idle_messages()
        seq: list[str] = []
        wrote = finished = greeted = False
        err = ""
        t0 = time.perf_counter()
        for _ in range(max_steps):
            try:
                r = caller.call(messages)
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                break
            if not r.action:
                seq.append("(answer)")
                finished = True
                break
            args = r.action_input or {}
            seq.append(r.action)
            if r.action in ("write_file", "edit_file_safe"):
                wrote = True
            if r.action in _STOP_ACTIONS:
                finished = True
                if r.action == "notify_user" and _is_greeting(args):
                    greeted = True
                break
            _append_observation(messages, r, _stub(r.action, args))
        rows.append(
            {
                "rep": rep,
                "actions": seq,
                "steps": len(seq),
                "file_written": wrote,
                "finished": finished,
                "greeting_notify": greeted,
                "sec": round(time.perf_counter() - t0, 2),
                "error": err,
            }
        )
    return {
        "rows": rows,
        "files_written": sum(r["file_written"] for r in rows),
        "finished": sum(r["finished"] for r in rows),
        "total": len(rows),
        "median_steps": _med([r["steps"] for r in rows]),
        "median_sec": _med([r["sec"] for r in rows]),
    }


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in rows]
    return "\n".join(lines)


def print_tools(res: dict[str, Any]) -> None:
    print(
        _table(
            ["request", "path", "ok", "args", "sec"],
            [[r["request"], " → ".join(r["path"]), "o" if r["acceptable"] else "x",
              {True: "o", False: "x", None: "-"}[r["args_valid"]], r["sec"]] for r in res["rows"]],
        )
    )
    print(
        f"\ntools: {res['acceptable']}/{res['total']} acceptable"
        f" ({res['skill_first']} loaded a skill first), median {res['median_sec']} s/request\n"
    )


def print_idle(res: dict[str, Any]) -> None:
    print(
        _table(
            ["rep", "actions", "steps", "file", "finished", "greeting", "sec"],
            [[r["rep"], " > ".join(r["actions"]) or r["error"].splitlines()[0], r["steps"], r["file_written"], r["finished"],
              r["greeting_notify"], r["sec"]] for r in res["rows"]],
        )
    )
    print(
        f"\nidle: files written {res['files_written']}/{res['total']}, finished {res['finished']}/{res['total']}, "
        f"median steps {res['median_steps']}, median {res['median_sec']} s\n"
    )


# --- companion: 音声コンパニオンの複数ターン（UC-01 / AC-2） ---------------------------------


class _Timers:
    """timer_* のスタブ。実際に残ったタイマーの状態で採点する。"""

    def __init__(self) -> None:
        self.sec: dict[str, int] = {}

    def add(self, duration: int) -> str:
        tid = f"TMR-{len(self.sec) + 1:04d}"
        self.sec[tid] = duration
        return tid

    def call(self, action: str, args: dict[str, Any]) -> str:
        tid = args.get("timer_id")
        if action == "timer_set":
            return f"Timer {self.add(int(args['duration_sec']))} set: {args['duration_sec']} sec."
        if action == "timer_list":
            return "\n".join(f"{t}: {s} sec remaining" for t, s in self.sec.items()) or "No active timers."
        if tid not in self.sec:
            return f"Error: timer {tid} not found."
        if action == "timer_update":
            if args.get("duration_sec") is not None:
                self.sec[tid] = int(args["duration_sec"])
            if args.get("add_sec") is not None:
                self.sec[tid] += int(args["add_sec"])
            return f"Timer {tid} updated: {self.sec[tid]} sec remaining."
        if action in ("timer_cancel", "timer_stop"):
            del self.sec[tid]
            return f"Timer {tid} cancelled."
        return json.dumps({"ok": True})


_TIMER_TOOLS = {"timer_set", "timer_list", "timer_update", "timer_cancel", "timer_stop"}


def _tool_result(action: str, args: dict[str, Any], timers: _Timers) -> str:
    """agent loop と同じく、不正な引数はスキーマ付きのエラーを返す。"""
    from ancilla_bot.tools.spec import TOOL_REGISTRY
    from ancilla_bot.tools.validate import invalid_args_message, validate_args

    if action not in TOOL_REGISTRY:
        return f"Error: unknown tool {action}"
    err = validate_args(action, args)
    if err:
        return invalid_args_message(action, err)
    if action in _TIMER_TOOLS:
        return timers.call(action, args)
    if action == "tool_schema":
        return TOOL_REGISTRY["tool_schema"](**args)
    return _stub(action, args)


def _timer_history(timers: _Timers) -> list[dict[str, Any]]:
    tid = timers.add(180)
    call = {"id": "call_1", "type": "function", "function": {"name": "timer_set", "arguments": '{"duration_sec": 180}'}}
    return [
        {"role": "user", "content": "3分のタイマーをセットして"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "content": f"Timer {tid} set: 180 sec.", "tool_call_id": "call_1", "name": "timer_set"},
        {"role": "assistant", "content": "3分のタイマーをセットしました。"},
    ]


def _run_companion_case(caller: Any, case: str, max_steps: int) -> dict[str, Any]:
    """case: uc01（聞き返し→「3分」→ timer_set 180）/ ac2（既存の 3 分タイマーを 5 分に変える）。"""
    timers = _Timers()
    if case == "uc01":
        first, history, want = "タイマーセットして", [], 180
        followup: str | None = "3分"
    else:
        first, history, want = "それを5分に変えて", _timer_history(timers), 300
        followup = None
    messages = _initial_messages(_no_memory_system(first, source="companion"), history, first)
    path: list[str] = []
    asked = False
    err = ""
    t0 = time.perf_counter()
    for _ in range(max_steps):
        try:
            r = caller.call(messages)
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            break
        if not r.action or r.action == "finish":  # finish は実際のループでも、返事を返して回を終える
            fargs = r.action_input or {}
            path.append("(text)" if not r.action else f"finish({next(iter(fargs), '')})")
            if followup is None:
                break  # AC-2: ツールを呼ばず文だけで済ませた（「変えました」の主張だけ）
            asked = True
            reply = str(fargs.get("message") or next(iter(fargs.values()), "")) if r.action else ""
            messages.append({"role": "assistant", "content": reply} if r.action else r.assistant_message)
            messages.append({"role": "user", "content": followup})
            path.append(f"user:{followup}")
            followup = None
            continue
        args = r.action_input or {}
        path.append(f"{r.action}({','.join(f'{k}={v}' for k, v in args.items() if k != 'names')})")
        _append_observation(messages, r, _tool_result(r.action, args, timers))
    ok = not err and list(timers.sec.values()) == [want]  # 文での主張ではなく、実際に残ったタイマーで採点
    return {
        "case": case,
        "path": path,
        "asked": asked,
        "ok": ok,
        "timers": dict(timers.sec),
        "sec": round(time.perf_counter() - t0, 2),
        "error": err,
    }


def run_companion_bench(caller: Any, reps: int = 1, max_steps: int = 8) -> dict[str, Any]:
    rows = [_run_companion_case(caller, c, max_steps) for c in ("uc01", "ac2") for _ in range(reps)]
    by = {c: [r for r in rows if r["case"] == c] for c in ("uc01", "ac2")}
    return {
        "rows": rows,
        "total": len(rows),
        "ok": {c: sum(r["ok"] for r in rs) for c, rs in by.items()},
        "n": {c: len(rs) for c, rs in by.items()},
        "median_sec": {c: _med([r["sec"] for r in rs]) for c, rs in by.items()},
    }


def print_companion(res: dict[str, Any]) -> None:
    print(
        _table(
            ["case", "path", "ok", "timers", "sec"],
            [[r["case"], " > ".join(r["path"]) or r["error"].splitlines()[0], "o" if r["ok"] else "x", r["timers"], r["sec"]]
             for r in res["rows"]],
        )
    )
    for c, label in (("uc01", "UC-01 (ask, then 3 min)"), ("ac2", "AC-2 (change to 5 min)")):
        print(f"companion {label}: {res['ok'][c]}/{res['n'][c]} correct, median {res['median_sec'][c]} s")
    print()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("which", nargs="?", choices=["tools", "idle", "companion", "all"], default="all")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=10)
    ap.add_argument("--json", dest="json_path")
    a = ap.parse_args(argv)

    from ancilla_bot.llm.tool_adapter import get_tool_caller

    key = "set" if os.getenv("LLM_API_KEY") else "unset"
    print(
        f"provider={os.getenv('LLM_PROVIDER', '')} "
        f"model={os.getenv('LLM_MODEL', '')} api_key={'***' if key == 'set' else key}\n"
    )
    caller = get_tool_caller()
    out: dict[str, Any] = {}
    if a.which in ("tools", "all"):
        out["tools"] = run_tools_bench(caller, a.reps)
        print_tools(out["tools"])
    if a.which in ("idle", "all"):
        out["idle"] = run_idle_bench(caller, a.reps, a.max_steps)
        print_idle(out["idle"])
    if a.which in ("companion", "all"):
        out["companion"] = run_companion_bench(caller, a.reps, a.max_steps)
        print_companion(out["companion"])
    if a.json_path:
        Path(a.json_path).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
