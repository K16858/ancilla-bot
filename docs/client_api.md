# Ancilla クライアント API（/api/v1）

WebUI / Companion 向け。Core の HTTP API（既定 `http://127.0.0.1:8765`）に同居する。

## 認証

```
ancilla api token create webui --role read      # 1 回だけ表示。同名で再実行するとローテーション
ancilla api token revoke webui
ancilla api token list
```

- トークンの代わりにワンタイムコードでサインインできる（長いトークンを打てない端末向け）。`ancilla api code --role read|operate|agent [--name 名前]` か、Core のマシンの WebUI の接続ページで出す（`XXXX-XXXX`、10 分・1 回だけ）。ログイン画面に入れると `POST /api/v1/login` でトークンに換わる。同名の有効なトークンがあるときはコードを出せない（他の端末のトークンを作り直さない）。
- `/api/v1/...` は常に `Authorization: Bearer <token>` が必要（ループバックでも）。
- 401: 無し・不明・失効 / 403: role 不足。`operate` は `read` を含む。`agent` は別枠で、`/api/v1/agent/` だけに使える（ほかはすべて 403。逆に read / operate のトークンは `/api/v1/agent/` に入れない）。
- DB には SHA-256 hash のみ保存。
- 本文は認証の後で読む（トークンが無い要求の本文は読まない）。本文の上限は 64 MiB（画像つきのチャットが入る大きさ。STT の音声は 10 MiB）で、超えると 413。
- 従来のエンドポイント（`/chat` `/cancel` `/threads` `/approvals/...` `/notifications/<id>/feedback`）も、ループバックからでも常にトークンが必要（無ければ 401、`read` だと 403）。`operate` の API トークンか、Core がデータ置き場（`ancilla.db` と同じ場所）に作る `local_api_token` の中身（CLI とチャットボットが使う。初回起動で一度だけ作られ、本人だけが読める権限。WebUI のトークン一覧には出ず、失効もできない）を `Authorization: Bearer` に付ける。`/health` と `/ui/` `/companion/` はトークン不要。
  以前の版でトークン無しに `/chat` などを呼ぶスクリプトを書いていた場合は、トークンを付ける必要がある（破壊的変更）。
  転送の見出し（`X-Forwarded-For`・`Forwarded`・`X-Real-IP`・`Via` など）は、コネクタの資格情報のような「Core のマシンだけ」の操作の判定に今も使う。
  そのため API を `ANCILLA_API_BIND_HOST=0.0.0.0` 等で公開しても `ANCILLA_INSECURE_BIND` は不要（MCP HTTP / Node の平文 ws は従来どおり必要）。
- LAN の端末から使うときは `ANCILLA_LAN=1`（Core のマシンからだけ変えられ、再起動で効く）。API だけをすべてのアドレスで待ち受け（`ANCILLA_API_BIND_HOST` に決まったアドレスがあればそれ）、プライベート・リンクローカル・ループバック・CGNAT（`100.64.0.0/10`、Tailscale など）以外の相手は答えずに切る。MCP HTTP と Node の待ち受けは変えない。`ANCILLA_API_BIND_HOST=0.0.0.0` を手で設定した場合は、相手のアドレスを絞らない（今まで通り）。平文の HTTP なので、コードとトークンは LAN を平文で流れる。

## 参照（role: read、JSON）

