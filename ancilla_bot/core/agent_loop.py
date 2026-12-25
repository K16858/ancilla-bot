"""
AgentLoop
"""

import json
import uuid
from datetime import datetime
from typing import Any, Callable, Final

from loguru import logger

from ancilla_bot import packs, settings
from ancilla_bot.core.cancel import is_cancelled, is_suspended
from ancilla_bot.core.reflection import verify_answer
from ancilla_bot.core.run_context import (
    approved_card,
    current_run_id,
    has_read_external,
    is_autonomous,
    mark_read_external,
    run_agent,
    run_source,
    run_task_id,
    run_thread,
)
from ancilla_bot.core.run_context import read_external as _read_external_var
from ancilla_bot.heartbeat.db import (
    append_audit_log,
    complete_agent_run_step,
    create_agent_run,
    create_agent_run_step,
    link_run_to_task,
    get_agent_run,
    get_user_task,
    mark_run_read_external,
    run_read_external,
    resolve_pending_approval,
    update_agent_run_status,
)
from ancilla_bot.llm import send_chat
from ancilla_bot.llm.errors import describe_llm_error
from ancilla_bot.llm.tool_adapter import (
    _build_native_tool_message,
    get_tool_caller,
)
from ancilla_bot.memory.conversation_store import is_system_event_content
from ancilla_bot.memory.router import MemoryContext, retrieve_context
from ancilla_bot.runtime.policy import gated_call
from ancilla_bot.tools import TOOL_REGISTRY, build_tools_system_prompt
from ancilla_bot.tools.validate import invalid_args_message, normalize_args, validate_args

RETRY_USER_MESSAGE: Final[str] = (
    "Self-verification found the answer insufficient. Use a tool once more or revise your reply."
)
NATIVE_MISSING_ACTION_MESSAGE: Final[str] = (
    "Call a tool, or reply with your user-facing message."
)
FAKE_CARD_MESSAGE: Final[str] = (
    "You wrote an approval card as plain text, but no tool was called, so nothing is waiting for approval. "
    "Call the tool now; the system shows the card. Never write a card yourself."
)
FAKE_CARD_REPLY: Final[str] = "承認のカードを出せませんでした。もう一度頼んでください。"
SUSPENDED_REPLY: Final[str] = "処理を中断し、後で再開します。"

SUMMARY_MAX_LEN = 200

_FORCE_SUMMARY_PROMPT: Final[str] = (
    "Tool calls are no longer available. Do not call any tool."
    " Summarize what you have thought and gathered so far, and give the best answer you can in plain text."
    " If information is incomplete, say so briefly."
)

EXIT_COMMANDS: Final[set[str]] = {"exit", "quit", ":q", "/bye"}


def _finish_run(run_id: str, status: str, *, last_error: str = "") -> None:
    update_agent_run_status(run_id, status, last_error=last_error)


def _note_external_read(run_id: str, tool_name: str, result: str) -> None:
    """実行されて正常に返った外部系ツールの出力は外のもの。Run に印を付け、記録する。"""
    from ancilla_bot.runtime.capability import effect_for

    if result.startswith("Error") or effect_for(tool_name) not in ("external_read", "external_write", "send"):
        return
    mark_read_external()
    mark_run_read_external(run_id)


_REPEATED_CALL_WARNING: Final[str] = (
    "同じツールを同じ引数で続けて呼んでいます。結果はすでに上にあります。"
    "次の一手に進むか、結果をまとめて終えてください。"
)


def _force_final_summary(
    run_id: str, messages: list[dict[str, Any]], turn_index: int, status: str
) -> tuple[str, None]:
    """ターンを打ち切り、ここまでの結果を要約させて終える。"""
    try:
        summary_msgs = list(messages) + [{"role": "user", "content": _FORCE_SUMMARY_PROMPT}]
        raw_summary = send_chat(summary_msgs, think=False)
        answer = (raw_summary or "").strip() or "処理を完了できませんでした。"
        _finish_run(run_id, status)
    except Exception as exc:
        logger.warning("force summary failed: {}", exc)
        _finish_run(run_id, "failed", last_error=str(exc))
        answer = "処理を完了できませんでした。"
    return answer, None


