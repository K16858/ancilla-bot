import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import {
  Unauthorized, clearToken, del, get, getToken, patch, post, put, redeemCode, setToken, stream,
  type ActivityItem, type AgentTask, type Approval, type Connections, type ApprovalMode, type Conn, type Drafts, type Job, type Memory, type Notif, type Onboarding, type RoutineRow, type Tasks, type Evidence, type Feature, type Host, type Incident, type IncidentDetail, type Me, type NodeInfo, type Page, type Permit, type Rule, type Service, type Setting, type Summary,
} from "./api";
import { BrowserView } from "./Browser";
import { BoardView, TASK_STATE, who } from "./Board";

type Ctx = { rev: number; now: number; logout: () => void };
const Ctx = createContext<Ctx>({ rev: 0, now: 0, logout: () => {} });

// ---- 共通部品 ----

// bump: 同じ path を読み直す（読み直す間も前のデータを出し続けるので、子の入力中の値が消えない）
function useGet<T>(path: string, bump = 0) {
  const { rev, logout } = useContext(Ctx);
  const [state, setState] = useState<{ path: string; data?: T; error?: string }>({ path });
  useEffect(() => {
    const ac = new AbortController();
    get<T>(path, ac.signal)
      .then((data) => setState({ path, data }))
      .catch((e) => {
        if (ac.signal.aborted) return;
        if (e instanceof Unauthorized) logout();
        else setState((s) => ({ path, data: s.path === path ? s.data : undefined, error: String(e.message ?? e) }));
      });
    return () => ac.abort();
  }, [path, rev, logout, bump]);
  return state.path === path ? state : { path };
}

function Async<T>({ r, children }: { r: { data?: T; error?: string }; children: (d: T) => ReactNode }) {
  if (r.error && !r.data) return <p role="alert" className="err">読み込めませんでした: {r.error}</p>;
  if (!r.data) return <p>読み込み中…</p>;
  return (
    <>
      {r.error && <p role="alert" className="err">更新に失敗しました: {r.error}</p>}
      {children(r.data)}
    </>
  );
}

const UNITS: [number, string][] = [[86400, "日"], [3600, "時間"], [60, "分"]];

function relative(ms: number): string {
  const s = Math.round(Math.abs(ms) / 1000);
  const [n, u] = UNITS.find(([n]) => s >= n) ?? [1, "秒"];
  return `${Math.floor(s / n)}${u}${ms < 0 ? "後" : "前"}`;
}

/** 観測時刻。相対表示 + title に絶対時刻。 */
function Time({ at, label }: { at?: string | null; label?: string }) {
  const { now } = useContext(Ctx);
  if (!at) return <span className="dim">{label}時刻なし</span>;
  const t = new Date(at).getTime();
  return (
    <time dateTime={at} title={at} className="time">
      {label}{Number.isNaN(t) ? at : relative(now - t)}
    </time>
  );
}

const STATE: Record<string, [string, string]> = {
  healthy: ["✔", "正常"], degraded: ["▲", "劣化"], unhealthy: ["✖", "異常"], unknown: ["?", "不明"],
};
function State({ s }: { s: string }) {
  const [icon, word] = STATE[s] ?? ["?", s];
  return (
    <span className={`badge s-${STATE[s] ? s : "unknown"}`}>
      <span aria-hidden="true">{icon} </span>{word}<span className="dim"> ({s})</span>
    </span>
  );
}

const SEV: Record<string, string> = { critical: "重大", high: "高", warning: "警告", medium: "中", low: "低", info: "情報" };
const INC_STATUS: Record<string, string> = { open: "未対応", acknowledged: "確認済み", resolved: "解決済み" };
function Sev({ s }: { s: string }) {
  return <span className={`badge sev-${s}`}>{SEV[s] ?? s}<span className="dim"> ({s})</span></span>;
}
function IncStatus({ s }: { s: string }) {
  return <span className={`badge i-${s}`}>{INC_STATUS[s] ?? s}</span>;
}

const link = (kind: string, id: string) => <a href={`#/${kind}/${encodeURIComponent(id)}`}>{id}</a>;
const text = (v: unknown) => (v !== null && typeof v === "object" ? JSON.stringify(v) : String(v));

function KV({ o }: { o: Record<string, unknown> }) {
  return (
    <dl className="kv">
      {Object.entries(o).map(([k, v]) => (
        <div key={k}><dt>{k}</dt><dd>{text(v)}</dd></div>
      ))}
    </dl>
  );
}

