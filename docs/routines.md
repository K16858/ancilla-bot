# ルーチン（定期の仕事）と朝のまとめ

決まった時刻に、Core が依頼文を LLM に渡して実行し、結果を通知で届ける機能。
通知は、ほかの通知と同じ経路で WebUI、Discord、Slack に届く（通知の分類は `routine`）。

## 作り方

### 会話から

「毎朝 7 時半に、今日のリマインダーをまとめて」のように頼むと、`routine_create` ツールで作られる。
「ルーチンの一覧」「朝のまとめを止めて」も会話でできる（`routine_list`、`routine_stop`）。

### CLI から

```bash
ancilla routine templates                                   # 同梱の雛形の一覧
ancilla routine add-template morning-brief --time 07:30     # 朝のまとめ（既定は毎日 08:00）
ancilla routine add "週報" --prompt "今週終えた仕事をまとめる" --weekly 18:00 --days fri
ancilla routine add "空き容量" --prompt "HomeLab のディスクの空きを確かめる" --every 360
ancilla routine list [--all]                                # --all で止めたものも出す
ancilla routine add "障害の確認" --prompt "Incident の状況を調べる" --on-event homelab.incident --match nas
ancilla routine stop <id> / start <id> / delete <id>
```

- 時刻は Core を動かしている機械のローカル時刻。
- 繰り返しは `--daily HH:MM`、`--weekly HH:MM --days mon,wed,fri`（`月,水,金` でもよい）、`--every 分`（5 分以上）のどれか 1 つ。
- イベントで動かすときは `--on-event homelab.incident`（Incident が起きた・再発した）、`--on-event timer.fired`（タイマーが鳴った）、`--on-event homeassistant.state_changed`（Home Assistant の `HA_EVENT_ENTITIES` の状態が変わった）のどれか。`--match 文字列` を付けると、イベントの subject か payload にその文字列を含むものだけが引き金になる。
- `start` で再開すると、次の実行は今から数え直す（止めていた間の分は実行しない）。
- CLI は DB を直接書き換える。Core を止めていても使え、Core は次の確認で読み直す。

## イベントで動くルーチン

時刻の代わりに、Core の中で起きたイベントを引き金にできる（会話では `routine_create` の kind に `event`、`event` と任意の `match` を渡す）。

- 作った後に起きたイベントだけが引き金になる。作る前のイベントでは動かない。止めて再開したときも、止めていた間のイベントでは動かない。
- 引き金に合うイベントが複数たまっていても、実行は 1 回にまとめる。起きたイベント（最大 5 件）は依頼文の後ろに添えられる。
- 実行は 10 分に 1 回まで。直前の実行から 10 分以内は動かず、明けた後にまとめて 1 回動く。
- 決まった手順にホストのスクリプトがあり、まだ承認していない間に来たイベントは、承認の後には動かない（その回は「承認が必要」の通知だけで、イベントは扱い済みになる）。
- 実行の決まり・権限・下書き・自律の処理が作れる 10 件の上限は、時刻のルーチンと同じ。次回の欄は空になる。

## 決まった手順のルーチン（LLM を通さない）

本文は2種類ある。依頼文（毎回 LLM が考えて動く）と、決まった手順（LLM を通さずに、書いたとおりに動く）。決まった手順は、読むだけのツール呼び出しとスクリプトを並べたもの。CLI では `ancilla routine add 題 --daily 08:00 --prompt "短い説明" --steps steps.json`、会話では `routine_create` の `steps` に同じ JSON を渡す。

```json
{
  "steps": [
    {"tool": "timer_list", "args": {}, "save_as": "timers.json"},
    {"script": "wc -c routines/1/timers.json", "runner": "sandbox"}
  ],
  "page": {"slug": "timer-size", "title": "タイマーの大きさ"}
}
```

