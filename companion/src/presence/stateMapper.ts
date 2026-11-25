import type { CompanionState } from "../types";
import type { PresenceState, PresenceStateInput } from "./types";

/** Companion のセッション・通信・バックグラウンド状態を表示用 PresenceState に写像する。 */
export function resolvePresenceState(input: PresenceStateInput): PresenceState {
  if (input.alertContext !== null) {
    return "notification";
  }
  if (!input.online || input.conn === "retrying") {
    return "offline";
  }
  if (input.companionState === "listening") {
    return "listening";
  }
  if (input.companionState === "thinking") {
    return "thinking";
  }
  if (input.companionState === "speaking") {
    return "speaking";
  }
  if (input.hasError) {
    return "error";
  }
  if (input.companionState === "idle_in_chat") {
    return input.micAvailable ? "listening" : "idle";
  }
  if (input.notificationActive) {
    return "notification";
  }
  if (input.hasActiveTasks) {
    return "working";
  }
  return "idle";
}

/** 現在の状態に応じたミニマルな日本語ステータステキストを返す。 */
export function presenceStateLabel(
  state: PresenceState,
  opts?: {
    companionState?: CompanionState;
    silenceLeftSec?: number | null;
    alerting?: boolean;
    timeLabel?: string;
  },
): string {
  if (opts?.alerting) {
    return "アラーム鳴動中";
  }
  switch (state) {
    case "listening":
      if (
        opts?.companionState === "idle_in_chat" &&
        opts.silenceLeftSec !== null &&
        opts.silenceLeftSec !== undefined
      ) {
        return `続けて話せます · ${opts.silenceLeftSec}s`;
      }
      return "聞いています";
    case "thinking":
      return "考え中";
    case "speaking":
      return "話しています";
    case "working":
      return "作業中";
    case "notification":
      return "通知";
    case "error":
      return "エラー";
    case "offline":
      return "オフライン";
    case "idle":
    default:
      return opts?.timeLabel ? `待機中 · ${opts.timeLabel}` : "待機中";
  }
}
