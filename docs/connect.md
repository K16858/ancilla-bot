# ノート・予定・家電・コネクタをつなぐ

どれも、設定が空なら使いません。設定は WebUI の「設定」か、`ancilla setup set <名前>=<値>` で入れます。メールは [mail.md](mail.md)、HomeLab は [homelab.md](homelab.md) にあります。

## ノート（Obsidian など）

`ANCILLA_NOTES_DIR` に、ノートのフォルダ（Obsidian の vault）を指定します。`*.md` のノートを探し、読み、末尾に書き足せます。すでにある文は、変えたり消したりしません。ノートのチェックボックスは、Ancilla のタスクとは別のものです。

## 予定（読むだけ）

`ANCILLA_CALENDAR_URLS` に、カレンダーの共有 URL（iCal 形式の非公開 URL）を入れます。Google、iCloud、Outlook、Nextcloud などで作れます。空白で区切って複数を書けます。今日の予定が朝のまとめに入り、会話でも聞けます。

URL を知っていれば予定を読めてしまうので、Ancilla は秘密の値として保存し、表示しません。

## Home Assistant

1. Home Assistant のプロフィールで、長期アクセストークンを作ります。
2. `HA_URL`（例 `http://homeassistant.local:8123`）と `HA_TOKEN` を設定します。

状態を読むのに承認は要りません。操作は承認モードに従い、標準モードの会話では先に確認します。

家電の変化でルーチンを動かすには、`HA_EVENT_ENTITIES` に対象を書きます（例 `binary_sensor.*_door`。空白かカンマで区切ります）。「玄関が開いたら知らせて」のように頼めます。初めて設定したときは、Ancilla を起動し直してください。

## コネクタ（MCP サーバー）

Ancilla に、外の MCP サーバーの道具を足せます。

- WebUI の「接続」で足します。読むだけか、書き込みもするかを選べます。資格情報の入力と、コマンドで動くコネクタの追加は、Core のマシンでだけできます。資格情報は[保管庫](vault.md)に暗号化して入ります。
- 会話でも頼めます（承認が要ります）。起動し直さなくても使えます。
- ファイルで書くなら、`.mcp.json.example` を `mcp.json` に写して直します。場所は `ANCILLA_MCP_CONFIG` で変えられます。
- Prometheus と Wazuh を読むプラグインが付いています（`ancilla plugin prometheus`、`ancilla plugin wazuh`）。

反対に、ほかのエージェントから Ancilla を使わせるのは [ボード](board.md) です。