- 手順は10個まで。`tool` の手順は、登録済みで読むだけ（`local_read` / `external_read`）のツールだけ。`args` は JSON で 4 KB まで。`save_as`（英数字と `. _ -`、64文字まで）を付けると、出力を `workspace/sandbox/routines/<ルーチンID>/<save_as>` に保存する。後ろのスクリプトが読める（sandbox の中では `routines/<ID>/<save_as>`、ホストでは `sandbox/routines/<ID>/<save_as>`）。
- `script` の手順は `runner` が `sandbox`（Docker の中。ネットワーク無し、書けるのは `workspace/sandbox` だけ。承認は要らない）か `host`（ホストの bash）。1本 8 KB まで。Docker が無いとき、sandbox の手順は失敗する。ホストには決して落とさない。
- 順に動かし、手順が失敗したらそこで止めて、警告の通知を出す。最後の手順の出力（4000 文字まで）を、依頼文のルーチンと同じように通知する。`page` を付けると、その出力を Markdown のページにも保存する。
- 各手順は「記録」（`GET /api/v1/activity`）に、ほかの実行と同じように残る。
- イベントで動くルーチンでも使える。引き金のイベントは、手順の前に `sandbox/routines/<ID>/events.json` に書かれる。

### ホストのスクリプトの承認

- ホストのスクリプトを含むルーチンを会話（ツール）で作ると、承認するまで動かない。受信箱の下書きか `ancilla drafts` に、スクリプトの全文が出る。`ancilla drafts approve script <ID>` か、受信箱の「承認」で、そのときのスクリプトの hash（sha256）を承認として記録する。却下するとルーチンを停止する。
- 承認はスクリプトの内容に結び付く。スクリプトを変えると hash が合わなくなり、動かずに、もう一度承認を求める通知が出る。
- CLI で利用者が自分で作ったルーチンは、打った本人が書いたので、作った時点で承認済み。
- 承認があっても、ホストのスクリプトは「実行しないこと」の一覧（`.env`・DB・設定の読み書きなど）に当たれば、実行しない。
- 外部の内容を読んだ実行が作ったルーチンは、従来どおり下書きになる（承認するまで動かない）。

## 実行の決まり

- Core が 30 秒ごとに期限を確かめ、期限の来たものを 1 件ずつ実行する。
- 会話の処理中は実行せず、次の確認まで待つ。
- 実行中に会話が来たら、会話に譲って中断し、次の確認で始めからやり直す。Core を止めるなどで実行中に取り消されたら、その回はやめて次の予定に回す。会話の取り消し（`/cancel`、Discord の `/stop`）ではルーチンは止まらない。
- 結果は最後の答えをそのまま通知する。ルーチンの実行中は `notify_user` で別に送らない。
- Core が止まっていた間に期限が来たものは、起動後に 1 回だけ実行する（溜まった回数分は実行しない）。予定から 10 分以上遅れたときは、遅れたことを結果に添える。
- 失敗したら警告の通知を出し、次の予定の時刻まで待つ（すぐにはやり直さない）。
- 1 回の実行で使える手数は 12 まで。直前と同じツールを同じ引数で呼ぶと実行せずに注意し、2 回目は打ち切って、そこまでの結果をまとめて終える。
- 権限は、ほかの自律の処理（heartbeat、idle）と同じ。読むこと、記録、通知はできる。外部への書き込み、削除、特権の操作（`external_write`、`destructive`、`privileged`）はできない。
- 自律の処理が作ったルーチンは、持ち主が `agent` になる。自律の処理は、利用者が作ったルーチンを止められない。

### わかっている制限

- ルーチンの実行中（数十秒から数分）は、会話の返事が待たされることがある。

## 朝のまとめ（`morning-brief`）

毎日決まった時刻に、次をまとめて届ける雛形。当てはまるものが無い項目は書かない。

1. 今日までが期限のリマインダー、まだ終わっていない頼まれた仕事と自分の ToDo
2. 動いているタイマー
3. 今日の予定（カレンダー `ANCILLA_CALENDAR_URLS` を設定しているとき）
4. HomeLab の未解決の Incident（HomeLab を設定していて、あるときだけ）
5. まとめに回した通知（あるときだけ）

設定していないパックの項目は、確かめずに省く。雛形の文を変えずに作ったルーチンは、Ancilla を更新したときに今の雛形の文に置き換わる（自分で文を変えたものはそのまま）。

依頼文を変えたいときは、雛形を使わずに `ancilla routine add` で自分の文を書いて作る。