| Endpoint | 内容 |
| --- | --- |
| `GET /api/v1/summary` | `hosts` / `services` の状態別件数、`open_incidents` の深刻度別件数、`evaluated_at` |
| `GET /api/v1/hosts`, `/hosts/{id}` | 宣言 + `status`（state / flags / evidence[].observed_at）+ `evaluated_at`。詳細は `services` |
| `GET /api/v1/services`, `/services/{id}` | 同上。詳細は `impact: {dependencies, dependents}` |
| `GET /api/v1/nodes` | `host_id` `connected` `last_seen` `os` `version` `hostname`（トークン hash は返さない） |
| `GET /api/v1/incidents?all=1` | 既定は未解決のみ |
| `GET /api/v1/incidents/{INC-000001}` | 詳細（Event・影響・診断） |
| `GET /api/v1/features` | 機能の設定状況（`ancilla doctor` の検査のうち、導入の検査（root・Python・Git・.env）と Core の生存確認を除いたもの）。`[{id, label, ok, detail, next, optional}]`。`next` は直す手順のコマンド、`optional` が true の項目（Discord / Slack）は未設定でも問題ない |
| `GET /api/v1/me` | トークン名と role と承認モード（`{name, role, approval_mode, homelab, browser}`。`browser` は Core のマシンに Chrome / Chromium があるか。`approval_mode` は `careful` / `standard` / `auto`。`homelab` は `homelab.yaml` があるか）。UI が操作ボタンの出し分けと現在のモード表示、HomeLab の項目を出すかに使う |
| `GET /api/v1/approvals` | 承認待ち。`run_id` `tool` `args` `description`（操作・対象・引数・期限）`created_at` `expires_at`（TTL=`ANCILLA_APPROVAL_TTL_HOURS`）`source`（依頼元）`effect`（ツールの影響の種類）`remember_options`（承認時に選べる記憶。`task` = 「この仕事（会話）の間は許可」は external_write かつ標準モードのときだけ、`always` = 「今後このツールは許可」は privileged 以外。引数や相手を見て判定するツール（`homelab_run_action` `agent_mail_send` `browser_click` `browser_type` `browser_fill_secret`）はどちらも選べず空。承認の POST に `{"remember": ...}` で渡す） |
| `GET /api/v1/approval-rules` | 承認の常設ルールとスコープ付き許可（role: read。作成・削除は operate）。`{"rules": [{id, target, verdict, note, created_by, created_at}], "permits": [{id, target, scope, expires_at, created_at}]}`。`target` はツール名（完全一致）か `effect:<effect>`、`verdict` は `allow` / `ask` / `deny`。permits は期限内のものだけ。同梱ルール（`created_by: bundled`）も消せる |
| `GET /api/v1/tasks` | 受信箱用のタスク一覧（role: read）。`{"jobs": [...], "handoffs": [...], "todos": [...], "agent_tasks": [...]}`。`handoffs` はほかの相手が引き受けるボードの仕事で、job / todo の項目に加えて `assignee`（相手の名前か `*`）`claimed_by` `thread_id` `result`（`owner` は `user` か `agent:<名前>`）。既定は未完了だけ。`?all=1` で作成から7日以内の終わったものも含む。job / todo は `id` `content` `status`（`pending` `in_progress` `waiting_input` `completed` `failed` `cancelled`）`progress` `owner` `source` `artifacts` `scheduled_at` `created_at` `completed` `last_run_id`。job には、ボードのスレッドの番号 `thread_id`（無ければ 0）も付く。`agent_tasks` は Ancilla が自分で始めたもの（`source=self`） |
| `GET /api/v1/routines` | ルーチン一覧（role: read）。`id` `title` `prompt` `schedule_text` `enabled` `next_run_at` `last_run_at` `last_status` `owner`（`user` / `agent`）`draft` |
| `GET /api/v1/drafts` | 承認待ちの下書き（role: read）。外部の内容を読んだ Run が書いた skill とルーチンは、利用者が承認するまで使われない。`{"skills": [{name, sha256, created_at, run_id, preview}], "routines": [ルーチン（draft=true）], "scripts": [{id, title, schedule_text, script}]}`。`scripts` は、ホストで動かすスクリプトを含む決まった手順のルーチンのうち、まだ承認されていない（または承認のあとスクリプトが変わった）有効なもの。`script` はホストのスクリプトの全文。skill は今のファイルが下書きの内容と一致するものだけ載る |
| `GET /api/v1/pages` | エージェントが書いたページの一覧（role: read）。更新が新しい順の `[{slug, title, format, path, created_by, run_id, created_at, updated_at}]`。`format` は `markdown` / `html`。本体は workspace の `pages/<slug>.md|html` |
| `GET /api/v1/pages/{slug}` | ページ 1 件。一覧の行に本文 `content` を足したもの。行かファイルが無ければ 404。HTML は利用者の画面では `sandbox` 付きの iframe に入れ、アプリの DOM には入れない |
| `GET /api/v1/activity?kind=&limit=` | 記録（role: read）。Ancilla が実際にしたことの時系列。`kind` は `tool`（`agent_run_steps` のツール呼び出し。`source` は Run の依頼元で `user` `job` `routine` `heartbeat` `idle_reflection` など。`summary` は引数を 200 文字に縮めたもの、`status` は `ok` `failed` `denied` `approval_pending` など保存された値）/ `approval`（承認の待ちと結果。`status`、`summary` は承認者 `resolved_by`）/ `change`（監査ログ。`name` は操作の種類、`summary` は引数の要約）/ `homelab`（`action_log`。`name` は action、`summary` は対象とエラー、`status` は decision）。省略はすべてを混ぜて新しい順。`limit` は既定 100、上限 500（超えたら 500）。各行は `{at, kind, source, name, summary, status}`。不正な `kind` / `limit` は 400 |
| `GET /api/v1/connections` | 接続の一覧（role: read）。`{"mcp": [{name, transport: "stdio"\|"http", disabled, access: "read"\|"write", secret_keys}], "nodes": [list_nodes の列（`host_id` `issued_at` `revoked_at` `last_seen` `os` `version` `hostname` `connected`。トークン hash は返さない）], "tokens": [{name, role, created_at}]}`。`tokens` は operate のトークンで見たときだけ載る（read では キーごと無い）。失効済みのトークンは載らない。トークン本体とハッシュは返さない |
| `GET /api/v1/events?subject=&since=&limit=` | `since` は `24h` / `30m` / `7d` または ISO 時刻 |
| `GET /api/v1/timers`, `/timers/{id}` | 秒精度タイマー一覧（`?all=1` で終了済み含む）と `server_now` |
| `GET /api/v1/notifications?since_id=&limit=` | 通知イベント履歴（`since_id` 指定でそれ以降を昇順取得）。各行に `delivery`（`now` = すぐ届ける / `digest` = 朝のまとめに回す / `silent` = 黙る）と `reason`（その理由の短い文）、`digested_at` `feedback`（`less` / `more` / null）がある。`digest` と `silent` も記録されるので、UI は目立たない場所に出してよい |
| `GET /api/v1/settings` | 設定の一覧（登録順）。role は operate が必要（read は 403）。`name` `group` `type` `default` `help` `secret` `live` `locked` `core_only` `source`（`environment` / `.env` / `default`） `set`（値があるか） `value` `restart_required`。秘密の設定は `value` を返さない（書き込み専用。`set` だけ分かる） |
| `GET /api/v1/threads` | `{"threads": [...]}`。メインが先頭、あとは更新が新しい順。各要素は `id` `kind`（`main` / `topic`） `title` `created_at` `updated_at` |
| `GET /api/v1/threads/{id}/messages` | `{"thread": {...}, "messages": [{role, content, ts}]}`。存在しない ID は 404 |

エラーは `{"error": "..."}`（400 / 404 / 503=Inventory 不正）。

## 操作（role: operate）

`POST /api/v1/chat` — `{"message": "...", "images": [...], "channel": "discord"}` → `{"response": "..."}`（409: 会話中）。`/chat` と同じ処理。`channel`（省略可）は呼び出し元の種別で `cli` / `discord` / `slack` / `webui` のどれか。それ以外・省略は `api` として扱う。`thread_id`（省略可、整数）で会話するスレッドを選ぶ。省略はメインスレッド。整数以外は 400、存在しないスレッドは 404（`{"error": "thread not found"}`）。

