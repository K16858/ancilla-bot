"""ancilla.db の番号付きマイグレーション（PRAGMA user_version で版を管理）。

ensure_schema() が作るスキーマが version 1（BASELINE）。
変更を足すときは、conn を受け取る関数を書いて MIGRATIONS の末尾に追加する
（先頭が version 2、次が version 3 ...）。一度出した関数は書き換えず、並びも変えない。
関数の中で executescript を使わない（暗黙に commit され、失敗時に戻せなくなる）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime


def _v2_routines(conn: sqlite3.Connection) -> None:
    """定期ルーチン（毎朝のブリーフィングなど）。schedule は JSON、時刻はローカルのナイーブ文字列。"""
    conn.execute(
        """
        CREATE TABLE routines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            prompt TEXT NOT NULL,
            schedule TEXT NOT NULL,
            owner TEXT NOT NULL DEFAULT 'user',
            source TEXT NOT NULL DEFAULT 'user',
            enabled INTEGER NOT NULL DEFAULT 1,
            next_run_at TEXT NOT NULL,
            last_run_at TEXT NOT NULL DEFAULT '',
            last_status TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """
    )


def _v3_task_kind(conn: sqlite3.Connection) -> None:
    """user_tasks に種類（todo/job）・状態・進捗・成果物を足す。agent_runs にはタスクとの紐付け。"""
    for col, spec in (
        ("kind", "TEXT NOT NULL DEFAULT 'todo'"),
        ("status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("notified_at", "TEXT NOT NULL DEFAULT ''"),
        ("progress", "TEXT NOT NULL DEFAULT ''"),
        ("artifacts", "TEXT NOT NULL DEFAULT '[]'"),  # ワークスペース相対パスの JSON 配列
        ("last_run_id", "TEXT NOT NULL DEFAULT ''"),
    ):
        conn.execute(f"ALTER TABLE user_tasks ADD COLUMN {col} {spec}")
    conn.execute("UPDATE user_tasks SET status = 'completed' WHERE completed = 1")
    conn.execute("ALTER TABLE agent_runs ADD COLUMN task_id INTEGER")


def _v4_threads(conn: sqlite3.Connection) -> None:
    """会話スレッドの一覧（本文は JSONL）。kind は main / topic。id 1 がメインスレッド。"""
    conn.execute(
        """
        CREATE TABLE threads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO threads (id, kind, title, created_at, updated_at) VALUES (1, 'main', 'メイン', ?, ?)",
        (now, now),
    )


def _v5_core_events(conn: sqlite3.Connection) -> None:
    """プロセス内イベントバスの記録（core/events.py）。handled_at が空のものが未処理。"""
    conn.execute(
        """
        CREATE TABLE core_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            source TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT '',
            payload TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            handled_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX idx_core_events_handled ON core_events (handled_at, kind)")


def _v6_run_read_external(conn: sqlite3.Connection) -> None:
    """外のものを読んだ Run の印（core/run_context.py の read_external）。"""
    conn.execute("ALTER TABLE agent_runs ADD COLUMN read_external INTEGER NOT NULL DEFAULT 0")


def _v7_approval_rules(conn: sqlite3.Connection) -> None:
    """利用者の常設ルールとスコープ付き許可（runtime/rules.py）。同梱ルールを 1 件入れる。"""
    conn.execute(
        """
        CREATE TABLE approval_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target TEXT NOT NULL,
            verdict TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL DEFAULT 'user',
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE approval_permits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target TEXT NOT NULL,
            scope TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO approval_rules (target, verdict, note, created_by, created_at) "
        "VALUES ('effect:privileged', 'ask', '同梱: おまかせでもホストでの実行は毎回カード', 'bundled', datetime('now', 'localtime'))"
    )


