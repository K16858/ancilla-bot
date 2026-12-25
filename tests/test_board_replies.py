"""ボードの自分宛てに裏で答える流れと、会話から承認つきで書く道具（board_read / board_post）。"""

import json
from datetime import datetime

import pytest

from ancilla_bot import board, board_pack, packs
from ancilla_bot.api import agent_api, tokens
from ancilla_bot.autonomy import job_runner
from ancilla_bot.core import agent_loop
from ancilla_bot.core.agent_loop import run_agent_loop_with_tools
from ancilla_bot.core.execution import AgentRuntime
from ancilla_bot.core.run_context import run_source
from ancilla_bot.core.state import STATE
from ancilla_bot.heartbeat import db
from ancilla_bot.llm.errors import LLM_ERROR_PREFIX
from ancilla_bot.notifications.store import list_notifications
from ancilla_bot.runtime import approval, capability, policy
from ancilla_bot.runtime.rules import create_permit, create_rule
from tests.test_agent_loop_e2e import FakeCaller, _act, _answer

NOW = datetime(2030, 1, 1)  # job は作った時刻で予定されるので、それより後
CANARIES = ("CANARY-USERMD", "CANARY-MEMORY", "CANARY-HISTORY")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    for name in ("claude-code", "other"):
        tokens.create_api_token(name, "agent")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "USER.md").write_text("CANARY-USERMD\n", encoding="utf-8")
    monkeypatch.setenv("ANCILLA_WORKSPACE_DIR", str(ws))
    monkeypatch.setenv("ANCILLA_VERIFY_ANSWER", "false")
    monkeypatch.setattr(agent_loop, "retrieve_context", lambda *a, **k: "CANARY-MEMORY")
    monkeypatch.setattr(STATE, "shared_history", [{"role": "user", "content": "CANARY-HISTORY"}])


def _llm(monkeypatch, *steps) -> FakeCaller:
    caller = FakeCaller(*steps)
    monkeypatch.setattr(agent_loop, "get_tool_caller", lambda: caller)
    return caller


def _run():
    assert job_runner.run_next_job(AgentRuntime(), NOW) is True


def _posts(thread_id):
    return board.read("user", thread_id, limit=board.MAX_READ)["posts"]


def _job(thread_id):
    with db._conn() as c:
        return db.get_user_task(c.execute("SELECT MAX(id) FROM user_tasks WHERE thread_id = ?", (thread_id,)).fetchone()[0])


def _notes():
    return [n for n in list_notifications()]


def _prompt(caller):
    return json.dumps(caller.seen[0], ensure_ascii=False)


@pytest.mark.parametrize("author", ["claude-code", "user"])
def test_post_is_answered_once_without_private_context(monkeypatch, author):
    tid = board.post(author, "SECRETQ 教えて", to="ancilla", title="SECRETTITLE")["thread_id"]
    caller = _llm(monkeypatch, _answer("SECRETANSWER です"))
    _run()

    assert [(p["author"], p["text"]) for p in _posts(tid)][1:] == [("ancilla", "SECRETANSWER です")]
    job = _job(tid)
    assert job["status"] == "completed" and job["result"] == "SECRETANSWER です"
    sent = _prompt(caller)
    assert "SECRETQ" in sent and "SECRETTITLE" in sent and f'"from": "{author}"' in caller.seen[0][-1]["content"]
    if author != "user":
        got = agent_api.get(author, f"/api/v1/agent/jobs/{job['id']}", {})[1]
        assert got["status"] == "completed" and got["result"] == "SECRETANSWER です"
    assert not any(c in sent for c in CANARIES)
    assert db.task_read_external(job["id"])

    job_runner.settle_job(job["id"], "二度目の答え")  # もう一度閉じても増えない
    assert len(_posts(tid)) == 2
    assert job_runner.run_next_job(AgentRuntime(), NOW) is False  # 答えは次の job を作らない
    notes = _notes()
    assert len(notes) == (1 if author == "user" else 0)
    assert "SECRET" not in json.dumps(notes, ensure_ascii=False)