`POST /api/v1/threads` — `{"title": "..."}` → `201` 作成した話題スレッドの JSON。題が空なら 400。`{"title": "...", "external": {"channel": "discord"|"slack", "id": "..."}}` を付けると、外部のスレッドに対応する話題スレッドを返す（何度呼んでも同じスレッド。無ければ `title` で作って対応を記録し `201`、既にあれば `200`）。`id` は 200 文字以内の文字列で、`channel` / `id` が不正なら 400。Discord / Slack のボットは、同じ処理をローカルトークンで使える従来パス `POST /threads` で呼ぶ（`/chat` と同じ）。

Discord / Slack の使い分け: Discord のスレッド（`id` はスレッドの ID）と Slack のスレッド（`id` は `<チャンネル ID>:<親の ts>`）は、それぞれ 1 つの話題スレッドになる。DM とチャンネルのトップレベルの発言はメインスレッド。Slack のトップレベルの発言には、スレッドを作らずトップレベルで返す。

`POST /api/v1/chat/cancel` — `{"ok": true, "cancelled": true|false}`。実行中の会話を中断する。止めるのは会話の Run だけで、ハートビート・ルーチン・アイドル・再開した背景の Run は止めない。会話が動いていなければ `cancelled` は `false`（`ok` は常に `true`）。`/cancel` も同じ。

`POST /api/v1/companion/chat` — `{"message": "...", "session_id": "default", "reset_pending": false}` → `{"reply": "...", "emotion": ..., "end_conversation": false, "session_id": "..."}`（409: 会話中）。会話は他のチャネルと同じメインスレッドに入る（`session_id` は受け取るが履歴の分離には使わない。ループに渡すのは直近 12 メッセージ）。音声経由の `approve` 承認コマンドは無効。

`POST /api/v1/companion/session/end` — `{"session_id": "default"}` → `{"ok": true, "ended": ..., "session_id": "..."}`。待機復帰や約 10 秒無言タイムアウト時に未完了の聞き返し状態を打ち切る（メインスレッドを終了扱いにし、次のターンに未完了の聞き返しはキャンセル済みという注意書きが入る。履歴は保持）。

`POST /api/v1/timers` — `{"duration_sec": 180, "label": ""}` → `201` 作成したタイマー JSON。

`PATCH /api/v1/timers/{id}` — `{"action": "stop"}`（鳴動停止）または `{"duration_sec": ..., "add_sec": ..., "label": ...}`。

`PATCH /api/v1/settings` — `{"values": {"NAME": "文字列" | null}}`。`.env` を書き換える（null は行を消して既定へ戻す。空文字も既定扱い）。全項目を検証してから書き、1つでも不正なら何も書かず `400`（`{"error", "name"}`。未登録名・文字列でない値・型に読めない値・`.env` に書くと起動のとき別の値に読まれるもの（改行、`${`、`'` と `#` を両方含むものなど））。`locked` の設定は `403`。`core_only` の設定（鍵や会話を送る先の URL: `LLM_BASE_URL` `OLLAMA_BASE_URL` `TTS_BASE_URL` `STT_BASE_URL` `SEARXNG_URL` `HA_URL` `PROMETHEUS_URL`、とノートのフォルダ `ANCILLA_NOTES_DIR`）は、Core のマシンからの直の要求（ループバックで、転送の見出しが無い）でなければ `403`。ほかの機械の operate トークンで接続先を差し替えて秘密を抜かれないため。Docker ではブラウザの要求がコンテナの外から来るので、`.env` か `docker compose exec` の `ancilla setup set` で変える。実環境の環境変数（systemd・docker など）で決まっている設定は `.env` を書いても効かないので `409`。`live` の設定はすぐ反映され `applied` に入る。それ以外は再起動後に効き `restart_required` に入る（GET の `restart_required` も true）。→ `{"changed": [...], "applied": [...], "restart_required": [...]}`。操作は監査ログに名前だけ残る（値は残さない）。

`GET /api/v1/onboarding`（operate） — はじめにガイド用の現状。`{"llm": {"provider": "ollama"|"openai", "configured": bool}, "name": 文字列|null, "approval_mode": "careful"|"standard"|"auto", "channels": {"discord": bool, "slack": bool}}`。`configured` は接続先とモデル名が設定されているか、`channels` は Bot トークンと操作を許可するユーザー ID が揃っているか。秘密の値は返さない。

`POST /api/v1/llm/test`（operate） — 起動時と同じ LLM の確認（接続先・モデル・短い推論）を今の設定で実行する。→ `{"ok": true, "loops_started": bool}` または `{"ok": false, "error": "短い理由"}`（どちらも 200。`error` に API キーは含めない）。起動時の確認が失敗してハートビート・ルーチン・ジョブ・アイドルのループが止まっていた場合、成功した最初の 1 回だけそれらを始めて `loops_started` が `true` になる（同時に複数回呼んでも始めるのは一度）。

`PUT /api/v1/profile/name`（operate） — `{"name": 1〜40文字（前後の空白は除く）}` → `{"name": "..."}`。プロフィールの記憶（`kind=profile`・`subject=name`）を 1 件に保って置き換え、USER.md を作り直す。不正な本文は 400。監査ログ（`profile`）に残るのは操作だけで、名前は残さない。

`DELETE /api/v1/timers/{id}` — タイマー取消。

`POST /api/v1/voice/stt?prompt=...` — 音声バイナリ（`Content-Type: audio/webm` / `audio/mp4` / `audio/wav` 等）→ `{"text": "..."}`（`STT_BASE_URL` 未設定時は 503。OpenAI 互換の `/v1/audio/transcriptions` を呼ぶ。`STT_MODEL` / `STT_API_KEY` / `STT_LANGUAGE`（既定 `ja`、`auto` で送らない）で調整。上流の失敗は 502 `{"error": "理由"}`。成功して空の文字起こしは 200 の空文字）。