def _inject_time_note(messages: list[dict[str, str]]) -> None:
    """
    先頭の system メッセージへ現在時刻ノートを付与する。
    system が無ければ先頭に作る。
    """
    if not messages:
        return
    now = datetime.now()
    note = f"[System Note: 現在時刻: {now:%Y-%m-%d %H:%M}（{'月火水木金土日'[now.weekday()]}曜日）]"

    if messages[0].get("role") == "system":
        first = dict(messages[0])
        body = first.get("content") or ""
        lines = [
            line
            for line in body.splitlines()
            if not line.startswith("[System Note: 現在時刻:")
        ]
        cleaned = "\n".join(lines).rstrip()
        first["content"] = f"{cleaned}\n\n{note}".strip() if cleaned else note
        messages[0] = first
        return

    messages.insert(0, {"role": "system", "content": note})


def is_exit_command(text: str) -> bool:
    """
    REPL を終了するためのコマンドかどうかを判定する。
    """
    normalized = text.strip().lower()
    return normalized in EXIT_COMMANDS


_COMPANION_VOICE_INSTRUCTIONS = (
    "## 音声コンパニオン応答ルール\n"
    "- 応答は音声で読み上げるため、短く自然な日本語の話し言葉にする（目安 1〜3 文）。\n"
    "- Markdown 記法（見出し・箇条書きの記号・太字・コードブロック・URL の羅列）は避ける。\n"
    "- タイマーの秒数など必要な情報が欠けている場合は、勝手に補完せず短く聞き返す。\n"
    "- 調べものなど時間のかかる頼みごと（「調べといて」「やっておいて」）は、この場で長く作業せず task_create（kind=job, content=頼まれた内容と欲しい成果）で依頼として登録し、「終わったら声でお知らせするね」のように短く答える。\n"
    "- ユーザーが会話を終える意思を示した場合（挨拶の終了・お礼・キャンセル等）は、返答の末尾に `[END_CONVERSATION]` を付ける。"
)


def compose_run_system(user_input: str, *, task_key: str = "", source: str = "") -> str:
    system = build_tools_system_prompt()
    if source == "companion":
        system = system + "\n\n" + _COMPANION_VOICE_INSTRUCTIONS
    if source == "idle_reflection" or run_agent.get():  # 外のエージェントの依頼には、記憶の想起も入れない
        return system
    memory = retrieve_context(user_input, MemoryContext(task_id=task_key))
    if not memory:
        return system
    return system + "\n\n" + memory


def run_agent_loop_with_tools(
    user_input: str,
    conversation_history: list[dict[str, str]] | None = None,
    *,
    on_turn: Callable[
        [str, str | None, dict[str, Any] | None, str | None], None
    ] | None = None,
    images: list[str] | None = None,
    max_turns: int | None = None,
    nag_interval: int | None = None,
    nag_message: str | None = None,
    source: str = "unknown",
    parent_run_id: str | None = None,
    task_key: str = "",
    read_external: bool = False,
) -> tuple[str, str | None]:
    """
    ツール呼び出しありの ReAct ループ。

    action があればツールを実行し、Observation を LLM に返して再呼び出し。
    final_answer が出るか最大ターン数に達するまで繰り返す。

    on_turn が指定されている場合、各ターンで
    on_turn(thought, action, action_input, observation) を 1 回呼ぶ。
    """
    logger.info("user_input={!r}", user_input[:100] + "..." if len(user_input) > 100 else user_input)
    token = run_source.set(source)
    # 親の Run（中断の再開）が外を読んでいたなら、記録を引き継ぐ新しい Run も印付きで始める
    ext_token = _read_external_var.set(read_external or bool(run_agent.get()) or run_read_external(parent_run_id))
    from ancilla_bot.runtime.persona import _temporary_persona

    persona_token = _temporary_persona.set(_temporary_persona.get())
    try:
        return _run_agent_loop_with_tools(
            user_input,
            conversation_history,
            on_turn=on_turn,
            images=images,
            max_turns=max_turns,
            nag_interval=nag_interval,
            nag_message=nag_message,
            source=source,
            parent_run_id=parent_run_id,
            task_key=task_key,
        )
    finally:
        _temporary_persona.reset(persona_token)
        _read_external_var.reset(ext_token)
        run_source.reset(token)