def _v8_notification_attention(conn: sqlite3.Connection) -> None:
    """通知の届け方（now / digest / silent）・理由・まとめ済み・反応を notification_events に持つ。表が無ければ作る。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            source TEXT NOT NULL,
            category TEXT NOT NULL,
            level TEXT NOT NULL,
            title TEXT,
            message TEXT NOT NULL,
            detail TEXT
        )
        """
    )
    have = {r[1] for r in conn.execute("PRAGMA table_info(notification_events)")}
    for name, decl in (
        ("delivery", "TEXT NOT NULL DEFAULT 'now'"),
        ("reason", "TEXT"),
        ("digested_at", "TEXT"),
        ("feedback", "TEXT"),
    ):
        if name not in have:
            conn.execute(f"ALTER TABLE notification_events ADD COLUMN {name} {decl}")


def _v9_drafts(conn: sqlite3.Connection) -> None:
    """外部の内容を読んだ実行が書いた skill / ルーチンは下書き（skills/drafts.py）。承認は内容の hash で持つ。"""
    conn.execute(
        """
        CREATE TABLE skill_hashes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            state TEXT NOT NULL,
            run_id TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX idx_skill_hashes_name_sha ON skill_hashes (name, sha256)")
    conn.execute("ALTER TABLE routines ADD COLUMN draft INTEGER NOT NULL DEFAULT 0")


def _v10_drop_skill_evolution(conn: sqlite3.Connection) -> None:
    """Skill Evolution（trial の昇格・ロールバック）を廃止。下書き（v9）に置き換わった。"""
    conn.execute("DROP TABLE IF EXISTS skill_runs")
    conn.execute("DROP TABLE IF EXISTS skill_promotions")


def _v11_pages(conn: sqlite3.Connection) -> None:
    """エージェントが書くページ（本体は workspace/pages/ のファイル）。"""
    conn.execute(
        """
        CREATE TABLE pages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            format TEXT NOT NULL,
            path TEXT NOT NULL,
            created_by TEXT NOT NULL,
            run_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _v12_event_routines(conn: sqlite3.Connection) -> None:
    """イベントで動くルーチンが、どのイベントまで見たか（core_events.id）。"""
    conn.execute("ALTER TABLE routines ADD COLUMN last_event_id INTEGER NOT NULL DEFAULT 0")


def _v13_routine_steps(conn: sqlite3.Connection) -> None:
    """決まった手順（JSON）と、承認済みのホストのスクリプトの hash。"""
    conn.execute("ALTER TABLE routines ADD COLUMN steps TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE routines ADD COLUMN approved_script_sha TEXT NOT NULL DEFAULT ''")


def _v14_channel_threads(conn: sqlite3.Connection) -> None:
    """Discord / Slack のスレッドと話題スレッド（threads）の対応。"""
    conn.execute(
        """
        CREATE TABLE channel_threads (
            channel TEXT NOT NULL,
            external_id TEXT NOT NULL,
            thread_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (channel, external_id)
        )
        """
    )


# 朝のまとめのテンプレートの、前の版の文（そのまま作られたルーチンだけを今の文に置き換える）
_MORNING_BRIEF_V1 = (
    "利用者への朝のまとめを作る。次の5つのツールを、この順に1回ずつ呼んで確かめる。\n"
    "1. manage_state で reminders を select する（今日までが期限で、completed が 0 のもの）。\n"
    "2. manage_state で user_tasks を select する（completed が 0 の行。kind=job は頼まれた仕事で status と progress も添え、"
    "kind=todo はユーザー自身のToDo）。\n"
    "3. timer_list で、動いているタイマーを見る。\n"
    "4. homelab_list_incidents で、未解決の Incident を見る。未解決のものがあるときだけ書く。\n"
    "5. notification_digest で、まとめに回した通知を受け取る。あるときだけ、1件ずつ短く書く。\n"
    "期限を過ぎたものは、過ぎていると書く。最後に、見出しと箇条書きで、全体を10行くらいにまとめて答える。"
    "何も無い項目は書かない。どれも無ければ「今日の予定や気になる点はありません」と一言で答える。"
)
_MORNING_BRIEF_V2 = (
    "利用者への朝のまとめを作る。次の順に、使えるツールを1回ずつ呼んで確かめる。\n"
    "1. manage_state で reminders を select する（今日までが期限で、completed が 0 のもの）。\n"
    "2. manage_state で user_tasks を select する（completed が 0 の行。kind=job は頼まれた仕事で status と progress も添え、"
    "kind=todo はユーザー自身のToDo）。\n"
    "3. timer_list で、動いているタイマーを見る。\n"
    "4. calendar_events がツールの一覧にあるときだけ、今日の予定を見る（時刻順に、時刻とタイトルを短く書く）。\n"
    "5. homelab_list_incidents がツールの一覧にあるときだけ、未解決の Incident を見る。未解決のものがあるときだけ書く。\n"
    "6. notification_digest で、まとめに回した通知を受け取る。あるときだけ、1件ずつ短く書く。\n"
    "期限を過ぎたものは、過ぎていると書く。最後に、見出しと箇条書きで、全体を10行くらいにまとめて答える。"
    "何も無い項目は書かない。どれも無ければ「今日の予定や気になる点はありません」と一言で答える。"
)
_MORNING_BRIEF_V3 = (
    "利用者への朝のまとめを作る。次の順に、使えるツールを1回ずつ呼んで確かめる。\n"
    "1. manage_state で reminders を select する（今日までが期限で、completed が 0 のもの）。\n"
    "2. manage_state で user_tasks を select する（completed が 0 の行。kind=job は頼まれた仕事で status と progress も添え、"
    "kind=todo はユーザー自身のToDo）。\n"
    "3. timer_list で、動いているタイマーを見る。\n"
    "4. calendar_events がツールの一覧にあるときだけ、今日の予定を見る（時刻順に、時刻とタイトルを短く書く）。\n"
    "5. homelab_list_incidents がツールの一覧にあるときだけ、未解決の Incident を見る。未解決のものがあるときだけ書く。\n"
    "6. notification_digest で、まとめに回した通知を受け取る。あるときだけ、1件ずつ短く書く。\n"
    "期限を過ぎたものは、過ぎていると書く。最後に、見出しと箇条書きで、全体を10行くらいにまとめて答える。"
    "何も無い項目は書かない。どれも無ければ「今日の予定や気になる点はありません」と一言で答える。"
)


def _v15_morning_brief_prompt(conn: sqlite3.Connection) -> None:
    """テンプレートから作り、文を変えていない朝のまとめを、今のテンプレートの文にする（HomeLab の無い導入と予定のため）。"""
    from ancilla_bot.autonomy.routines import TEMPLATES

    new = TEMPLATES["morning-brief"]["prompt"]
    for old in (_MORNING_BRIEF_V1, _MORNING_BRIEF_V2):
        conn.execute("UPDATE routines SET prompt = ? WHERE prompt = ?", (new, old))


def _v16_job_result(conn: sqlite3.Connection) -> None:
    """job の最終の答え（外のエージェントが job_get で受け取る。利用者には従来どおり通知で届く）。"""
    conn.execute("ALTER TABLE user_tasks ADD COLUMN result TEXT NOT NULL DEFAULT ''")


def _v17_vault_items(conn: sqlite3.Connection) -> None:
    """保管庫（資格情報）。値は暗号文だけ。鍵は DB とは別のファイル（vault.key）。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS vault_items ("
        "name TEXT PRIMARY KEY, purpose TEXT NOT NULL DEFAULT '', destinations TEXT NOT NULL, "
        "ciphertext TEXT NOT NULL, created_at TEXT NOT NULL, used_at TEXT)"
    )


def _v18_morning_brief_mail(conn: sqlite3.Connection) -> None:
    """朝のまとめにメールの項目を足す（文を変えていないルーチンだけ）。"""
    from ancilla_bot.autonomy.routines import TEMPLATES

    conn.execute("UPDATE routines SET prompt = ? WHERE prompt = ?", (TEMPLATES["morning-brief"]["prompt"], _MORNING_BRIEF_V3))


def _v19_mail_owner(conn: sqlite3.Connection) -> None:
    """Ancilla のメールの持ち主のアドレス（1 件だけ）。確認コードは sha256 だけ置く。verified_at が空の間は持ち主なし。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mail_owner ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), address TEXT NOT NULL, code_hash TEXT NOT NULL DEFAULT '', "
        "expires_at TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, verified_at TEXT)"
    )


