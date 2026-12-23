"""ルーチン（定期実行ジョブ）の永続化。実行は routine_runner（ここは保存と、会話から使うツール）。時刻はナイーブなローカル時刻。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator

from ancilla_bot.autonomy.schedule import describe, next_run, validate
from ancilla_bot.core import events
from ancilla_bot.core.run_context import has_read_external, is_autonomous
from ancilla_bot.heartbeat import db

MAX_TITLE = 100
MAX_PROMPT = 4000
# ponytail: イベントのルーチンは10分に1回まで（固定。嵐のときの暴走止め。変えたくなったら設定にする）
EVENT_COOLDOWN = timedelta(minutes=10)
MAX_AGENT_ROUTINES = 10  # 自律の実行が作れる有効なルーチンの上限
_FMT = "%Y-%m-%d %H:%M:%S"


def _ts(dt: datetime) -> str:
    return dt.strftime(_FMT)


def _parse(s: str) -> datetime:
    return datetime.strptime(s, _FMT)


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    db.ensure_schema()
    with closing(db._conn()) as c:
        c.row_factory = sqlite3.Row
        with c:
            yield c


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["schedule"] = json.loads(d["schedule"])
    d["enabled"] = bool(d["enabled"])
    d["draft"] = bool(d["draft"])
    d["steps"] = json.loads(d["steps"]) if d["steps"] else None
    d["schedule_text"] = describe(d["schedule"])
    return d


def _next_ts(schedule: dict, after: datetime) -> str:
    """event のルーチンに次の時刻は無い（空）。"""
    return "" if schedule["kind"] == "event" else _ts(next_run(schedule, after))


def _max_event_id(c: sqlite3.Connection) -> int:
    return c.execute("SELECT COALESCE(MAX(id), 0) FROM core_events").fetchone()[0]


def _get(c: sqlite3.Connection, routine_id: int) -> dict | None:
    r = c.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
    return _row(r) if r else None


def create_routine(
    title: str,
    prompt: str,
    schedule: dict,
    *,
    owner: str = "user",
    source: str = "user",
    draft: bool = False,
    steps: Any = None,
    approved: bool = False,
    now: datetime | None = None,
) -> dict:
    title = (title or "").strip()
    prompt = (prompt or "").strip()
    if not title or len(title) > MAX_TITLE:
        raise ValueError(f"タイトルは1〜{MAX_TITLE}文字で指定してください")
    if not prompt or len(prompt) > MAX_PROMPT:
        raise ValueError(f"指示は1〜{MAX_PROMPT}文字で指定してください")
    if owner not in ("user", "agent"):
        raise ValueError("owner は user / agent のどちらかにしてください")
    if source not in ("user", "agent", "template"):
        raise ValueError("source は user / agent / template のいずれかにしてください")
    if is_autonomous():  # 自律実行がユーザー所有のものを作らない
        owner = "agent"
    schedule = validate(schedule)
    if schedule["kind"] == "event" and schedule["event"] not in (known := events.routine_events()):
        raise ValueError(f"{schedule['event']} は未設定の機能のイベントなので使えません。使えるのは {' / '.join(known)} です")
    if steps not in (None, "", {}):
        from ancilla_bot.autonomy.steps import host_sha, validate_steps

        steps = validate_steps(steps)
        sha = host_sha(steps) if approved else ""  # 承認は利用者が打ったとき（CLI）だけ。ツールからは空のまま
    else:
        steps, sha = None, ""
    now = now or datetime.now()
    with _conn() as c:
        if is_autonomous():
            n = c.execute("SELECT COUNT(*) FROM routines WHERE enabled = 1 AND owner = 'agent'").fetchone()[0]
            if n >= MAX_AGENT_ROUTINES:
                raise ValueError(
                    f"自律の実行が作れるルーチンは有効なものを{MAX_AGENT_ROUTINES}件までです。"
                    "不要なものを無効にするか削除してから作ってください"
                )
        cur = c.execute(
            "INSERT INTO routines (title, prompt, schedule, owner, source, next_run_at, created_at, draft, last_event_id, steps, approved_script_sha)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (title, prompt, json.dumps(schedule), owner, source, _next_ts(schedule, now), _ts(now), int(draft),
             _max_event_id(c), json.dumps(steps, ensure_ascii=False) if steps else "", sha),  # これまでのイベントでは動かさない
        )
        r = _get(c, cur.lastrowid)  # type: ignore[arg-type]
    events.wake()
    return r  # type: ignore[return-value]


def list_routines(*, include_disabled: bool = True) -> list[dict]:
    sql = "SELECT * FROM routines" + ("" if include_disabled else " WHERE enabled = 1") + " ORDER BY id"
    with _conn() as c:
        return [_row(r) for r in c.execute(sql)]


def get_routine(routine_id: int) -> dict | None:
    with _conn() as c:
        return _get(c, routine_id)


def set_enabled(routine_id: int, enabled: bool, *, now: datetime | None = None) -> dict | None:
    with _conn() as c:
        r = _get(c, routine_id)
        if r is None:
            return None
        if enabled:  # 再有効化は今から数え直す（古い枠で即発火しない）
            c.execute(
                "UPDATE routines SET enabled = 1, next_run_at = ?, last_event_id = ? WHERE id = ?",
                (_next_ts(r["schedule"], now or datetime.now()), _max_event_id(c), routine_id),
            )
        else:
            c.execute("UPDATE routines SET enabled = 0 WHERE id = ?", (routine_id,))
        r = _get(c, routine_id)
    events.wake()
    return r


def clear_draft(routine_id: int) -> None:
    """下書きを外す。利用者の承認（API / CLI）だけが呼ぶ。ツールには出さない。"""
    with _conn() as c:
        c.execute("UPDATE routines SET draft = 0 WHERE id = ?", (routine_id,))
    events.wake()


def approve_scripts(routine_id: int) -> None:
    """今のホストのスクリプトを承認する（hash を記録）。利用者の承認（API / CLI）だけが呼ぶ。"""
    from ancilla_bot.autonomy.steps import host_sha

    with _conn() as c:
        r = _get(c, routine_id)
        if r is None or not r["steps"]:
            raise LookupError(f"手順のあるルーチンではありません: #{routine_id}")
        c.execute("UPDATE routines SET approved_script_sha = ? WHERE id = ?", (host_sha(r["steps"]), routine_id))


def delete_routine(routine_id: int) -> bool:
    with _conn() as c:
        deleted = c.execute("DELETE FROM routines WHERE id = ?", (routine_id,)).rowcount > 0
    events.wake()
    return deleted


def due_routines(now: datetime) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM routines WHERE enabled = 1 AND draft = 0 AND next_run_at != '' AND next_run_at <= ? ORDER BY next_run_at, id",
            (_ts(now),),
        )
        return [_row(r) for r in rows]


def next_future_run(now: datetime) -> datetime | None:
    """有効なルーチンのうち、now より後でいちばん早い next_run_at。event のルーチンは、冷却が明ける時刻も含める。"""
    with _conn() as c:
        row = c.execute(
            "SELECT MIN(next_run_at) FROM routines WHERE enabled = 1 AND draft = 0 AND next_run_at != '' AND next_run_at > ?",
            (_ts(now),),
        ).fetchone()
    times = [_parse(row[0])] if row and row[0] else []
    times += [e for r in event_routines() if (e := cooldown_end(r)) and e > now]
    return min(times) if times else None


def event_routines() -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM routines WHERE enabled = 1 AND draft = 0 AND json_extract(schedule, '$.kind') = 'event' ORDER BY id"
        )
        return [_row(r) for r in rows]


def cooldown_end(r: dict) -> datetime | None:
    return _parse(r["last_run_at"]) + EVENT_COOLDOWN if r["last_run_at"] else None


def new_events(r: dict, limit: int = 50) -> list[dict]:
    """r が見ていない、r の種類のイベント（古い順）。"""
    with _conn() as c:
        rows = c.execute(
            "SELECT id, kind, subject, payload FROM core_events WHERE id > ? AND kind = ? ORDER BY id LIMIT ?",
            (r["last_event_id"], r["schedule"]["event"], limit),
        )
        return [dict(x) for x in rows]


def set_event_cursor(routine_id: int, event_id: int) -> None:
    with _conn() as c:
        c.execute("UPDATE routines SET last_event_id = ? WHERE id = ?", (event_id, routine_id))


def record_run(routine_id: int, *, ran_at: datetime, status: str) -> dict | None:
    with _conn() as c:
        r = _get(c, routine_id)
        if r is None:
            return None
        c.execute(
            "UPDATE routines SET last_run_at = ?, last_status = ?, next_run_at = ? WHERE id = ?",
            (_ts(ran_at), status, _next_ts(r["schedule"], ran_at), routine_id),
        )
        return _get(c, routine_id)


TEMPLATES: dict[str, dict] = {
    "morning-brief": {
        "title": "朝のまとめ",
        "schedule": {"kind": "daily", "time": "08:00"},
        "prompt": (
            "利用者への朝のまとめを作る。次の順に、使えるツールを1回ずつ呼んで確かめる。ツールの一覧に無いものの項目は、呼ばず、まとめにも書かない（使えなかったとも書かない）。\n"
            "1. manage_state で reminders を select する（今日までが期限で、completed が 0 のもの）。\n"
            "2. manage_state で user_tasks を select する（completed が 0 の行。kind=job は頼まれた仕事で status と progress も添え、"
            "kind=todo はユーザー自身のToDo）。\n"
            "3. timer_list で、動いているタイマーを見る。\n"
            "4. calendar_events がツールの一覧にあるときだけ、今日の予定を見る（時刻順に、時刻とタイトルを短く書く）。\n"
            "5. mail_list がツールの一覧にあるときだけ、未読で対応が要りそうなメールを見る（差出人と件名を短く）。\n"
            "6. homelab_list_incidents がツールの一覧にあるときだけ、未解決の Incident を見る。未解決のものがあるときだけ書く。\n"
            "7. notification_digest で、まとめに回した通知を受け取る。あるときだけ、1件ずつ短く書く。\n"
            "期限を過ぎたものは、過ぎていると書く。最後に、見出しと箇条書きで、全体を10行くらいにまとめて答える。"
            "何も無い項目は書かない。どれも無ければ「今日の予定や気になる点はありません」と一言で答える。"
        ),
    },
}


def create_from_template(name: str, *, time: str | None = None, now: datetime | None = None) -> dict:
    t = TEMPLATES.get(name)
    if t is None:
        raise ValueError(f"不明なテンプレートです: {name}（使えるもの: {', '.join(TEMPLATES)}）")
    schedule = {**t["schedule"], **({"time": time} if time else {})}
    return create_routine(t["title"], t["prompt"], schedule, source="template", now=now)


# ── ツール（会話からルーチンを管理する） ─────────────────────────────


def _int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label}は整数で指定してください")
    try:
        return int(str(value).strip())
    except ValueError:
        raise ValueError(f"{label}は整数で指定してください") from None


def _build_schedule(kind: str, time: str, weekdays: Any, every_min: Any, event: Any = "", match: Any = "") -> dict:
    """kind に関係する項目だけを拾う（モデルが余計に送る空の値は無視する）。"""
    if kind == "daily":
        return {"kind": kind, "time": time}
    if kind == "weekly":
        if not isinstance(weekdays, list):
            raise ValueError("曜日は0(月)〜6(日)の整数の配列で指定してください")
        return {"kind": kind, "time": time, "weekdays": [_int(d, "曜日") for d in weekdays]}
    if kind == "interval":
        return {"kind": kind, "every_min": _int(every_min, "間隔")}
    if kind == "event":
        return {"kind": kind, "event": str(event or "").strip(), "match": str(match or "")}
    return {"kind": kind}  # validate が不正な kind として弾く


def steps_need_approval(r: dict) -> bool:
    from ancilla_bot.autonomy.steps import needs_approval

    return needs_approval(r)


def _public(r: dict) -> dict:
    return {
        k: r[k]
        for k in ("id", "title", "prompt", "schedule_text", "enabled", "next_run_at", "last_run_at", "last_status", "owner", "draft")
    } | {"has_steps": bool(r["steps"])}


def tool_routine_create(
    title: str = "",
    prompt: str = "",
    kind: str = "",
    time: str = "",
    weekdays: Any = None,
    every_min: Any = None,
    event: Any = "",
    match: Any = "",
    steps: Any = None,
    **kwargs: Any,
) -> str:
    _ = kwargs
    try:
        schedule = _build_schedule(kind, time, weekdays, every_min, event, match)
        draft = has_read_external()  # 外で読んだ内容に動かされうる。利用者が承認するまで動かさない
        r = create_routine(title, prompt, schedule, source="agent" if is_autonomous() else "user", draft=draft, steps=steps)
        if draft:
            from ancilla_bot.skills.drafts import notify

            notify(f"ルーチン「{r['title']}」を下書きとして保存しました（#{r['id']}）")
        if steps_need_approval(r):
            from ancilla_bot.skills.drafts import SCRIPT_REASON, notify

            notify(f"ルーチン「{r['title']}」のホストで動かすスクリプトは、承認するまで動きません（#{r['id']}）", SCRIPT_REASON)
        return json.dumps(_public(r), ensure_ascii=False)
    except ValueError as exc:
        return f"Error: {exc}"


def tool_routine_list(include_disabled: Any = False, **kwargs: Any) -> str:
    _ = kwargs
    on = include_disabled is True or str(include_disabled).strip().lower() in ("true", "1", "yes")
    return json.dumps([_public(r) for r in list_routines(include_disabled=on)], ensure_ascii=False)


def tool_routine_stop(routine_id: Any = None, **kwargs: Any) -> str:
    _ = kwargs
    try:
        rid = _int(routine_id, "routine_id")
    except ValueError as exc:
        return f"Error: {exc}"
    r = get_routine(rid)
    if r is None:
        return f"Error: ルーチン #{rid} が見つかりません"
    if is_autonomous() and r["owner"] != "agent":
        return "Error: 自律実行はユーザーのルーチンを止められません"
    return json.dumps(_public(set_enabled(rid, False)), ensure_ascii=False)  # type: ignore[arg-type]