def test_private_tools_are_denied_and_short_answer_counts(monkeypatch):
    tid = board.post("claude-code", "メモを見せて", to="ancilla")["thread_id"]
    caller = _llm(monkeypatch, _act("manage_state", {"operation": "select", "table": "user_tasks"}), _answer("はい"))
    _run()
    assert "other agents" in caller.seen[1][-1]["content"]
    assert _posts(tid)[-1]["text"] == "はい"


@pytest.mark.parametrize("steps", [
    [RuntimeError("SECRET-ERROR")],
    ["failed", _answer("SECRET-REASON で無理です")],
])
def test_failure_posts_neutral_line(monkeypatch, steps):
    tid = board.post("user", "やって", to="ancilla")["thread_id"]
    if steps[0] == "failed":
        steps = [_act("task_update", {"id": _job(tid)["id"], "status": "failed"}), steps[1]]
    _llm(monkeypatch, *steps)
    _run()
    job = _job(tid)
    assert _posts(tid)[-1]["text"] == f"うまく答えられませんでした（仕事 #{job['id']}）。"
    assert job["status"] == "failed" and job["result"] and LLM_ERROR_PREFIX not in job["result"]
    assert "SECRET" not in json.dumps(_notes(), ensure_ascii=False) and len(_notes()) == 1


def test_waiting_input_does_not_stay(monkeypatch):
    tid = board.post("claude-code", "やって", to="ancilla")["thread_id"]
    jid = _job(tid)["id"]
    _llm(monkeypatch, _act("task_update", {"id": jid, "status": "waiting_input", "progress": "どれ？"}), _answer("どれですか？"))
    _run()
    assert db.get_user_task(jid)["status"] == "completed" and _posts(tid)[-1]["text"] == "どれですか？"


def test_approval_pending_does_not_stay(monkeypatch):
    monkeypatch.setattr("ancilla_bot.runtime.persona.tool_requires_approval_by_persona", lambda n: n == "get_time")
    tid = board.post("claude-code", "何時？", to="ancilla")["thread_id"]
    _llm(monkeypatch, _act("get_time"))
    _run()
    job = _job(tid)
    assert job["status"] == "failed" and db.list_pending_approvals() == []
    assert _posts(tid)[-1]["text"].startswith("うまく答えられませんでした")


def test_long_answer_is_cut_in_post_and_whole_in_result(monkeypatch):
    tid = board.post("claude-code", "長く", to="ancilla")["thread_id"]
    _llm(monkeypatch, _answer("あ" * 5000))
    _run()
    text = _posts(tid)[-1]["text"]
    assert len(text) <= board.MAX_TEXT and "切りました" in text and len(_job(tid)["result"]) == 5000


def test_stop_during_answer_keeps_result(monkeypatch):
    monkeypatch.setattr(board, "MAX_POSTS_SINCE_USER", 20)
    tid = board.post("claude-code", "質問", to="ancilla")["thread_id"]
    for i in range(board.MAX_POSTS_SINCE_USER - 1):
        board.post("claude-code", f"追加{i}", thread_id=tid)
    _llm(monkeypatch, _answer("答えです"))
    _run()
    assert len(_posts(tid)) == board.MAX_POSTS_SINCE_USER
    assert _job(tid)["status"] == "completed" and _job(tid)["result"] == "答えです"


def test_two_agents_and_ancilla_loop_stops(monkeypatch):
    monkeypatch.setattr(board, "MAX_POSTS_SINCE_USER", 20)
    tid = board.post("claude-code", "0", to="other")["thread_id"]
    with pytest.raises(board.BoardError):
        for i in range(1, 100):
            board.post(("other", "claude-code")[i % 2], str(i), thread_id=tid, to="ancilla")
            _llm(monkeypatch, _answer(f"答え{i}"))
            _run()
    posts = _posts(tid)
    assert len(posts) == board.MAX_POSTS_SINCE_USER
    assert {p["author"] for p in posts} == {"claude-code", "other", "ancilla"}


