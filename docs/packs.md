# Pack（機能のまとまり）

HomeLab のような「ひとまとまりの機能」を、汎用層（API・CLI・ポリシー・daemon）に手を入れずに足すための仕組み。
機能は `Pack`（`ancilla_bot/packs/__init__.py`）を1つ宣言し、`BUILTIN_PACKS` にモジュールパスを足すだけで登録される。
汎用層が機能の名前を出してよいのは `BUILTIN_PACKS` だけ（`grep -rn "ancilla_bot.homelab" ancilla_bot --include=*.py` が、`homelab/` と `node/` 以外では `BUILTIN_PACKS` の1行だけになる）。

2つ目は notes（`ancilla_bot/notes/pack.py`。`register_tools` と `tool_available` だけ使う最小の例）。
3つ目は calendar（`ancilla_bot/calendar/pack.py`。ICS の共有 URL から予定を読む `calendar_events`。`ANCILLA_CALENDAR_URLS` が空なら隠れる）。

メールは mail（`ancilla_bot/mail/pack.py`。IMAP の受信箱を読む `mail_list` / `mail_read` と、下書きを置く `mail_draft`。Ancilla 自身のアドレスの `agent_mail_list` / `agent_mail_read` / `agent_mail_send`（`agent_mail_send` は Pack の `policy_hook` が宛先を見て判定する）。`ANCILLA_MAIL_HOST`・`ANCILLA_MAIL_USER`・保管庫の `mail-imap` がそろうまで隠れる）。

4つ目は homeassistant（`ancilla_bot/homeassistant/pack.py`。`ha_states` / `ha_call_service` と、WebSocket の `state_changed` をイベント `homeassistant.state_changed` にする `start_services`。`HA_URL` と `HA_TOKEN` が空なら隠れる）。

ブラウザは browser（`ancilla_bot/browser/pack.py`。専用のヘッドレス Chromium でページを開いて読む `browser_open` / `browser_read` と、押す・打つ `browser_click` / `browser_type`、保管庫の値をパスワードの欄に入れる `browser_fill_secret`（使う先が http(s) の項目があるときだけ）。Chrome / Chromium / Edge が見つからなければ隠れる）。

`browser_click` / `browser_type` は Pack の `policy_hook`（`browser/guard.py`）が、今のページの相手を見て判定する。

- 外のものを読んだ Run でも、サイトごとに 1 回の承認で、その会話（その仕事）の間だけ最長 2 時間続けられる。別のサイト・別の会話・別の仕事では、また承認を求める。サイトは要素があるフレームの出どころ。
- 買い物・支払い・金融・SNS らしいサイト（ホスト名で判断。`ANCILLA_BROWSER_ASK_SITES` で足せる）と、慎重モードでは毎回承認を求める。`effect:external_write` の ask ルールも毎回、deny は拒否。allow は効かない。
- 仕事（job）以外の自律の実行では使えない。
- 購入・注文・支払い・送金の確定と、パスワードの変更・アカウントの削除などのボタンは、どのモードでも承認があっても押さない。名前の照合による見落とし止めで、**保証ではない**（アイコン・画像・変わった言い回しのボタン、フォームを使わず Enter をページの JS が受ける欄は通る）。
- `browser_type` は、パスワード・確認コード・カードの欄には入力しない。パスワードの欄には `browser_fill_secret` が保管庫の値を入れる（AI は値を見ない。項目とサイトの組ごとに別の承認。[vault.md](vault.md)）。
- 承認した後でページが変わっていれば操作せず、開き直すように返す。
- 利用者は WebUI の「ブラウザ」で、同じブラウザを静止画で見て引き継げる（`browser/control.py`。[client_api.md](client_api.md)）。ワンタイムコード・CAPTCHA・最後の支払いボタンのように本人にしかできない操作に使う。引き継いでいる間、ツールは断る。返すまでにページがダイアログで出した文は、エージェントに渡さない。上の確定ボタンや欄の制限はエージェントだけで、利用者は何でも押せる。選択欄や日付の一覧はクリックできないので、↑↓ と Enter で選ぶ。
- クリックは座標ではなく要素そのものに送るので、本物の操作かを調べる（`isTrusted`）サイトは反応しないことがある。