function Metrics({ values }: { values: unknown }) {
  const v = values as { resources?: Record<string, unknown>; disks?: Record<string, unknown>[] } | null;
  if (!v || typeof v !== "object") return null;
  const disks = Array.isArray(v.disks) ? v.disks : [];
  const cols = [...new Set(disks.flatMap((d) => Object.keys(d)))];
  return (
    <>
      {v.resources && <KV o={v.resources} />}
      {disks.length > 0 && (
        <table>
          <caption>ディスク</caption>
          <thead><tr>{cols.map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
          <tbody>
            {disks.map((d, i) => <tr key={i}>{cols.map((c) => <td key={c}>{d[c] === undefined ? "" : text(d[c])}</td>)}</tr>)}
          </tbody>
        </table>
      )}
    </>
  );
}

function EvidenceList({ ev, metrics }: { ev: Evidence[]; metrics?: boolean }) {
  if (!ev.length) return <p className="dim">証拠なし</p>;
  return (
    <ul className="plain">
      {ev.map((e, i) => {
        const asMetrics = metrics && e.source === "node" && e.values;
        return (
          <li key={i} className="card">
            <strong>{e.source}</strong>{" "}
            <span className="badge">{e.freshness === "fresh" ? "新しい (fresh)" : e.freshness === "missing" ? "なし (missing)" : e.freshness}</span>{" "}
            <Time at={e.observed_at} label="観測: " />
            {asMetrics ? <Metrics values={e.values} /> : e.values != null && <pre>{JSON.stringify(e.values, null, 2)}</pre>}
          </li>
        );
      })}
    </ul>
  );
}

function Back({ to, label }: { to: string; label: string }) {
  return <p><a href={`#/${to}`}>← {label}</a></p>;
}

// ---- 画面 ----

function FeatureState({ f }: { f: Feature }) {
  if (f.ok) return <span className="badge s-healthy"><span aria-hidden="true">✓ </span>設定済み</span>;
  if (f.optional) return <span className="badge s-unknown"><span aria-hidden="true">– </span>未設定（任意）</span>;
  return <span className="badge s-unhealthy"><span aria-hidden="true">✗ </span>要対応</span>;
}

/** Core が LLM サーバーなどに問い合わせる検査なので、SSE の更新では取り直さず、開いたときと「再確認」だけ取る。 */
function Features() {
  const { logout } = useContext(Ctx);
  const [tick, setTick] = useState(0);
  const [state, setState] = useState<{ data?: Feature[]; error?: string }>({});
  useEffect(() => {
    const ac = new AbortController();
    get<Feature[]>("/features", ac.signal)
      .then((data) => setState({ data }))
      .catch((e) => {
        if (ac.signal.aborted) return;
        if (e instanceof Unauthorized) logout();
        else setState((s) => ({ data: s.data, error: String(e.message ?? e) }));
      });
    return () => ac.abort();
  }, [tick, logout]);
  return (
    <>
      <p className="dim"><code>ancilla doctor</code> と同じ検査です。任意の項目は、使わないなら未設定のままで構いません。</p>
      <p><button type="button" onClick={() => setTick((x) => x + 1)}>再確認</button></p>
      <Async r={state}>
        {(fs) => {
          const rank = (f: Feature) => (!f.ok && !f.optional ? 0 : 1);
          const rows = [...fs].sort((a, b) => rank(a) - rank(b));
          return (
            <table>
              <thead><tr><th>項目</th><th>状態</th><th>詳細</th><th>直し方</th></tr></thead>
              <tbody>
                {rows.map((f) => (
                  <tr key={f.id}>
                    <td>{f.label}</td><td><FeatureState f={f} /></td><td>{f.detail}</td>
                    <td>{!f.ok && f.next ? <code>{f.next}</code> : "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          );
        }}
      </Async>
    </>
  );
}

function Overview() {
  const r = useGet<Summary>("/summary");
  return (
    <Async r={r}>
      {(s) => {
        const row = (title: string, m: Record<string, number>, href: string) => (
          <section className="card" aria-label={title}>
            <h2><a href={href}>{title}</a></h2>
            <ul className="plain counts">
              {["healthy", "degraded", "unhealthy", "unknown"].map((k) => (
                <li key={k}><State s={k} /> <strong>{m[k] ?? 0}</strong></li>
              ))}
            </ul>
          </section>
        );
        const total = Object.values(s.open_incidents).reduce((a, b) => a + b, 0);
        return (
          <>
            <p className="dim">評価時刻: <Time at={s.evaluated_at} /></p>
            <div className="grid">
              {row("Host", s.hosts, "#/hosts")}
              {row("Service", s.services, "#/services")}
              <section className="card" aria-label="未解決 Incident">
                <h2><a href="#/incidents">未解決 Incident</a></h2>
                <p><strong>{total}</strong> 件</p>
                <ul className="plain counts">
                  {Object.entries(s.open_incidents).map(([k, n]) => <li key={k}><Sev s={k} /> <strong>{n}</strong></li>)}
                </ul>
              </section>
            </div>
          </>
        );
      }}
    </Async>
  );
}

function HostList() {
  const r = useGet<Host[]>("/hosts");
  return (
    <Async r={r}>
      {(hs) => (
        <table>
          <thead>
            <tr><th scope="col">Host</th><th scope="col">状態</th><th scope="col">フラグ</th><th scope="col">OS</th><th scope="col">重要度</th><th scope="col">評価</th></tr>
          </thead>
          <tbody>
            {hs.map((h) => (
              <tr key={h.id}>
                <th scope="row">{link("hosts", h.id)} <span className="dim">{h.name}</span></th>
                <td><State s={h.status.state} /></td>
                <td>{h.status.flags.map((f) => <span key={f} className="badge flag">⚑ {f}</span>)}</td>
                <td>{h.os}</td><td>{h.criticality}</td>
                <td><Time at={h.evaluated_at} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Async>
  );
}

function HostDetail({ id }: { id: string }) {
  const r = useGet<Host>(`/hosts/${encodeURIComponent(id)}`);
  const sv = useGet<Service[]>("/services");
  return (
    <>
      <Back to="hosts" label="Host 一覧" />
      <Async r={r}>
        {(h) => (
          <>
            <h2>{h.name} <span className="dim">{h.id}</span></h2>
            <p>
              <State s={h.status.state} /> {h.status.flags.map((f) => <span key={f} className="badge flag">⚑ {f}</span>)}{" "}
              <Time at={h.evaluated_at} label="評価: " />
            </p>
            <KV o={{ os: h.os, role: h.role, criticality: h.criticality, address: h.address, node: h.node }} />
            <h3>最新メトリクス・証拠</h3>
            <EvidenceList ev={h.status.evidence} metrics />
            <h3>Service</h3>
            <Async r={sv}>
              {(all) => {
                const mine = all.filter((s) => (h.services ?? []).includes(s.id));
                return mine.length ? (
                  <ul className="plain">
                    {mine.map((s) => (
                      <li key={s.id}>{link("services", s.id)} <State s={s.status.state} /> <Time at={s.evaluated_at} label="評価: " /></li>
                    ))}
                  </ul>
                ) : <p className="dim">なし</p>;
              }}
            </Async>
          </>
        )}
      </Async>
    </>
  );
}

function ServiceList() {
  const r = useGet<Service[]>("/services");
  return (
    <Async r={r}>
      {(ss) => (
        <table>
          <thead>
            <tr><th scope="col">Service</th><th scope="col">状態</th><th scope="col">Host</th><th scope="col">種別</th><th scope="col">重要度</th><th scope="col">評価</th></tr>
          </thead>
          <tbody>
            {ss.map((s) => (
              <tr key={s.id}>
                <th scope="row">{link("services", s.id)} <span className="dim">{s.name}</span></th>
                <td><State s={s.status.state} /></td>
                <td>{link("hosts", s.host)}</td><td>{s.kind}</td><td>{s.criticality}</td>
                <td><Time at={s.evaluated_at} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Async>
  );
}

function ServiceDetail({ id }: { id: string }) {
  const r = useGet<Service>(`/services/${encodeURIComponent(id)}`);
  const ids = (xs: string[]) =>
    xs.length ? <ul className="plain">{xs.map((x) => <li key={x}>{link("services", x)}</li>)}</ul> : <p className="dim">なし</p>;
  return (
    <>
      <Back to="services" label="Service 一覧" />
      <Async r={r}>
        {(s) => (
          <>
            <h2>{s.name} <span className="dim">{s.id}</span></h2>
            <p><State s={s.status.state} /> <Time at={s.evaluated_at} label="評価: " /></p>
            <KV o={{ kind: s.kind, unit: s.unit, health_url: s.health_url, criticality: s.criticality }} />
            <p>Host: {link("hosts", s.host)}</p>
            {s.status.mismatches.length > 0 && (
              <><h3>不整合</h3><ul>{s.status.mismatches.map((m, i) => <li key={i}>{m}</li>)}</ul></>
            )}
            <h3>証拠</h3>
            <EvidenceList ev={s.status.evidence} />
            <div className="grid">
              <section><h3>依存先（動くために必要）</h3>{ids(s.impact?.dependencies ?? [])}</section>
              <section><h3>依存元（止まると影響を受ける）</h3>{ids(s.impact?.dependents ?? [])}</section>
            </div>
          </>
        )}
      </Async>
    </>
  );
}

function IncidentList() {
  const [all, setAll] = useState(false);
  const r = useGet<Incident[]>(`/incidents${all ? "?all=1" : ""}`);
  return (
    <>
      <label><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> 解決済みも表示</label>
      <Async r={r}>
        {(xs) => xs.length === 0 ? <p>該当する Incident はありません。</p> : (
          <table>
            <thead>
              <tr><th scope="col">ID</th><th scope="col">状態</th><th scope="col">深刻度</th><th scope="col">対象</th><th scope="col">種別</th><th scope="col">検知</th><th scope="col">解決</th></tr>
            </thead>
            <tbody>
              {xs.map((x) => (
                <tr key={x.id}>
                  <th scope="row">{link("incidents", x.id)}</th>
                  <td><IncStatus s={x.status} /></td><td><Sev s={x.severity} /></td>
                  <td>{x.subject}</td><td>{x.kind}</td>
                  <td><Time at={x.detected_at} /></td>
                  <td>{x.resolved_at ? <Time at={x.resolved_at} /> : <span className="dim">-</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Async>
    </>
  );
}

function IncidentView({ id }: { id: string }) {
  const r = useGet<IncidentDetail>(`/incidents/${encodeURIComponent(id)}`);
  return (
    <>
      <Back to="incidents" label="Incident 一覧" />
      <Async r={r}>
        {(x) => (
          <>
            <h2>{x.id} <span className="dim">{x.kind}</span></h2>
            <p><IncStatus s={x.status} /> <Sev s={x.severity} /></p>
            <dl className="kv">
              <div><dt>対象</dt><dd>{x.subject}</dd></div>
              <div><dt>検知</dt><dd><Time at={x.detected_at} /></dd></div>
              <div><dt>確認</dt><dd>{x.acknowledged_at ? <Time at={x.acknowledged_at} /> : "-"}</dd></div>
              <div><dt>解決</dt><dd>{x.resolved_at ? <><Time at={x.resolved_at} /> ({x.resolved_by})</> : "-"}</dd></div>
            </dl>
            <h3>影響を受ける Service</h3>
            {x.affected_services.length
              ? <ul className="plain">{x.affected_services.map((s) => <li key={s}>{link("services", s)}</li>)}</ul>
              : <p className="dim">なし</p>}
            <h3>診断</h3>
            {x.diagnosis
              ? <pre className="wrap">{x.diagnosis}</pre>
              : <p>診断未実施{x.diagnosis_status && x.diagnosis_status !== "none" && <span className="dim"> ({x.diagnosis_status})</span>}</p>}
            <h3>Event</h3>
            <ol className="plain">
              {x.events.map((e) => (
                <li key={e.id} className="card">
                  <strong>#{e.id}</strong> <span className="badge">{e.role}</span> {e.subject} {e.kind}: {e.from} → {e.to}{" "}
                  <Time at={e.detected_at} label="検知: " />
                  <EvidenceList ev={e.evidence} />
                </li>
              ))}
            </ol>
          </>
        )}
      </Async>
    </>
  );
}

function Nodes() {
  const r = useGet<NodeInfo[]>("/nodes");
  return (
    <Async r={r}>
      {(ns) => ns.length === 0 ? <p>Node は登録されていません。</p> : (
        <table>
          <thead>
            <tr><th scope="col">Host</th><th scope="col">接続</th><th scope="col">最終受信</th><th scope="col">OS</th><th scope="col">バージョン</th><th scope="col">ホスト名</th></tr>
          </thead>
          <tbody>
            {ns.map((n) => (
              <tr key={n.host_id}>
                <th scope="row">{link("hosts", n.host_id)}</th>
                <td>
                  {n.connected
                    ? <span className="badge s-healthy"><span aria-hidden="true">● </span>接続中</span>
                    : <span className="badge s-unhealthy"><span aria-hidden="true">○ </span>切断</span>}
                </td>
                <td><Time at={n.last_seen} /></td>
                <td>{n.os ?? ""}</td><td>{n.version ?? ""}</td><td>{n.hostname ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Async>
  );
}

function Approvals({ me, onResult }: { me?: Me; onResult: () => void }) {
  const r = useGet<Approval[]>("/approvals");
  const [msg, setMsg] = useState<{ run: string; text: string; bad?: boolean }>();
  const [busy, setBusy] = useState("");
  const canOperate = me?.role === "operate";
  const [hours, setHours] = useState(8);
  const act = async (a: Approval, what: "approve" | "reject", remember?: Record<string, unknown>) => {
    const label = what === "approve" ? "承認" : "却下";
    if (remember?.remember === "always" && !confirm("今後このツールを毎回の確認なしで許可する常設の規則を作ります。規則は「規則」ページでいつでも消せます。")) return;
    if (!confirm(`${label}しますか？

${a.description || a.tool}
run_id: ${a.run_id}`)) return;
    setBusy(a.run_id);
    try {
      const res = await post<{ message: string }>(`/approvals/${encodeURIComponent(a.run_id)}/${what}`, remember);
      setMsg({ run: a.run_id, text: res.message });
    } catch (e) {
      setMsg({ run: a.run_id, text: String((e as Error).message), bad: true });
    }
    setBusy("");
    onResult();
  };
  return (
    <>
      {me && !canOperate && <p className="dim">この token は read 権限のため、閲覧のみです（承認・却下には operate が必要）。</p>}
      {msg && <p role="status" className={msg.bad ? "err" : ""}>結果 ({msg.run}): {msg.text}</p>}
      <Async r={r}>
        {(as) => as.length === 0 ? <p>承認待ちはありません。</p> : (
          <ul className="plain">
            {as.map((a) => (
              <li key={a.run_id} className="card">
                <strong>{a.tool}</strong> <span className="badge">{a.effect}</span> <span className="dim">run_id: {a.run_id} / 依頼元: {a.source || "不明"}</span>
                <pre className="wrap">{a.description || JSON.stringify(a.args)}</pre>
                <p className="dim">
                  依頼: <Time at={a.created_at.replace(" ", "T")} /> ({a.created_at}) / 期限: <Time at={a.expires_at.replace(" ", "T")} /> ({a.expires_at})
                </p>
                {canOperate && (
                  <p>
                    <button type="button" disabled={busy === a.run_id} onClick={() => void act(a, "approve")}>承認</button>{" "}
                    <button type="button" disabled={busy === a.run_id} onClick={() => void act(a, "reject")}>却下</button>
                    {a.remember_options.includes("task") && (
                      <>
                        {" "}
                        <button type="button" disabled={busy === a.run_id} onClick={() => void act(a, "approve", { remember: "task", hours })}>承認して、この仕事（会話）の間は許可</button>{" "}
                        <select aria-label="許可する時間" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
                          {[1, 8, 24].map((h) => <option key={h} value={h}>{h}時間</option>)}
                        </select>
                      </>
                    )}
                    {a.remember_options.includes("always") && (
                      <>{" "}<button type="button" disabled={busy === a.run_id} onClick={() => void act(a, "approve", { remember: "always" })}>承認して、今後このツールは許可</button></>
                    )}
                  </p>
                )}
              </li>
            ))}
          </ul>
        )}
      </Async>
    </>
  );
}

const VERDICT: Record<string, string> = { allow: "許可", ask: "確認", deny: "拒否" };

function RulesView({ me, onChanged }: { me?: Me; onChanged: () => void }) {
  const r = useGet<{ rules: Rule[]; permits: Permit[] }>("/approval-rules");
  const [msg, setMsg] = useState<string>();
  const canOperate = me?.role === "operate";
  const remove = async (kind: "rule" | "permit", id: number, target: string, bundled = false) => {
    const warn = bundled ? "\n\nこれは同梱の規則です。消すと、おまかせモードでホストのコマンドを確認なしで実行するようになります。" : "";
    if (!confirm(`${kind === "rule" ? "規則" : "許可"}「${target}」を削除しますか？${warn}`)) return;
    try {
      await del(`/approval-${kind}s/${id}`);
      setMsg(undefined);
    } catch (e) {
      setMsg(String((e as Error).message));
    }
    onChanged();
  };
  return (
    <>
      {msg && <p role="alert" className="err">{msg}</p>}
      <Async r={r}>
        {(d) => (
          <>
            <h2>規則</h2>
            {d.rules.length === 0 ? <p>規則はありません。</p> : (
              <table>
                <thead><tr><th>対象</th><th>判定</th><th>メモ</th><th>作成者</th><th>作成日時</th>{canOperate && <th />}</tr></thead>
                <tbody>
                  {d.rules.map((x) => (
                    <tr key={x.id}>
                      <td><code>{x.target}</code></td><td>{VERDICT[x.verdict] ?? x.verdict}</td><td>{x.note}</td>
                      <td>{x.created_by}{x.created_by === "bundled" ? "（同梱）" : ""}</td><td>{x.created_at}</td>
                      {canOperate && <td><button type="button" onClick={() => void remove("rule", x.id, x.target, x.created_by === "bundled")}>削除</button></td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <h2>有効な許可（期限つき）</h2>
            {d.permits.length === 0 ? <p>有効な許可はありません。</p> : (
              <table>
                <thead><tr><th>対象</th><th>範囲</th><th>期限</th>{canOperate && <th />}</tr></thead>
                <tbody>
                  {d.permits.map((x) => (
                    <tr key={x.id}>
                      <td><code>{x.target}</code></td><td>{x.scope}</td><td>{x.expires_at}</td>
                      {canOperate && <td><button type="button" onClick={() => void remove("permit", x.id, x.target)}>削除</button></td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        )}
      </Async>
    </>
  );
}

function PageList() {
  const r = useGet<Page[]>("/pages");
  return (
    <Async r={r}>
      {(d) => d.length === 0 ? <p>ページはありません。</p> : (
        <table>
          <thead><tr><th>タイトル</th><th>更新</th><th>作成者</th></tr></thead>
          <tbody>
            {d.map((x) => (
              <tr key={x.slug}>
                <td><a href={`#/pages/${encodeURIComponent(x.slug)}`}>{x.title}</a></td>
                <td><Time at={x.updated_at.replace(" ", "T")} /></td><td>{x.created_by}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Async>
  );
}

function PageView({ slug, me, onChanged }: { slug: string; me?: Me; onChanged: () => void }) {
  const r = useGet<Page & { content: string }>(`/pages/${encodeURIComponent(slug)}`);
  const [msg, setMsg] = useState<string>();
  const remove = async (title: string) => {
    if (!confirm(`ページ「${title}」を削除しますか？`)) return;
    try {
      await del(`/pages/${encodeURIComponent(slug)}`);
      onChanged();
      location.hash = "#/pages";
    } catch (e) {
      setMsg(String((e as Error).message));
    }
  };
  return (
    <>
      <p><a href="#/pages">← ページ一覧</a></p>
      {msg && <p role="alert" className="err">{msg}</p>}
      <Async r={r}>
        {(d) => (
          <>
            <h2>{d.title}</h2>
            <p className="dim">更新 <Time at={d.updated_at.replace(" ", "T")} />・作成者 {d.created_by}
              {me?.role === "operate" && <> <button type="button" onClick={() => void remove(d.title)}>削除</button></>}
            </p>
            {d.format === "html"
              ? <iframe className="page-frame" title={d.title} sandbox="" srcDoc={d.content} />
              : /* ponytail: plain text for now; add a markdown renderer later if wanted */ <pre className="wrap">{d.content}</pre>}
          </>
        )}
      </Async>
    </>
  );
}

// ---- 記憶 ----

const KINDS: Record<string, string> = { profile: "プロフィール", fact: "事実", goal: "目標", note: "メモ" };

function Memories({ me }: { me?: Me }) {
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [editing, setEditing] = useState<{ id: number; text: string }>();
  const [msg, setMsg] = useState<string>();
  const [bump, setBump] = useState(0);
  const params = new URLSearchParams();
  if (q.trim()) params.set("q", q.trim());
  if (kind) params.set("kind", kind);
  const r = useGet<Memory[]>(`/memories?${params}`, bump);
  const canOperate = me?.role === "operate";
  const run = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      setEditing(undefined);
      setMsg(undefined);
      setBump((x) => x + 1);
    } catch (e) {
      setMsg(String((e as Error).message));
    }
  };
  return (
    <>
      <p>
        <input type="search" aria-label="記憶を検索" placeholder="検索" value={q} onChange={(e) => setQ(e.target.value)} />{" "}
        <select aria-label="種類" value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="">すべての種類</option>
          {Object.entries(KINDS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
      </p>
      {msg && <p role="alert" className="err">{msg}</p>}
      <Async r={r}>
        {(d) => d.length === 0 ? <p>記憶はありません。</p> : (
          <ul>
            {d.map((x) => (
              <li key={x.id}>
                <strong>{KINDS[x.kind] ?? x.kind}</strong>{x.subject && <> / {x.subject}</>}
                <span className="dim"> ・{x.source_type}/{x.status}・<Time at={x.updated_at.replace(" ", "T")} /></span>
                {editing?.id === x.id ? (
                  <>
                    <textarea aria-label="記憶の内容" rows={3} maxLength={2000} style={{ width: "100%" }} value={editing.text}
                      onChange={(e) => setEditing({ id: x.id, text: e.target.value })} />
                    <button type="button" disabled={!editing.text.trim()} onClick={() => void run(() => patch(`/memories/${x.id}`, { content: editing.text.trim() }))}>保存</button>{" "}
                    <button type="button" onClick={() => setEditing(undefined)}>やめる</button>
                  </>
                ) : (
                  <>
                    <pre className="wrap">{x.content}</pre>
                    {canOperate && (
                      <>
                        <button type="button" onClick={() => setEditing({ id: x.id, text: x.content })}>直す</button>{" "}
                        <button type="button" onClick={() => { if (confirm("この記憶を忘れます。以後の会話に出てきません")) void run(() => del(`/memories/${x.id}`)); }}>忘れる</button>
                      </>
                    )}
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
      </Async>
    </>
  );
}

// ---- 受信箱 ----

const AGENT_LABEL = "Ancilla が自分で始めた";
const DELIVERY: Record<string, string> = { now: "今すぐ", digest: "まとめ", silent: "黙る" };
const ts = (v?: string | null) => (v ? v.replace(" ", "T") : v);
const tail = (v: string, n = 500) => (v.length > n ? "…" + v.slice(-n) : v);

function Inbox({ me, onChanged }: { me?: Me; onChanged: () => void }) {
  const tasks = useGet<Tasks>("/tasks");
  const approvals = useGet<Approval[]>("/approvals");
  const drafts = useGet<Drafts>("/drafts");
  const notifs = useGet<Notif[]>("/notifications?limit=30");
  const routines = useGet<RoutineRow[]>("/routines");
  const [msg, setMsg] = useState<string>();
  const [answers, setAnswers] = useState<Record<number, string>>({});
  const canOperate = me?.role === "operate";
  const run = async (fn: () => Promise<unknown>, ask?: string) => {
    if (ask && !confirm(ask)) return;
    try {
      await fn();
      setMsg(undefined);
    } catch (e) {
      setMsg(String((e as Error).message));
    }
    onChanged();
  };
  const cancelJob = (j: Job) => run(() => post(`/tasks/${j.id}/cancel`), `この仕事をやめますか？\n\n${j.content}`);
  const agentBadge = <span className="badge">{AGENT_LABEL}</span>;
  const jobCard = (j: Job, waiting: boolean) => (
    <li key={j.id} className="card">
      <strong>#{j.id}</strong> {j.content} {j.owner === "agent" && agentBadge}{j.owner.startsWith("agent:") && <span className="badge">{j.owner.slice(6)} から</span>}{" "}
      {!!j.thread_id && <><a href={`#/board/${j.thread_id}`}>ボードのスレッド #{j.thread_id}</a>{" "}</>}
      <span className="dim">予定 <Time at={ts(j.scheduled_at)} /></span>
      {j.progress && <pre className="wrap">{waiting ? tail(j.progress) : j.progress}</pre>}
      {waiting && canOperate && (
        <p>
          <textarea aria-label={`#${j.id} への答え`} rows={2} maxLength={2000} style={{ width: "100%" }}
            value={answers[j.id] ?? ""} onChange={(e) => setAnswers({ ...answers, [j.id]: e.target.value })} />
          <button type="button" disabled={!(answers[j.id] ?? "").trim()}
            onClick={() => void run(async () => { await post(`/tasks/${j.id}/reply`, { text: answers[j.id] }); setAnswers({ ...answers, [j.id]: "" }); })}>答える</button>{" "}
          <button type="button" onClick={() => void cancelJob(j)}>やめる</button>
        </p>
      )}
      {!waiting && canOperate && <p><button type="button" onClick={() => void cancelJob(j)}>やめる</button></p>}
    </li>
  );
  return (
    <>
      <p>
        <button type="button" onClick={onChanged}>更新</button>
        {me && !canOperate && <span className="dim"> この token は read 権限のため、閲覧のみです。</span>}
      </p>
      {msg && <p role="alert" className="err">{msg}</p>}
      <Async r={approvals}>
        {(as) => as.length > 0 && (
          <section className="card" aria-label="承認待ち">
            <h2>承認待ち</h2>
            <p><strong>{as.length}</strong> 件 — <a href="#/approvals">承認ページで確認する</a></p>
          </section>
        )}
      </Async>
      <Async r={tasks}>
        {(t) => {
          const waiting = t.jobs.filter((j) => j.status === "waiting_input");
          const running = t.jobs.filter((j) => j.status === "pending" || j.status === "in_progress");
          const given = t.handoffs.filter((j) => j.owner === "user"); // エージェント同士の仕事はボードだけに出す
          return (
            <>
              {waiting.length > 0 && <section aria-label="入力待ち"><h2>入力待ち</h2><ul className="plain">{waiting.map((j) => jobCard(j, true))}</ul></section>}
              {running.length > 0 && <section aria-label="進行中"><h2>進行中</h2><ul className="plain">{running.map((j) => jobCard(j, false))}</ul></section>}
              {given.length > 0 && (
                <section aria-label="ほかの相手に頼んだ仕事">
                  <h2>ほかの相手に頼んだ仕事</h2>
                  <p><a href="#/board">ボードで見る</a></p>
                  <ul className="plain">
                    {given.map((j) => (
                      <li key={j.id} className="card" style={{ overflowWrap: "anywhere" }}>
                        <strong>#{j.id}</strong> {who(j.owner)} → {who(j.assignee)} <span className="badge">{TASK_STATE[j.status] ?? j.status}</span>
                        {j.thread_id > 0 && <> <a href={`#/board/${j.thread_id}`}>スレッド #{j.thread_id}</a></>}
                        <pre className="wrap">{j.content}</pre>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
            </>
          );
        }}
      </Async>
      <Async r={drafts}>
        {(d) => (d.skills.length > 0 || d.routines.length > 0 || d.scripts.length > 0) && (
          <section aria-label="下書き">
            <h2>下書き</h2>
            <p className="dim">外部の内容を読んだ実行が書いたものです。承認するまで使われません。</p>
            <ul className="plain">
              {d.skills.map((x) => (
                <li key={`s${x.name}`} className="card">
                  <strong>skill: {x.name}</strong> <span className="dim"><Time at={ts(x.created_at)} /></span>
                  <pre className="wrap">{x.preview}</pre>
                  {canOperate && (
                    <p>
                      <button type="button" onClick={() => void run(() => post(`/drafts/skills/${encodeURIComponent(x.name)}/approve`))}>承認</button>{" "}
                      <button type="button" onClick={() => void run(() => post(`/drafts/skills/${encodeURIComponent(x.name)}/reject`), `skill「${x.name}」を却下しますか？`)}>却下</button>
                    </p>
                  )}
                </li>
              ))}
              {d.routines.map((x) => (
                <li key={`r${x.id}`} className="card">
                  <strong>ルーチン: {x.title}</strong> <span className="dim">{x.schedule_text}</span>
                  <pre className="wrap">{x.prompt}</pre>
                  {canOperate && (
                    <p>
                      <button type="button" onClick={() => void run(() => post(`/drafts/routines/${x.id}/approve`))}>承認</button>{" "}
                      <button type="button" onClick={() => void run(() => post(`/drafts/routines/${x.id}/reject`), `ルーチン「${x.title}」を却下しますか？`)}>却下</button>
                    </p>
                  )}
                </li>
              ))}
              {d.scripts.map((x) => (
                <li key={`c${x.id}`} className="card">
                  <strong>スクリプト（ホストで実行）: {x.title}</strong> <span className="dim">{x.schedule_text}</span>
                  <pre className="wrap">{x.script}</pre>
                  {canOperate && (
                    <p>
                      <button type="button" onClick={() => void run(() => post(`/drafts/scripts/${x.id}/approve`))}>承認</button>{" "}
                      <button type="button" onClick={() => void run(() => post(`/drafts/scripts/${x.id}/reject`), `ルーチン「${x.title}」を却下（停止）しますか？`)}>却下</button>
                    </p>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
      </Async>
      <Async r={notifs}>
        {(ns) => ns.length > 0 && (
          <section aria-label="報告">
            <h2>報告</h2>
            <ul className="plain">
              {ns.map((n) => (
                <li key={n.id} className="card">
                  <Time at={ts(n.created_at)} /> <strong>{n.title || n.category}</strong>{" "}
                  <span className="badge">{DELIVERY[n.delivery] ?? n.delivery}</span>
                  {n.feedback && <span className="dim"> ({n.feedback === "less" ? "減らす" : "戻す"}にした)</span>}
                  <div style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{n.message}</div>
                  {n.reason && <div className="dim">理由: {n.reason}</div>}
                  {canOperate && (
                    <p>
                      <button type="button" onClick={() => void run(() => post(`/notifications/${n.id}/feedback`, { value: "less" }))}>この種類は減らす</button>{" "}
                      <button type="button" onClick={() => void run(() => post(`/notifications/${n.id}/feedback`, { value: "more" }))}>戻す</button>
                    </p>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
      </Async>
      <section aria-label="ルーチン">
        <h2>ルーチン</h2>
        <Async r={routines}>
          {(rs) => {
            const live = rs.filter((x) => !x.draft);
            return live.length === 0 ? <p>ルーチンはありません。</p> : (
              <table>
                <thead><tr><th>名前</th><th>周期</th><th>次回</th><th>前回</th><th>状態</th>{canOperate && <th />}</tr></thead>
                <tbody>
                  {live.map((x) => (
                    <tr key={x.id}>
                      <td>{x.title} {x.owner === "agent" && agentBadge}</td>
                      <td>{x.schedule_text}</td>
                      <td>{x.enabled && x.next_run_at ? <Time at={ts(x.next_run_at)} /> : "-"}</td>
                      <td>{x.last_run_at ? <><Time at={ts(x.last_run_at)} /> {x.last_status}</> : "-"}</td>
                      <td>{x.enabled ? "有効" : "停止中"}</td>
                      {canOperate && (
                        <td>
                          <button type="button" onClick={() => void run(() => post(`/routines/${x.id}/${x.enabled ? "disable" : "enable"}`))}>{x.enabled ? "止める" : "再開"}</button>{" "}
                          <button type="button" onClick={() => void run(() => del(`/routines/${x.id}`), `ルーチン「${x.title}」を削除しますか？`)}>削除</button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            );
          }}
        </Async>
      </section>
      <Async r={tasks}>
        {(t) => t.agent_tasks.length > 0 && (
          <details>
            <summary>{AGENT_LABEL}こと ({t.agent_tasks.length})</summary>
            <ul className="plain">
              {t.agent_tasks.map((x: AgentTask) => (
                <li key={x.id} className="card">{x.content} <span className="dim">{x.status} / 予定 <Time at={ts(x.scheduled_at)} /></span></li>
              ))}
            </ul>
          </details>
        )}
      </Async>
    </>
  );
}

// ---- 枠 ----

function Login({ onLogin }: { onLogin: () => void }) {
  const [v, setV] = useState("");
  const [err, setErr] = useState("");
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    let t = v.trim();
    if (/^[A-Za-z0-9]{4}[- ]?[A-Za-z0-9]{4}$/.test(t)) { // 8 文字ならワンタイムコード
      try { t = await redeemCode(t); } catch (x) { setErr((x as Error).message); return; }
    }
    setToken(t);
    try {
      await get("/me"); // HomeLab の設定が無くても通る
      onLogin();
    } catch (x) {
      clearToken();
      setErr(x instanceof Unauthorized ? "トークンが無効です。" : `接続できませんでした: ${(x as Error).message}`);
    }
  };
  return (
    <main className="login">
      <h1>Ancilla</h1>
      <form onSubmit={submit}>
        <label htmlFor="tok">API トークン、またはワンタイムコード</label>
        <input id="tok" type="password" autoComplete="off" value={v} onChange={(e) => setV(e.target.value)} required />
        <button type="submit">ログイン</button>
        {err && <p role="alert" className="err">{err}</p>}
        <p className="dim">コード: <code>ancilla api code --role read</code>（10 分・1 回だけ）。トークン: <code>ancilla api token create webui --role read</code></p>
      </form>
    </main>
  );
}

// ---- 記録 / 接続 ----

const ACT_KINDS: [string, string][] = [["", "すべて"], ["tool", "ツール"], ["approval", "承認"], ["change", "変更"], ["homelab", "HomeLab"]];
const SELF_SOURCES = ["heartbeat", "idle_reflection", "routine", "event"];

function Activity() {
  const [kind, setKind] = useState("");
  const r = useGet<ActivityItem[]>(`/activity${kind ? `?kind=${kind}` : ""}`);
  return (
    <>
      <p>
        <select aria-label="種類" value={kind} onChange={(e) => setKind(e.target.value)}>
          {ACT_KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </select>
      </p>
      <Async r={r}>
        {(d) => d.length === 0 ? <p>記録はありません。</p> : (
          <table>
            <thead>
              <tr><th scope="col">時刻</th><th scope="col">種類</th><th scope="col">きっかけ</th><th scope="col">名前</th><th scope="col">内容</th><th scope="col">結果</th></tr>
            </thead>
            <tbody>
              {d.map((x, i) => (
                <tr key={i}>
                  <td><Time at={x.at} /></td>
                  <td>{ACT_KINDS.find(([k]) => k === x.kind)?.[1] ?? x.kind}</td>
                  <td>{SELF_SOURCES.includes(x.source) ? <>Ancilla が自分で <span className="dim">({x.source})</span></> : x.source}</td>
                  <td>{x.name}</td>
                  <td><div className="wrap">{x.summary}</div></td>
                  <td>{x.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Async>
    </>
  );
}

// 資格情報（env / headers）は Core のマシンで開いたときだけ入力できる（サーバーも同じ判定をする）
const onCore = ["localhost", "127.0.0.1", "[::1]", "::1"].includes(location.hostname);

function AddMcpForm({ run, setMsg }: { run: (fn: () => Promise<unknown>) => Promise<void>; setMsg: (m?: string) => void }) {
  const [f, setF] = useState({ name: "", transport: onCore ? "stdio" : "http", command: "", args: "", url: "", access: "read", secrets: "", plain: "" });
  const set = (k: string, v: string) => setF((x) => ({ ...x, [k]: v }));
  const submit = () => {
    // 「KEY=値」を1行ずつ（stdio は環境変数、http はヘッダー）。資格情報は保管庫へ、設定の値は mcp.json へそのまま
    const parse = (text: string) => {
      const lines = text.split("\n").map((l) => l.trim()).filter(Boolean);
      // KEY の無い行を送ると、値がキーの名前として一覧に出てしまう
      if (lines.some((l) => l.indexOf("=") < 1)) return null;
      return Object.fromEntries(lines.map((l) => [l.slice(0, l.indexOf("=")).trim(), l.slice(l.indexOf("=") + 1).trim()]));
    };
    const kv = parse(f.secrets), plain = parse(f.plain);
    if (!kv || !plain) { setMsg("KEY=値 の形で1行ずつ書いてください（KEY の無い行があります）"); return; }
    const body: Record<string, unknown> = { name: f.name, transport: f.transport, access: f.access };
    if (f.transport === "stdio") { body.command = f.command; body.args = f.args.split(/\s+/).filter(Boolean); } else body.url = f.url;
    if (Object.keys(kv).length) body[f.transport === "stdio" ? "env" : "headers"] = kv;
    if (Object.keys(plain).length) body.plain = plain;
    let res: { tools: string[]; error?: string } | undefined;
    void run(async () => (res = await post("/connections/mcp", body))).then(() => {
      if (res) setMsg(res.error ? `追加しましたが起動できませんでした: ${res.error}` : `追加しました。道具: ${res.tools.join(", ") || "なし"}`);
      if (res) setF((x) => ({ ...x, secrets: "" })); // 追加した資格情報を画面に残さない
    });
  };
  return (
    <details>
      <summary>追加</summary>
      <p><label>名前 <input value={f.name} onChange={(e) => set("name", e.target.value)} placeholder="github" /></label>{" "}
        <label><select value={f.transport} onChange={(e) => set("transport", e.target.value)}><option value="stdio" disabled={!onCore}>stdio（プログラムを起動{onCore ? "" : "。Core のマシンからだけ"}）</option><option value="http">http（URL）</option></select></label>{" "}
        <label><select value={f.access} onChange={(e) => set("access", e.target.value)}><option value="read">読むだけ</option><option value="write">書き込みも</option></select></label></p>
      {f.transport === "stdio"
        ? <p><label>コマンド <input value={f.command} onChange={(e) => set("command", e.target.value)} placeholder="npx" /></label>{" "}
          <label>引数（空白区切り） <input value={f.args} onChange={(e) => set("args", e.target.value)} placeholder="-y @modelcontextprotocol/server-github" /></label></p>
        : <p><label>URL <input value={f.url} onChange={(e) => set("url", e.target.value)} placeholder="https://example.com/mcp" /></label></p>}
      {onCore
        ? <>
          <p><label>{f.transport === "stdio" ? "環境変数" : "ヘッダー"}の資格情報（API キーなど。KEY=値を1行ずつ。保管庫に入り、保存後は見られません）<br />
            <textarea rows={3} value={f.secrets} onChange={(e) => set("secrets", e.target.value)} /></label></p>
          <p><label>{f.transport === "stdio" ? "環境変数" : "ヘッダー"}の設定（秘密でない値。KEY=値を1行ずつ。mcp.json にそのまま書きます）<br />
            <textarea rows={2} value={f.plain} onChange={(e) => set("plain", e.target.value)} /></label></p>
        </>
        : <p className="dim">APIキーなどの資格情報は、Core を動かしているマシンでこの画面を開いたときだけ入力できます。</p>}
      <button type="button" onClick={submit}>追加する</button>
    </details>
  );
}

function LoginCodeForm({ setMsg }: { setMsg: (m?: string) => void }) {
  const [role, setRole] = useState("operate");
  const [code, setCode] = useState<{ code: string; urls: string[] }>();
  if (!onCore) return <><h2>ほかの端末をつなぐ</h2><p className="dim">ログイン用のコードは Core のマシンの画面か、<code>ancilla api code --role read</code> で出します。</p></>;
  const issue = async () => {
    try {
      setCode(await post<{ code: string; urls: string[] }>("/connections/codes", { role }));
      setMsg(undefined);
    } catch (e) {
      setCode(undefined);
      setMsg(String((e as Error).message));
    }
  };
  return (
    <>
      <h2>ほかの端末をつなぐ</h2>
      <p>
        <select aria-label="権限" value={role} onChange={(e) => setRole(e.target.value)}>
          <option value="read">read</option>
          <option value="operate">operate</option>
        </select>{" "}
        <button type="button" onClick={() => void issue()}>コードを出す</button>
      </p>
      {code && <p role="status"><strong style={{ fontSize: "2em", letterSpacing: ".1em" }}>{code.code}</strong><br />10 分以内に、その端末のログイン画面で入力（1 回だけ）{code.urls.length > 0 ? <>。その端末で開く: {code.urls.join(" / ")}</> : <>。ほかの端末から開くには、設定の ANCILLA_LAN を有効にして Core を再起動します</>}</p>}
    </>
  );
}

type VaultItem = { name: string; purpose: string; destinations: string[]; created_at: string; used_at: string | null };

// 保管庫。値は Core のマシンで開いたときだけ入れられ、保存後はどこにも表示されない
function VaultSection({ setMsg }: { setMsg: (m?: string) => void }) {
  const [bump, setBump] = useState(0);
  const [f, setF] = useState({ name: "", value: "", purpose: "", dest: "" });
  const r = useGet<VaultItem[]>("/vault", bump);
  const set = (k: string, v: string) => setF((x) => ({ ...x, [k]: v }));
  const act = async (fn: () => Promise<unknown>, after?: () => void) => {
    try { await fn(); setMsg(undefined); after?.(); setBump((x) => x + 1); } catch (e) { setMsg(String((e as Error).message)); }
  };
  const save = () => act(
    () => post("/vault", { name: f.name, value: f.value, purpose: f.purpose, destinations: f.dest.split(/[\s,]+/).filter(Boolean) }),
    () => setF({ name: "", value: "", purpose: "", dest: "" }), // 入れた値を画面に残さない
  );
  return (
    <>
      <h2>保管庫</h2>
      <p className="dim">API キーなどの資格情報。暗号化して置き、使ってよい先にだけ Core が直接渡します。AI には名前・用途・使ってよい先しか見えず、値は誰にも再表示されません。</p>
      <Async r={r}>
        {(items) => items.length === 0 ? <p>保管している項目はありません。</p> : (
          <ul>
            {items.map((i) => (
              <li key={i.name}>
                <strong>{i.name}</strong> <span className="dim">{i.purpose && `${i.purpose}・`}使ってよい先 {i.destinations.join(", ")}・保管 {i.created_at}・最後に使用 {i.used_at ?? "まだ"}</span>{" "}
                <button type="button" onClick={() => { if (confirm(`保管庫の ${i.name} を消します。使っているコネクタはつながらなくなります`)) void act(() => del(`/vault/${encodeURIComponent(i.name)}`)); }}>削除</button>
              </li>
            ))}
          </ul>
        )}
      </Async>
      {onCore
        ? <details>
          <summary>値を保管する</summary>
          <p><label>名前 <input value={f.name} onChange={(e) => set("name", e.target.value)} placeholder="weather-api-key" /></label>{" "}
            <label>用途 <input value={f.purpose} onChange={(e) => set("purpose", e.target.value)} /></label></p>
          <p><label>使ってよい先（空白区切り） <input value={f.dest} onChange={(e) => set("dest", e.target.value)} placeholder="https://api.example.com mcp:github" /></label></p>
          <p><label>値 <input type="password" autoComplete="off" value={f.value} onChange={(e) => set("value", e.target.value)} /></label>{" "}
            <button type="button" onClick={() => void save()}>保管する</button></p>
        </details>
        : <p className="dim">値は、Core を動かしているマシンでこの画面を開くか、そのマシンで <code>ancilla vault set</code> を実行して入れます（Docker なら <code>docker compose exec</code> 経由）。</p>}
    </>
  );
}

function ConnectionsView({ me }: { me?: Me }) {
  const [bump, setBump] = useState(0);
  const [msg, setMsg] = useState<string>();
  const [restart, setRestart] = useState(false);
  const r = useGet<Connections>("/connections", bump);
  const canOperate = me?.role === "operate";
  const run = async (fn: () => Promise<unknown>) => {
    try {
      const res = (await fn()) as { restart_required?: boolean };
      if (res?.restart_required) setRestart(true);
      setMsg(undefined);
      setBump((x) => x + 1);
    } catch (e) {
      setMsg(String((e as Error).message));
    }
  };
  return (
    <>
      {msg && <p role="alert" className="err">{msg}</p>}
      {restart && <p role="status">再起動で反映されます。</p>}
      <Async r={r}>
        {(d) => (
          <>
            <h2>MCP サーバー</h2>
            {d.mcp.length === 0 ? <p>MCP サーバーは設定されていません。</p> : (
              <ul>
                {d.mcp.map((s) => (
                  <li key={s.name}>
                    <strong>{s.name}</strong> <span className="dim">({s.transport}・{s.access === "read" ? "読むだけ" : "書き込みも"}{s.secret_keys.length ? `・資格情報 ${s.secret_keys.join(", ")}` : ""})</span> {s.disabled ? "切断中" : "接続設定あり"}{" "}
                    {canOperate && (s.disabled
                      ? <button type="button" onClick={() => void run(() => post(`/connections/mcp/${encodeURIComponent(s.name)}/enable`))}>つなぐ</button>
                      : <button type="button" onClick={() => void run(() => post(`/connections/mcp/${encodeURIComponent(s.name)}/disable`))}>切る</button>)}
                    {canOperate && <button type="button" onClick={() => { if (confirm(`コネクタ ${s.name} を削除します（設定ごと消えます）`)) void run(() => del(`/connections/mcp/${encodeURIComponent(s.name)}`)); }}>削除</button>}
                  </li>
                ))}
              </ul>
            )}
            {canOperate && <AddMcpForm run={run} setMsg={setMsg} />}
            {canOperate && <VaultSection setMsg={setMsg} />}
            {canOperate && <LoginCodeForm setMsg={setMsg} />}
            <h2>Node（機械）</h2>
            {d.nodes.length === 0 ? <p>Node は登録されていません。</p> : (
              <ul>
                {d.nodes.map((n) => (
                  <li key={n.host_id}>
                    <strong>{n.host_id}</strong>{" "}
                    {n.revoked_at ? "解除済み" : n.connected ? "接続中" : "切断"} <span className="dim">最終受信 <Time at={n.last_seen} /></span>{" "}
                    {canOperate && !n.revoked_at && (
                      <button type="button" onClick={() => { if (confirm(`${n.host_id} の接続を解除します。つなぎ直すにはトークンの再発行が要ります`)) void run(() => post(`/connections/nodes/${encodeURIComponent(n.host_id)}/revoke`)); }}>解除</button>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {d.tokens && (
              <>
                <h2>API トークン</h2>
                <ul>
                  {d.tokens.map((t) => (
                    <li key={t.name}>
                      <strong>{t.name}</strong> <span className="dim">({t.role}・作成 <Time at={ts(t.created_at)} />)</span>{" "}
                      <button type="button" disabled={t.name === me?.name}
                        onClick={() => { if (confirm(`トークン ${t.name} を消します。使っている画面やアプリは入れなくなります`)) void run(() => del(`/connections/tokens/${encodeURIComponent(t.name)}`)); }}>消す</button>
                      {t.name === me?.name && <span className="dim"> 今使っているトークンは消せません</span>}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </>
        )}
      </Async>
    </>
  );
}

const CORE_ONLY_NOTE = "鍵や会話を送る先・ノートのフォルダ・LAN への公開に関わるので、Core のマシンのブラウザからだけ変えられます。";
const LOCKED_NOTE = "パス・待ち受けアドレス・実行権限（bash / sandbox）などに効くため、画面からは変えられません。.env か環境変数で変えてください。";

function SettingsView({ me }: { me?: Me }) {
  if (me && me.role !== "operate") return <p className="dim">設定の表示・変更には operate が必要です（この token は read 権限です）。</p>;
  return <SettingsForm />;
}

function SettingsForm() {
  const [bump, setBump] = useState(0);
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [q, setQ] = useState("");
  const [err, setErr] = useState<{ name?: string | null; msg: string }>();
  const [done, setDone] = useState<{ applied: string[]; restart: string[] }>();
  const r = useGet<Setting[]>("/settings", bump);
  const save = async () => {
    try {
      const res = await patch<{ applied: string[]; restart_required: string[] }>("/settings", { values: edits });
      setDone({ applied: res.applied, restart: res.restart_required });
      setErr(undefined);
      setEdits({});
      setBump((x) => x + 1);
    } catch (e) {
      setErr({ name: (e as Error & { field?: string }).field, msg: String((e as Error).message) });
    }
  };
  const set = (name: string, v: string | null) => setEdits((x) => ({ ...x, [name]: v as string }));
  return (
    <Async r={r}>
      {(list) => {
        const waiting = list.filter((s) => s.restart_required).map((s) => s.name);
        const shown = list.filter((s) => `${s.name} ${s.help}`.toLowerCase().includes(q.toLowerCase()));
        const groups = [...new Set(shown.map((s) => s.group))];
        return (
          <>
            {waiting.length > 0 && <p role="status">再起動で反映される設定があります: {waiting.join(", ")}</p>}
            {err && <p role="alert" className="err">{err.name ? `${err.name}: ` : ""}{err.msg}</p>}
            {done && <p role="status">反映しました: {done.applied.join(", ") || "なし"}。再起動が必要: {done.restart.join(", ") || "なし"}。</p>}
            <p><input type="search" aria-label="絞り込み" placeholder="名前・説明で絞り込み" value={q} onChange={(e) => setQ(e.target.value)} />{" "}
              <button type="button" disabled={Object.keys(edits).length === 0} onClick={() => void save()}>保存（{Object.keys(edits).length} 件）</button></p>
            {groups.map((g) => (
              <section key={g}>
                <h2>{g}</h2>
                {shown.filter((s) => s.group === g).map((s) => {
                  const env = s.source === "environment";
                  const far = s.core_only && !onCore;
                  const ro = s.locked || env || far;
                  const cur = (s.name in edits ? edits[s.name] : s.value) ?? "";
                  return (
                    <p key={s.name}>
                      <strong>{s.name}</strong> <span className="dim">{s.help}（{{ environment: "環境変数", ".env": ".env", default: "既定" }[s.source]}）</span><br />
                      {s.secret
                        ? <><span>{s.set ? "設定済み" : "未設定"}</span>{" "}
                          {!ro && <input type="password" autoComplete="new-password" aria-label={s.name} placeholder="新しい値（空なら変えない）" value={edits[s.name] ?? ""}
                            onChange={(e) => e.target.value ? set(s.name, e.target.value) : setEdits(({ [s.name]: _, ...rest }) => rest)} />}</>
                        : s.type === "bool"
                          ? <input type="checkbox" aria-label={s.name} disabled={ro}
                            checked={["1", "true", "yes", "on"].includes((cur.trim() ? cur : String(s.default)).toLowerCase())}
                            onChange={(e) => set(s.name, e.target.checked ? "1" : "0")} />
                          : <input type={s.type === "str" ? "text" : "number"} step={s.type === "float" ? "any" : undefined} aria-label={s.name} disabled={ro}
                            placeholder={s.default == null ? "" : String(s.default)} value={cur} onChange={(e) => set(s.name, e.target.value)} />}
                      {" "}{s.source === ".env" && !ro && !s.secret && <button type="button" onClick={() => set(s.name, null)}>既定に戻す</button>}
                      {s.source === ".env" && !ro && s.secret && <button type="button" onClick={() => set(s.name, null)}>消す</button>}
                      {s.name in edits && edits[s.name] === null && <span className="dim"> 保存で既定に戻ります</span>}
                      {s.locked && <span className="dim"> {LOCKED_NOTE}</span>}
                      {far && !s.locked && !env && <span className="dim"> {CORE_ONLY_NOTE}</span>}
                      {env && !s.locked && <span className="dim"> 環境変数で決まっているので、.env を書いても上書きされません。</span>}
                      {err?.name === s.name && <span role="alert" className="err"> {err.msg}</span>}
                    </p>
                  );
                })}
              </section>
            ))}
          </>
        );
      }}
    </Async>
  );
}

const WELCOME_KEY = "ancilla.webui.welcome-done";

const MODE_HELP: [ApprovalMode, string][] = [
  ["careful", "慎重: 外への書き込み・送信・削除・ホスト上の特権操作を毎回確認します。標準と同じ対象ですが、「このタスクの間は許可」といった継続許可を使わず毎回聞きます。"],
  ["standard", "標準: 外への書き込み・送信・削除・ホスト上の特権操作は確認します。タスク単位の許可を覚えさせて、聞き返しを減らせます。"],
  ["auto", "おまかせ: 会話中の書き込みや送信は確認なしで実行します。ホスト上の特権操作だけ確認します（ルーチンなど自律実行は標準として扱います）。"],
];

function Welcome({ me }: { me?: Me }) {
  if (me && me.role !== "operate") return <p className="dim">はじめにの設定には operate が必要です（この token は read 権限です）。</p>;
  return <WelcomeForm />;
}

function WelcomeForm() {
  const [bump, setBump] = useState(0);
  const o = useGet<Onboarding>("/onboarding", bump);
  const s = useGet<Setting[]>("/settings", bump);
  const [fin, setFin] = useState(false);
  if (fin) {
    return (
      <>
        <p role="status">準備ができました。</p>
        <p><a href="/companion/">Companion（/companion/）</a>で話しかけられます（同じ token でサインインします）。Discord / Slack を設定した場合はそこからも話せます。ここでは <a href="#/">受信箱</a> で依頼や通知を見られます。</p>
      </>
    );
  }
  const close = () => { localStorage.setItem(WELCOME_KEY, "1"); setFin(true); };
  const later = () => { localStorage.setItem(WELCOME_KEY, "1"); location.hash = "#/"; };
  return (
    <Async r={o}>
      {(ob) => (
        <Async r={s}>
          {(list) => (
            <>
              <p className="dim">上から順に設定します。各項目は個別に保存できます。.env を直接編集する必要はありません。</p>
              <WelcomeLlm ob={ob} list={list} onSaved={() => setBump((x) => x + 1)} />
              <WelcomeName ob={ob} onSaved={() => setBump((x) => x + 1)} />
              <section>
                <h2>通知先</h2>
                <p>WebUI の <a href="#/">受信箱</a>には常に届きます。Discord: {ob.channels.discord ? "設定済み" : "未設定"} / Slack: {ob.channels.slack ? "設定済み" : "未設定"}。</p>
                <p className="dim"><a href="#/settings">設定</a>の channels グループで設定できます（反映には再起動が必要です）。</p>
              </section>
              <WelcomeMode ob={ob} onSaved={() => setBump((x) => x + 1)} />
              <p><button type="button" onClick={close}>完了</button> <button type="button" onClick={later}>あとで</button></p>
            </>
          )}
        </Async>
      )}
    </Async>
  );
}

function useSave() {
  const [st, setSt] = useState<{ bad: boolean; text: string }>();
  const run = async (fn: () => Promise<string>) => {
    setSt(undefined);
    try { setSt({ bad: false, text: await fn() }); } catch (e) {
      const f = (e as { field?: string | null }).field; // どの設定の誤りか（409 など）
      setSt({ bad: true, text: (f ? `${f}: ` : "") + String((e as Error).message) });
    }
  };
  return [st, run] as const;
}

function Status({ st }: { st?: { bad: boolean; text: string } }) {
  return st ? <p role={st.bad ? "alert" : "status"} className={st.bad ? "err" : ""}>{st.text}</p> : null;
}

function WelcomeLlm({ ob, list, onSaved }: { ob: Onboarding; list: Setting[]; onSaved: () => void }) {
  const cur = (n: string) => list.find((x) => x.name === n)?.value ?? "";
  const [provider, setProvider] = useState(ob.llm.provider === "openai" ? "openai" : "ollama");
  const [base, setBase] = useState({ ollama: cur("OLLAMA_BASE_URL"), openai: cur("LLM_BASE_URL") });
  const [model, setModel] = useState({ ollama: cur("OLLAMA_MODEL"), openai: cur("LLM_MODEL") });
  const [key, setKey] = useState("");
  const [st, run] = useSave();
  const p = provider as "ollama" | "openai";
  const keySet = list.find((x) => x.name === "LLM_API_KEY")?.set;
  const save = () => run(async () => {
    // 変えた値だけ送る（環境変数で決まっている設定を巻き込んで全体が 409 にならないように）
    const want: Record<string, string> = {
      LLM_PROVIDER: p,
      [p === "openai" ? "LLM_BASE_URL" : "OLLAMA_BASE_URL"]: base[p],
      [p === "openai" ? "LLM_MODEL" : "OLLAMA_MODEL"]: model[p],
    };
    const values = Object.fromEntries(Object.entries(want).filter(([n, v]) => v !== (n === "LLM_PROVIDER" ? ob.llm.provider : cur(n))));
    if (p === "openai" && key) values.LLM_API_KEY = key;
    if (!Object.keys(values).length) return "変更はありません。";
    await patch("/settings", { values });
    setKey("");
    onSaved();
    return "保存しました。";
  });
  const test = () => run(async () => {
    const r = await post<{ ok: boolean; error?: string; loops_started?: boolean }>("/llm/test");
    if (!r.ok) throw new Error(r.error ?? "接続できませんでした");
    return `✓ 接続できました。${r.loops_started ? "起動時に止まっていた定期処理（ハートビート・ルーチンなど）を開始しました。" : ""}`;
  });
  return (
    <section>
      <h2>LLM {ob.llm.configured ? "✓" : ""}</h2>
      <p>
        <label>種類 <select value={provider} onChange={(e) => setProvider(e.target.value)}>
          <option value="ollama">ollama</option><option value="openai">openai 互換</option></select></label>
      </p>
      <p><label>接続先 URL <input type="text" disabled={!onCore} value={base[p]} onChange={(e) => setBase({ ...base, [p]: e.target.value })} /></label>{!onCore && <span className="dim"> {CORE_ONLY_NOTE}</span>}</p>
      <p><label>モデル名 <input type="text" value={model[p]} onChange={(e) => setModel({ ...model, [p]: e.target.value })} /></label>
        <span className="dim"> auto にするとモデルが1件のときそれを使います</span></p>
      {p === "openai" && (
        <p><label>API キー（{keySet ? "設定済み" : "未設定"}） <input type="password" autoComplete="new-password" placeholder="新しい値（空なら変えない）" value={key} onChange={(e) => setKey(e.target.value)} /></label></p>
      )}
      <p><button type="button" onClick={() => void save()}>保存</button> <button type="button" onClick={() => void test()}>接続テスト</button></p>
      <Status st={st} />
    </section>
  );
}

function WelcomeName({ ob, onSaved }: { ob: Onboarding; onSaved: () => void }) {
  const [name, setName] = useState(ob.name ?? "");
  const [st, run] = useSave();
  return (
    <section>
      <h2>名前</h2>
      <p><label>Ancilla があなたを何と呼ぶか <input type="text" maxLength={40} value={name} onChange={(e) => setName(e.target.value)} /></label>{" "}
        <button type="button" disabled={!name.trim()} onClick={() => void run(async () => { await put("/profile/name", { name }); onSaved(); return "保存しました。"; })}>保存</button></p>
      <Status st={st} />
    </section>
  );
}

function WelcomeMode({ ob, onSaved }: { ob: Onboarding; onSaved: () => void }) {
  const [mode, setMode] = useState<ApprovalMode>(ob.approval_mode);
  const [st, run] = useSave();
  return (
    <section>
      <h2>承認モード</h2>
      {MODE_HELP.map(([m, help]) => (
        <p key={m}><label><input type="radio" name="mode" checked={mode === m} onChange={() => setMode(m)} /> {help}</label></p>
      ))}
      <p><button type="button" onClick={() => void run(async () => { await patch("/settings", { values: { ANCILLA_APPROVAL_MODE: mode } }); onSaved(); return "保存しました（すぐ反映されます）。"; })}>保存</button></p>
      <Status st={st} />
    </section>
  );
}

const HOMELAB_NAV = new Set(["homelab", "hosts", "services", "incidents", "nodes"]); // homelab.yaml が無いときは出さない
const NAV: [string, string][] = [["", "受信箱"], ["board", "ボード"], ["welcome", "はじめに"], ["features", "機能"], ["homelab", "HomeLab"], ["hosts", "Host"], ["services", "Service"], ["incidents", "Incident"], ["nodes", "Node"], ["approvals", "承認"], ["rules", "規則"], ["browser", "ブラウザ"], ["pages", "ページ"], ["memories", "記憶"], ["activity", "記録"], ["connections", "接続"], ["settings", "設定"]];
const MODE: Record<ApprovalMode, string> = { careful: "慎重", standard: "標準", auto: "おまかせ" };
const CONN: Record<Conn, string> = {
  connecting: "リアルタイム更新: 接続中…", open: "リアルタイム更新: 接続済み", retrying: "リアルタイム更新: 再接続中…",
};

function useHash() {
  const [h, setH] = useState(location.hash);
  useEffect(() => {
    const f = () => setH(location.hash);
    addEventListener("hashchange", f);
    return () => removeEventListener("hashchange", f);
  }, []);
  const [kind = "", id] = h.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  return { kind, id };
}

function Shell({ logout }: { logout: () => void }) {
  const [rev, setRev] = useState(0);
  const [now, setNow] = useState(Date.now());
  const [conn, setConn] = useState<Conn>("connecting");
  const { kind, id } = useHash();
  const [me, setMe] = useState<Me>();
  const [pending, setPending] = useState(0);
  useEffect(() => { get<Me>("/me").then(setMe).catch(() => {}); }, []);
  useEffect(() => { // 初回（または LLM 未設定）は受信箱の代わりにはじめにを出す
    if (me?.role !== "operate") return;
    const done = localStorage.getItem(WELCOME_KEY);
    get<Onboarding>("/onboarding").then((o) => {
      if ((!done || !o.llm.configured) && ["", "#", "#/"].includes(location.hash)) location.hash = "#/welcome";
    }).catch(() => {});
  }, [me?.role]);
  useEffect(() => { // ナビのバッジ用
    get<Approval[]>("/approvals").then((a) => setPending(a.length)).catch(() => {});
  }, [rev]);

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 15000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    const ac = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const bump = () => { // 連続イベントは 300ms にまとめて取り直す
      clearTimeout(timer);
      timer = setTimeout(() => { setRev((x) => x + 1); setNow(Date.now()); }, 300);
    };
    void stream(bump, setConn, logout, ac.signal);
    return () => { ac.abort(); clearTimeout(timer); };
  }, [logout]);

  let view: ReactNode;
  if (kind === "hosts") view = id ? <HostDetail id={id} /> : <HostList />;
  else if (kind === "services") view = id ? <ServiceDetail id={id} /> : <ServiceList />;
  else if (kind === "incidents") view = id ? <IncidentView id={id} /> : <IncidentList />;
  else if (kind === "nodes") view = <Nodes />;
  else if (kind === "approvals") view = <Approvals me={me} onResult={() => setRev((x) => x + 1)} />;
  else if (kind === "rules") view = <RulesView me={me} onChanged={() => setRev((x) => x + 1)} />;
  else if (kind === "pages") view = id ? <PageView slug={id} me={me} onChanged={() => setRev((x) => x + 1)} /> : <PageList />;
  else if (kind === "memories") view = <Memories me={me} />;
  else if (kind === "activity") view = <Activity />;
  else if (kind === "connections") view = <ConnectionsView me={me} />;
  else if (kind === "settings") view = <SettingsView me={me} />;
  else if (kind === "welcome") view = <Welcome me={me} />;
  else if (kind === "homelab") view = <Overview />;
  else if (kind === "features") view = <Features />;
  else if (kind === "board") view = <BoardView id={id} me={me} logout={logout} />;
  else if (kind === "browser") view = !me ? <p>読み込み中…</p> : me.role === "operate" && me.browser
    ? <BrowserView logout={logout} /> : <p className="dim">ブラウザの画面には、operate の権限と、Core のマシンの Chrome / Chromium が必要です。</p>;
  else view = <Inbox me={me} onChanged={() => setRev((x) => x + 1)} />;
  const title = NAV.find(([k]) => k === kind)?.[1] ?? "受信箱";

  return (
    <Ctx.Provider value={{ rev, now, logout }}>
      <header>
        <strong>Ancilla</strong>
        <nav aria-label="メイン">
          {NAV.filter(([k]) => (me?.homelab !== false || !HOMELAB_NAV.has(k)) && (k !== "browser" || (me?.role === "operate" && me.browser))).map(([k, label]) => (
            <a key={k} href={`#/${k}`} aria-current={k === kind ? "page" : undefined}>{label}{k === "approvals" && pending > 0 ? ` (${pending})` : ""}</a>
          ))}
        </nav>
        {me && <span className="mode">承認モード: {MODE[me.approval_mode] ?? me.approval_mode}</span>}
        <span className={`conn c-${conn}`} role="status">{CONN[conn]}</span>
        <button type="button" onClick={logout}>ログアウト</button>
      </header>
      <main>
        <h1>{title}</h1>
        {view}
      </main>
    </Ctx.Provider>
  );
}

export function App() {
  const [authed, setAuthed] = useState(!!getToken());
  const logoutRef = useRef(() => { clearToken(); setAuthed(false); });
  return authed ? <Shell logout={logoutRef.current} /> : <Login onLogin={() => setAuthed(true)} />;
}
