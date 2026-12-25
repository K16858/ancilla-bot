# タブレットやスマホから HTTPS で使う

ブラウザは、HTTPS か `localhost` でしかマイクを使わせません。LAN の端末から声で話すには HTTPS が要ります。`ANCILLA_LAN=1` だけだと、画面は使えますが声は使えず、ログインのコードとトークンも暗号化されません。

Core と同じマシンで逆プロキシを動かし、HTTPS にします。`ANCILLA_LAN` は要りません。

## Caddy（おすすめ）

1. **[Caddy](https://caddyserver.com/) の `Caddyfile` に書く**。

   ```
   ancilla.home.arpa {
   	tls internal
   	reverse_proxy 127.0.0.1:8765
   }
   ```

   名前は、端末から Core のマシンを引けるものにします（家のルーターの DNS に登録するなど）。用意できなければ、LAN のアドレス（例 `https://192.168.1.10`）を書きます。

2. **端末に証明書を信頼させる**。Caddy のデータのフォルダの `pki/authorities/local/root.crt` を端末に送り、CA 証明書として入れます。iPhone と iPad では、そのあと「証明書信頼設定」で有効にします。Core のマシンでは `caddy trust` で済みます。

3. **端末で開く**。`https://ancilla.home.arpa/companion/`（WebUI は `/ui/`）を開き、Core のマシンで `ancilla api code --role operate` を実行して、出たコードを入れます。

自分のドメインがあれば、その名前を書き、`tls internal` を消します。Caddy が公開の証明書を取るので、手順2は要りません。ポート 80 と 443 に外から届くか、DNS での認証が要ります。

## Nginx

証明書は自分で用意します。

```
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header Host $host;
    proxy_buffering off;
    proxy_read_timeout 1h;
}
```

## 気をつけること

- **`X-Forwarded-For` を付けないプロキシは使わないでください**。付いていないと、資格情報の変更など「Core のマシンだけ」の操作が、ほかの端末からもできてしまいます。Caddy は初めから付けます。Tailscale Serve などを使うときは、付くか確かめてください。
- Docker でも同じ設定で使えます。
- クラウドのエージェントをボードにつなぐときは、画面を出さず、MCP の入口だけを出します。[ボード](board.md#外の相手をつなぐ)にあります。
