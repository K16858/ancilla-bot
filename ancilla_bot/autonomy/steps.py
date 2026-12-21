"""ルーチンの「決まった手順」。LLM を通さずに、読むだけのツール呼び出しとスクリプトを順に動かす。

手順の JSON: {"steps": [{"tool", "args", "save_as"?} | {"script", "runner": "sandbox"|"host"}], "page": {"slug", "title"}?}
ホストのスクリプトは、利用者が承認した内容（sha256）と同じときだけ動く。サンドボックスのスクリプトは承認不要。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any

from ancilla_bot.core.run_context import current_run_id, run_source

MAX_STEPS = 10
MAX_SCRIPT = 8 * 1024
MAX_ARGS = 4 * 1024
MAX_OUTPUT = 4000  # 通知に載せる最大文字数
SAVE_AS_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
READ_EFFECTS = ("local_read", "external_read")


def validate_steps(raw: Any) -> dict:
    """JSON 文字列か dict を検査して正規化したものを返す。不正なら ValueError。ツール・CLI・実行が共通で使う。"""
    from ancilla_bot import pages
    from ancilla_bot.runtime.capability import effect_for
    from ancilla_bot.tools.registry import TOOL_REGISTRY

    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError("steps は JSON で指定してください") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("steps"), list):
        raise ValueError('steps は {"steps": [...]} の形で指定してください')
    items = raw["steps"]
    if not 1 <= len(items) <= MAX_STEPS:
        raise ValueError(f"手順は1〜{MAX_STEPS}個にしてください")
    out: list[dict] = []
    for i, s in enumerate(items, 1):
        if not isinstance(s, dict):
            raise ValueError(f"手順{i}は オブジェクトで指定してください")
        if "tool" in s:
            name = s["tool"]
            if not isinstance(name, str) or name not in TOOL_REGISTRY:
                raise ValueError(f"手順{i}: 登録されていないツールです: {name!r}")
            if effect_for(name) not in READ_EFFECTS:
                raise ValueError(f"手順{i}: {name} は読むだけのツールではないため使えません")
            args = s.get("args") or {}
            if not isinstance(args, dict) or len(json.dumps(args, ensure_ascii=False)) > MAX_ARGS:
                raise ValueError(f"手順{i}: args はオブジェクトで、JSON で {MAX_ARGS // 1024} KB 以内にしてください")
            step: dict = {"tool": name, "args": args}
            if s.get("save_as") not in (None, ""):
                if not isinstance(s["save_as"], str) or not SAVE_AS_RE.fullmatch(s["save_as"]) or s["save_as"] in (".", ".."):
                    raise ValueError(f"手順{i}: save_as は英数字・. _ - の64文字以内にしてください")
                step["save_as"] = s["save_as"]
        elif "script" in s:
            text = s["script"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"手順{i}: script を指定してください")
            if len(text.encode("utf-8")) > MAX_SCRIPT:
                raise ValueError(f"手順{i}: script は {MAX_SCRIPT // 1024} KB 以内にしてください")
            if s.get("runner") not in ("sandbox", "host"):
                raise ValueError(f"手順{i}: runner は sandbox か host を指定してください")
            step = {"script": text, "runner": s["runner"]}
        else:
            raise ValueError(f"手順{i}: tool か script のどちらかを指定してください")
        out.append(step)
    result: dict = {"steps": out}
    page = raw.get("page")
    if page not in (None, {}):
        if not isinstance(page, dict) or not pages.SLUG_RE.fullmatch(str(page.get("slug", ""))) or not str(page.get("title", "")).strip():
            raise ValueError("page は slug（英小文字・数字・ハイフン）と title で指定してください")
        result["page"] = {"slug": page["slug"], "title": str(page["title"]).strip()}
    return result


def host_scripts(steps: dict | None) -> list[str]:
    return [s["script"] for s in (steps or {}).get("steps", []) if s.get("runner") == "host"]


def host_sha(steps: dict | None) -> str:
    """ホストのスクリプト全部の hash。無ければ空。"""
    scripts = host_scripts(steps)
    return hashlib.sha256("\n\0\n".join(scripts).encode("utf-8")).hexdigest() if scripts else ""


def needs_approval(r: dict) -> bool:
    return bool(r.get("steps")) and bool(host_scripts(r["steps"])) and r["approved_script_sha"] != host_sha(r["steps"])


def work_dir(routine_id: int):
    from ancilla_bot.tools.workspace_io import get_workspace_root

    d = get_workspace_root() / "sandbox" / "routines" / str(routine_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _failed(out: str) -> bool:
    return out.startswith("Error") or out.startswith("[exit")


def _call(i: int, step: dict, r: dict) -> str:
    """1手順を動かす。失敗は先頭が Error の文字列で返す。"""
    if "tool" in step:
        from ancilla_bot.runtime.policy import ALLOW, decide
        from ancilla_bot.tools.registry import TOOL_REGISTRY

        d = decide(step["tool"], step["args"])
        if d.verdict != ALLOW:
            return d.message or f"Error: {step['tool']} は許可されません"
        out = str(TOOL_REGISTRY[step["tool"]](**step["args"]))
        if step.get("save_as") and not _failed(out):
            (work_dir(r["id"]) / step["save_as"]).write_text(out, encoding="utf-8")
        return out
    if step["runner"] == "sandbox":
        from ancilla_bot.tools.sandbox import sandbox_run

        return str(sandbox_run(step["script"]))  # Docker が無ければ Error を返すだけ。ホストには落とさない
    from ancilla_bot.runtime.never import never_reason
    from ancilla_bot.tools.bash import bash

    if (reason := never_reason("bash", {"command": step["script"]})) is not None:
        return f"Error: 実行しません（{reason}）"
    return str(bash(step["script"]))


def run_steps(r: dict, matched: list[dict] | None = None) -> tuple[bool, str]:
    """手順を順に動かす。(成功か, 最後の出力かエラー)。各手順は agent_run_step に残る。"""
    from ancilla_bot.heartbeat import db

    steps = r["steps"]
    run_id = uuid.uuid4().hex
    db.create_agent_run(run_id, source="routine", user_input=f"ルーチン「{r['title']}」の手順")
    t1, t2 = run_source.set("routine"), current_run_id.set(run_id)
    ok, out = True, ""
    try:
        if matched is not None:
            (work_dir(r["id"]) / "events.json").write_text(json.dumps(matched, ensure_ascii=False), encoding="utf-8")
        for i, step in enumerate(steps["steps"], 1):
            label = step.get("tool") or ("sandbox_run" if step["runner"] == "sandbox" else "bash")
            inp = step["args"] if "tool" in step else {"command": step["script"]}
            sid = db.create_agent_run_step(run_id, turn_index=i, status="running", action=label, action_input=inp)
            try:
                out = _call(i, step, r)
            except Exception as e:  # noqa: BLE001
                out = f"Error: {e}"
            if _failed(out):
                db.complete_agent_run_step(sid, "tool_failed", observation=out, error=out)
                ok = False
                break
            db.complete_agent_run_step(sid, "tool_succeeded", observation=out)
        if ok and steps.get("page"):
            from ancilla_bot import pages

            msg = pages.publish(steps["page"]["slug"], steps["page"]["title"], out)
            if msg.startswith("Error"):
                ok, out = False, msg
    finally:
        db.update_agent_run_status(run_id, "completed" if ok else "failed", last_error="" if ok else out[:500])
        current_run_id.reset(t2)
        run_source.reset(t1)
    return ok, out[:MAX_OUTPUT]
