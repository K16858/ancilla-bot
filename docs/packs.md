# Pack（機能のまとまり）

開発者向けです。HomeLab やメールのような機能を、API・CLI・ポリシー・daemon に手を入れずに足す仕組みです。

## 足す

1. `ancilla_bot/<feature>/pack.py` に `PACK = Pack(name=..., ...)` を置きます。重い import は、各フックの中で遅らせます。
2. `ancilla_bot/packs/__init__.py` の `BUILTIN_PACKS` に、モジュールパスを足します。

ほかの所から機能を直接 import しないでください。機能の名前を書いてよいのは `BUILTIN_PACKS` だけです（`node/` は HomeLab の一部なので例外）。

## 今ある Pack

いちばん小さい見本は notes です。

| Pack | ツール | 使えるとき |
|---|---|---|
| `homelab/pack.py` | HomeLab の照会と操作 | `homelab.yaml` がある |
| `notes/pack.py` | ノートの検索・読み・書き足し | `ANCILLA_NOTES_DIR` |
| `calendar/pack.py` | `calendar_events` | `ANCILLA_CALENDAR_URLS` |
| `homeassistant/pack.py` | `ha_states` `ha_call_service` | `HA_URL` と `HA_TOKEN` |
| `mail/pack.py` | `mail_*` `agent_mail_*` | メールの設定と保管庫のパスワード |
| `browser/pack.py` | `browser_*` | Chrome / Chromium / Edge がある |
| `board_pack.py` | `board_read` `board_post` | agent ロールのトークンがある |
| `settings_pack.py` | `settings_show` `settings_change` | いつでも |

## フック

使うものだけ書きます。

| フック | 役割 | 呼ぶ側 |
|---|---|---|
| `register_tools()` | `ToolSpec` を `register()` する | `tools/defs/__init__.py` |
| `tool_available(name)` | 今使えるか。`None` は自分のツールではない | `runtime/capability.py` |
| `args_tools` | 引数を見て判定するツール名の集合。effect のルールは効かず、名前の deny / ask だけ効く | `runtime/policy.py` |
| `policy_hook(name, args, autonomous)` | その判定 `(verdict, message)` | `runtime/policy.py`、`runtime/approval.py` |
| `approval_card(name, args)` | 承認待ちにするとき、判定した内容（dict）を返す。Core が `_card` に保存し、承認後の実行中だけ `run_context.approved_card` で渡す。モデルが書いた `_card` は使わない | `core/agent_loop.py` |
| `approval_detail(name, args, created)` | 承認カードの説明。`None` は自分のツールではない | `runtime/approval.py` |
| `api_get(parts, query)` | `/api/v1` の GET。`(status, body)`、自分の経路でなければ `None` | `api/v1.py` |
| `stream_open(after)` | SSE の源。新着のチャンクを返す関数を作る。位置が不正なら `ValueError` | `api/server.py` |
| `connections()` / `revoke_connection(kind, id)` | `/api/v1/connections` に足す一覧と、その失効 | `api/connections_api.py` |
| `bind_hosts()` | 待ち受けるホスト。ループバック外なら Core が確かめる | `core/daemon.py` |
| `start_services(runtime, stop)` | 常駐スレッドを起動して返す | `core/daemon.py` |
| `routine_events` | ルーチンを動かせるイベント `{kind: 説明}` | `autonomy/schedule.py` |
| `events_available()` | それを今出してよいか。省くといつでも | `core/events.py` |
| `cli_command` / `cli(subparsers)` / `run_cli(args)` | サブコマンド | `cli/main.py` |

## ブラウザの判定

`browser/guard.py` が、今のページの相手を見て決めます。利用者から見た決まりは [browser.md](browser.md) にあります。

- 許可の範囲は、要素があるフレームの出どころと、その会話か仕事です。
- `effect:external_write` の ask は毎回、deny は拒否になります。allow は効きません。
- 仕事（job）以外の自律の実行では使えません。
- 承認のあとでページが変わっていれば、操作せずに開き直しを求めます。
- 確定ボタンは名前で見分けるだけなので、**保証ではありません**。アイコンのボタンや、Enter をページの JS が受ける欄は通ります。

## 気をつけること

`cli/commands/install.py` の `UNIT_RE` は、`homelab/actions.py` の写しです。変えるときは両方をそろえます。
