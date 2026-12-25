# HomeLab（自宅サーバーの見張り）

サーバーとサービスの状態を見張り、障害を知らせ、原因を調べ、許可したサービスだけを再起動します。

- **Core** は、Ancilla の本体です。`health_url` に直接つないで、サービスを確かめます。
- **Node** は、見張るマシンに入れる小さなプログラムです。CPU・メモリ・ディスク・サービスの状態を Core に送ります。

障害は **Incident** という1件にまとめます。マシンが止まったときは、その上のサービスごとではなく、マシンの1件になります。起きたとき、悪くなったとき、原因が分かったとき、直ったときに通知します。

## 始める

### 1. 見張るものを書く

```bash
cp homelab.yaml.example data/homelab.yaml   # 自分の環境に書き換える
ancilla homelab check                       # 書き方を確かめる
```

```yaml
services:
  - id: prometheus
    name: Prometheus
    host: core
    kind: docker          # systemd / docker / windows_service / http / other
    unit: prometheus      # systemd の unit、コンテナ、Windows サービスの名前
    health_url: http://core.home.arpa:9090/-/healthy
    actions:              # 書いていない操作は断る
      logs: auto
      restart: approval
```

- 保存すると10秒ほどで読み込みます。Core の再起動は要りません。
- `id` は英小文字・数字・`-`・`_` です。`on` / `off` / `yes` / `no` は引用符で囲みます。
- Node を入れられるマシンは `node: true`、Home Assistant OS などの専用 OS は `node: false` にします。
- サービスの依存は `depends_on` に書きます。障害を、元のサービスの Incident に寄せます。

### 2. Node を入れる

Core のマシンで、マシンごとに1行のコマンドを出します。

```bash
ancilla homelab node-code node-1
# ancilla install node --core wss://core.home.arpa:8768 --host-id node-1 --code ABCD-2345
```

出た1行を、見張るマシンで実行します。コードは10分以内に1回だけ使えます。使うと、そのマシンの前の Node はつながらなくなります。

`ancilla homelab nodes` で `connected` と出れば終わりです。

**Linux** では systemd のサービスになります（sudo が要ります）。再起動とログの取得を許すなら、1行の後ろに足します。

```bash
… --allow-restart wazuh-manager,prometheus --allow-logs wazuh-manager,prometheus
```

- ここに無いサービスは、Core が乗っ取られても、Node が断ります。実行し直すと、指定は全部置き換わります。
- Docker のコンテナを再起動するには、Node のユーザーを `docker` グループに入れます。
- systemd のログを読むには、表示される `sudo usermod -aG systemd-journal <user>` を実行し、Node を起動し直します。

**Windows** ではタスク `AncillaNode` になり、ログオンしている間だけ動きます。見張るだけで、再起動とログの取得はできません。

### ほかのマシンからつなぐ

Core は初め、同じマシンの Node だけを受け付けます。ほかのマシンからつなぐには、どちらかを Core に設定し、起動し直します。

| 方法 | 設定 |
|---|---|
| TLS（おすすめ） | `ANCILLA_NODE_HOST=0.0.0.0`、`ANCILLA_NODE_TLS_CERT`、`ANCILLA_NODE_TLS_KEY`。自己署名の証明書なら、Node を入れる1行に `--ca-file <CA 証明書>` を足します |
| 暗号化された経路（Tailscale、WireGuard など） | `ANCILLA_NODE_HOST` に VPN の IP、`ANCILLA_INSECURE_BIND=1` |

Node の認証はトークンだけです。漏れたら `ancilla homelab node-revoke <マシンの id>` で切ります。

## 使う

会話で「サーバーの調子は？」「Prometheus を再起動して」と頼めます。WebUI では「HomeLab」から見られます。