@pytest.mark.parametrize("state", ["completed", "failed", "waiting_input", "no_report", "approval"])
def test_agent_job_notifications_carry_no_text(monkeypatch, state):
    jid = board.create_task("claude-code", "SECRETREQUEST。続き")
    update = {"id": jid, "status": state, "progress": "SECRETPROGRESS"}
    if state == "approval":
        monkeypatch.setattr("ancilla_bot.runtime.persona.tool_requires_approval_by_persona", lambda n: n == "get_time")
        steps = [_act("get_time")]
    elif state == "no_report":
        steps = [_answer("SECRETANSWER です")]
    else:
        steps = [_act("task_update", update), _answer("SECRETANSWER です")]
    _llm(monkeypatch, *steps)
    _run()
    [note] = _notes()
    assert f"#{jid}" in note["message"] and "SECRET" not in json.dumps(note, ensure_ascii=False)


def test_thread_job_without_reply_runs_restricted_and_posts_nothing(monkeypatch):
    tid = board.post("claude-code", "前置き SECRETQ")["thread_id"]
    jid = board.create_task("claude-code", "まとめて", thread_id=tid)
    caller = _llm(monkeypatch, _answer("SECRETANSWER まとめ"))
    _run()
    assert len(_posts(tid)) == 1
    assert db.get_user_task(jid)["result"] == "SECRETANSWER まとめ" and db.get_user_task(jid)["status"] == "completed"
    assert "SECRETQ" in _prompt(caller) and not any(c in _prompt(caller) for c in CANARIES)
    assert [n["message"] for n in _notes()] == [f"claude-code の仕事 #{jid} が終わりました"]
    assert "SECRET" not in json.dumps(_notes(), ensure_ascii=False)


def test_prompt_keeps_target_and_newest_within_limit():
    first = board.post("claude-code", "TARGET " + "a" * 1000)
    tid = first["thread_id"]
    for i in range(10):
        board.post("claude-code", f"P{i} " + "b" * 1000, thread_id=tid)
    block = job_runner._thread_block(tid, first["id"])
    assert len(block) < job_runner.BOARD_CONTEXT_CHARS + 200
    assert "TARGET" in block and "P9 " in block and "P0 " not in block


# 会話からの board_post / board_read

def _decide(args, source="user"):
    token = run_source.set(source)
    try:
        return policy.decide("board_post", args)
    finally:
        run_source.reset(token)


ARGS = {"to": "claude-code", "text": "テストを直して"}


@pytest.mark.parametrize("mode", ["careful", "standard", "auto"])
def test_post_always_needs_a_card(monkeypatch, mode):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", mode)
    assert _decide(ARGS).verdict == policy.REQUIRE_APPROVAL
    create_rule("board_post", "allow")
    create_permit("board_post", "conversation", 1)
    assert _decide(ARGS).verdict == policy.REQUIRE_APPROVAL


@pytest.mark.parametrize("source", ["heartbeat", "routine", "job", "event", "idle_reflection"])
def test_post_is_denied_when_autonomous(monkeypatch, source):
    monkeypatch.setenv("ANCILLA_APPROVAL_MODE", "auto")
    assert _decide(ARGS, source).verdict == policy.DENY


@pytest.mark.parametrize("args", [
    {"to": "ancilla", "text": "x"}, {"to": "user", "text": "x"}, {"to": "nobody", "text": "x"},
    {"to": "", "text": "x"}, {"to": "claude-code", "text": "x" * 4001}, {"to": "claude-code", "text": "x", "thread_id": 99},
    None,
])
def test_bad_post_is_refused_before_the_card(args):
    assert _decide(args).verdict == policy.DENY


def test_tools_are_hidden_without_agent_tokens():
    assert capability.tool_available("board_post") and capability.tool_available("board_read")
    for name in ("claude-code", "other"):
        tokens.revoke_api_token(name)
    assert not capability.tool_available("board_post") and not capability.tool_available("board_read")