ボードは board（`ancilla_bot/board_pack.py`。`board_read` / `board_post`。`board_post` は Pack の `policy_hook` が毎回カードにし、自律の実行では拒否する。agent ロールのトークンが無いと隠れる）。

最初の Pack は HomeLab（`ancilla_bot/homelab/pack.py` の `PACK`）。Node エージェント（`ancilla_bot/node/`）は HomeLab の一部なので、`ancilla_bot.homelab` を直接使ってよい。

## フック

全部省略できる。使うものだけ埋める。

| フック | 役割 | 呼ぶ側 |
|---|---|---|
| `register_tools()` | `ToolSpec` を `register()` する | `tools/defs/__init__.py` |
| `tool_available(name)` | 今使えるか。`None` は自分のツールではない | `runtime/capability.py` |
| `args_tools` / `policy_hook(name, args, autonomous)` | 引数を見て判定するツール名の集合と、その判定 `(verdict, message)`。集合のツールには effect ルールを効かせず、名前の deny / ask ルールだけ効く | `runtime/policy.py`, `runtime/approval.py` |
| `approval_card(name, args)` | `args_tools` が承認待ちになるとき、判定した内容（dict）を返す。Core が引数の `_card` に保存し（モデルの `_card` は使わない）、承認の後の実行中だけ `run_context.approved_card` で渡す。`None` はカード無し | `core/agent_loop.py` |
| `approval_detail(name, args, created)` | 承認カード・承認依頼文の説明。`None` は自分のツールではない | `runtime/approval.py` |
| `api_get(parts, query)` | `/api/v1` の GET。`(status, body)` か、`None`（自分の経路ではない） | `api/v1.py` |
| `stream_open(after)` | SSE の源。開始位置の文字列から、「新着の SSE チャンクを返す関数」を作る。位置が不正なら `ValueError` | `api/server.py` |
| `connections()` / `revoke_connection(kind, id)` | `/api/v1/connections` に足す一覧（例 `{"nodes": [...]}`）と、その失効 | `api/connections_api.py` |
| `bind_hosts()` | 待ち受けホストのループバック外ガードの対象 | `core/daemon.py` |
| `start_services(runtime, stop)` | 常駐スレッドの起動（起動したスレッドを返す）とイベントの購読 | `core/daemon.py` |
| `routine_events` | ルーチンが引き金にできるイベント `{kind: 説明}`。`core.events.routine_events()` が汎用の `timer.fired` と設定済みの Pack の分を合わせる | `autonomy/schedule.py`, `tools/defs/time_timer_routine.py` |
| `events_available()` | `routine_events` を今出してよいか（HomeLab は homelab.yaml がある、Home Assistant は接続設定と `HA_EVENT_ENTITIES` がある）。省略するといつでも。保存済みのルーチンの読み込みは影響を受けない（鳴らないだけ） | `core/events.py` |
| `cli_command` / `cli(subparsers)` / `run_cli(args)` | サブコマンドの追加と実行 | `cli/main.py` |

## 足すとき

1. `ancilla_bot/<feature>/pack.py` に `PACK = Pack(name=..., ...)` を置く。重い import は各フックの中で遅らせる。
2. `BUILTIN_PACKS` にモジュールパスを足す。
3. 既存の挙動（API のルートと応答、SSE のイベント名、CLI の出力、ツール名とスキーマ、ポリシーの判定）は変えない。

## 今は Pack にしていないもの

- 同梱スキル（`skills/homelab-*`）は `skills/` に置いたまま。パッケージ同梱の経路を変えるリスクがあるので、`skills_dir` フックは必要になるまで作らない。
- `cli/commands/install.py` の `UNIT_RE`（systemd ユニット名の正規表現）は、汎用層から機能を import しないために `homelab/actions.py` のものを1行複製している。変えるときは両方そろえる。
