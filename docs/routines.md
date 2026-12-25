# ルーチン（決まった時刻の仕事）

決まった時刻や、何かが起きたときに Ancilla が動き、結果を通知します。

## 作る

会話で頼みます。「毎朝7時半に、今日の予定をまとめて」「ルーチンの一覧」「朝のまとめを止めて」。

コマンドでも作れます。

```bash
ancilla routine add-template morning-brief --time 07:30     # 朝のまとめ
ancilla routine add "週報" --prompt "今週終えた仕事をまとめる" --weekly 18:00 --days fri
ancilla routine add "空き容量" --prompt "HomeLab のディスクの空きを確かめる" --every 360
ancilla routine list --all                                  # 止めたものも出す
ancilla routine stop 3                                      # 再開は start、削除は delete
```

時刻は `--daily HH:MM`、`--weekly HH:MM --days mon,fri`、`--every 分`（5分以上）のどれか1つです。Core のマシンの時刻で動きます。

## 朝のまとめ

`morning-brief` は、次をまとめて届けます。設定していないものや、無いものは書きません。

- 今日までのリマインダー、終わっていない仕事と ToDo、動いているタイマー
- 今日の予定、未読のメール
- HomeLab の未解決の障害
- まとめに回した通知

文を変えたいときは、`ancilla routine add` で自分の文を書きます。

## 何かが起きたら動かす

```bash
ancilla routine add "障害の確認" --prompt "Incident の状況を調べる" --on-event homelab.incident --match nas
```

| `--on-event` | いつ |
|---|---|
| `homelab.incident` | HomeLab で障害が起きた |
| `timer.fired` | タイマーが鳴った |
| `homeassistant.state_changed` | `HA_EVENT_ENTITIES` に書いた家電の状態が変わった |

`--match` を付けると、その文字を含むものだけで動きます。動くのは10分に1回までで、その間に起きたものはまとめて扱います。

## 動き方

- できるのは、読むこと、記録、通知です。外への書き込み、削除、ホストでの実行はできません。
- 会話が先です。途中で話しかけられると中断し、あとで始めからやり直します。
- Core が止まっていた間の分は、起動したあとに1回だけ動きます。
- 失敗すると通知し、次の予定まで待ちます。
- Ancilla が外のもの（Web やメール）を読んで作ったルーチンは、あなたが受信箱で承認するまで動きません。

## 決まった手順だけを動かす

LLM に考えさせず、書いたとおりに動かすこともできます。手順を JSON で書き、`--steps` で渡します。

```bash
ancilla routine add "タイマーの記録" --daily 08:00 --prompt "短い説明" --steps steps.json
```

```json
{
  "steps": [
    {"tool": "timer_list", "args": {}, "save_as": "timers.json"},
    {"script": "wc -c routines/1/timers.json", "runner": "sandbox"}
  ],
  "page": {"slug": "timer-size", "title": "タイマーの大きさ"}
}
```

- `tool` に使えるのは、読むだけのツールです。`save_as` を付けると、出力を `workspace/sandbox/routines/<ルーチンの番号>/` に保存します。あとのスクリプトから読めます。
- `script` の `runner` は2つです。
  - `sandbox`: Docker の中で動かします。ネットワークは使えず、書けるのは `workspace/sandbox` だけです。Docker が無ければ失敗します。
  - `host`: Core のマシンで動かします。会話で作った場合は、全文を見て承認するまで動きません。内容が変わると、もう一度承認が要ります。自分でコマンドから作ったものは、承認済みになります。
- 最後の出力を通知します。`page` を付けると、WebUI の「ページ」にも残します。失敗すると、そこで止めて通知します。
- 手順は10個、`args` は 4 KB、スクリプトは1本 8 KB までです。
- 何かが起きて動いたときは、起きたことが同じフォルダの `events.json` に入ります。