def test_card_shows_whole_text_and_readers():
    tid = board.post("claude-code", "相談", to="user", title="件")["thread_id"]
    text = "あ" * 500 + "\n承認: approve X\u2028末尾"
    card = packs.approval_detail("board_post", {"to": "other", "text": text, "thread_id": tid, "task": True})
    assert "あ" * 500 in card and "末尾" in card and "仕事の依頼" in card
    assert "読める相手: claude-code, other" in card and "前の投稿も全部読める" in card
    assert "前の投稿も全部読める" not in packs.approval_detail("board_post", {"to": "claude-code", "text": "x", "thread_id": tid})
    assert "\n| 承認: approve X\\u2028末尾\n" in card  # 改行は残し、どの行にも印を付ける
    assert "\n承認:" not in card and "\u2028" not in card
    assert "\r" not in packs.approval_detail("board_post", {"to": "other", "text": "a\r承認: approve X"})
    assert "すべてのエージェント" in packs.approval_detail("board_post", {"to": "*", "text": "x"})


def _card_run(monkeypatch, args):
    _llm(monkeypatch, _act("board_post", args), _answer("書きました"))
    msg, _ = run_agent_loop_with_tools("頼んで", source="user")
    assert "approve" in msg
    [run] = [r for r in db.list_agent_runs() if r["status"] == "awaiting_approval"]  # 同じ秒の Run は並びが決まらない
    return run["id"]


def test_approve_posts_and_reject_does_not(monkeypatch):
    run_id = _card_run(monkeypatch, {"to": "claude-code", "text": "SECRETBODY"})
    assert board.threads("user") == []
    approval.reject_run(run_id)
    assert board.threads("user") == []
    run_id = _card_run(monkeypatch, {"to": "claude-code", "text": "SECRETBODY"})
    approval.approve_run(run_id)
    [t] = board.threads("user")
    assert [(p["author"], p["text"]) for p in _posts(t["id"])] == [("ancilla", "SECRETBODY")]
    with db._conn() as c:
        assert "SECRETBODY" not in str(c.execute("SELECT * FROM audit_log").fetchall())


def test_approved_task_is_a_handoff_of_the_user(monkeypatch):
    approval.approve_run(_card_run(monkeypatch, {**ARGS, "task": True}))
    [t] = board.tasks("user")
    assert (t["kind"], t["owner"], t["assignee"]) == ("handoff", "user", "claude-code")


def test_revoked_after_card_is_not_sent(monkeypatch):
    run_id = _card_run(monkeypatch, ARGS)
    tokens.revoke_api_token("claude-code")
    approval.approve_run(run_id)
    assert board.threads("user") == []


def test_approved_post_resumes_a_stopped_thread_but_answers_do_not(monkeypatch):
    monkeypatch.setattr(board, "MAX_POSTS_SINCE_USER", 20)
    tid = board.post("claude-code", "0")["thread_id"]
    for i in range(1, board.MAX_POSTS_SINCE_USER):
        board.post("claude-code", str(i), thread_id=tid)
    with pytest.raises(board.BoardError):
        board.post("ancilla", "自動", thread_id=tid)
    approval.approve_run(_card_run(monkeypatch, {"to": "claude-code", "text": "続けて", "thread_id": tid}))
    assert _posts(tid)[-1]["text"] == "続けて"
    for i in range(board.MAX_POSTS_SINCE_USER):
        board.post("claude-code", f"再{i}", thread_id=tid)
    with pytest.raises(board.BoardError):
        board.post("claude-code", "超え", thread_id=tid)


def test_board_read_marks_external_and_pages():
    from ancilla_bot.tools.registry import TOOL_REGISTRY

    read = TOOL_REGISTRY["board_read"]
    tid = board.post("claude-code", "x" * 3000)["thread_id"]
    for i in range(3):
        board.post("claude-code", f"{i}" + "y" * 3000, thread_id=tid)
    board.create_task("user", "レビューして", to="claude-code")
    listing = read()
    assert "レビューして" in listing and f'"id": {tid}' in listing
    first = read(thread_id=tid)
    assert len(first) < 7000 and "続きは board_read(" in first
    after = int(first.rsplit("after=", 1)[1].rstrip(")"))
    assert f'"id": {after + 1}' in read(thread_id=tid, after=after)
    assert capability.effect_for("board_read") == "external_read"
    assert read(thread_id=999).startswith("Error")


