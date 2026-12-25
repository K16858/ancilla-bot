# メール

使い方は2つあり、片方だけでも使えます。

| | できること |
|---|---|
| [あなたの受信箱](#あなたの受信箱) | 読む、返信の下書きを置く。**送りません** |
| [Ancilla のアドレス](#ancilla-のアドレス) | Ancilla があなたにメールを送る。あなたがメールで仕事を頼む |

どちらも IMAP と SMTP で、OAuth には対応していません。Gmail や Outlook.com では、アプリパスワードが要ることがあります。提供元の今の決まりを確かめてください。

設定は WebUI の「設定」か `ancilla setup set <名前>=<値>`、パスワードは[保管庫](vault.md)に入れます。

## あなたの受信箱

1. `ANCILLA_MAIL_HOST`（例 `imap.example.com`）と `ANCILLA_MAIL_USER`（ログイン名）を設定します。
2. Core のマシンで、パスワードを入れます。

   ```bash
   ancilla vault set mail-imap --for imap://imap.example.com:993
   ```

3. 下書きも使うなら、`ANCILLA_MAIL_DRAFTS` をオンにします。

「未読のメールをまとめて」「田中さんへの返信を下書きして」のように頼みます。読んでも既読になりません。添付は、名前だけ分かります。

## Ancilla のアドレス

Ancilla 専用のメールボックスを、1つ用意します。

1. **つなぐ**。Gmail・Outlook.com・iCloud は、まとめて設定できます（`gmail` / `outlook` / `icloud`）。

   ```bash
   ancilla mail preset gmail --address my-ancilla@gmail.com
   ```

   ほかは `ANCILLA_AGENT_MAIL_ADDRESS`、`ANCILLA_AGENT_MAIL_IMAP`、`ANCILLA_AGENT_MAIL_SMTP` を設定します。

2. **パスワードを入れる**。

   ```bash
   ancilla vault set agent-mail --for imap://imap.gmail.com:993 --for smtp://smtp.gmail.com:465
   ```

3. **あなたのアドレスを確かめる**。届いた6桁のコードを、15分以内に入れます。

   ```bash
   ancilla mail owner you@example.org
   ancilla mail owner-confirm 123456
   ```

4. **Core を起動し直す**（`ancilla restart core`）。

### だれに送れるか

- **あなた宛て**は、承認なしで送ります。
- **ほかの人が混じるとき**は送りません。`ANCILLA_AGENT_MAIL_SEND_OTHERS` をオンにすると、会話でだけ、承認モードに従って送れます（おまかせモードでは承認なし）。この設定は Core のマシンでだけ変えられます。
- 1通の宛先は5人（`ANCILLA_AGENT_MAIL_MAX_RECIPIENTS`）、1日に20通（`ANCILLA_AGENT_MAIL_DAILY_LIMIT`）までです。

### メールで頼む

確かめたアドレスから Ancilla にメールを送ると、仕事として動き、結果がメールで返ります。受信箱は2分ごとに見ます（`ANCILLA_AGENT_MAIL_POLL_SEC`）。

なりすましを防ぐため、**`ANCILLA_AGENT_MAIL_AUTHSERV_ID` が空の間は、メールを仕事にしません**。

- Gmail は、手順1で `mx.google.com` が入ります。公開された例による値で、実際のメールでは確かめていません。
- ほかは自分で調べます。Ancilla のアドレスで受け取ったメールの元のヘッダを開き、いちばん上の `Authentication-Results:` の次の語（`;` の前）を入れます。
- 名前が書かれていない提供元では、使えません。Outlook.com は書かないという報告があります。
- 提供元が必ずこのヘッダをいちばん上に足すことが前提です。

仕事になるのは、差出人があなただけで、DKIM・SPF・DMARC の3つとも通ったメールです。

- あなたを名乗っても通らないメールは、警告を通知します。
- ほかの人からのメールは、差出人と件名だけを朝のまとめで知らせます。返事はしません。
- 引用や転送された文は、情報として読むだけで、指示としては従いません。
- メールに「承認」と書いても、承認にはなりません。
- 不在の自動返信は、仕事にしません。

## 認証コードのメール

認証コード、パスワードの再設定、ログイン用のリンクのメールは、AI に渡さず、届いたことだけを通知します。言葉で見分けるので、見逃しや取りすぎがあります。