`POST /api/v1/voice/tts` — `{"text": "..."}` → `audio/wav` バイナリ（`TTS_BASE_URL` 未設定時は 503、上流の失敗時は 502 `{"error": "理由"}`）。`TTS_PROVIDER` で上流を選ぶ: `coeiroink`（既定。`TTS_SPEAKER_UUID` / `TTS_STYLE_ID`）、`irodori`（`POST /synthesize`。`TTS_IRODORI_VOICE_CAPTION` / `TTS_IRODORI_STYLE_CAPTION` / `TTS_IRODORI_SEED`、設定したものだけ送る）、`openai`（OpenAI 互換の `POST /v1/audio/speech`。`TTS_MODEL` / `TTS_VOICE` / `TTS_API_KEY`）。

`POST /api/v1/notifications/{id}/feedback`（operate） — `{"value": "less" | "more"}` → 200 `{"ok": true}`。`value` が不正なら 400、存在しない通知 ID は 404。`less` を付けると、同じ種類（`source` と `category` の組）の通知は以後 90 日間まとめ（`digest`）に回る（急ぎ・タイマー・リマインダーを除く）。`more` は、その種類の `less` を取り消す。同じ種類の反応は最新の 1 件だけが有効。監査ログ（`notifications`）に残る。

`DELETE /api/v1/pages/{slug}`（operate） — ページを消す。ファイルは workspace の `.trash/` へ移し、行を削除する。無ければ 404。監査ログ（`pages`）に残る。ページはエージェント（ルーチン含む）が `page_publish` で書く（同じ slug は上書き更新）。

`GET /api/v1/memories`（read） — Ancilla が覚えている有効な記憶を新しい順に `[{id, kind, subject, predicate, content, status, source_type, confidence, importance, expires_at, created_at, updated_at, …}]`。`?q=` は subject / content の部分一致（大文字小文字を区別しない）、`?kind=` は `profile|fact|goal|note`。期限切れ・忘れた記憶は出ない。

`PATCH /api/v1/memories/{id}`（operate） — 記憶を直す。本文 `{"content": 1〜2000文字, "subject"?: 200文字以内}`。新しい行（`status=user`・`source_type=user`）が古い行を `supersedes` で置き換え、古い行（とその祖先）は忘れた扱いになる。200 で新しい行、無い（または既に忘れた）なら 404、不正な本文は 400。監査ログ（`memories`）には `edit id=<id>` だけが残る（記憶の中身は残さない）。

`DELETE /api/v1/memories/{id}`（operate） — 記憶を忘れる。行は `lifecycle=forgotten` になり、以後の会話（USER.md・関連記憶の検索・`search_memory`・`manage_state`・目標の参照）に出なくなる。同じ事実の古い版（`supersedes` の祖先）も一緒に忘れる。200 / 404。監査ログには `forget id=<id>` だけが残る。

`POST /api/v1/tasks/{id}/reply`（operate） — `{"text": "1〜2000文字"}`。`waiting_input` の job だけ（それ以外は 409）。progress の末尾に `
利用者の答え: <text>` を足して `pending` に戻し、job の実行者が続きを拾う。範囲外の text は 400、無い id は 404。

`POST /api/v1/tasks/{id}/cancel`（operate） — 未完了の job / handoff / todo を `cancelled` にする（動いている job の Run も止める）。すでに終わっていれば 409、無い id は 404。

`POST /api/v1/routines/{id}/enable` / `.../disable`、`DELETE /api/v1/routines/{id}`（operate） — ルーチンの再開・停止・削除。下書きのルーチンは有効にできず 409（承認は `/drafts` から）。無い id は 404。

`POST /api/v1/connections/mcp/{name}/disable` / `.../enable`（operate） — `mcp.json`（設定 `ANCILLA_MCP_CONFIG`）のそのサーバーに `"disabled": true` を付ける・外す（原子的に書き直し、ほかのサーバーと項目は変えない。ただし整形は 2 スペース字下げになる）。`disabled` のサーバーは `load_mcp_config` が読み飛ばす。Core が動いている間はその場で読み直す（止める・つなぎ直すのはそのサーバーだけで、ほかは動かしたまま）ので、`restart_required` は `false`。マネージャがまだ起動していないときだけ `true`（再起動で効く）。無い名前は 404。→ `{"ok": true, "name", "disabled", "restart_required"}`

`POST /api/v1/connections/nodes/{host_id}/revoke`（operate） — Node のトークンを失効させる。つながっている接続があれば閉じる（すぐ切れる。取りこぼしても数十秒ごとの再確認で切れる）。再び使うには `ancilla` の Node 発行をやり直す。無い・失効済みの Host は 404。

`POST /api/v1/login`（トークン不要） — `{"code": "XXXX-XXXX"}`（大文字小文字・`-` は問わない）。成功は `200 {"token", "name", "role"}`（新しいトークンを 1 つ作る）。違う・期限切れ・使用済みは `401 {"error"}`。本文は 4 KiB まで（超えたら 413）。連続 10 回失敗すると、出ているコードをすべて無効にして `429`（失敗の数は全体で 1 つ。IP では分けない）。コード自体は監査ログに残さない。

`POST /api/v1/connections/codes`（operate） — `{"role": "read"|"operate", "name"?: str}` → `201 {"code", "name", "expires_in": 600, "urls": [...]}`（`urls` は `ANCILLA_LAN` のとき、この機械の LAN の Companion の URL。ほかは空）。`name` を省くと `device-YYYYMMDD-HHMMSS`。Core のマシンからの直の要求だけ（それ以外は 403。ほかの機械の operate トークンで新しいトークンを作らせないため）。不正な role・name、同名の有効なトークンがあるときは 400。