def _run_agent_loop_with_tools(
    user_input: str,
    conversation_history: list[dict[str, str]] | None,
    *,
    on_turn: Callable[
        [str, str | None, dict[str, Any] | None, str | None], None
    ] | None,
    images: list[str] | None,
    max_turns: int | None,
    nag_interval: int | None,
    nag_message: str | None,
    source: str,
    parent_run_id: str | None,
    task_key: str = "",
) -> tuple[str, str | None]:
    run_id = uuid.uuid4().hex
    create_agent_run(run_id, source=source, user_input=user_input, parent_run_id=parent_run_id)
    if run_task_id.get() is not None:  # 背景の job の Run
        link_run_to_task(run_id, run_task_id.get())
    if has_read_external():  # 印付きで始まる Run
        mark_run_read_external(run_id)
    history = list(conversation_history or [])
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": compose_run_system(user_input, task_key=task_key, source=source),
        },
        *history,
        {"role": "user", "content": user_input},
    ]
    _inject_time_note(messages)
    run_token = current_run_id.set(run_id)
    try:
        return _agent_loop_turns(
            run_id=run_id,
            messages=messages,
            on_turn=on_turn,
            images=images,
            max_turns=max_turns,
            nag_interval=nag_interval,
            nag_message=nag_message,
            source=source,
            user_input=user_input,
            start_turn=0,
            turns_since_manage_state=0,
            retry_after_verify=False,
        )
    finally:
        current_run_id.reset(run_token)


def continue_after_approval(
    run_id: str,
    pending: dict[str, Any],
) -> tuple[str, str | None]:
    """Execute the approved tool and resume the same agent run.

    job の Run は承認したツールだけを実行して閉じ、続きは背景の実行者に任せる。
    """
    from ancilla_bot.core.run_context import current_run_id, run_source
    from ancilla_bot.runtime.approval import note_job_approval

    tool_name = str(pending["tool_name"])
    args = normalize_args(tool_name, dict(pending.get("args") or {}))
    card = args.pop("_card", None)
    card = card if isinstance(card, dict) else {}
    scope = str(card.get("scope") or "")
    thread = int(scope.split(":", 1)[1]) if scope.startswith("conversation:") else None
    messages: list[dict[str, Any]] = list(pending.get("messages") or [])
    turn = int(pending["turn_index"])
    step_id = int(pending["step_id"])
    source = str(pending.get("source") or "user")
    assistant_raw = str(pending.get("assistant_raw") or "")
    assistant_message = pending.get("assistant_message")

    run = get_agent_run(run_id) or {}
    task_id = run.get("task_id")  # 背景の job の Run なら job の id
    job = get_user_task(task_id) if task_id is not None else None
    if task_id is not None and (job is None or job["status"] in ("completed", "failed", "cancelled")):
        resolve_pending_approval(int(pending["id"]), "rejected")
        _finish_run(run_id, "cancelled", last_error="job closed")
        return f"この仕事はもう終わっているか取り消されたので、{tool_name} は実行しませんでした。", None

    job_tokens = []
    if job is not None:  # job_runner と同じ出所を戻してから、方針の再確認と実行をする
        from ancilla_bot.autonomy.job_runner import job_agent

        job_tokens = [(run_task_id, run_task_id.set(task_id)), (run_agent, run_agent.set(job_agent(job)))]
    token = run_source.set(source)
    run_token = current_run_id.set(run_id)
    ext_token = _read_external_var.set(run_read_external(run_id))  # 承認待ちまでに読んだ分を戻す
    from ancilla_bot.runtime.persona import _temporary_persona

    persona_token = _temporary_persona.set(_temporary_persona.get())
    # ponytail: 別のツールのカードを承認した続きはスレッドが分からず、ブラウザはまた確認する（厳しい側）。保存するなら承認待ちの行に持たせる
    thread_token = run_thread.set(thread)  # 続きの Run は、カードを出した会話の許可を使う
    try:
        func = TOOL_REGISTRY.get(tool_name)
        if func is None:
            resolve_pending_approval(int(pending["id"]), "rejected")
            _finish_run(run_id, "failed", last_error=f"unknown tool: {tool_name}")
            note_job_approval(run, tool_name, f"{tool_name} は使えないので実行できなかった。")
            return f"Error: unknown tool {tool_name}", None

        from ancilla_bot.runtime.policy import DENY, decide

        card_token = approved_card.set(card)  # 再判定とこの 1 回の実行の間だけ
        try:
            decision = decide(tool_name, args)
            if decision.verdict == DENY:
                resolve_pending_approval(int(pending["id"]), "rejected")
                _finish_run(run_id, "failed", last_error=decision.message)
                note_job_approval(run, tool_name, f"{tool_name} は実行できなかった: {decision.message}")
                return decision.message, None

            update_agent_run_status(run_id, "running")
            arg_error = validate_args(tool_name, args)
            try:
                if arg_error:
                    result = invalid_args_message(tool_name, arg_error)
                    step_status = "invalid_arguments"
                else:
                    result = func(**args)
                    step_status = "tool_succeeded"
                    _note_external_read(run_id, tool_name, result)
            except Exception as e:
                result = f"Error: {e!s}"
                step_status = "tool_failed"
        finally:
            approved_card.reset(card_token)

        resolve_pending_approval(int(pending["id"]), "approved")
        complete_agent_run_step(
            step_id,
            step_status,
            observation=result,
            error=result if step_status != "tool_succeeded" else "",
        )

        if job is not None:
            _finish_run(run_id, "completed")
            failed = step_status != "tool_succeeded" or result.startswith("Error")
            note = f"承認されて {tool_name} を実行した（{'失敗' if failed else '成功'}）。"
            note_job_approval(run, tool_name, note, resume=True)
            head = f"承認した {tool_name} は失敗しました: {result[:300]}" if failed else f"承認した {tool_name} を実行しました。"
            closed = get_user_task(task_id)["status"] in ("completed", "failed", "cancelled")
            tail = "仕事は取り消されたか終わったので、続きは進めません。" if closed else "仕事の続きは裏で進めます。"
            return f"{head}\n{tail}", None

        tool_content = result
        observation = f"Observation: {result}"
        if isinstance(assistant_message, dict):
            messages.append(assistant_message)
            messages.append(_build_native_tool_message(assistant_message, tool_content))
        else:  # 古い保存形式（assistant_message なし）
            messages.append({"role": "assistant", "content": assistant_raw})
            messages.append({"role": "user", "content": observation})

        return _agent_loop_turns(
            run_id=run_id,
            messages=messages,
            on_turn=None,
            images=None,
            max_turns=None,
            nag_interval=None,
            nag_message=None,
            source=source,
            user_input="",
            start_turn=turn + 1,
            turns_since_manage_state=0,
            retry_after_verify=False,
        )
    finally:
        run_thread.reset(thread_token)
        _temporary_persona.reset(persona_token)
        current_run_id.reset(run_token)
        _read_external_var.reset(ext_token)
        run_source.reset(token)
        for var, job_token in job_tokens:
            var.reset(job_token)


