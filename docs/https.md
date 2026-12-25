# タブレットやスマホから HTTPS で使う

ブラウザは、マイク（Companion の声の入力）を HTTPS か `localhost` でしか許しません。`ANCILLA_LAN=1` は平文の HTTP なので、LAN の端末から画面は使えても声は入れられず、ログインのコードとトークンも LAN を平文で流れます。

Core は HTTPS を持ちません。同じ機械で逆プロキシを動かし、LAN へ HTTPS で出します。Core はループバックのままにします（`ANCILLA_LAN` は要りません）。

## Caddy（おすすめ）

[Caddy](https://caddyserver.com/) は、自分の認証局（CA）で LAN 向けの証明書を作れます。`Caddyfile` の例:

```
ancilla.home.arpa {
	tls internal
	reverse_proxy 127.0.0.1:8765
}
```

- `ancilla.home.arpa` は、端末から Core の機械を引ける名前にします（家のルーターの DNS に登録する、など）。名前を用意できなければ、Core の機械の LAN のアドレス（例 `https://192.168.1.10`）を書きます。
- `tls internal` の証明書は、Caddy の CA を信頼した端末でだけ通ります。Caddy のデータのフォルダの `pki/authorities/local` にあるルート証明書（`root.crt`）を端末に送り、CA 証明書として入れて信頼します（iPadOS と iOS は、入れた後に「証明書信頼設定」で有効にします）。Core の機械のブラウザは `caddy trust` で信頼できます。
- 自分のドメインがあれば、そのドメインを書くと Caddy が公開の証明書を取ります（ポート 80 / 443 を外から届くようにするか、DNS の認証を設定します）。このとき `tls internal` は要りません。
- Caddy は `X-Forwarded-For` を既定で付けます。Core はこれで端末を「Core のマシンではない」と見分け、接続先の URL や資格情報の変更、ログインのコードを出すことなどを断ります。これらは Core のマシンの画面か CLI で行います。
- 通知の流れ（`/api/v1/stream`、SSE）は、Caddy が既定ですぐ送ります。設定は要りません。

端末では `https://ancilla.home.arpa/companion/`（WebUI は `/ui/`）を開き、Core の機械で `ancilla api code --role operate` を実行して、出たコードを入れます。

## Nginx

証明書は自分で用意します。必要な設定は、転送の見出しと、SSE を溜めないことです。

```
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header Host $host;
    proxy_buffering off;
    proxy_read_timeout 1h;
}
```

## 外のエージェントに MCP を出すとき

ここまでは、自分の端末で画面を使うための設定です。クラウドのエージェントなどをボードにつなぐときは、画面と API は出さず、MCP の入口だけを別の名前で出します。[board.md](board.md#外の相手をつなぐ) にあります。

## 注意

- 逆プロキシが `X-Forwarded-For` などの転送の見出しを付けないと、Core はプロキシ越しの要求を Core のマシンからの要求と見なし、「Core のマシンだけ」の操作がプロキシ越しにもできてしまいます（どの要求にもトークンは要ります）。Tailscale Serve などほかのプロキシを使うときは、転送の見出しを付けるか確かめてください。
- Docker でも同じです。compose は Core をホストの `127.0.0.1:8765` に出すので、ホストの Caddy から `reverse_proxy 127.0.0.1:8765` で届きます。
