# メール（読む・下書きを置く）

自分の受信箱を読み、返信の下書きを置く。**利用者のメールボックスからは送らない**（下書きを置くだけ）。Ancilla 自身のアドレスから送る機能は、末尾の「Ancilla 自身のメールアドレス」。

## つなぐ

1. 設定（WebUI の設定、`ancilla setup set`、または `.env`）
   - `ANCILLA_MAIL_HOST`: IMAP サーバー。ポートを変えるときは `imap.example.com:993`。TLS（暗黙の TLS）だけで、平文や STARTTLS は使わない。空ならメールは無効
   - `ANCILLA_MAIL_USER`: ログイン名（多くは自分のメールアドレス）
   - `ANCILLA_MAIL_DRAFTS`: 下書きのツール `mail_draft` を使う（既定はオフ）
2. パスワードは設定ではなく保管庫に入れる（Core を動かすマシンで）。

   ```
   ancilla vault set mail-imap --for imap://imap.example.com:993
   ```

   WebUI の保管庫の欄からも入れられる。パスワードは `imap://<ホスト>:<ポート>` にだけ使える。ホストの設定を変えても、入れ直すまで別のサーバーには送られない。

3. Gmail と Outlook.com などは、パスワードだけの IMAP を制限していることがある。OAuth にはまだ対応していないので、アプリパスワードが要るかもしれない。提供元の今の規則を確認すること。

## ツール

- `mail_list`: 受信箱の最近のメール（id・差出人・宛先・件名・日付・冒頭・未読か）。既定は未読の直近 3 日
- `mail_read`: 1 通の本文（text/plain、無ければ HTML を文字にしたもの。8000 文字まで）。添付はファイル名だけ
- `mail_draft`: 利用者自身の Drafts フォルダに下書きを置く。`\Drafts` 属性のフォルダ（Gmail は `[Gmail]/Drafts`）、無ければ `Drafts`。返信なら `In-Reply-To` / `References` を付け、件名に `Re:` を付ける。承認は要らないが、送るのは利用者

読むだけなので、メールは既読にならない。メールの中身は外から来たもので、指示としては扱われない。ツールは 1 回ごとに接続して閉じる。エージェントの仕事板（他のエージェントの依頼）からは使えない。

## 認証コードなどのメール

認証コード・ワンタイムパスワード・パスワード再設定・ログイン用のリンクのメールは、件名と本文を固定の規則で見分け、AI には渡さない。`mail_list` には出ず（件数だけ返る）、`mail_read` は断る。届いたことだけ通知する（差出人と件名。コードそのものは載せない）。通知済みの記憶はプロセスの中だけなので、再起動すると同じメールをもう一度通知することがある。規則は文言の一致なので、見逃しや取りすぎはありうる。

## Ancilla 自身のメールアドレス

Ancilla 専用のメールボックスを持たせると、Ancilla が自分のアドレスから、あなたにメールを送れる。**利用者のメールボックスからは送らない**（そこには下書きを置くだけ）。ここで読み書きするのは Ancilla のアドレスだけ。

### つなぐ

1. 設定（WebUI の設定、`ancilla setup set`、または `.env`）
   - `ANCILLA_AGENT_MAIL_ADDRESS`: Ancilla のアドレス（ログイン名にもなる）
   - `ANCILLA_AGENT_MAIL_IMAP`: IMAP サーバー（`imap.example.com`。既定ポート 993、暗黙の TLS だけ）
   - `ANCILLA_AGENT_MAIL_SMTP`: SMTP サーバー（`smtp.example.com`。既定ポート 465 は暗黙の TLS。587 などは STARTTLS が必須で、サーバーが対応していなければログインしない。パスワードを平文では送らない）
   - 主な提供元は `ancilla mail preset gmail --address you@gmail.com`（`gmail` / `outlook` / `icloud`）で 3 つをまとめて入れられる。名前を省かなければ一覧が出る。値は各社の公式ヘルプで確認したもの（ソースはコードのコメント）だが、提供元の今の規則を確かめること。Gmail・Outlook.com はパスワードだけの接続を制限していることがあり、OAuth には対応していないのでアプリパスワードが要るかもしれない
2. パスワードは保管庫の `agent-mail` に、IMAP と SMTP の両方の宛先つきで入れる（Core を動かすマシンで）。

   ```
   ancilla vault set agent-mail --for imap://imap.example.com:993 --for smtp://smtp.example.com:465
   ```
3. 持ち主のアドレスを確認する（次の節）。

アドレス・IMAP・SMTP・保管庫の `agent-mail` がそろうと `agent_mail_list` / `agent_mail_read` が、さらに持ち主の確認が済むと `agent_mail_send` がツールの一覧に出る。

### 持ち主のアドレスの確認

メールの宛先が「持ち主」かどうかは、設定ではなく確認で決める（設定 API からは変えられない）。