`DELETE /api/v1/connections/tokens/{name}`（operate） — API トークンを失効させる。リクエストに使っているトークン自身は締め出しになるので 409。無い・失効済みは 404。

`POST /api/v1/connections/mcp`（operate） — コネクタ（MCP サーバー）を足す。`mcp.json` を手で書かなくてよい。本文 `{"name", "transport": "stdio"|"http", "command"?, "args"?, "url"?, "access": "read"|"write", "env"?: {KEY: 値}, "headers"?: {KEY: 値}, "plain"?: {KEY: 値}}`。`name` は `^[a-z0-9][a-z0-9_-]{0,31}$`（`__` は不可）で、既にあれば 409。stdio は `command`（`args` は文字列の配列）、http は `http(s)://` の `url` が要る。`access` を省くと `read`。`mcp.json`（無ければ作る）へ原子的に書き、その場で読み込み直して、使えるようになった道具の名前を返す（起動に失敗したときは設定は残り、`error` に理由が載る）。→ `{"ok": true, "name", "access", "tools": ["<name>__<tool>", ...], "restart_required", "error"?}`。`env`（stdio）と `headers`（http）は資格情報で、値は保管庫に入り（項目 `mcp-<name>-<キー>`、使ってよい先 `mcp:<name>`。同じ名前の項目が既にあれば 409）、`mcp.json` には `vault:<項目>` だけを書く。`plain` は秘密でない設定の値（`LOG_LEVEL` や接続先の URL など）で、stdio なら環境変数、http ならヘッダーとして `mcp.json` にそのまま書く（`env` / `headers` と同じキーは 400）。AI に渡る道具の結果からは保管庫の値を伏せ字にするので、秘密でない値を `env` / `headers` に入れると、結果のふつうの文字列まで伏せ字になる。どれも**Core を動かしているマシン自身（ループバックの 127.0.0.1 / ::1 から、`X-Forwarded-For` なし）からのリクエストだけ**受け付け、それ以外は 400。保存した値はどの API も返さない（`GET /api/v1/connections` は `secret_keys` にキー名だけ載せる）。エージェントのツール `connector_propose` は `env` / `headers` を受け付けない。

stdio のコネクタ（Core のマシンでプログラムを動かす）と `env` / `headers` / `plain` は、Core を動かしているマシン（ループバックで、`X-Forwarded-For`・`Forwarded`・`X-Real-IP`・`Via` などの転送の見出しが無い）からの要求でだけ受け付ける。ほかからは 400。http のコネクタは、資格情報が無ければどこからでも足せる。

`DELETE /api/v1/connections/mcp/{name}`（operate） — コネクタを `mcp.json` から消し、その場で止める。無い名前は 404。→ `{"ok": true, "name", "restart_required"}`

コネクタの `access`: `write`（設定に無いときの既定。従来どおり）は、道具の注釈（`readOnlyHint` が真なら `external_read`、`destructiveHint` が真なら `destructive`、それ以外・注釈なしは `external_write`）と `tool_risks` の上書きに従う。`read` は「読むだけ」で、`readOnlyHint` が真の道具（と、`tool_risks` で `local_read` / `external_read` と明示した道具）だけを `external_read` として出し、それ以外は登録しないので呼ばれても動かない。注釈をつけない MCP サーバーは `read` では道具が出ない。（`readOnlyHint` は MCP サーバーの自己申告で、Ancilla は確かめない。信用できないサーバーは `read` にしても書き込みを防げるとは限らない）

チャットからはツール `connector_propose(name, transport, access, command?, args?, url?)`（effect `privileged`）で足せる。承認カードが出て、承認されたら資格情報なしで追加して読み込み直す（自律実行では拒否）。資格情報が要るときは、Core のマシンの WebUI で入れる。※資格情報は今は `mcp.json` に平文で置く。保管庫（vault）ができたらそちらへ移す。

`GET /api/v1/vault`（operate） — 保管庫の項目の一覧 `[{name, purpose, destinations, created_at, used_at}]`。値は返さない。agent トークンは入れない。

`POST /api/v1/vault`（operate、**Core を動かしているマシン自身からの直の要求だけ**。それ以外は 403） — `{"name", "value", "purpose", "destinations": ["https://example.com" | "imap://host:993" | "mcp:<コネクタ名>", ...]}`。本文は 16 KiB まで、値は 8 KiB まで。同名は上書き。名前・値・送り先が不正、または項目があるのに鍵（`vault.key`）が無い・合わないときは 400。→ `{"ok": true, "name"}`

`DELETE /api/v1/vault/{name}`（operate） — 項目をすぐ消す。無い名前は 404。

保管庫の使用・拒否・追加・削除は監査ログ（`vault`）に残る。値は残さない。詳しくは [vault.md](vault.md)。

接続の操作は監査ログ（`connections`、`<disable|enable|revoke> <mcp|node|token> <名前>`、コネクタの追加・削除は `<add|remove> mcp <名前> access=<read|write>`）に残る。秘密は残さない。

受信箱の操作（reply / cancel / enable / disable / delete）は監査ログ（`inbox`、`<操作> <task|todo|job|routine> <id>`）に残る。

`POST /api/v1/drafts/scripts/{id}/approve` / `.../reject`（operate） — ホストのスクリプトの承認と却下。承認は今のスクリプトの sha256 をルーチンに記録する（スクリプトを変えると再び承認待ち）。却下はルーチンを停止する。承認待ちでなければ 404。監査ログ（`drafts`）に `<approve|reject> script <id>` が残る。

