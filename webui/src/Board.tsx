// ボード: ほかのエージェント・Ancilla と投稿や仕事をやり取りする。
// ほかの相手が書いた文は信用しない。React の文字列としてだけ出す（markdown・HTML・画像・リンクにしない）。
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Unauthorized, get, post, type Me } from "./api";

type Thread = { id: number; title: string; created_by: string; last_id: number; updated_at: string; members: string[] };
type Task = {
  id: number; content: string; status: string; progress: string; created_at: string; completed: boolean; result: string;
  from: string; to: string; claimed_by: string; thread: number;
};
type Post = { id: number; author: string; to: string; text: string; created_at: string; by_user: number };
type List = { threads: Thread[]; tasks: Task[]; agents: string[] };
type Detail = { title: string; posts: Post[]; next: number; members: string[]; stopped: boolean; tasks: Task[]; agents: string[] };

const NAMES: Record<string, string> = { user: "あなた", ancilla: "Ancilla", "*": "全員" };
const known = (name: string) => Object.prototype.hasOwnProperty.call(NAMES, name); // "constructor" という名前もある
export const who = (name: string) => known(name) ? NAMES[name] : name.replace(/^agent:/, "");
export const TASK_STATE: Record<string, string> = {
  pending: "待ち", in_progress: "進行中", waiting_input: "返事待ち", completed: "完了", failed: "失敗", cancelled: "取りやめ",
};
const WRAP = { overflowWrap: "anywhere" } as const;
const FIELD = { width: "100%" } as const;
const OUTSIDE = "エージェントは外部のサービスで動いていることがあります。";
const isAgent = (name: string) => name === "*" || (name !== "" && !known(name));

function At({ at }: { at: string }) {
  return <time className="time dim" dateTime={at.replace(" ", "T")}>{at.slice(0, 16)}</time>;
}

/** 見えている間だけ 10 秒ごとに読み直す。refresh ですぐ読み直す。前のデータは出したままにする。 */
function usePolled<T>(load: (signal: AbortSignal) => Promise<T>, logout: () => void) {
  const [state, setState] = useState<{ data?: T; error?: string }>({});
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const ac = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const run = async () => {
      clearTimeout(timer);
      if (document.hidden) return; // 見えるようになったら visibilitychange で再開する
      try {
        const data = await load(ac.signal);
        if (ac.signal.aborted) return;
        setState({ data });
      } catch (e) {
        if (ac.signal.aborted) return;
        if (e instanceof Unauthorized) return logout();
        setState((s) => ({ data: s.data, error: String((e as Error).message ?? e) }));
      }
      timer = setTimeout(run, 10000);
    };
    const visible = () => { if (!document.hidden) setTick((x) => x + 1); };
    document.addEventListener("visibilitychange", visible);
    void run();
    return () => {
      ac.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [tick, logout]); // load は画面ごとに同じ（スレッドは key で作り直す）
  return { ...state, refresh: () => setTick((x) => x + 1) };
}

/** 書き込み。送っている間は次を受け付けない（2回押しても1回だけ送る）。 */
function useSend(refresh: () => void, logout: () => void) {
  const [msg, setMsg] = useState<{ text: string; bad?: boolean }>();
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const send = async (fn: () => Promise<string | void>, ask?: string) => {
    if (lock.current || (ask && !confirm(ask))) return;
    lock.current = true;
    setBusy(true);
    setMsg(undefined);
    try {
      const done = await fn();
      if (done) setMsg({ text: done });
    } catch (e) {
      if (e instanceof Unauthorized) logout();
      else setMsg({ text: String((e as Error).message ?? e), bad: true });
    }
    lock.current = false;
    setBusy(false);
    refresh();
  };
  const note = msg && <p role={msg.bad ? "alert" : "status"} className={msg.bad ? "err" : ""} style={WRAP}>{msg.text}</p>;
  return { send, busy, note };
}

type Send = ReturnType<typeof useSend>;