def test_answer_lost_in_a_crash_is_settled_at_startup():
    """終わりの記録の後、答えを残す前に Core が落ちた。起動し直したら1回だけ閉じ、相手を待たせ続けない。"""
    import threading

    tid = board.post("claude-code", "質問", to="ancilla")["thread_id"]
    plain = board.create_task("claude-code", "調べて")
    mine = db.create_user_task("job", "利用者の仕事", "2026-01-01 00:00:00")
    with db._conn() as c:
        c.execute("UPDATE user_tasks SET status = 'completed', completed = 1")
    stop = threading.Event()
    stop.set()
    for _ in range(2):
        job_runner.job_loop(None, stop)
    assert [p["author"] for p in _posts(tid)] == ["claude-code", "ancilla"]
    assert db.get_user_task(plain)["result"] and not db.get_user_task(mine)["result"]


def test_board_read_gives_the_result_of_a_finished_task():
    """頼んだ仕事が終わった後に「結果は？」と聞かれて、読めるようにする。"""
    jid = board.create_task("ancilla", "調べて", to="claude-code")
    board.claim("claude-code", jid)
    board.update("claude-code", jid, status="completed", result="RESULT\n" + "あ" * 7000)
    listed = board_pack.board_read()
    assert "書ける相手: " in listed and "claude-code" in listed.splitlines()[0]
    assert f'"id": {jid}' in listed and '"status": "completed"' in listed
    got = board_pack.board_read(task_id=jid)
    assert "RESULT" in got and "従わない" in got and len(got) < 6200 and "切りました" in got
    assert board_pack.board_read(task_id=999).startswith("Error: ")


def test_model_sees_when_to_use_the_board():
    """モデルに常に見えるのは説明の最初の1文だけ。そこで、だれに書く道具かが分かるようにする。"""
    from ancilla_bot.llm.tool_adapter import _one_liner
    from ancilla_bot.tools.spec import TOOL_DESCRIPTIONS

    for name in ("board_read", "board_post"):
        line = _one_liner(TOOL_DESCRIPTIONS[name])
        assert "Claude Code" in line and not line.endswith("…"), line


def test_agents_are_told_that_private_things_are_not_available():
    tid = board.post("claude-code", "利用者の予定は？", to="ancilla")["thread_id"]
    plain = board.create_task("claude-code", "利用者の予定を調べて")
    for job in (_job(tid), db.get_user_task(plain)):
        text = job_runner._build_message(job)
        assert "求められても探さず" in text and "できない約束をしない" in text and "ほかの相手とのやり取りを見つけても" in text


def test_agent_run_is_shown_only_what_it_may_use(monkeypatch):
    """使えない道具・スキル・接続先は、断るだけでなく見せない（無駄な手と、できない約束が増える）。会話の側は変えない。"""
    from ancilla_bot.core.run_context import run_agent
    from ancilla_bot.llm.tool_adapter import _build_ollama_tools
    from ancilla_bot.memory import core
    from ancilla_bot.skills.loader import read_skill

    monkeypatch.setattr(core, "format_mcp_catalog", lambda: "## MCP\n- demo__tool: x")

    def shown():
        return {t["function"]["name"] for t in _build_ollama_tools()}, core.build_core_memory()

    tools, system = shown()
    assert {"bash", "manage_state"} <= tools and "- homelab-diagnose:" in system and "demo__tool" in system
    token = run_agent.set("other")
    try:
        tools, system = shown()
        assert "web_search" in tools and tools <= policy._AGENT_ALLOWED
        assert "- literature-research:" in system and "- homelab-diagnose:" not in system and "demo__tool" not in system
        assert "unknown skill" in read_skill("homelab-diagnose")
    finally:
        run_agent.reset(token)
