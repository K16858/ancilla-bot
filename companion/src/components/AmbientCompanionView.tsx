import { useEffect, useState, type FormEvent } from "react";
import { presenceStateLabel, type AudioSignalBus, type PresenceState, type PresenceTaskSummary } from "../presence";
import type { AlertContext, CompanionState, ConnState, Emotion, NotificationItem } from "../types";
import { AncillaBrand } from "./AncillaBrand";
import {
  IconClose,
  IconHistory,
  IconKeyboard,
  IconMic,
  IconMoon,
  IconSend,
  IconSettings,
  IconStop,
  IconTask,
  IconVolumeOff,
  IconVolumeOn,
} from "./Icons";
import { PresenceVisualizer } from "./PresenceVisualizer";

type AmbientCompanionViewProps = {
  conn: ConnState;
  online: boolean;
  companionState: CompanionState;
  presenceState: PresenceState;
  audioBus: AudioSignalBus;
  emotion: Emotion | null;
  notificationSeq: number;
  workingIntensity: number;
  timeLabel: string;
  activeSubtitle: { role: "user" | "assistant"; text: string } | null;
  statusNote: string;
  silenceLeftSec: number | null;
  alertContext: AlertContext | null;
  activeToast: NotificationItem | null;
  taskSummary: PresenceTaskSummary | null;
  dndActive: boolean;
  voiceOutputEnabled: boolean;
  micAvailable: boolean;
  unreadCount: number;
  textOpen: boolean;
  onOrbActivate: () => void;
  onMicAction: () => void;
  onEndConversation: () => void;
  onToggleVoiceOutput: () => void;
  onToggleTextOpen: () => void;
  onSubmitText: (text: string) => void;
  onTypingActiveChange: (active: boolean) => void;
  onDismissToast: () => void;
  onStopAlert: () => void;
  onOpenTasksSheet: () => void;
  onOpenHistorySheet: () => void;
  onOpenSettings: () => void;
};

function connectionLabel(online: boolean, conn: ConnState): string {
  if (!online) return "オフライン";
  switch (conn) {
    case "open":
      return "接続中";
    case "retrying":
      return "再接続中";
    default:
      return "接続準備中";
  }
}