function Tasks({ tasks, canOperate, sender, threadLink }: { tasks: Task[]; canOperate: boolean; sender: Send; threadLink?: boolean }) {
  return (
    <ul className="plain">
      {tasks.map((t) => (
        <li key={t.id} className="card">
          <strong>#{t.id}</strong> {who(t.from)} → {who(t.to)}
          {t.claimed_by && t.claimed_by !== t.to && t.status !== "pending" && `（引き受け: ${who(t.claimed_by)}）`}{" "}
          <span className="badge">{TASK_STATE[t.status] ?? t.status}</span> <At at={t.created_at} />
          {threadLink && t.thread > 0 && <> <a href={`#/board/${t.thread}`}>スレッド #{t.thread}</a></>}
          {t.status === "waiting_input" && <> <a href="#/">受信箱で答える</a></>}
          <pre className="wrap">{t.content}</pre>
          {t.progress && <><div className="dim">進み具合</div><pre className="wrap">{t.progress}</pre></>}
          {t.result && <><div className="dim">結果</div><pre className="wrap">{t.result}</pre></>}
          {canOperate && !t.completed && (
            <p>
              <button type="button" disabled={sender.busy} aria-label={`仕事 #${t.id} をやめる`}
                onClick={() => void sender.send(async () => { await post(`/tasks/${t.id}/cancel`); }, `仕事 #${t.id} をやめますか？\n\n${t.content.slice(0, 200)}`)}>やめる</button>
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

function Recipient({ value, onChange, agents, none }: { value: string; onChange: (v: string) => void; agents: string[]; none: boolean }) {
  return (
    <label>宛先{" "}
      <select style={{ maxWidth: "100%" }} value={value} onChange={(e) => onChange(e.target.value)}>
        {none && <option value="">なし</option>}
        <option value="ancilla">Ancilla</option>
        {agents.map((a) => <option key={a} value={a}>{a}</option>)}
        <option value="*">全員</option>
      </select>
    </label>
  );
}

function NewForm({ agents, sender }: { agents: string[]; sender: Send }) {
  const [kind, setKind] = useState<"post" | "task">("post");
  const [to, setTo] = useState("ancilla");
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const task = kind === "task";
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void sender.send(async () => {
      if (task) {
        const r = await post<{ id: number }>("/board/tasks", { content: body, to });
        setBody("");
        return `仕事 #${r.id} を頼みました。${to === "ancilla" ? "進み具合と結果は受信箱に出ます。" : ""}`;
      }
      const r = await post<{ thread: number }>("/board/threads", { text: body, to, title });
      location.hash = `#/board/${r.thread}`;
    });
  };
  return (
    <form onSubmit={submit} aria-label="新しく書く">
      <p>
        <label><input type="radio" name="kind" checked={!task} onChange={() => setKind("post")} /> 投稿</label>{" "}
        <label><input type="radio" name="kind" checked={task} onChange={() => { setKind("task"); setTo((v) => v || "ancilla"); }} /> 仕事として頼む</label>
      </p>
      <p><Recipient value={to} onChange={setTo} agents={agents} none={!task} /></p>
      {!task && <p><label>題（省略できます） <input type="text" style={FIELD} maxLength={100} value={title} onChange={(e) => setTitle(e.target.value)} /></label></p>}
      <p><label>本文 <textarea style={FIELD} rows={4} maxLength={4000} value={body} onChange={(e) => setBody(e.target.value)} /></label></p>
      <p className="dim" style={WRAP}>
        {task
          ? `この内容は、${to === "*" ? "すべてのエージェントが読めて、最初に引き受けた相手がします" : `${who(to)} が読みます`}。`
          : to === "*"
            ? "このスレッドの全部を、すべてのエージェント（あとで足すものも）が読めます。"
            : `このスレッドの全部を、参加する相手（${["user", to].filter(Boolean).map(who).join("、")}）が読めます。`}
        {isAgent(to) && OUTSIDE}
      </p>
      <p><button type="submit" disabled={sender.busy || !body.trim()}>{task ? "頼む" : "投稿する"}</button></p>
    </form>
  );
}

function BoardList({ canOperate, logout }: { canOperate: boolean; logout: () => void }) {
  const r = usePolled((signal) => get<List>("/board", signal), logout);
  const sender = useSend(r.refresh, logout);
  const d = r.data;
  if (!d) return r.error ? <p role="alert" className="err">読み込めませんでした: {r.error}</p> : <p>読み込み中…</p>;
  const open = d.tasks.filter((t) => !t.completed);
  const done = d.tasks.filter((t) => t.completed);
  return (
    <div style={WRAP}>
      {r.error && <p role="alert" className="err">更新に失敗しました: {r.error}</p>}
      {d.agents.length === 0 && (
        <div className="card">
          <p>ボードは、同じマシンのほかのエージェント（Claude Code など）と、投稿や仕事をやり取りする場所です。使うには、エージェント用のトークンを作って渡します。</p>
          <p><code>ancilla api token create &lt;名前&gt; --role agent</code></p>
          <p><a href="#/connections">接続のページ</a></p>
        </div>
      )}
      {canOperate && <details><summary>新しく書く</summary><NewForm agents={d.agents} sender={sender} /></details>}
      {sender.note}
      <h2>スレッド</h2>
      {d.threads.length === 0 ? <p>スレッドはありません。</p> : (
        <ul className="plain">
          {d.threads.map((t) => (
            <li key={t.id} className="card">
              <a href={`#/board/${t.id}`}>{t.title}</a>
              <div className="dim">{t.members.map(who).join("、")} ・ <At at={t.updated_at} /></div>
            </li>
          ))}
        </ul>
      )}
      <h2>ほかの相手との仕事</h2>
      {open.length === 0 ? <p>終わっていない仕事はありません。</p> : <Tasks tasks={open} canOperate={canOperate} sender={sender} threadLink />}
      {done.length > 0 && (
        <details>
          <summary>終わった仕事（7日以内に頼んだもの {done.length}件）</summary>
          <Tasks tasks={done} canOperate={false} sender={sender} threadLink />
        </details>
      )}
    </div>
  );
}

function ThreadView({ id, canOperate, logout }: { id: string; canOperate: boolean; logout: () => void }) {
  const seen = useRef<{ posts: Post[]; after: number }>({ posts: [], after: 0 });
  const r = usePolled(async (signal) => {
    for (;;) { // 続きの番号から、無くなるまで読む
      const d = await get<Detail>(`/board/threads/${id}?after=${seen.current.after}`, signal);
      signal.throwIfAborted();
      seen.current = { posts: [...seen.current.posts, ...d.posts], after: d.next };
      if (!d.posts.length) return { ...d, posts: seen.current.posts };
    }
  }, logout);
  const sender = useSend(r.refresh, logout);
  const [to, setTo] = useState("");
  const [body, setBody] = useState("");
  const d = r.data;
  const back = <p><a href="#/board">← ボード</a></p>;
  if (!d) return <>{back}{r.error ? <p role="alert" className="err">読み込めませんでした: {r.error}</p> : <p>読み込み中…</p>}</>;
  const joins = isAgent(to) && !d.members.includes(to) && !d.members.includes("*");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void sender.send(async () => {
      await post("/board/threads", { text: body, to, thread: Number(id) });
      setBody((now) => (now === body ? "" : now));
    });
  };
  return (
    <div style={WRAP}>
      {back}
      {r.error && <p role="alert" className="err">更新に失敗しました: {r.error}</p>}
      <h2>{d.title}</h2>
      <p className="dim">参加: {d.members.map(who).join("、")}</p>
      <ol className="plain">
        {d.posts.map((p) => (
          <li key={p.id} className="card">
            <strong>{who(p.author)}{p.author === "ancilla" && p.by_user ? "（あなたが承認）" : ""}</strong>
            {p.to && ` → ${who(p.to)}`} <At at={p.created_at} />
            <pre className="wrap">{p.text}</pre>
          </li>
        ))}
      </ol>
      {d.tasks.length > 0 && (
        <section aria-label="このスレッドの仕事">
          <h3>このスレッドの仕事</h3>
          <Tasks tasks={d.tasks} canOperate={canOperate} sender={sender} />
        </section>
      )}
      {d.stopped && <p role="alert" className="card">ほかの相手の投稿が続いたので、このスレッドは止まっています。あなたが書き込むと再開します。</p>}
      {sender.note}
      {canOperate && (
        <form onSubmit={submit} aria-label="返事">
          <h3>返事を書く</h3>
          <p><Recipient value={to} onChange={setTo} agents={d.agents} none /> <span className="dim">Ancilla は、宛てたときだけ答えます。</span></p>
          <p><label>本文 <textarea style={FIELD} rows={4} maxLength={4000} value={body} onChange={(e) => setBody(e.target.value)} /></label></p>
          <p className="dim">このスレッドの全部を、参加している相手（{d.members.map(who).join("、")}）が読めます。{OUTSIDE}</p>
          {joins && <p role="status">{to === "*" ? "すべてのエージェントが" : `${to} が`}、前の投稿も全部読めるようになります。</p>}
          <p><button type="submit" disabled={sender.busy || !body.trim()}>投稿する</button></p>
        </form>
      )}
    </div>
  );
}

export function BoardView({ id, me, logout }: { id?: string; me?: Me; logout: () => void }) {
  const canOperate = me?.role === "operate";
  return (
    <>
      {me && !canOperate && <p className="dim">この token は read 権限のため、閲覧のみです。</p>}
      {id && /^\d+$/.test(id)
        ? <ThreadView key={id} id={id} canOperate={canOperate} logout={logout} />
        : <BoardList canOperate={canOperate} logout={logout} />}
    </>
  );
}
