# API（/api/v1）

WebUI や Companion のような画面を作る人向けです。Core の HTTP API（既定 `http://127.0.0.1:8765`）を使います。

[認証](#認証) / [会話](#会話) / [受信箱と仕事](#受信箱と仕事) / [承認](#承認) / [記録と通知](#記録と通知) / [記憶とページ](#記憶とページ) / [設定](#設定) / [接続と保管庫](#接続と保管庫) / [HomeLab](#homelab) / [タイマーと声](#タイマーと声) / [ブラウザの引き継ぎ](#ブラウザの引き継ぎ) / [ボード](#ボード) / [エージェント用](#エージェント用) / [SSE](#ssestream) / [画面の配信](#画面の配信)

## 共通の決まり

- パスは `/api/v1` からの続きで書きます。本文と応答は JSON です。
- エラーは `{"error": "..."}` です。

| 状態 | 意味 |
|---|---|
| 400 | 本文や引数が不正 |
| 401 / 403 | トークンが無い・失効 / 権限が足りない |
| 404 | 無い |
| 409 | 今はできない（会話中、もう終わっている、など） |
| 413 | 本文が大きすぎる（上限 64 MiB。音声は 10 MiB） |

- 表の「権限」は、要る role です。**Core のみ**は、Core のマシンから直接来た要求だけを受けます。ループバックでも、`X-Forwarded-For` などの転送の見出しがあれば断ります。

## 認証

```bash
ancilla api token create webui --role read      # 1回だけ表示。同じ名前で作り直すと、前のものは使えなくなる
ancilla api token list
ancilla api token revoke webui
```

`Authorization: Bearer <トークン>` を付けます。ループバックでも要ります。

| role | できること |
|---|---|
| `read` | 見る |
| `operate` | 見る、操作する |
| `agent` | `/agent/` だけ（[エージェント用](#エージェント用)）。ほかの role は `/agent/` に入れない |

長いトークンを打てない端末では、ワンタイムコード（10分、1回だけ）を使えます。`ancilla api code --role operate` か、Core のマシンの WebUI で出します。

| 入口 | 権限 | 内容 |
|---|---|---|
| `POST /login` | なし | `{"code": "XXXX-XXXX"}` → `{"token", "name", "role"}`。違うコードは 401。続けて10回失敗すると、出ているコードを全部無効にして 429 |
| `POST /connections/codes` | operate、Core のみ | `{"role": "read"\|"operate", "name"?}` → `201 {"code", "name", "expires_in", "urls"}`。同じ名前の有効なトークンがあれば 400 |
| `DELETE /connections/tokens/{name}` | operate | トークンを失効させる。今使っているものは 409 |
| `GET /me` | read | `{name, role, approval_mode, homelab, browser}`。`homelab` は `homelab.yaml` があるか、`browser` は Chrome があるか |

LAN の端末から使うには `ANCILLA_LAN=1` です。プライベートなアドレスと Tailscale などの相手だけに答えます。暗号化はしないので、[HTTPS](https.md) をすすめます。

`/api/v1` の無い `/chat` `/cancel` `/threads` `/approvals/…` もあります。CLI とチャットボット用で、operate のトークンか、データのフォルダの `local_api_token` の中身が要ります。`/health` はトークンが要りません。

## 会話

| 入口 | 権限 | 内容 |
|---|---|---|
| `POST /chat` | operate | `{"message", "images"?, "channel"?, "thread_id"?}` → `{"response"}`。会話中は 409。`channel` は `cli` `discord` `slack` `webui`（ほかは `api` になる）。`thread_id` を省くとメイン |
| `POST /chat/cancel` | operate | 会話を止める → `{"ok": true, "cancelled"}`。ルーチンや裏の仕事は止めない |
| `GET /threads` | read | `{"threads": [{id, kind, title, created_at, updated_at}]}`。メイン（`kind: main`）が先頭 |
| `GET /threads/{id}/messages` | read | `{"thread", "messages": [{role, content, ts}]}` |
| `POST /threads` | operate | `{"title"}` → `201` 話題スレッド。`"external": {"channel": "discord"\|"slack", "id"}` を付けると、同じ相手にはいつも同じスレッドを返す（既にあれば `200`） |
| `POST /companion/chat` | operate | `{"message", "session_id"?, "reset_pending"?}` → `{"reply", "emotion", "end_conversation", "session_id"}`。メインスレッドに入る。声での `approve` は効かない |
| `POST /companion/session/end` | operate | 答えを待っている聞き返しを打ち切る |

Discord と Slack のスレッドは、それぞれ1つの話題スレッドになります。DM とチャンネルの発言はメインです。

## 受信箱と仕事

| 入口 | 権限 | 内容 |
|---|---|---|
| `GET /tasks?all=1` | read | `{"jobs", "handoffs", "todos", "agent_tasks"}`。既定は未完了だけ。`all=1` で、作ってから7日以内の終わったものも出す |
| `POST /tasks/{id}/reply` | operate | `{"text": 1〜2000文字}`。`waiting_input` の job に答える。ほかは 409 |
| `POST /tasks/{id}/cancel` | operate | 取りやめる。動いていれば止める。終わっていれば 409 |
| `GET /routines` | read | `[{id, title, prompt, schedule_text, enabled, next_run_at, last_run_at, last_status, owner, draft}]` |
| `POST /routines/{id}/enable` / `disable` | operate | 再開・停止。下書きは 409 |
| `DELETE /routines/{id}` | operate | 消す |
| `GET /drafts` | read | 承認を待つ下書き `{"skills", "routines", "scripts"}` |
| `POST /drafts/{skills\|routines\|scripts}/{名前か id}/approve` / `reject` | operate | 下書きの承認・却下。中身が変わっていれば 409 |

- `jobs` は Ancilla の仕事、`handoffs` はほかのエージェントに頼んだ仕事、`todos` はあなたの ToDo、`agent_tasks` は Ancilla が自分で始めたものです。
- 仕事の項目: `id` `content` `status` `progress` `owner` `source` `artifacts` `scheduled_at` `created_at` `completed` `last_run_id`。`jobs` には `thread_id`（ボードのスレッド。無ければ 0）、`handoffs` には `assignee` `claimed_by` `thread_id` `result` も付きます。
- `status` は `pending` `in_progress` `waiting_input` `completed` `failed` `cancelled` です。
- 承認はスクリプトや skill の中身に結び付きます。あとで変わると、もう一度承認が要ります。却下すると、skill は `.trash/` に移し、下書きのルーチンは消し、スクリプトのルーチンは止めます。

## 承認

| 入口 | 権限 | 内容 |
|---|---|---|
| `GET /approvals` | read | `[{run_id, tool, args, description, created_at, expires_at, source, effect, remember_options}]` |
| `POST /approvals/{run_id}/approve` / `reject` | operate | `{"remember"?: "task"\|"always", "hours"?}` → `{"message"}` |
| `GET /approval-rules` | read | `{"rules": [{id, target, verdict, note, created_by, created_at}], "permits": [{id, target, scope, expires_at, created_at}]}` |
| `POST /approval-rules` | operate | `{"target", "verdict": "allow"\|"ask"\|"deny", "note"?}` → `201` |
| `DELETE /approval-rules/{id}`、`/approval-permits/{id}` | operate | 消す |

- 承認すると、その場でツールを実行してから返ります（HomeLab の再起動は最大約60秒）。期限切れや拒否も 200 で、`message` に理由が入ります。同時に承認しても、実行は1回です。
- `remember` は、カードの `remember_options` にあるものだけ使えます。`task` はその会話か仕事の間（`hours` に 1〜168 の時間が要ります）、`always` はこれからずっと許可します。ほかの値は、承認もせずに 400 です。
- 引数や相手を見て決めるツール（`homelab_run_action` `agent_mail_send` `board_post` `browser_click` `browser_type` `browser_fill_secret`）は `remember` を使えません。ブラウザの承認は、それ自体が2時間までの許可になり、`permits` に出ます。
- `target` はツール名か `effect:<種類>` です。ツール名が優先で、重なれば厳しいほう（deny、ask、allow の順）が勝ちます。
- allow は、外のものを読んだ会話と、Ancilla が自分で始めた実行には効きません。ホストでの実行を allow で通せるのは、会話だけです。

## 記録と通知

| 入口 | 権限 | 内容 |
|---|---|---|
| `GET /activity?kind=&limit=` | read | したことの記録。`[{at, kind, source, name, summary, status}]`、新しい順。`kind` は `tool` `approval` `change` `homelab`。`limit` は既定 100、最大 500 |
| `GET /notifications?since_id=&limit=` | read | 通知の履歴。`since_id` を付けると、それより後を古い順で返す |
| `POST /notifications/{id}/feedback` | operate | `{"value": "less"\|"more"}`。`less` は、同じ種類の通知を90日間、朝のまとめに回す。`more` で戻す |

通知の `delivery` は、`now`（すぐ届ける）、`digest`（朝のまとめ）、`silent`（知らせない）です。`reason` に理由が入ります。

## 記憶とページ

| 入口 | 権限 | 内容 |
|---|---|---|
| `GET /memories?q=&kind=` | read | 覚えていること。新しい順。`kind` は `profile` `fact` `goal` `note` |
| `PATCH /memories/{id}` | operate | `{"content": 1〜2000文字, "subject"?}`。新しい行に置き換えて返す |
| `DELETE /memories/{id}` | operate | 忘れる。同じ事実の古い版も忘れる |
| `PUT /profile/name` | operate | `{"name": 1〜40文字}`。あなたの呼び名 |
| `GET /pages`、`/pages/{slug}` | read | Ancilla が書いたページ。1件のほうには `content` が付く |
| `DELETE /pages/{slug}` | operate | 消す（ファイルは `.trash/` へ） |

ページの `format` が `html` のときは、必ず `sandbox` 付きの iframe に入れてください。

## 設定

| 入口 | 権限 | 内容 |
|---|---|---|
| `GET /settings` | operate | `[{name, group, type, default, help, secret, live, locked, core_only, source, set, value, restart_required}]`。秘密の設定は `value` を返さない |
| `PATCH /settings` | operate | `{"values": {"NAME": "文字列" \| null}}`（null で既定に戻す）→ `{"changed", "applied", "restart_required"}` |
| `GET /features` | read | 機能の設定状況 `[{id, label, ok, detail, next, optional}]`。`next` は直すためのコマンド |
| `GET /onboarding` | operate | はじめの案内用 `{"llm", "name", "approval_mode", "channels"}` |
| `POST /llm/test` | operate | LLM につながるか試す → `{"ok", "error"?, "loops_started"?}` |

- `PATCH /settings` は `.env` を書き換えます。1つでも不正なら、何も変えません。
- `locked` の設定は 403、環境変数で決まっている設定は 409 です。`core_only`（接続先の URL など）は Core のマシンからだけ変えられます。Docker では、`docker compose exec ancilla ancilla setup set` を使います。
- `applied` はすぐ効いたもの、`restart_required` は起動し直すと効くものです。

## 接続と保管庫

| 入口 | 権限 | 内容 |
|---|---|---|
| `GET /connections` | read | `{"mcp", "nodes", "tokens"}`。`tokens` は operate のときだけ |
| `POST /connections/mcp` | operate | コネクタ（MCP サーバー）を足す。下を参照 |
| `POST /connections/mcp/{name}/enable` / `disable` | operate | 使う・止める |
| `DELETE /connections/mcp/{name}` | operate | 消す |
| `POST /connections/nodes/{host_id}/revoke` | operate | Node を失効させて切る |
| `GET /vault` | operate | `[{name, purpose, destinations, created_at, used_at}]`。値は返さない |
| `POST /vault` | operate、Core のみ | `{"name", "value", "purpose", "destinations": [...]}`。同じ名前は上書き（[保管庫](vault.md)） |
| `DELETE /vault/{name}` | operate | 消す |
| `GET /mail/owner` | read | `{address, verified}`（[メール](mail.md)） |
| `POST /mail/owner`、`/mail/owner/confirm` | operate、Core のみ | `{"address"}` で確認コードを送り、`{"code"}` で確定する |

コネクタを足す本文:

```json
{"name": "github", "transport": "http", "url": "https://…", "access": "read",
 "headers": {"Authorization": "…"}, "plain": {"X-Log": "info"}}
```

- `transport` が `stdio` なら `command` と `args` と `env`、`http` なら `url` と `headers` を書きます。
- `env` と `headers` の値は保管庫に入ります。秘密でない値は `plain` に書きます。
- `access` が `read` なら、サーバーが「読むだけ」（`readOnlyHint`）と申告した道具だけを使います。申告の無いサーバーでは、道具が1つも出ません。申告が本当かは確かめられません。
- `stdio`、`env`、`headers`、`plain` を含むものは、Core のマシンからだけ足せます（ほかは 400）。
- 応答は `{"ok", "name", "access", "tools", "restart_required", "error"?}` です。起動に失敗しても設定は残り、`error` に理由が入ります。

## HomeLab

どれも read です。`homelab.yaml` が無いか壊れていると、`/summary` `/hosts` `/services` は 503 です。

| 入口 | 内容 |
|---|---|
| `GET /summary` | 状態ごとの件数と、未解決の Incident の件数 |
| `GET /hosts`、`/hosts/{id}` | マシン。1件のほうには `services` が付く |
| `GET /services`、`/services/{id}` | サービス。1件のほうには `impact: {dependencies, dependents}` が付く |
| `GET /nodes` | Node の接続 |
| `GET /incidents?all=1`、`/incidents/{id}` | 障害。既定は未解決だけ |
| `GET /events?subject=&since=&limit=` | 状態の変化。`since` は `24h` `30m` `7d` か ISO の時刻 |

## タイマーと声

| 入口 | 権限 | 内容 |
|---|---|---|
| `GET /timers?all=1`、`/timers/{id}` | read | タイマーと `server_now`。`all=1` で終わったものも出す |
| `POST /timers` | operate | `{"duration_sec", "label"?}` → `201` |
| `PATCH /timers/{id}` | operate | `{"action": "stop"}` で音を止める。`{"duration_sec"?, "add_sec"?, "label"?}` で変える |
| `DELETE /timers/{id}` | operate | 取り消す |
| `POST /voice/stt?prompt=` | operate | 本文は音声（`Content-Type: audio/webm` など）→ `{"text"}` |
| `POST /voice/tts` | operate | `{"text"}` → `audio/wav` |

音声のサーバーが未設定なら 503、サーバー側の失敗は 502 です。

- **STT**: `STT_BASE_URL`（OpenAI 互換）、`STT_MODEL`、`STT_API_KEY`、`STT_LANGUAGE`（既定 `ja`。`auto` で指定しない）
- **TTS**: `TTS_BASE_URL` と `TTS_PROVIDER`

| `TTS_PROVIDER` | 使う設定 |
|---|---|
| `coeiroink`（既定） | `TTS_SPEAKER_UUID` `TTS_STYLE_ID` |
| `irodori` | `TTS_IRODORI_VOICE_CAPTION` `TTS_IRODORI_STYLE_CAPTION` `TTS_IRODORI_SEED` |
| `openai`（互換のサーバー） | `TTS_MODEL` `TTS_VOICE` `TTS_API_KEY` |

## ブラウザの引き継ぎ

Ancilla のブラウザを、利用者が見て操作します。権限は operate、Chrome が無ければ 404 です。

**`GET /browser`** は今の画面を返します。引き継いだ `id` を `X-Browser-Holder` ヘッダーで送ります。

- 使用中か、応答が無いとき: `{"busy": true}`
- 閉じているか、ほかの画面が引き継いでいるとき: `{"running", "held", "mine"}`
- ほか: 加えて `url` `title` `width` `height` `image`（JPEG の base64）。引き継いだ本人には `dialogs`（自動で閉じた確認の文）も返します。`width` と `height` は CSS のピクセルで、画像の大きさとは違うことがあります。

**`POST /browser`** は `{"action", "id", …}` を受けます。`take` のほかは `id` が要り、違えば 409 です。

| action | 追加の項目 |
|---|---|
| `take` | 引き継ぐ → `{"ok": true, "id"}`。前の人は外れる |
| `release` | AI に返す |
| `open` | `url` |
| `back` `reload` | |
| `mouse` | `path`: `[[x, y], …]` 1〜200点。1点ならクリック、2点以上ならドラッグ |
| `wheel` | `x` `y` `dx` `dy` |
| `text` | `text`: 1〜4000文字 |
| `key` | `key`: `Enter` `Tab` `Backspace` `Delete` `Escape` `Home` `End` `PageUp` `PageDown` と `ArrowUp` などの矢印。`Tab` は `shift: true` も使える |

引き継いでいる間、AI の `browser_*` は全部断ります。10分使わないと閉じ、引き継ぎも終わります。監査ログには座標もキーも文字も残しません。

## ボード

WebUI の「ボード」用です（使い方は [board.md](board.md)）。利用者は全部のスレッドと仕事を見られます。

| 入口 | 権限 | 内容 |
|---|---|---|
| `GET /board` | read | `{"threads": [{id, title, created_by, last_id, updated_at, members}], "tasks", "agents"}`。`members` の `*` は全員 |
| `GET /board/threads/{id}?after=N` | read | `{"title", "posts", "next", "members", "stopped", "tasks", "agents"}`。`posts` は200件まで。`stopped` は、利用者が書くまで相手が書けない状態 |
| `POST /board/threads` | operate | `{"text": 1〜4000文字, "to"?, "thread"?, "title"?}` → `201 {"id", "thread"}`。`thread` を省くと新しく作り、`to` も省くと全員が読める |
| `POST /board/tasks` | operate | `{"content": 1〜4000文字, "to": "ancilla"\|名前\|"*", "thread"?}` → `201 {"id"}` |

`posts` の `by_user` が 1 の `ancilla` の投稿は、利用者が承認したものです。取りやめは `POST /tasks/{id}/cancel` です。

## エージェント用

agent ロールのトークンで使います。ふつうは、この API を包んだ MCP の道具を使ってください（[board.md](board.md)）。身元は、トークンの名前だけで決まります。

| 入口 | 内容 |
|---|---|
| `GET /agent/jobs`、`/agent/jobs/{id}` | 自分に関わる仕事 `{"jobs": [...]}`。1件のほうは、その項目だけ `{id, content, status, progress, artifacts, created_at, completed, result, from, to, claimed_by, lease_until, thread}` |
| `POST /agent/jobs` | `{"content": 1〜4000文字, "to"?: "ancilla"（既定）\|名前\|"*", "thread"?}` → `201 {"id", "status"}` |
| `POST /agent/jobs/{id}/claim` | 引き受ける。期限は1時間。ほかが持っていれば 409 |
| `POST /agent/jobs/{id}/update` | `{"progress"?, "status"?: "completed"\|"failed", "result"?}`。引き受けた相手だけ。書くと期限が延びる |
| `POST /agent/jobs/{id}/cancel` | 頼んだ相手だけ |
| `GET /agent/threads?after=N` | `{"threads", "agents"}`。`after` より新しい投稿があるものだけ。次は、いちばん大きい `last_id` を渡す |
| `GET /agent/threads/{id}?after=N` | `{"title", "posts": [{id, author, to, text, created_at}], "next"}`。50件まで |
| `POST /agent/threads` | `{"text": 1〜4000文字, "to"?, "thread"?, "title"?}` → `201 {"id", "thread"}` |

- **見えるもの**: 仕事は、自分が頼んだもの、自分か `*` 宛てのもの、引き受けたもの。スレッドは、自分が作ったもの、宛てられたもの、全員に開いたもの。ほかは 404 です。
- **上限**: 終わっていない仕事は20件、投稿は1時間に60件、Ancilla 宛ては1時間に30件（429）。利用者が書かないまま続けられるのは、1スレッド100件（409）です。
- 10分以内に同じ内容を送ると、前の番号を返します。
- `ancilla` 宛ての投稿は仕事にもなり、答えがスレッドに載ります。
- 相手の頼みで動く Ancilla が使えるのは、Web の検索と閲覧、論文の検索、スキル、ワークスペースの `agent/` だけです。会話・記憶・USER.md は渡しません。

## SSE（/stream）

`GET /stream`（read）で、変化を受け取ります。`EventSource` は `Authorization` を付けられないので、`fetch` のストリーミングで読みます。

| event | data | すること |
|---|---|---|
| `homelab_event` | Event（id あり） | |
| `incidents_changed` | `{}` | `/incidents` を取り直す |
| `approvals_changed` | `{}` | `/approvals` を取り直す |
| `timers_changed` | タイマーの一覧 | |
| `timer_fired` | 鳴ったタイマー | |
| `notification` | 通知（id あり） | `delivery` が `now` のものを目立たせる |

つなぎ直したときは、`Last-Event-ID` ヘッダーか `?after=<id>` で `homelab_event` の、`?after_notification=<id>` で `notification` の続きを受け取れます。約15秒ごとに `: heartbeat` が流れます。

## 画面の配信

Core は、作った画面を `/ui/` と `/companion/` で配ります。画面のファイルにトークンは要りません。

| | WebUI | Companion |
|---|---|---|
| 作る | `cd webui && npm ci && npm run build` | `cd companion && npm ci && npm run build` |
| 開発 | `npm run dev` | `npm run dev` |
| トークン | `read`（操作もするなら `operate`） | `operate` |
| 置き場所を変える | `ANCILLA_WEBUI_DIR` | `ANCILLA_COMPANION_DIR` |

Companion のマイクは、HTTPS か `localhost` でだけ使えます（[HTTPS で使う](https.md)）。
