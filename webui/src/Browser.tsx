// 専用ブラウザを静止画で見て、引き継いで操作する。画像は 1 枚ずつ取り、前の返事を待ってから次を頼む。
// 引き継ぎの id と打った文字は、このタブのメモリだけに置く（localStorage にも URL にも入れない）。
import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { Unauthorized, get, post, releaseBrowser } from "./api";

type Screen = {
  busy?: boolean; running?: boolean; held?: boolean; mine?: boolean; url?: string; title?: string;
  width?: number; height?: number; image?: string; dialogs?: string[];
};

const PLAIN_WARNING = "この接続は暗号化されていません。画面の画像と、打った文字（パスワードなど）を、同じネットワークの人に見られる恐れがあります";
const KEYS = new Set(["Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"]);
const BUTTONS: [string, string][] = [["Enter", "Enter"], ["Tab", "Tab"], ["Backspace", "Backspace"], ["ArrowUp", "↑"], ["ArrowDown", "↓"], ["Escape", "Esc"]];

export function BrowserView({ logout }: { logout: () => void }) {
  const [shown, setShown] = useState<Screen>(); // 最後に撮れた画面
  const [busy, setBusy] = useState(false);
  const [holding, setHolding] = useState(false);
  const [dialogs, setDialogs] = useState<string[]>([]);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean }>();
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [hide, setHide] = useState(false);
  const holder = useRef("");
  const gone = useRef(false);
  const chain = useRef(Promise.resolve()); // 操作は順に 1 つずつ送る
  const wake = useRef(() => {});
  const picture = useRef<HTMLImageElement>(null);
  const path = useRef<number[][]>([]);
  const size = useRef({ width: 0, height: 0 }); // ページの CSS ピクセル（画像の画素数ではない）

  const hold = (id: string) => { holder.current = id; setHolding(!!id); };
  const fail = (e: unknown) => {
    if (e instanceof Unauthorized) logout();
    else setMsg({ text: String((e as Error).message ?? e), bad: true });
  };

  useEffect(() => {
    gone.current = false;
    const ac = new AbortController();
    void (async () => {
      while (!ac.signal.aborted) {
        let woken = false;
        let done = () => {};
        const wait = new Promise<void>((resolve) => { done = () => { woken = true; resolve(); }; });
        wake.current = done; // 取っている間に操作したら、待たずにもう一度撮る
        if (!document.hidden) {
          const asked = holder.current;
          try {
            const s = await get<Screen>("/browser", ac.signal, asked ? { "X-Browser-Holder": asked } : {});
            if (ac.signal.aborted) return;
            if (asked === holder.current) { // 引き継ぎの前後に頼んだ古い返事は使わない
              setBusy(!!s.busy);
              if (!s.busy) {
                setShown(s);
                if (s.width && s.height) size.current = { width: s.width, height: s.height };
                if (s.dialogs?.length) setDialogs((d) => [...d, ...s.dialogs!].slice(-10));
                if (asked && !s.mine) {
                  hold("");
                  setMsg({ text: "操作はエージェントに戻りました（別の画面で引き継いだか、ブラウザが閉じました）" });
                }
              }
            }
          } catch (e) {
            if (ac.signal.aborted) return;
            fail(e);
          }
        }
        const timer = document.hidden ? undefined : setTimeout(done, holder.current ? 500 : 2000);
        if (!woken) await wait;
        clearTimeout(timer);
      }
    })();
    const visible = () => { if (!document.hidden) wake.current(); };
    const leave = () => { if (holder.current) releaseBrowser(holder.current); };
    document.addEventListener("visibilitychange", visible);
    addEventListener("pagehide", leave);
    return () => {
      gone.current = true;
      ac.abort();
      wake.current();
      leave();
      holder.current = "";
      document.removeEventListener("visibilitychange", visible);
      removeEventListener("pagehide", leave);
    };
  }, []);

  function send(action: string, data: Record<string, unknown> = {}) {
    const id = holder.current;
    if (!id) return;
    chain.current = chain.current.then(async () => {
      if (holder.current !== id) return;
      try {
        await post("/browser", { action, id, ...data });
        setMsg(undefined);
      } catch (e) {
        fail(e);
      }
      wake.current();
    });
  }

  function take() {
    chain.current = chain.current.then(async () => {
      try {
        const { id } = await post<{ id: string }>("/browser", { action: "take" });
        if (gone.current) return releaseBrowser(id);
        hold(id);
        setDialogs([]);
        setMsg(undefined);
      } catch (e) {
        fail(e);
      }
      wake.current();
    });
  }

  function giveBack() {
    const id = holder.current;
    chain.current = chain.current.then(async () => {
      try {
        await post("/browser", { action: "release", id });
        hold("");
        setText("");
        setDialogs([]);
        setMsg({ text: "返しました。会話か受信箱で、続きを頼んでください" });
      } catch (e) {
        fail(e);
      }
      wake.current();
    });
  }

  // 表示している大きさから、ページの CSS ピクセルへ
  function point(e: { clientX: number; clientY: number }) {
    const r = picture.current!.getBoundingClientRect();
    const at = (v: number, shownSize: number, real: number) => Math.min(Math.max((v / shownSize) * real, 0), real - 1);
    return [at(e.clientX - r.left, r.width, size.current.width), at(e.clientY - r.top, r.height, size.current.height)];
  }

  const down = (e: PointerEvent<HTMLImageElement>) => {
    if (!holding || e.button !== 0) return;
    e.preventDefault();
    e.currentTarget.focus();
    e.currentTarget.setPointerCapture(e.pointerId);
    path.current = [point(e)];
  };
  const move = (e: PointerEvent<HTMLImageElement>) => {
    const p = path.current;
    if (!p.length) return;
    const next = point(e);
    if (Math.hypot(next[0] - p[p.length - 1][0], next[1] - p[p.length - 1][1]) < 3) return;
    if (p.length < 200) p.push(next);
    else p[199] = next;
  };
  const up = (e: PointerEvent<HTMLImageElement>) => {
    const p = path.current;
    if (!p.length) return;
    path.current = [];
    move(e);
    const end = point(e);
    if (p.length > 1) p[p.length - 1] = end;
    send("mouse", { path: p });
  };

  function keydown(e: KeyboardEvent) {
    if (!holding || e.nativeEvent.isComposing || e.keyCode === 229 || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Escape" && e.shiftKey) { // Tab もページに送るので、キーボードで画像から抜ける道
      e.preventDefault();
      picture.current?.blur();
    } else if ([...e.key].length === 1) {
      e.preventDefault();
      send("text", { text: e.key });
    } else if (KEYS.has(e.key)) {
      e.preventDefault();
      send("key", { key: e.key, shift: e.key === "Tab" && e.shiftKey });
    }
  }

  const image = shown?.image;
  useEffect(() => { // React の onWheel は preventDefault できない
    const el = picture.current;
    if (!el || !holding) return;
    let total: { x: number; y: number; dx: number; dy: number } | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const limit = (v: number) => Math.min(Math.max(v, -10000), 10000);
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const [x, y] = point(e);
      const unit = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? size.current.height : 1;
      total = { x, y, dx: limit((total?.dx ?? 0) + e.deltaX * unit), dy: limit((total?.dy ?? 0) + e.deltaY * unit) };
      timer ??= setTimeout(() => {
        if (total) send("wheel", total);
        total = timer = undefined;
      }, 200);
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => { el.removeEventListener("wheel", wheel); clearTimeout(timer); };
  }, [holding, !!image]);

  function sendText() {
    if (!text) return;
    send("text", { text });
    setText("");
  }
  function open() {
    if (url.trim()) send("open", { url: url.trim() });
  }

  const elsewhere = !holding && shown?.held;
  const state = elsewhere ? "別の画面で操作中" : shown && !shown.running ? "閉じています" : holding ? "あなたが操作中" : shown ? "エージェントが使えます" : "確認中…";

  return (
    <>
      {!window.isSecureContext && <p role="alert" className="err">{PLAIN_WARNING}</p>}
      <p>
        <span role="status">状態: <strong>{state}</strong>{busy && <span className="dim">（応答待ち）</span>}</span>{" "}
        <button type="button" onClick={take} disabled={holding}>引き継ぐ</button>{" "}
        <button type="button" onClick={giveBack} disabled={!holding}>返す</button>
      </p>
      {!holding && <p className="dim">ワンタイムコードや CAPTCHA など、あなたにしかできない操作のときに引き継ぎます。引き継いでいる間、エージェントはこのブラウザを使えません。10 分操作がなく、この画面も開いていなければ、閉じて返ります。</p>}
      {msg && <p role={msg.bad ? "alert" : "status"} className={msg.bad ? "err" : ""}>{msg.text}</p>}
      {holding && (
        <div className="browser-tools">
          <label>URL <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) open(); }} /></label>
          <button type="button" onClick={open}>開く</button>
          <button type="button" onClick={() => send("back")}>戻る</button>
          <button type="button" onClick={() => send("reload")}>再読み込み</button>
          {/* form にしない（手元のブラウザがパスワードの保存を勧めないように） */}
          <label>文字 <input type={hide ? "password" : "text"} value={text} maxLength={4000} autoComplete="off" autoCapitalize="off" autoCorrect="off" spellCheck={false}
            onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) sendText(); }} /></label>
          <button type="button" onClick={sendText}>送る</button>
          <label><input type="checkbox" checked={hide} onChange={(e) => setHide(e.target.checked)} /> 隠して打つ</label>
          <span role="group" aria-label="キー">{BUTTONS.map(([key, label]) => <button key={key} type="button" onClick={() => send("key", { key })}>{label}</button>)}</span>
        </div>
      )}
      {dialogs.length > 0 && (
        <div className="card" role="status">
          <strong>ページのダイアログ（自動で閉じました。確認はキャンセル）</strong>
          <ul>{dialogs.map((d, i) => <li key={i}>{d}</li>)}</ul>
          <button type="button" onClick={() => setDialogs([])}>消す</button>
        </div>
      )}
      {image && (
        <>
          <p className="dim">{shown.title} <span>{shown.url}</span></p>
          {holding && <p className="dim" id="browser-help">画像をクリック・ドラッグ・ホイールで操作できます。画像にフォーカスがある間は、打ったキーがページに届きます（Shift+Esc で抜けます）。</p>}
          <img ref={picture} className={`browser-screen${holding ? " mine" : ""}`} src={`data:image/jpeg;base64,${image}`}
            alt={`ブラウザの画面: ${shown.title || shown.url}`} aria-describedby={holding ? "browser-help" : undefined}
            tabIndex={holding ? 0 : undefined} draggable={false}
            onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={() => { path.current = []; }} onKeyDown={keydown} />
        </>
      )}
    </>
  );
}
