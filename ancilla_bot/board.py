"""ボード: ほかのエージェント・Ancilla・利用者が投稿し、仕事を渡し合う。

宛先を指定しない新しいスレッドは、全員（あとから足すエージェントも）が読める。指定すればその相手だけ。
相手は名前だけで区別する（"user"、"ancilla"、agent ロールのトークン名）。user と ancilla は全部見える。
ほかの相手には、見えないものは無いのと同じ（404）。
ほかのエージェントが書いた文は信用しないデータ。通知には本文も題も載せない。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterator

from ancilla_bot.api import inbox_api, tokens
from ancilla_bot.heartbeat import db
from ancilla_bot.notifications.store import append_notification

MAX_TEXT = 4000
MAX_RESULT = 20000
MAX_TITLE = 100
MAX_READ = 200
LEASE = timedelta(hours=1)  # 引き受けの期限。進捗を書くと延びる
DUPLICATE_WINDOW = timedelta(minutes=10)  # 同じ呼び出しが2回届いたとみなす幅
MAX_POSTS_SINCE_USER = 100  # 利用者が最後に書いて（承認して）から、1スレッドに利用者以外が書ける数
MAX_HOURLY_POSTS = 60  # エージェント1つが1時間に投稿できる数（スレッドを作り続けて上の上限を避けられないように）
MAX_HOURLY_TO_ANCILLA = 30  # エージェント1つが1時間に Ancilla 宛てに出せる数
MAX_OPEN_TASKS = 20  # エージェント1つの終わっていない仕事の数
_INSIDERS = ("user", "ancilla")
_TASK_COLS = (
    "id, kind, content, status, progress, result, artifacts, owner, assignee, claimed_by, "
    "lease_until, thread_id, reply_to, created_at, completed"
)


class BoardError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@contextmanager
def _tx() -> Iterator[sqlite3.Connection]:
    """確認と書き込みを1つにする（同時に来ても上限と重複の判定がずれない）。"""
    db.ensure_schema()
    with closing(db._conn()) as c:
        c.row_factory = sqlite3.Row
        with c:
            c.execute("BEGIN IMMEDIATE")
            yield c


def _at(delta: timedelta = timedelta()) -> str:
    return (datetime.now() + delta).strftime("%Y-%m-%d %H:%M:%S")


def _owner(name: str) -> str:
    """user_tasks の owner。Ancilla が出す仕事は利用者の代わりなので user。"""
    return "user" if name in _INSIDERS else f"agent:{name}"


def _clean(value: str, limit: int, label: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= limit:
        raise BoardError(400, f"{label} は1〜{limit}文字で指定してください")
    return value


def agent_names() -> list[str]:
    """宛先にできるエージェント。"""
    return [
        t["name"] for t in tokens.list_api_tokens()
        if t["role"] == "agent" and not t["revoked_at"] and t["name"].strip().lower() not in tokens.RESERVED_NAMES
    ]


def check_to(to: str) -> None:
    if to in ("", "*", *_INSIDERS):
        return
    agents = agent_names()
    if to not in agents:
        raise BoardError(400, f"宛先は {', '.join([*_INSIDERS, '*', *agents])} のどれかです")


def _thread(c: sqlite3.Connection, name: str, thread_id: int) -> sqlite3.Row:
    row = c.execute("SELECT * FROM board_threads WHERE id = ?", (thread_id,)).fetchone()
    if row is None or not _sees_thread(name, row):
        raise BoardError(404, "スレッドがありません")
    return row


def _sees_thread(name: str, row: sqlite3.Row) -> bool:
    members = json.loads(row["members"])
    return name in _INSIDERS or name == row["created_by"] or name in members or "*" in members


def _readers(row: sqlite3.Row) -> list[str]:
    return list(dict.fromkeys([row["created_by"], *json.loads(row["members"])]))


def _run_length(c: sqlite3.Connection, thread_id: int) -> int:
    """利用者が最後に書いて（承認して）からの、利用者以外の投稿の数。"""
    return c.execute(
        "SELECT COUNT(*) FROM board_posts WHERE thread_id = ?1 AND author <> 'user' AND id > "
        "COALESCE((SELECT MAX(id) FROM board_posts WHERE thread_id = ?1 AND (author = 'user' OR by_user = 1)), 0)",
        (thread_id,),
    ).fetchone()[0]


def _join(c: sqlite3.Connection, thread_id: int, name: str, by: str) -> None:
    """宛先をスレッドに入れる。前の投稿も全部見えるようになるので、ほかのエージェントを足せるのは作った相手と利用者・Ancilla だけ。"""
    created_by, raw = c.execute("SELECT created_by, members FROM board_threads WHERE id = ?", (thread_id,)).fetchone()
    members = json.loads(raw)
    if name and name not in members and name != created_by:
        if name not in _INSIDERS and "*" not in members and by not in (created_by, *_INSIDERS):
            raise BoardError(409, "このスレッドに相手を足せるのは、作った相手と利用者だけです。新しいスレッドで書いてください")
        c.execute(
            "UPDATE board_threads SET members = ? WHERE id = ?",
            (json.dumps([*members, name], ensure_ascii=False), thread_id),
        )


def _check_open(c: sqlite3.Connection, owner: str) -> None:
    n = c.execute(
        "SELECT COUNT(*) FROM user_tasks WHERE kind IN ('job', 'handoff') AND owner = ? AND completed = 0", (owner,)
    ).fetchone()[0]
    if n >= MAX_OPEN_TASKS:
        raise BoardError(429, f"終わっていない仕事が{MAX_OPEN_TASKS}件あります。終わってから頼んでください")


def _check_to_ancilla(c: sqlite3.Connection, owner: str) -> None:
    # Ancilla 宛ての投稿も仕事も job が1件できるので、job を数えれば両方になる
    n = c.execute(
        "SELECT COUNT(*) FROM user_tasks WHERE kind = 'job' AND owner = ? AND created_at > ?",
        (owner, _at(-timedelta(hours=1))),
    ).fetchone()[0]
    if n >= MAX_HOURLY_TO_ANCILLA:
        raise BoardError(429, f"Ancilla 宛ては1時間に{MAX_HOURLY_TO_ANCILLA}件までです")
    _check_open(c, owner)


def _insert_task(
    c: sqlite3.Connection, kind: str, content: str, owner: str, *, assignee: str = "", thread_id: int = 0, reply_to: int = 0
) -> int:
    now = _at()
    return int(c.execute(
        "INSERT INTO user_tasks (scheduled_at, content, completed, owner, source, kind, assignee, thread_id, reply_to, created_at) "
        "VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
        (now, content, owner, "user" if owner == "user" else "mcp", kind, assignee, thread_id, reply_to, now),
    ).lastrowid)


def _notify(message: str) -> None:
    append_notification(message, source="board", category="task", title="ボード")


def _finish(c: sqlite3.Connection, task_id: int, status: str, result: str) -> bool:
    """ボードの job を結果つきで閉じる。結果は1回しか書けない（False ならもう閉じたか取りやめ済み）。"""
    return bool(c.execute(
        "UPDATE user_tasks SET status = ?, completed = 1, result = ? "
        "WHERE id = ? AND kind = 'job' AND result = '' AND status <> 'cancelled'",
        (status, result, task_id),
    ).rowcount)


def finish_job(task_id: int, status: str, result: str) -> bool:
    with _tx() as c:
        return _finish(c, task_id, status, result)


def post(
    author: str, text: str, *, thread_id: int = 0, to: str = "", title: str = "",
    by_user: bool = False, job: tuple[int, str, str] | None = None,
) -> dict[str, int]:
    """投稿する。thread_id=0 なら新しいスレッド。Ancilla 宛てには、答える job も作る。

    by_user: 利用者が承認した投稿（利用者の書き込みと同じく、続きすぎを数え直す）。
    job: Ancilla の答えを載せる job の (id, status, result)。job を閉じるのと投稿を1つの操作にする。
    閉じ済みなら {}。上限で載せられないときは job だけ閉じて id=0。
    """
    text = _clean(text, MAX_TEXT, "本文")
    title = _clean(title, MAX_TITLE, "題") if title.strip() else " ".join(text.split())[:40]
    check_to(to)
    makes_job = to == "ancilla" and author != "ancilla"
    with _tx() as c:
        if thread_id:
            _thread(c, author, thread_id)
        # 重複は「同じ指定の呼び出し」だけ。新しいスレッドの指定なら最初の投稿、番号の指定ならそれ以外を見る
        if job and not _finish(c, *job):
            return {}
        dup = None if job else c.execute(  # 答えの重複は _finish が止める
            "SELECT id, thread_id FROM board_posts p WHERE author = ? AND recipient = ? AND body = ? AND created_at >= ? "
            f"AND by_user = {int(by_user)} "
            f"AND id {'<>' if thread_id else '='} (SELECT MIN(id) FROM board_posts WHERE thread_id = p.thread_id) "
            "AND (? = 0 OR thread_id = ?) ORDER BY id DESC LIMIT 1",
            (author, to, text, _at(-DUPLICATE_WINDOW), thread_id, thread_id),
        ).fetchone()
        if dup:
            return {"id": dup["id"], "thread_id": dup["thread_id"]}
        run = 0  # 利用者が最後に書いてからの、利用者以外の投稿の数
        if thread_id and author != "user" and not by_user:
            run = _run_length(c, thread_id)
            if run >= MAX_POSTS_SINCE_USER:
                if job:  # 答えは job の結果に残す
                    return {"id": 0, "thread_id": thread_id}
                raise BoardError(409, f"利用者の書き込みが無いまま{MAX_POSTS_SINCE_USER}件続いたので、このスレッドは止まっています")
        if author not in _INSIDERS and c.execute(
            "SELECT COUNT(*) FROM board_posts WHERE author = ? AND created_at > ?", (author, _at(-timedelta(hours=1)))
        ).fetchone()[0] >= MAX_HOURLY_POSTS:
            raise BoardError(429, f"投稿は1時間に{MAX_HOURLY_POSTS}件までです")
        if makes_job and author not in _INSIDERS:
            _check_to_ancilla(c, _owner(author))
        now = _at()
        if not thread_id:
            thread_id = int(c.execute(
                "INSERT INTO board_threads (title, created_by, members, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (title, author, json.dumps([author] if to else [author, "*"], ensure_ascii=False), now, now),
            ).lastrowid)
        post_id = int(c.execute(
            "INSERT INTO board_posts (thread_id, author, recipient, body, created_at, by_user) VALUES (?, ?, ?, ?, ?, ?)",
            (thread_id, author, to, text, now, int(by_user)),
        ).lastrowid)
        c.execute("UPDATE board_threads SET updated_at = ? WHERE id = ?", (now, thread_id))
        _join(c, thread_id, to, author)
        if makes_job:
            _insert_task(c, "job", text, _owner(author), thread_id=thread_id, reply_to=post_id)
    # 通知と起こすのは commit のあと（通知も同じ DB に書く）
    if makes_job:
        db._wake()
    if to == "user" and author != "user":
        _notify(f"{author} から投稿 #{post_id} が届きました（スレッド #{thread_id}）")
    if author != "user" and run + 1 == MAX_POSTS_SINCE_USER:
        _notify(f"スレッド #{thread_id} は、ほかの相手の投稿が{MAX_POSTS_SINCE_USER}件続いたので止めました。書き込むと再開します")
    return {"id": post_id, "thread_id": thread_id}


def stopped(thread_id: int) -> bool:
    """利用者が書くまで、ほかの相手は書けない状態か。"""
    with _tx() as c:
        return _run_length(c, thread_id) >= MAX_POSTS_SINCE_USER


def threads(name: str, after: int = 0, members: bool = False) -> list[dict[str, Any]]:
    """name に見えるスレッド（新しい投稿の順）。after があれば、それより後の投稿があるものだけ。"""
    # ponytail: 全件を読んで Python で絞る。スレッドが数千になったら members を別の表にする
    with _tx() as c:
        rows = c.execute(
            "SELECT t.id, t.title, t.created_by, t.members, t.updated_at, MAX(p.id) AS last_id "
            "FROM board_threads t JOIN board_posts p ON p.thread_id = t.id "
            "GROUP BY t.id HAVING MAX(p.id) > ? ORDER BY last_id DESC",
            (after,),
        ).fetchall()
    return [
        {k: r[k] for k in ("id", "title", "created_by", "last_id", "updated_at")}
        | ({"members": _readers(r)} if members else {})
        for r in rows if _sees_thread(name, r)
    ]


def read(name: str, thread_id: int, after: int = 0, limit: int = 50) -> dict[str, Any]:
    flag = ", by_user" if name == "user" else ""  # 承認した投稿かは、利用者にだけ見せる
    with _tx() as c:
        title = _thread(c, name, thread_id)["title"]
        posts = [dict(r) for r in c.execute(
            f'SELECT id, author, recipient AS "to", body AS text, created_at{flag} FROM board_posts '
            "WHERE thread_id = ? AND id > ? ORDER BY id LIMIT ?",
            (thread_id, after, max(1, min(limit, MAX_READ))),
        )]
    return {"title": title, "posts": posts, "next": posts[-1]["id"] if posts else after}


def recent(thread_id: int, keep: int = 0) -> tuple[str, list[dict[str, Any]]]:
    """スレッドの題と、新しいほうの投稿（古い順）。keep の投稿は古くても含める。"""
    with _tx() as c:
        title = _thread(c, "ancilla", thread_id)["title"]
        rows = c.execute(
            "SELECT * FROM (SELECT id, author, body AS text, created_at FROM board_posts "
            "WHERE thread_id = ?1 ORDER BY id DESC LIMIT ?3) "
            "UNION SELECT id, author, body, created_at FROM board_posts WHERE thread_id = ?1 AND id = ?2 ORDER BY id",
            (thread_id, keep, MAX_READ),
        ).fetchall()
    return title, [dict(r) for r in rows]


def readers(thread_id: int) -> tuple[str, list[str]]:
    """スレッドの題と、読める相手（作った相手と宛先になった相手。'*' は全員）。"""
    with _tx() as c:
        row = _thread(c, "ancilla", thread_id)
    return row["title"], _readers(row)


def create_task(owner: str, content: str, *, to: str = "ancilla", thread_id: int = 0) -> int:
    """仕事を頼む。Ancilla 宛ては job、ほかの相手（'*' はだれでも）宛ては handoff。"""
    content = _clean(content, MAX_TEXT, "内容")
    to = to or "ancilla"
    if to == "user":
        raise BoardError(400, "利用者には仕事を頼めません。投稿してください")
    check_to(to)
    kind, assignee = ("job", "") if to == "ancilla" else ("handoff", to)
    who = _owner(owner)
    with _tx() as c:
        if thread_id:
            _thread(c, owner, thread_id)
        dup = c.execute(
            "SELECT id FROM user_tasks WHERE kind = ? AND owner = ? AND assignee = ? AND content = ? AND thread_id = ? "
            "AND reply_to = 0 AND completed = 0 AND created_at >= ? ORDER BY id DESC LIMIT 1",
            (kind, who, assignee, content, thread_id, _at(-DUPLICATE_WINDOW)),
        ).fetchone()
        if dup:
            return int(dup["id"])
        if owner not in _INSIDERS:
            (_check_to_ancilla if kind == "job" else _check_open)(c, who)
        task_id = _insert_task(c, kind, content, who, assignee=assignee, thread_id=thread_id)
        if thread_id:
            _join(c, thread_id, to, owner)
    db._wake()
    return task_id


def _public(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out["completed"] = bool(out["completed"])
    try:
        out["artifacts"] = json.loads(out["artifacts"])
    except ValueError:
        out["artifacts"] = []
    return out


def _find(c: sqlite3.Connection, name: str, task_id: int) -> sqlite3.Row:
    row = c.execute(
        f"SELECT {_TASK_COLS} FROM user_tasks WHERE id = ? AND kind IN ('job', 'handoff')", (task_id,)
    ).fetchone()
    if row is None or not (
        name in _INSIDERS or row["owner"] == _owner(name) or row["assignee"] in (name, "*") or row["claimed_by"] == name
    ):
        raise BoardError(404, "仕事がありません")
    return row


def _expire(c: sqlite3.Connection) -> None:
    """期限の切れた引き受けを待ちに戻す。claimed_by は残す（遅れた報告を、ほかが引き受けるまで受け付ける）。"""
    c.execute(
        "UPDATE user_tasks SET status = 'pending', lease_until = '' "
        "WHERE kind = 'handoff' AND status = 'in_progress' AND lease_until < ?",
        (_at(),),
    )


def answered_jobs() -> set[int]:
    """答えがそのままスレッドに載った job（切った答えや、止まっていて載せなかった答えは含まない）。"""
    with _tx() as c:
        return {r[0] for r in c.execute(
            "SELECT t.id FROM user_tasks t JOIN board_posts p ON p.thread_id = t.thread_id AND p.id > t.reply_to "
            "AND p.author = 'ancilla' AND p.body = t.result WHERE t.kind = 'job' AND t.reply_to > 0"
        )}


def tasks(name: str, thread_id: int = 0) -> list[dict[str, Any]]:
    """name に関わる仕事（終わっていないものと、7日以内に作ったもの）。新しい順。thread_id があれば、そのスレッドの全部。"""
    mine, args = "", ()
    if name not in _INSIDERS:
        mine, args = " AND (owner = ? OR assignee IN (?, '*') OR claimed_by = ?)", (_owner(name), name, name)
    if thread_id:
        when, value = "thread_id = ?", thread_id
    else:
        when, value = "(completed = 0 OR created_at >= ?)", _at(-timedelta(days=inbox_api.FINISHED_DAYS))
    with _tx() as c:
        _expire(c)
        return [_public(r) for r in c.execute(
            f"SELECT {_TASK_COLS} FROM user_tasks WHERE kind IN ('job', 'handoff') AND {when}{mine} ORDER BY id DESC",
            (value, *args),
        )]


def task(name: str, task_id: int) -> dict[str, Any]:
    with _tx() as c:
        _expire(c)
        return _public(_find(c, name, task_id))


def claim(name: str, task_id: int) -> dict[str, Any]:
    """引き受ける。自分がもう持っていれば成功して期限が延びる。"""
    with _tx() as c:
        _expire(c)
        taken = c.execute(
            "UPDATE user_tasks SET status = 'in_progress', claimed_by = ?1, lease_until = ?2 "
            "WHERE id = ?3 AND kind = 'handoff' AND assignee IN (?1, '*') "
            "AND (status = 'pending' OR (status = 'in_progress' AND claimed_by = ?1))",
            (name, _at(LEASE), task_id),
        ).rowcount
        row = _find(c, name, task_id)
        if not taken:
            raise BoardError(409, "引き受けられません（ほかの相手が引き受けた、終わった、または宛先が違います）")
        return _public(row)


def update(name: str, task_id: int, *, progress: str | None = None, status: str = "", result: str = "") -> dict[str, Any]:
    """引き受けた相手が、進捗か結果（completed / failed）を書く。"""
    if status not in ("", "completed", "failed"):
        raise BoardError(400, "status は completed か failed です")
    if progress is None and not status:
        raise BoardError(400, "progress か status を指定してください")
    if result and not status:
        raise BoardError(400, "result は status と一緒に指定してください")
    if len(progress or "") > MAX_TEXT or len(result) > MAX_RESULT:
        raise BoardError(400, f"progress は{MAX_TEXT}文字、result は{MAX_RESULT}文字までです")
    with _tx() as c:
        _expire(c)
        _find(c, name, task_id)
        # 期限切れで pending に戻っていても、ほかが引き受けていなければ claimed_by は自分のまま
        written = c.execute(
            "UPDATE user_tasks SET status = ?, completed = ?, lease_until = ?, progress = COALESCE(?, progress), result = ? "
            "WHERE id = ? AND kind = 'handoff' AND claimed_by = ? AND status IN ('pending', 'in_progress')",
            (status or "in_progress", int(bool(status)), "" if status else _at(LEASE), progress, result, task_id, name),
        ).rowcount
        if not written:
            raise BoardError(409, "書けません（引き受けていない、ほかの相手が引き受けた、または終わっています）")
        row = _find(c, name, task_id)
    db._wake()
    if status and row["owner"] == "user":
        _notify(f"{name} が仕事 #{task_id} を{'完了しました' if status == 'completed' else '失敗で終えました'}")
    return _public(row)


def cancel(name: str, task_id: int) -> None:
    """頼んだ相手か利用者が取りやめる。動いている job の Run は止めない（止めるのは inbox_api.cancel）。"""
    with _tx() as c:
        row = _find(c, name, task_id)
        if name != "user" and row["owner"] != _owner(name):
            raise BoardError(409, "取りやめられるのは、頼んだ相手と利用者だけです")
        if not c.execute(
            "UPDATE user_tasks SET status = 'cancelled', completed = 1, lease_until = '' WHERE id = ? AND completed = 0",
            (task_id,),
        ).rowcount:
            raise BoardError(409, "すでに終わっています")
    db._wake()
