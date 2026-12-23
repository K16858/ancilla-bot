import { useState, type FormEvent } from "react";
import { fetchMe, redeemCode, setToken, Unauthorized } from "../api";
import type { Me } from "../types";
import { AncillaBrand } from "./AncillaBrand";

type LoginViewProps = {
  onLoggedIn: (me: Me) => void;
};

export function LoginView({ onLoggedIn }: LoginViewProps) {
  const [input, setInput] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    let token = input.trim();
    if (!token) {
      setError("トークンかワンタイムコードを入力してください");
      return;
    }
    setBusy(true);
    setError("");
    try {
      if (/^[A-Za-z0-9]{4}[- ]?[A-Za-z0-9]{4}$/.test(token)) token = await redeemCode(token); // 8 文字ならワンタイムコード
      const me = await fetchMe(token);
      setToken(token);
      onLoggedIn(me);
    } catch (err) {
      if (err instanceof Unauthorized) {
        setError("トークンが無効または失効しています。もう一度確認してください。");
      } else {
        setError(err instanceof Error ? err.message : "接続に失敗しました");
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="ambient-shell login-shell">
      <section className="card-panel login-panel">
        <header className="panel-head">
          <AncillaBrand className="login-wordmark" />
          <h1>Companion</h1>
          <p className="muted">
            Core API の Bearer トークンで常駐コンパニオン端末を接続します。
          </p>
        </header>
        <form onSubmit={handleSubmit} className="login-form">
          <div className="field-block">
            <label htmlFor="companion-token" className="field-label">
              アクセストークン、またはワンタイムコード
            </label>
            <input
              id="companion-token"
              type="password"
              className="text-input"
              placeholder="トークンを貼り付け、またはコード（XXXX-XXXX）"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              autoComplete="current-password"
              disabled={busy}
            />
          </div>
          {error && (
            <p className="error-text" role="alert">
              {error}
            </p>
          )}
          <button type="submit" className="primary-btn full-btn" disabled={busy}>
            {busy ? "確認中…" : "接続する"}
          </button>
        </form>
        <footer className="panel-footer-note">
          <p className="muted">音声対話・タイマー操作には operate ロールが必要です。</p>
          <code className="mono-meta">ancilla api code --role operate</code>
          <code className="mono-meta">ancilla api token create companion --role operate</code>
        </footer>
      </section>
    </main>
  );
}