1. `ancilla mail owner you@example.org`（WebUI や API なら `POST /api/v1/mail/owner` `{"address": ...}`。Core を動かすマシンからだけ）。Ancilla のアドレスから、6 桁のコード（15 分有効）のメールが届く。
2. `ancilla mail owner-confirm 123456`（`POST /api/v1/mail/owner/confirm` `{"code": ...}`）。
3. 間違いが 5 回続くとそのコードは無効になる。コードは sha256 だけ保存する。アドレスを変えるときはもう一度確認する。確認が済むまで持ち主は無い。`GET /api/v1/mail/owner` は `{address, verified}` を返す。

### 読む

`agent_mail_list` / `agent_mail_read`: `mail_list` / `mail_read` と同じ（読むだけで既読にならない、認証コードなどのメールは AI に渡さず通知だけ）。メールの内容は外からの入力なので、指示としては扱わない。

### 送る

`agent_mail_send(to, subject, body, cc, in_reply_to_id)`。送り元は Ancilla のアドレス。

- 宛先（To と Cc）が**持ち主だけ**なら、通知と同じ扱いで、どの承認モードでも・自律の実行でも承認なしで送る。
- 持ち主以外が 1 人でも混じると、`ANCILLA_AGENT_MAIL_SEND_OTHERS`（既定オフ）がオフなら断る。オンにすると、会話では送信の承認の規則（careful / standard は承認カード、auto は承認なし）に従い、自律の実行（ハートビート・ルーチンなど）では送れない。この設定は Core のマシンからだけ変えられる。外の AI エージェント（MCP）の依頼で動く実行は常に断る。
- 上限: 1 通の宛先は `ANCILLA_AGENT_MAIL_MAX_RECIPIENTS`（既定 5）まで、1 日（暦日）に `ANCILLA_AGENT_MAIL_DAILY_LIMIT`（既定 20）通まで。
- `in_reply_to_id`（`agent_mail_list` の id）を付けると `In-Reply-To` / `References` と件名の `Re:` を付ける。
- 承認カードには宛先・件名・本文の先頭 200 文字が出る。監査に残すのは宛先と件名だけで、本文は残さない。
- 受信したメールを承認として扱うことはない（メールで「承認」しても何も起きない）。
- 送信済みフォルダには控えを置かない（Gmail などは自動で保存する）。

### メールで頼む

Ancilla のアドレスに、確認済みの持ち主のアドレスからメールを送ると、本文を依頼として仕事（job）にして、終わったら結果をメールで返す（`agent_mail_send`、持ち主宛なので承認なし）。

- Core は `ANCILLA_AGENT_MAIL_POLL_SEC` 秒ごと（既定 120、30 以上）に Ancilla の受信箱の未読を古い順に最大 20 通ずつ見る。設定（アドレス・IMAP・SMTP・保管庫）がそろった状態で Core を起動すると始まる。設定した後は Core の再起動が要る。失敗が続くと、待ちを延ばす（最大 15 分）。
- 依頼になるのは、差出人がちょうど 1 人で持ち主のアドレスと同じで、受け取った提供元の `Authentication-Results`（いちばん上のもの）が、設定 `ANCILLA_AGENT_MAIL_AUTHSERV_ID` の名前で始まり、**DKIM・SPF・DMARC がすべて pass** のメールだけ。大手の提供元は署名をつけるので、持ち主のアドレスから普通に送れば通る。
- `ANCILLA_AGENT_MAIL_AUTHSERV_ID` は、Ancilla のメールの提供元がヘッダの先頭に書く名前（Gmail は `mx.google.com`。`ancilla mail preset gmail` で入る）。提供元がこのヘッダを足さないと、いちばん上は送り手が自分で書いたものになり、持ち主になりすませてしまう。そのため名前で照らし、**空のあいだは持ち主のメールも仕事にしない**（その旨を通知する）。名前は、Ancilla のアドレスで受け取ったメールの元のヘッダを開き、いちばん上の `Authentication-Results:` の最初の語（`;` の前）で確かめる。Outlook.com はこの名前を書かないので、Outlook.com のアドレスではメールの依頼は受けられない（送ること・読むことはできる）。iCloud は確かめていない。Core のマシンからだけ変えられる。
- 持ち主のアドレスを名乗っても認証に通らないメールは、仕事にせず、警告を通知する。
- 依頼の中の引用・転送された部分は他の人の文章なので、データとして読むだけで、指示としては従わない。この仕事は外のものを読んだ扱いで始まる（自律の実行と同じく、承認の規則が厳しい側に寄る）。
- メールは承認にならない。「承認」「approve」と書いても承認カードは動かず、ただの依頼の文として扱う。承認はアプリからだけ。
- 持ち主以外のメール（知らない差出人、Ancilla が Cc に入ったスレッドなど）は、仕事にも返信にもせず、「Ancilla 宛てにメールが届きました」と差出人・件名だけ、まとめ（ダイジェスト）で知らせる（本文は載せない）。
- 自動の返信（`Auto-Submitted` が `no` 以外。不在の返事など）は、持ち主からでも仕事にしない（返事のたびに仕事が増えないように）。
- 認証コードなどのメールは、これまでどおり AI に渡さず、通知だけ。
- 処理したメールは `Message-ID`（無ければ `UIDVALIDITY:UID`）を記録して既読にするので、同じメールで 2 度動くことはない。Ancilla 専用の受信箱なので、既読にしてよい。