def _agent_loop_turns(
    *,
    run_id: str,
    messages: list[dict[str, Any]],
    on_turn: Callable[
        [str, str | None, dict[str, Any] | None, str | None], None
    ] | None,
    images: list[str] | None,
    max_turns: int | None,
    nag_interval: int | None,
    nag_message: str | None,
    source: str,
    user_input: str,
    start_turn: int,
    turns_since_manage_state: int,
    retry_after_verify: bool,
) -> tuple[str, str | None]:
    tool_caller = get_tool_caller()
    effective_max_turns = max_turns if max_turns is not None else settings.get("ANCILLA_MAX_TOOL_TURNS")
    _turns_since_manage_state = turns_since_manage_state
    prev_call: tuple[str, str] | None = None  # 自律実行だけ: 直前の呼び出し（同じ呼び出しの連続を止める）
    repeats = 0
    faked_card = False

    for turn in range(start_turn, effective_max_turns):
        if is_cancelled():
            _finish_run(run_id, "cancelled")
            return "処理をキャンセルしました。", None
        if is_suspended():
            _finish_run(run_id, "suspended")
            from ancilla_bot.core.execution import get_runtime

            get_runtime().note_suspended(run_id)
            return SUSPENDED_REPLY, None
        logger.debug("ReAct turn {} messages={}", turn + 1, messages)
        send_images: list[str] | None = None
        if turn == 0 and images:
            send_images = images
        try:
            parsed_result = tool_caller.call(messages, images=send_images)
        except Exception as e:
            if is_cancelled():
                _finish_run(run_id, "cancelled")
                return "処理をキャンセルしました。", None
            if is_suspended():
                _finish_run(run_id, "suspended")
                from ancilla_bot.core.execution import get_runtime

                get_runtime().note_suspended(run_id)
                return SUSPENDED_REPLY, None
            kind, user_message = describe_llm_error(e)
            logger.warning("tool caller failed ({}): {} ", kind, e)
            _finish_run(run_id, "failed", last_error=f"[{kind}] {e}")
            return user_message, None

        raw = parsed_result.raw
        step_id = create_agent_run_step(
            run_id,
            turn_index=turn,
            status="llm_responded",
            thought=parsed_result.thought,
            action=parsed_result.action,
            action_input=parsed_result.action_input,
        )
        logger.debug("LLM raw={}", (raw or "")[:500] + "..." if len(raw or "") > 500 else raw)
        if (
            not (raw or "").strip()
            and not parsed_result.action
            and not (parsed_result.final_answer or "").strip()
        ):
            logger.warning("LLM returned empty response")
            complete_agent_run_step(step_id, "failed", error="empty LLM response")
            _finish_run(run_id, "failed", last_error="empty LLM response")
            return (
                "内部エラーが発生しました（空の応答）。少し待ってからもう一度試してください。",
                None,
            )

        if parsed_result.final_answer:
            user_answer = parsed_result.final_answer
            if "承認が必要です (run_id=" in user_answer:
                # 前のカードをまねて書いただけの返事。本物のカードはツールの判定から返り、ここは通らない
                complete_agent_run_step(step_id, "verification_failed", observation=user_answer)
                if faked_card:
                    _finish_run(run_id, "completed")
                    return FAKE_CARD_REPLY, parsed_result.emotion
                faked_card = True
                messages.append(parsed_result.assistant_message)
                messages.append({"role": "user", "content": FAKE_CARD_MESSAGE})
                continue
            if retry_after_verify:
                logger.info(
                    "final_answer (after retry) returned len={}",
                    len(user_answer),
                )
                complete_agent_run_step(step_id, "completed", observation=user_answer)
                _finish_run(run_id, "completed")
                return user_answer, parsed_result.emotion
            do_verify = (
                settings.get("ANCILLA_VERIFY_ANSWER")
                and not is_system_event_content(user_input)
                and (not settings.get("ANCILLA_VERIFY_ONLY_AFTER_TOOL") or turn >= 1)
            )
            if do_verify and not verify_answer(user_input, user_answer):
                complete_agent_run_step(step_id, "verification_failed", observation=user_answer)
                messages.append(parsed_result.assistant_message)
                messages.append({"role": "user", "content": RETRY_USER_MESSAGE})
                retry_after_verify = True
                continue
            if on_turn is not None:
                on_turn(parsed_result.thought, None, None, None)
            logger.info("final_answer returned len={}", len(user_answer))
            complete_agent_run_step(step_id, "completed", observation=user_answer)
            _finish_run(run_id, "completed")
            return user_answer, parsed_result.emotion

        if parsed_result.action == "finish":
            args = parsed_result.action_input or {}
            # 引数の名前を間違えるモデルがある（reply など）。途中の考えを答えにしないよう、書かれた文字を使う
            written = args.get("message") or next((v for v in args.values() if isinstance(v, str) and v.strip()), "")
            user_answer = str(written or parsed_result.raw or "").strip()
            if not user_answer:
                user_answer = (parsed_result.thought or "").strip()
            logger.info("finish returned len={}", len(user_answer))
            complete_agent_run_step(step_id, "completed", observation=user_answer)
            _finish_run(run_id, "completed")
            return user_answer, parsed_result.emotion

        if parsed_result.action and parsed_result.action in TOOL_REGISTRY:
            func = TOOL_REGISTRY[parsed_result.action]
            args = normalize_args(parsed_result.action, parsed_result.action_input or {})
            if is_autonomous():
                call_key = (parsed_result.action, json.dumps(args, sort_keys=True, ensure_ascii=False))
                if call_key == prev_call:
                    repeats += 1
                    logger.warning("repeated tool call action={} (#{})", parsed_result.action, repeats)
                    complete_agent_run_step(step_id, "repeated_call", error=_REPEATED_CALL_WARNING)
                    if repeats >= 2:  # 警告を無視してまた繰り返した
                        return _force_final_summary(run_id, messages, turn, "repeated")
                    messages.append(parsed_result.assistant_message)
                    messages.append(
                        _build_native_tool_message(parsed_result.assistant_message, _REPEATED_CALL_WARNING)
                    )
                    continue
                prev_call = call_key
            # メールやボードに送る本文、ブラウザに打つ文字（パスワードのこともある）、設定の値（秘密を渡してくることがある）は記録しない
            unlogged = "body" if parsed_result.action == "agent_mail_send" else "text" if parsed_result.action in ("browser_type", "board_post") else "values" if parsed_result.action == "settings_change" else None
            shown = {k: v for k, v in args.items() if k != unlogged}
            logger.info("tool_call action={} args={}", parsed_result.action, shown)
            append_audit_log(parsed_result.action, str(shown))
            try:
                arg_error = parsed_result.args_error or validate_args(parsed_result.action, args)
                if arg_error:  # 実行せず、誤りをモデルに返す（ツールの失敗としては数えない）
                    step_status = "invalid_arguments"
                    result = invalid_args_message(parsed_result.action, arg_error)
                else:
                    step_status, result = gated_call(parsed_result.action, func, args)
                if step_status == "approval_pending":
                    from ancilla_bot.runtime.approval import save_pending_approval

                    complete_agent_run_step(
                        step_id, step_status, observation=result, error=result
                    )
                    args = {k: v for k, v in args.items() if k != "_card"}  # _card は Core だけが付ける（上書きし、混ぜない）
                    card = packs.approval_card(parsed_result.action, args)
                    msg = save_pending_approval(
                        run_id=run_id,
                        tool_name=parsed_result.action,
                        args=args if card is None else {**args, "_card": card},
                        turn_index=turn,
                        step_id=step_id,
                        messages=messages,
                        assistant_raw=raw or "",
                        assistant_message=parsed_result.assistant_message,
                        source=source,
                    )
                    if on_turn is not None:
                        on_turn(parsed_result.thought, parsed_result.action, args, msg)
                    return msg, None

                tool_content = result
                observation = f"Observation: {result}"
                summary = result[:SUMMARY_MAX_LEN] + "..." if len(result) > SUMMARY_MAX_LEN else result
                logger.info("tool_result status={} summary={!r}", step_status, summary)
                logger.debug("tool_result full observation={!r}", observation[:500])
                if step_status == "tool_succeeded":
                    _note_external_read(run_id, parsed_result.action, result)
                    complete_agent_run_step(step_id, step_status, observation=result)
                else:
                    complete_agent_run_step(
                        step_id, step_status, observation=result, error=result
                    )
            except Exception as e:
                tool_content = f"Error: {e!s}"
                observation = f"Observation: {tool_content}"
                logger.warning("tool exception action={} error={}", parsed_result.action, e)
                complete_agent_run_step(step_id, "tool_failed", error=str(e))
            args_table = (parsed_result.action_input or {}).get("table", "")
            if parsed_result.action == "manage_state" and args_table == "agent_tasks":
                _turns_since_manage_state = 0
            else:
                _turns_since_manage_state += 1
            if nag_interval and nag_message and _turns_since_manage_state >= nag_interval:
                tool_content += f"\n<reminder>{nag_message}</reminder>"
                _turns_since_manage_state = 0
            if on_turn is not None:
                on_turn(parsed_result.thought, parsed_result.action, args, observation)
            messages.append(parsed_result.assistant_message)
            messages.append(_build_native_tool_message(parsed_result.assistant_message, tool_content))
        else:
            if parsed_result.action:
                tool_content = f"Unknown tool: {parsed_result.action}"
                observation = f"Observation: {tool_content}"
                logger.warning("unknown tool action={}", parsed_result.action)
                complete_agent_run_step(step_id, "tool_failed", error=tool_content)
            else:
                tool_content = ""
                observation = "Observation: action または final_answer を指定してください。"
                logger.warning("action/final_answer missing")
                complete_agent_run_step(step_id, "invalid_response", observation=observation)
            if on_turn is not None:
                on_turn(
                    parsed_result.thought,
                    parsed_result.action,
                    parsed_result.action_input,
                    observation,
                )
            messages.append(parsed_result.assistant_message)
            if parsed_result.action:
                messages.append(_build_native_tool_message(parsed_result.assistant_message, tool_content))
            else:
                messages.append({"role": "user", "content": NATIVE_MISSING_ACTION_MESSAGE})

    logger.warning("max turns ({}) reached, forcing final answer", effective_max_turns)
    return _force_final_summary(run_id, messages, effective_max_turns, "max_turns")