`POST /api/v1/drafts/skills/{name}/approve` / `.../reject`、`POST /api/v1/drafts/routines/{id}/approve` / `.../reject`（operate） — 下書きの承認と却下。skill の承認は今のファイルの sha256 を承認済みとして記録する（承認は内容の hash で持つので、承認後にエージェントが書き換えると、外部を読んだ Run なら再び下書きに戻る）。却下は skill のディレクトリを workspace の `.trash/` へ移し、ルーチンは削除する。承認待ちでなければ 404、下書きのあとファイルが書き換わっていれば 409。承認・却下は利用者だけができ（ツールからは不可）、監査ログ（`drafts`）に残る。CLI は `ancilla drafts` / `ancilla drafts approve|reject skill <name>` / `... routine <id>`。外部を読んでいない Run が書いた skill とルーチンは、これまでどおりすぐ有効になる。

`POST /api/v1/approval-rules`（operate） — `{"target", "verdict", "note"?}` → 201 で行を返す。`target` が登録済みのツール名でも `effect:` + 既知の effect でもない、または `verdict` が不正なら 400。`DELETE /api/v1/approval-rules/{id}` / `DELETE /api/v1/approval-permits/{id}`（operate）は 200 / 404。ルールと許可を変えられるのは利用者だけで、ツール（LLM）からは触れない。作成・削除は監査ログ（`approval_rules`）に残る。deny は常に拒否、ask は毎回カード（自律の Run は拒否）、allow は会話・job などの Run で承認なしになる（heartbeat・アイドル・event の Run と、外のものを読んだ Run では効かない）。ツール名のルールは `effect:` より優先し、同じ段で重なれば厳しい方（deny > ask > allow）が勝つ。

`POST /api/v1/approvals/{run_id}/approve` / `/reject` — `{"message": "..."}`。CLI（`ancilla approve`）・Discord・Slack と同じ `approve_run` / `reject_run` を呼ぶので、期限（TTL）と Policy の再検査も同一。承認は同期実行で、homelab の再起動は Node の応答待ち（最大 約 60 秒）でブロックする（接続ごとのスレッドなので他は塞がれない）。job の Run の承認は、承認したツールだけを実行して返り、続きは背景で job が進める（job が終わっていれば実行しない）。拒否・期限切れ・Policy DENY も 200 でメッセージに入る。承認待ちの確保は DB の `UPDATE ... WHERE status='pending'` で原子的に行うため、同時に承認しても実行は 1 回。承認の body に `{"remember": "always"}` を付けると、そのツールの allow ルールを作る。`{"remember": "task", "hours": N}`（1〜168）は、その Run のスコープ（job の Run なら `task:<id>`、それ以外は `conversation`）で N 時間の許可を作る（標準モードの external_write だけに効く）。承認が成功したときだけ残り、不正な値は承認せずに 400。ホストでの実行（privileged）のツールは `always` にできない（400）。allow ルールでも、ホストでの実行を通すのは会話だけ（仕事・ルーチン・自律では拒否）。承認者は `pending_approvals.resolved_by` と `action_log.approved_by` に `webui:<token名>` / `cli` / `discord` / `slack` で残る。引数や相手を見て判定するツール（上の 5 つ）は `remember` を付けると 400（承認もしない）。`browser_click` / `browser_type` は承認そのものがサイトごとの許可（対象 `browser:<サイトの出どころ>`、範囲 `conversation:<スレッド>` か `task:<id>`、2 時間。[packs.md](packs.md)）を作り、`GET /api/v1/approval-rules` の `permits` に出る（`DELETE /api/v1/approval-permits/{id}` で消せる）。`browser_fill_secret` の許可の対象は `browser-secret:<保管庫の項目名>@<サイトの出どころ>` で、`browser:…` の許可とは別。

## ブラウザの引き継ぎ（role: operate）

エージェントが使う専用ヘッドレスブラウザを、利用者が見て操作する。どちらの応答も `Cache-Control: no-store`。read / agent は 403、Core のマシンに Chrome / Chromium が無ければ 404。

`GET /api/v1/browser` — 今の画面。引き継いだ id は `X-Browser-Holder` ヘッダーで送る（逆プロキシのアクセスログに残らないように、クエリには置かない）。
- `{"busy": true}`: エージェントの操作中か、ページが応答しない（約 3 秒で諦める。ブラウザは閉じない）。
- `{"running", "held", "mine"}`: 閉じているとき（`running: false`）と、ほかの画面が引き継いでいるとき（`held: true, mine: false`）はこれだけ。
- ほかは加えて `url` `title` `width` `height`（ページの CSS ピクセル。スクロールバーを含む。画像の画素数とは違うことがある）`image`（base64 の JPEG）。持ち主には `dialogs`（前の画像の後に自動で閉じたダイアログの文。返したら消える）。
- 持ち主でない要求は、ブラウザの状態（タブ・番号・閉じるまでの時間）を変えない。

`POST /api/v1/browser` — 本文は 32 KiB まで。`{"action": ..., "id": ...}`。`take` 以外は、引き継いだ `id` が要る（違えば 409）。

| action | 追加の項目 |
|---|---|
| `take` | なし。閉じていれば起動し、`{"ok": true, "id"}` を返す。前の持ち主は置き換わる |
| `release` | なし。エージェントに返す。エージェントはページを読み直すまで操作できない |
| `open` | `url`（http / https。`browser_open` と同じく内側のアドレスは開けない） |
| `back` `reload` | なし |
| `mouse` | `path`: `[[x, y], ...]` 1〜200 点。最初で押し、順に動かして最後で離す（1 点はクリック） |
| `wheel` | `x` `y` `dx` `dy` |
| `text` | `text`: 1〜4000 文字 |
| `key` | `key`: `Enter` `Tab` `Backspace` `Delete` `Escape` `ArrowUp` `ArrowDown` `ArrowLeft` `ArrowRight` `Home` `End` `PageUp` `PageDown`。`Tab` だけ `shift: true` |