def _v20_mail_inbox(conn: sqlite3.Connection) -> None:
    """Ancilla の受信箱で処理したメール（Message-ID、無ければ uidvalidity:uid）。同じメールで 2 度動かないための記録。"""
    conn.execute("CREATE TABLE IF NOT EXISTS mail_inbox (msg_key TEXT PRIMARY KEY, handled_at TEXT NOT NULL)")


def _v21_board(conn: sqlite3.Connection) -> None:
    """ボード（board.py）: スレッドと投稿、ほかの相手が引き受ける仕事（kind='handoff'）の列。"""
    conn.execute(
        "CREATE TABLE board_threads (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, created_by TEXT NOT NULL, "
        "members TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE board_posts (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id INTEGER NOT NULL, author TEXT NOT NULL, "
        "recipient TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX board_posts_thread ON board_posts (thread_id, id)")
    for col, spec in (
        ("assignee", "TEXT NOT NULL DEFAULT ''"),  # 相手の名前か '*'
        ("claimed_by", "TEXT NOT NULL DEFAULT ''"),
        ("lease_until", "TEXT NOT NULL DEFAULT ''"),
        ("thread_id", "INTEGER NOT NULL DEFAULT 0"),
        ("reply_to", "INTEGER NOT NULL DEFAULT 0"),  # board_posts.id
    ):
        conn.execute(f"ALTER TABLE user_tasks ADD COLUMN {col} {spec}")


