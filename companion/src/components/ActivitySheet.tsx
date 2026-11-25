import { useState, type FormEvent } from "react";
import { formatCountdown, remainingSeconds, sortTimers } from "../timers";
import type { ApprovalItem, IncidentItem, Me, NotificationItem, SubtitleTurn, TimerItem } from "../types";
import { IconClose } from "./Icons";

export type ActivityTab = "history" | "tasks";

type ActivitySheetProps = {
  open: boolean;
  activeTab: ActivityTab;
  onTabChange: (tab: ActivityTab) => void;
  onClose: () => void;
  turns: SubtitleTurn[];
  onClearHistory: () => void;
  me: Me;
  nowMs: number;
  clockOffsetMs: number;
  timers: TimerItem[];
  approvals: ApprovalItem[];
  incidents: IncidentItem[];
  notifications: NotificationItem[];
  onCreateTimer: (durationSec: number, label: string) => Promise<void>;
  onCancelTimer: (id: string) => Promise<void>;
};

function formatTimeHm(ms: number): string {
  const d = new Date(ms);
  return d.toLocaleTimeString("ja-JP", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

/** 必要時のみ展開する会話履歴・タスク・通知シート（チャットバブル非使用）。 */
export function ActivitySheet({
  open,
  activeTab,
  onTabChange,
  onClose,
  turns,
  onClearHistory,
  me,
  nowMs,
  clockOffsetMs,
  timers,
  approvals,
  incidents,
  notifications,
  onCreateTimer,
  onCancelTimer,
}: ActivitySheetProps) {
  const [amount, setAmount] = useState("3");
  const [unit, setUnit] = useState<"min" | "sec">("min");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  if (!open) return null;

  const running = sortTimers(timers.filter((t) => t.status === "running"));

  const runCreate = async (sec: number, timerLabel: string) => {
    setBusy(true);
    setErr("");
    try {
      await onCreateTimer(sec, timerLabel);
      setLabel("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "作成に失敗しました");
    } finally {
      setBusy(false);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const num = Number(amount);
    if (!Number.isFinite(num) || num <= 0) {
      setErr("正の数を入力してください");
      return;
    }
    const sec = unit === "min" ? Math.round(num * 60) : Math.round(num);
    void runCreate(sec, label.trim());
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <aside
        className="activity-sheet"
        onClick={(e) => e.stopPropagation()}
        aria-label="会話履歴とタスク"
      >
        <header className="sheet-header">
          <div className="sheet-tabs" role="tablist" aria-label="表示切替">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "history"}
              className={activeTab === "history" ? "tab-btn is-selected" : "tab-btn"}
              onClick={() => onTabChange("history")}
            >
              会話履歴 ({turns.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "tasks"}
              className={activeTab === "tasks" ? "tab-btn is-selected" : "tab-btn"}
              onClick={() => onTabChange("tasks")}
            >
              タスク・通知 ({running.length + approvals.length + incidents.length})
            </button>
          </div>
          <button
            type="button"
            className="icon-btn"
            aria-label="閉じる"
            onClick={onClose}
          >
            <IconClose size={18} />
          </button>
        </header>

        {activeTab === "history" ? (
          <div className="sheet-body" role="tabpanel" aria-label="会話履歴">
            {turns.length === 0 ? (
              <p className="muted sheet-empty">
                このセッションの会話履歴はまだありません。
              </p>
            ) : (
              <>
                <div className="history-toolbar">
                  <span className="muted">直近の対話記録</span>
                  <button type="button" className="ghost-btn compact-btn" onClick={onClearHistory}>
                    履歴をクリア
                  </button>
                </div>
                <ol className="history-list">
                  {turns.map((turn) => (
                    <li key={turn.id} className={`history-item role-${turn.role}`}>
                      <div className="history-meta">
                        <span className="history-speaker">
                          {turn.role === "user" ? "あなた" : "Ancilla"}
                        </span>
                        <span className="muted tabular">{formatTimeHm(turn.at)}</span>
                      </div>
                      <p className="history-text">{turn.text}</p>
                    </li>
                  ))}
                </ol>
              </>
            )}
          </div>
        ) : (
          <div className="sheet-body" role="tabpanel" aria-label="タスクと通知">
            <section className="sheet-section">
              <h3>タイマー</h3>
              {me.role === "operate" && (
                <>
                  <div className="preset-row">
                    <button
                      type="button"
                      className="ghost-btn compact-btn"
                      disabled={busy}
                      onClick={() => void runCreate(60, "")}
                    >
                      + 1分
                    </button>
                    <button
                      type="button"
                      className="ghost-btn compact-btn"
                      disabled={busy}
                      onClick={() => void runCreate(180, "")}
                    >
                      + 3分
                    </button>
                    <button
                      type="button"
                      className="ghost-btn compact-btn"
                      disabled={busy}
                      onClick={() => void runCreate(300, "")}
                    >
                      + 5分
                    </button>
                  </div>
                  <form className="timer-create-form" onSubmit={handleSubmit}>
                    <input
                      type="number"
                      min={1}
                      aria-label="タイマーの長さ"
                      className="text-input num-input"
                      value={amount}
                      onChange={(e) => setAmount(e.target.value)}
                      disabled={busy}
                    />
                    <select
                      aria-label="単位"
                      className="text-input unit-select"
                      value={unit}
                      onChange={(e) => setUnit(e.target.value as "min" | "sec")}
                      disabled={busy}
                    >
                      <option value="min">分</option>
                      <option value="sec">秒</option>
                    </select>
                    <input
                      type="text"
                      aria-label="タイマーのラベル"
                      className="text-input"
                      placeholder="ラベル（任意）"
                      value={label}
                      onChange={(e) => setLabel(e.target.value)}
                      disabled={busy}
                    />
                    <button type="submit" className="primary-btn compact-btn" disabled={busy}>
                      開始
                    </button>
                  </form>
                  {err && <p className="error-text">{err}</p>}
                </>
              )}

              {running.length === 0 ? (
                <p className="muted">動作中のタイマーはありません</p>
              ) : (
                <ul className="sheet-list">
                  {running.map((t) => (
                    <li key={t.id} className="sheet-row">
                      <div className="sheet-row-main">
                        <strong>{t.label || "タイマー"}</strong>
                        <span className="muted mono-meta tabular">
                          {t.id} / 残り {formatCountdown(remainingSeconds(t, clockOffsetMs, nowMs))}
                        </span>
                      </div>
                      {me.role === "operate" && (
                        <button
                          type="button"
                          className="ghost-btn compact-btn"
                          onClick={() => void onCancelTimer(t.id)}
                        >
                          取消
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {approvals.length > 0 && (
              <section className="sheet-section">
                <h3>承認待ち ({approvals.length})</h3>
                <ul className="sheet-list">
                  {approvals.map((a) => (
                    <li key={a.run_id} className="sheet-row">
                      <div className="sheet-row-main">
                        <strong>{a.tool}</strong>
                        <span className="muted">{a.description}</span>
                        <span className="muted mono-meta">{a.run_id} / CLI・WebUI から承認</span>
                      </div>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {incidents.length > 0 && (
              <section className="sheet-section">
                <h3>インシデント ({incidents.length})</h3>
                <ul className="sheet-list">
                  {incidents.map((inc) => (
                    <li key={inc.id} className="sheet-row">
                      <div className="sheet-row-main">
                        <strong>{inc.subject}</strong>
                        <span className="muted mono-meta">
                          {inc.severity} / {inc.kind} / {inc.status}
                        </span>
                      </div>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <section className="sheet-section">
              <h3>最近の通知 ({notifications.length})</h3>
              {notifications.length === 0 ? (
                <p className="muted">通知履歴はまだありません</p>
              ) : (
                <ul className="sheet-list">
                  {notifications.map((n) => (
                    <li key={n.id} className="sheet-row">
                      <div className="sheet-row-main">
                        <div className="notif-meta">
                          <span className={`meta-tag level-${n.level}`}>
                            {n.category} / {n.level}
                          </span>
                          <span className="muted tabular">{n.created_at.slice(11, 19)}</span>
                        </div>
                        {n.title && <strong>{n.title}</strong>}
                        <p className="notif-msg">{n.message}</p>
                        {n.detail && <p className="muted notif-detail">{n.detail}</p>}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        )}
      </aside>
    </div>
  );
}