export function AmbientCompanionView({
  conn,
  online,
  companionState,
  presenceState,
  audioBus,
  emotion,
  notificationSeq,
  workingIntensity,
  timeLabel,
  activeSubtitle,
  statusNote,
  silenceLeftSec,
  alertContext,
  activeToast,
  taskSummary,
  dndActive,
  voiceOutputEnabled,
  micAvailable,
  unreadCount,
  textOpen,
  onOrbActivate,
  onMicAction,
  onEndConversation,
  onToggleVoiceOutput,
  onToggleTextOpen,
  onSubmitText,
  onTypingActiveChange,
  onDismissToast,
  onStopAlert,
  onOpenTasksSheet,
  onOpenHistorySheet,
  onOpenSettings,
}: AmbientCompanionViewProps) {
  const [textInput, setTextInput] = useState("");
  const [inputFocused, setInputFocused] = useState(false);

  const inChat =
    companionState === "listening" ||
    companionState === "thinking" ||
    companionState === "speaking" ||
    companionState === "idle_in_chat";

  useEffect(() => {
    onTypingActiveChange(inputFocused || textInput.trim().length > 0);
  }, [inputFocused, textInput, onTypingActiveChange]);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const val = textInput.trim();
    if (!val || companionState === "thinking") return;
    setTextInput("");
    onTypingActiveChange(false);
    onSubmitText(val);
  };

  const micLabel =
    companionState === "listening"
      ? "話し終わった"
      : companionState === "thinking"
        ? "応答を中断"
        : companionState === "speaking"
          ? "割り込んで話す"
          : "マイクで話す";

  const statusText = presenceStateLabel(presenceState, {
    companionState,
    silenceLeftSec,
    alerting: alertContext !== null,
    timeLabel,
  });

  const connClass = !online ? "is-offline" : `is-${conn}`;

  return (
    <main className={alertContext ? "ambient-shell is-alerting" : "ambient-shell"}>
      <header className="ambient-header">
        <div className="brand-cluster">
          <AncillaBrand />
          <span className={`conn-indicator ${connClass}`} role="status">
            <span className="status-dot" aria-hidden="true" />
            {connectionLabel(online, conn)}
          </span>
          {dndActive && (
            <span className="dnd-whisper" aria-label="おやすみモード中">
              <IconMoon size={13} />
              DND
            </span>
          )}
        </div>

        <button
          type="button"
          className="icon-btn"
          aria-label="設定"
          title="設定"
          onClick={onOpenSettings}
        >
          <IconSettings size={19} />
        </button>
      </header>

      <section className="ambient-center" aria-label="Ancilla ビジュアライザー">
        <PresenceVisualizer
          state={presenceState}
          audioBus={audioBus}
          emotion={emotion}
          notificationSeq={notificationSeq}
          workingIntensity={workingIntensity}
          interactive
          ariaLabel={
            alertContext
              ? "アラームを止める"
              : inChat
                ? micLabel
                : "Ancilla に話しかける"
          }
          onActivate={alertContext ? onStopAlert : onOrbActivate}
        />
      </section>

      <section className="ambient-readout" aria-label="状態と概要">
        <p className="state-caption" role="status">
          <span className={`status-dot presence-${presenceState}`} aria-hidden="true" />
          <span>{statusText}</span>
        </p>

        {alertContext && (
          <div className="alert-inline" role="alert">
            <p className="alert-headline">
              {alertContext.kind === "timer"
                ? alertContext.timers.map((t) => `${t.label || "タイマー"} · 完了`).join(" / ")
                : alertContext.notification.title || alertContext.notification.message}
            </p>
            {alertContext.kind === "notification" && alertContext.notification.title && (
              <p className="muted alert-sub">{alertContext.notification.message}</p>
            )}
            <button type="button" className="primary-btn" onClick={onStopAlert}>
              アラームを止める
            </button>
          </div>
        )}

        {!alertContext && activeSubtitle && (
          <p
            className={`live-subtitle role-${activeSubtitle.role}`}
            aria-live="polite"
          >
            {activeSubtitle.text}
          </p>
        )}

        {!alertContext && statusNote && (
          <p className="status-note">{statusNote}</p>
        )}

        {!alertContext && activeToast && (
          <div className="toast-whisper" role="status">
            <span className="toast-whisper-text">
              {activeToast.title ? `${activeToast.title}: ` : ""}
              {activeToast.message}
            </span>
            <button
              type="button"
              className="whisper-dismiss"
              aria-label="通知を閉じる"
              onClick={onDismissToast}
            >
              ×
            </button>
          </div>
        )}

        {!alertContext && taskSummary && (
          <button
            type="button"
            className="task-summary-pill"
            onClick={onOpenTasksSheet}
            aria-label={`実行中のタスク概要: ${taskSummary.primaryLabel}`}
          >
            <IconTask size={14} />
            <span className="task-summary-label">{taskSummary.primaryLabel}</span>
            {taskSummary.primaryMeta && (
              <span className="task-summary-meta tabular">{taskSummary.primaryMeta}</span>
            )}
            {taskSummary.activeCount > 1 && (
              <span className="task-summary-more">+{taskSummary.activeCount - 1}</span>
            )}
          </button>
        )}
      </section>

      <footer className="ambient-footer">
        {textOpen && (
          <form className="text-composer" onSubmit={handleSubmit}>
            <input
              type="text"
              className="composer-input"
              aria-label="送信するメッセージ"
              placeholder={micAvailable ? "メッセージを入力…" : "音声入力がオフラインのため文字で入力…"}
              value={textInput}
              onChange={(e) => setTextInput(e.target.value)}
              onFocus={() => setInputFocused(true)}
              onBlur={() => setInputFocused(false)}
              disabled={companionState === "thinking"}
            />
            <button
              type="submit"
              className="composer-send primary-btn"
              aria-label="送信"
              disabled={!textInput.trim() || companionState === "thinking"}
            >
              <IconSend size={16} />
            </button>
          </form>
        )}

        <nav className="control-dock" aria-label="コンパニオン操作">
          <button
            type="button"
            className={voiceOutputEnabled ? "dock-btn is-active" : "dock-btn"}
            aria-label="音声出力"
            aria-pressed={voiceOutputEnabled}
            title={voiceOutputEnabled ? "音声出力オン" : "音声出力オフ"}
            onClick={onToggleVoiceOutput}
          >
            {voiceOutputEnabled ? <IconVolumeOn size={19} /> : <IconVolumeOff size={19} />}
          </button>

          <button
            type="button"
            className={
              companionState === "listening" || companionState === "speaking" || companionState === "thinking"
                ? "dock-mic primary-btn is-live"
                : "dock-mic primary-btn"
            }
            aria-label={micLabel}
            title={micLabel}
            onClick={onMicAction}
          >
            {companionState === "listening" || companionState === "thinking" ? (
              <IconStop size={20} />
            ) : (
              <IconMic size={20} />
            )}
          </button>

          <button
            type="button"
            className={textOpen ? "dock-btn is-active" : "dock-btn"}
            aria-label="テキスト入力"
            aria-pressed={textOpen}
            title="テキスト入力"
            onClick={onToggleTextOpen}
          >
            <IconKeyboard size={19} />
          </button>

          <button
            type="button"
            className="dock-btn"
            aria-label="会話履歴"
            title="会話履歴・タスク"
            onClick={onOpenHistorySheet}
          >
            <IconHistory size={19} />
            {unreadCount > 0 && <span className="dock-dot" aria-hidden="true" />}
          </button>

          {inChat && (
            <button
              type="button"
              className="dock-btn dock-end"
              aria-label="会話を終える"
              title="会話を終える"
              onClick={onEndConversation}
            >
              <IconClose size={18} />
            </button>
          )}
        </nav>
      </footer>
    </main>
  );
}