| コマンド（`ancilla homelab …`） | 内容 |
|---|---|
| `status [id]` | 今の状態 |
| `incidents [--all]` | 未解決の Incident（`--all` で全部） |
| `incident INC-000001` | 影響・診断・操作の履歴 |
| `ack` / `resolve` / `diagnose` `INC-000001` | 確認済みにする / 解決にする / 調べ直す |
| `events [--subject id]` | 状態の変化 |
| `inspect <id>` | 止まると影響するもの |
| `nodes` | Node の接続 |

Node だけが切れたマシンは、`health_url` のどれかが生きていれば `degraded`、なければ `unknown` になります。

### 再起動の承認

`restart: approval` のサービスは、頼むと承認待ちになります。期限は24時間です（`ANCILLA_APPROVAL_TTL_HOURS`）。WebUI、`ancilla approve <run_id>`、Discord や Slack の `approve <run_id>`（持ち主だけ）で承認します。

再起動のあと、元に戻ったかを確かめます。戻らなければ Incident に記録して通知します。

## 自動で再起動する

許可したサービスだけを、承認なしで再起動できます。LLM ではなく、決まった条件で判断します。

1. `restart: auto_dry_run` にします。再起動はせず、「再起動するはずだった」と通知します。
2. しばらく様子を見て、通知に納得できたら `restart: auto` にします。
3. 止めたいときは `ancilla homelab autoheal off`。すぐに全部止まります（`on` で戻ります）。

再起動するのは、次を全部満たすときだけです。

- 止まったのがそのサービス自身で、マシンと Node は動いている
- 依存先とマシンに、未解決の Incident が無い
- 1つの Incident で1回、1つのサービスで24時間に3回まで

満たさないときや、再起動しても直らないときは、通知してあなたに任せます。

## 設定

Core の設定です。Node の設定（`ANCILLA_NODE_CORE_URL` など）は、`ancilla install node` が書きます。

| 名前 | 既定 | 内容 |
|---|---|---|
| `ANCILLA_HOMELAB_PATH` | `data/homelab.yaml` | 見張るものを書いたファイル |
| `ANCILLA_HOMELAB_INTERVAL` | `30` | 確かめる間隔（秒）。Node にも伝わります |
| `ANCILLA_NODE_HOST` / `ANCILLA_NODE_PORT` | `127.0.0.1` / `8768` | Node を受け付ける所 |
| `ANCILLA_NODE_TLS_CERT` / `ANCILLA_NODE_TLS_KEY` | 空 | 証明書と鍵。両方要ります |
| `ANCILLA_INSECURE_BIND` | 空 | `1` で、暗号化しない受け付けをほかのマシンにも許します |

## 困ったとき

| 症状 | 確かめること |
|---|---|
| Node が `disconnected` | Node のログ（`journalctl -u ancilla-node`、Windows は `schtasks /Query /TN AncillaNode`）。`HTTP 401` なら `node-code` からやり直します。`ConnectionRefused` なら、上の「ほかのマシンからつなぐ」とファイアウォールです |
| `wss://` でつながらない | 自己署名なら CA 証明書を渡したか。証明書の名前（SAN）と、つなぐ先の名前が同じか |
| Core が起動しない | 暗号化しないまま、ほかのマシンに出そうとしています。TLS にするか、`ANCILLA_INSECURE_BIND=1` |
| 状態が `unknown` のまま | Node がつながっていないか、`health_url` がありません |
| 再起動が断られる | `actions` に書いたか、`node: true` か、`--allow-restart` に入れたか、Core と Node の時計が120秒以上ずれていないか |
| 診断が「未実施」 | LLM につながっていません。`ancilla doctor` のあと、`diagnose` でやり直します |
| 通知が来ない | Discord や Slack の Bot が動いているか、通知先の設定。通知は `data/notifications/` にも残ります |

## できないこと

- 再起動とログの取得は、systemd と Docker だけです。設定の変更、マシンの再起動はしません。
- Core を起動し直すと、待っていた診断は消えます。`diagnose` でやり直してください。
- サービスは1つずつ確かめます。数十を超えると、間隔に間に合わないことがあります。