def _v22_board_by_user(conn: sqlite3.Connection) -> None:
    """利用者が承認カードで全文を確かめた投稿の印（投稿の続きすぎを数え直す）。"""
    conn.execute("ALTER TABLE board_posts ADD COLUMN by_user INTEGER NOT NULL DEFAULT 0")


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [
    _v2_routines,
    _v3_task_kind,
    _v4_threads,
    _v5_core_events,
    _v6_run_read_external,
    _v7_approval_rules,
    _v8_notification_attention,
    _v9_drafts,
    _v10_drop_skill_evolution,
    _v11_pages,
    _v12_event_routines,
    _v13_routine_steps,
    _v14_channel_threads,
    _v15_morning_brief_prompt,
    _v16_job_result,
    _v17_vault_items,
    _v18_morning_brief_mail,
    _v19_mail_owner,
    _v20_mail_inbox,
    _v21_board,
    _v22_board_by_user,
]
BASELINE = 1


def apply(conn: sqlite3.Connection) -> int:
    """未適用のマイグレーションを順に実行し、最終的な user_version を返す。"""
    latest = BASELINE + len(MIGRATIONS)
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if current > latest:
        raise RuntimeError(
            f"DB のバージョン（{current}）がこの Ancilla の対応する最新（{latest}）より新しいです。"
            "新しい版の Ancilla で作られた DB のため、ダウングレードには対応していません。"
        )
    if current == 0:  # 新規 DB、またはこの仕組みより前の既存 DB。データには触れず印だけ付ける
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("PRAGMA user_version").fetchone()[0] == 0:  # 待つ間に先に適用されていたら、版を巻き戻さない
            conn.execute(f"PRAGMA user_version = {BASELINE}")
        conn.commit()
        current = BASELINE
    for version in range(current + 1, latest + 1):
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")  # 別のプロセス（Discord など）と同時に走らないよう書き込みロックを取る
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] >= version:  # 先に適用された
                conn.rollback()
                current = version
                continue
            MIGRATIONS[version - BASELINE - 1](conn)
            conn.execute(f"PRAGMA user_version = {version}")
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
        current = version
    return current