不正な指定は 400、id が違う・閉じている・応答が無い・選択欄や日付の一覧が開いたままの `mouse` は 409、起動できなければ 503。監査ログ（`browser`）に残るのは `take` `release` `open <出どころ>` だけで、座標・キー・打った文字は残さない。

持ち主がいる間、`browser_*` のツールは何もせずに断る（承認済みの操作も）。10 分使われないとブラウザが閉じ、引き継ぎも終わる。

## ボード（利用者向け）

WebUI の「ボード」が使う。見るのは role: read、書くのは operate。agent トークンは 403。書き手は常に `user`（トークンの名前は使わない）で、利用者は全部のスレッドと仕事が見える。予約した名前の確認はしない。

| エンドポイント | 内容 |
|---|---|
| `GET /api/v1/board` | `{"threads": [{id, title, created_by, last_id, updated_at, members}], "tasks": [...], "agents": [宛先にできるエージェント]}`。`members` の `*` は全員。`tasks` はほかの相手に頼んだ仕事と、ほかの相手から頼まれた仕事（未完了と、作成から7日以内の終わったもの。項目は下の agent の `jobs` と同じ） |
| `GET /api/v1/board/threads/{id}?after=N` | `{"title", "posts", "next", "members", "stopped", "tasks", "agents"}`。`posts` は一度に 200 件まで。`{id, author, to, text, created_at, by_user}` で、`by_user` が 1 の `ancilla` の投稿は利用者が承認したもの。`stopped` は利用者が書くまでほかの相手が書けない状態。`tasks` はこのスレッドの全部の仕事。無いスレッドは 404 |
| `POST /api/v1/board/threads` | `{"text": 1〜4000文字, "to"?, "thread"?: 0 なら新規, "title"?: 100文字まで}` → `201 {"id", "thread"}`。利用者の書き込みは、100 件で止まったスレッドを再開する。新しいスレッドで `to` を省くと、すべてのエージェントが読める |
| `POST /api/v1/board/tasks` | `{"content": 1〜4000文字, "to": "ancilla"\|エージェント名\|"*", "thread"?}` → `201 {"id"}` |

取りやめは `POST /api/v1/tasks/{id}/cancel`。投稿に答える `ancilla` の job は、終わって答えがそのままスレッドに載ったものと、取りやめたものを `tasks` に出さない。10 分以内の同じ内容は、前の番号を返す。型の違う値は 400。

## 外のエージェント（role: agent、JSON）

別のエージェントが使うボードの入口。外から来る相手には、この API ではなく MCP を出す（[board.md](board.md#外の相手をつなぐ)）。Ancilla に仕事を頼む、エージェント同士で仕事を渡し合う、スレッドで話す。`ancilla api token create claude-code --role agent` で発行する。身元はトークンの名前だけで決まる（引数の名前は信じない）。MCP の道具（`job_create` など）はこの API の薄いクライアント。相手には何も送らないので、次に見に来たときに分かる。

**Breaking change:** `GET/POST /api/v1/agent/thread`（自分専用のスレッドで Ancilla の返事を待つ）は無くなった。`thread_post` は返事を待たない。`thread_read` はスレッドの番号を取る。

**見える範囲**: 仕事は、自分が頼んだもの、自分か `*` 宛てのもの、自分が引き受けたもの。スレッドは、自分が作ったものと宛先になったもの。宛先を指定せずに作ったスレッドと `*` 宛てがあるスレッドは、全員（あとから発行したトークンも）。見えないものは、無いのと同じで 404。利用者と Ancilla は全部見える。

| エンドポイント | 内容 |
|---|---|
| `POST /api/v1/agent/jobs` | `{"content": 1〜4000文字, "to"?: "ancilla"（既定）\|エージェント名\|"*", "thread"?: スレッドの番号}` → `201 {"id", "status"}`。`*` は最初に引き受けた相手がする |
| `GET /api/v1/agent/jobs` | `{"jobs": [...]}`（新しい順）。未完了と、作成から7日以内の終わったもの。項目は `id, content, status, progress, artifacts, created_at, completed, result, from, to, claimed_by, lease_until, thread` |
| `GET /api/v1/agent/jobs/{id}` | 1 件（同じ項目） |
| `POST /api/v1/agent/jobs/{id}/claim` | 自分か `*` 宛ての仕事を引き受ける（仕事をする前に呼ぶ）。期限は1時間。ほかが持っていれば 409 |
| `POST /api/v1/agent/jobs/{id}/update` | `{"progress"?, "status"?: "completed"\|"failed", "result"?}`。引き受けた相手だけ。進捗を書くと期限が延びる |
| `POST /api/v1/agent/jobs/{id}/cancel` | 頼んだ相手だけ（ほかは 409）。Ancilla の動いている仕事は Run も止める。終わっていれば 409 |
| `GET /api/v1/agent/threads?after=N` | `{"threads": [{id, title, created_by, last_id, updated_at}], "agents": [宛先にできるほかのエージェント]}`。`after` より新しい投稿があるものだけ。次は、見た中で一番大きい `last_id` を渡す |
| `GET /api/v1/agent/threads/{id}?after=N` | `{"title", "posts": [{id, author, to, text, created_at}], "next"}`。一度に 50 件まで。`next` を次の `after` に渡す |
| `POST /api/v1/agent/threads` | `{"text": 1〜4000文字, "to"?, "thread"?: 0 なら新規, "title"?: 100文字まで}` → `201 {"id", "thread"}`。既にあるスレッドにほかのエージェントを足せるのは、作った相手と利用者だけ（409）。新しいスレッドで `to` を省くと全員が読め、指定するとその相手だけ。`ancilla` 宛ては仕事にもなる（Ancilla が答えをスレッドに投稿する。仕事の `result` にも残る） |

上限: 終わっていない仕事は 20 件（429）、Ancilla 宛て（仕事と投稿）は1時間に 30 件、投稿は1時間に 60 件（429）。利用者が最後に書いてから、1スレッドに書けるのは 100 件（409）。10 分以内の同じ呼び出しは、前の番号を返す。型の違う値（`null` も）は 400。予約した名前（`ancilla` `user` `agent` `mail` `board` `*`）の古いトークンは 403 になるので、別の名前で作り直す。

外のエージェントの依頼で動く Run（Ancilla の job）は、別の主体として扱う。会話の履歴（メイン）・USER.md・記憶の想起は渡さず、使えるツールは決まったものだけ（`finish` `task_update` `load_skill` `get_time` `tool_schema`、ワークスペースのファイル、`web_search` `fetch_page` `search_arxiv`）。記憶・メモ・予定・家電・通知・ルーチン・コネクタ（`<server>__<tool>`）・ホストでの実行など、ほかの道具はすべて断る（後から足した道具も）。外のものを読んだ Run として始まり、ホストでの実行・外への書き込み・送信は自律の Run と同じく拒否される。ワークスペースのファイルは、`agent/` の中だけ読み書きできる（どの相手の依頼でも同じフォルダ）。承認は agent のトークンでは操作できない。job の完了は、利用者には通常の job と同じ通知で届く。

## SSE: `GET /api/v1/stream`（role: read）

`fetch` のストリーミングで読む（`EventSource` は Authorization ヘッダーを付けられない）。

- `event: homelab_event` / `id: <events.id>` / `data: <Event JSON>`：新しい Event ごと。
- `event: incidents_changed` / `data: {}`（id なし）：Incident 表が変わった（作成・確認・解決・診断。CLI からの操作も検出）。受け取ったら `/incidents` を取り直す。
- `event: approvals_changed` / `data: {}`（id なし）：承認待ちの増減・状態変化。`/approvals` を取り直す。
- `event: timers_changed` / `data: <TimersPayload>`：タイマーの作成・更新・満了・停止・取消。
- `event: timer_fired` / `data: <TimerItem>`：タイマーが満了して `firing` になった瞬間。
- `event: notification` / `id: <notification_events.id>` / `data: <Notification JSON>`：`append_notification` で記録された通知（Discord / Slack の配送キューには干渉しない）。すべての通知が流れ、`delivery`（`now` / `digest` / `silent`）と `reason` を持つ。Discord / Slack が即時に送るのは `now` だけで、WebUI は `digest` と `silent` を目立たせずに出せる。
- `: heartbeat` コメントを約 15 秒ごと。
- 追い付き：`Last-Event-ID` ヘッダー（または `?after=<id>`）で `homelab_event`、`?after_notification=<id>` で `notification` の再接続後追い付きができる。無指定なら接続後の新規のみ。
- タイマー・通知変更時は `threading.Condition` で即時 wakeup しつつ、DB の変更は約 2 秒ごとにポーリングする。接続ごとにスレッドを使うため他のリクエストは塞がれない。

## WebUI（`/ui`）

WebUI（React + Vite、`webui/`）を Core が `/ui/` で静的配信する（`/` は `/ui/` へ 302）。静的ファイルはトークン不要で、データは `/api/v1` がトークンで守る。

```
cd webui && npm ci && npm run build        # webui/dist に出力
ancilla api token create webui --role read # ブラウザのログイン画面に貼る
```

- 配信元は `ANCILLA_WEBUI_DIR`（既定 `<ANCILLA_ROOT>/webui/dist`）。未ビルドなら `/ui/` は 404 でビルド手順を返す。
- トークンは localStorage に保存。「ログアウト」で消える。401 でもログイン画面に戻る。
- 開発: `cd webui && npm run dev`（Vite、`/api` は `http://127.0.0.1:8765` へプロキシ）。
- 画面: 機能（最初のページ。`ancilla doctor` と同じ検査）/ HomeLab（概要）/ Host / Service / Incident / Node / 承認 / 設定（`/settings` の一覧から生成。operate が必要）。HomeLab を設定していなくても、ログインと機能のページは使える。

## Companion（`/companion`）

Companion（React + Vite + PWA、`companion/`）を Core が `/companion/` で静的配信する（`/companion` は `/companion/` へ 302）。静的ファイルはトークン不要で、API 通信は Bearer トークンで保護される。

```
cd companion && npm ci && npm run build          # companion/dist に出力
ancilla api token create companion --role operate # 音声会話・タイマー停止用に operate を発行
```

- 配信元は `ANCILLA_COMPANION_DIR`（既定 `<ANCILLA_ROOT>/companion/dist`）。未ビルドなら `/companion/` は 404 でビルド手順を返す。
- 開発: `cd companion && npm run dev`（Vite、`/api` は `http://127.0.0.1:8765` へプロキシ）。
- 主な画面・機能: 起動時ワンタップ音声アンロック、待機時計画面、タップ起動の連続音声対話（両字幕・無言約 10 秒自動復帰・無音時はテキスト入力フォールバック）、秒精度タイマー（クライアント時刻ズレ補正・満了アラーム・停止同期）、おやすみモード／夜間スケジュール抑制（タイマー以外はサイレント蓄積）。声で頼んだ仕事（`task_create` の job）が終わる・失敗する・確認待ちになると、待機中なら短い要約を声で報告し、会話中は終わるのを待ってから順に報告する（おやすみモード中は通知のみ）。
- タブレット実機（iPad / Android）でマイク入力（`getUserMedia`）を使うには `https://`（リバースプロキシや Tailscale Serve 等での HTTPS 終端）または `localhost` 接続が必要。PWA（ホーム画面へ追加）での全画面表示に対応している。
