import type { DndSettings, NotificationItem } from "./types";

const SETTINGS_KEY = "ancilla.companion.settings";

export const DEFAULT_SETTINGS: DndSettings = {
  manualEnabled: false,
  scheduleEnabled: true,
  startTime: "23:00",
  endTime: "07:00",
  silenceTimeoutSec: 10,
  vadSilenceSec: 0.7,
  sttPrompt: "アンシラ、タイマー、キャンセル、ありがとう",
  muteNotificationSound: false,
  voiceOutputEnabled: true,
};

export function clampVadSilenceSec(v: unknown): number {
  return Math.min(2, Math.max(0.4, Number(v) || DEFAULT_SETTINGS.vadSilenceSec));
}

export function loadSettings(): DndSettings {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return { ...DEFAULT_SETTINGS };
    const parsed = JSON.parse(raw) as Partial<DndSettings>;
    return {
      ...DEFAULT_SETTINGS,
      ...parsed,
      voiceOutputEnabled: parsed.voiceOutputEnabled ?? true,
      silenceTimeoutSec: Math.min(60, Math.max(4, Number(parsed.silenceTimeoutSec ?? DEFAULT_SETTINGS.silenceTimeoutSec) || 10)),
      vadSilenceSec: clampVadSilenceSec(parsed.vadSilenceSec),
    };
  } catch {
    return { ...DEFAULT_SETTINGS };
  }
}

export function saveSettings(settings: DndSettings): void {
  localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
}

function parseMinutes(hhmm: string): number | null {
  const m = /^(\d{1,2}):(\d{2})$/.exec(hhmm.trim());
  if (!m) return null;
  const h = Number(m[1]);
  const min = Number(m[2]);
  if (h < 0 || h > 23 || min < 0 || min > 59) return null;
  return h * 60 + min;
}

/** 手動トグルまたは夜間スケジュールによりおやすみモード中か判定する。 */
export function isDndActive(settings: DndSettings, now = new Date()): boolean {
  if (settings.manualEnabled) return true;
  if (!settings.scheduleEnabled) return false;
  const start = parseMinutes(settings.startTime);
  const end = parseMinutes(settings.endTime);
  if (start === null || end === null || start === end) return false;
  const cur = now.getHours() * 60 + now.getMinutes();
  if (start < end) {
    return cur >= start && cur < end;
  }
  return cur >= start || cur < end;
}

export type NotificationAction = "ignore" | "badge_only" | "toast" | "interrupt";

/** 頼んだ仕事（job）の報告か。source が無い古い通知は category "task" で見る。 */
export function isJobReport(n: NotificationItem): boolean {
  return n.source === "job" || (!n.source && n.category === "task");
}

/** 通知種別・重要度とおやすみモードに応じて振る舞いを振り分ける。 */
export function classifyNotification(n: NotificationItem, dndActive: boolean): NotificationAction {
  if (n.category === "timer") return "ignore";
  if (isJobReport(n)) return dndActive ? "badge_only" : "interrupt";
  if ((n.category === "incident" && n.level === "critical") || n.category === "reminder") {
    return dndActive ? "badge_only" : "interrupt";
  }
  return dndActive ? "badge_only" : "toast";
}

/** 重要通知・リマインダの読み上げ用短文を作る。 */
export function notificationSummarySpeech(n: NotificationItem): string {
  const title = (n.title ?? "").trim();
  const msg = n.message.trim();
  if (n.category === "reminder") {
    return title ? `リマインダです。${title}。${msg}` : `リマインダです。${msg}`;
  }
  if (n.category === "incident") {
    return title ? `重要なお知らせです。${title}。${msg}` : `重要なお知らせです。${msg}`;
  }
  return title ? `${title}。${msg}` : msg;
}

const JOB_SUMMARY_MAX = 60;

/** ブラウザ読み上げ（サーバーの TTS を通らない経路）向けに Markdown の記号を外す。 */
function plain(text: string): string {
  return text
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/```[^\n]*\n?/g, "")
    .replace(/(\*\*|__|~~|`)/g, "");
}

/** 頼んだ仕事の報告を一息で読める長さにする。全文は画面で見てもらう。 */
export function jobReportSpeech(n: NotificationItem): string {
  const title = plain(n.title ?? "").trim();
  const head = title ? `${title}。` : "";
  if (n.level === "warning") return `頼まれた仕事ができませんでした。${head}`;
  if (n.level === "notice") return `頼まれた仕事で、確認したいことがあります。${head}`;
  const text = plain(n.message.replace(/^\s*#+\s.*$/gm, "")).replace(/^\s*(#+|[-*+]|\d+\.)\s+/gm, "").replace(/\s+/g, " ").trim();
  const first = /^.*?[。！？!?]/.exec(text)?.[0] ?? text;
  const short = first.length > JOB_SUMMARY_MAX ? first.slice(0, JOB_SUMMARY_MAX) : first;
  const cut = short.length < text.length;
  // 終わったときは題を読まない（題は頼みの文そのもので長い。結果の最初の文のほうが伝わる）
  const more = cut ? `${/[。！？!?]$/.test(short) ? "" : "。"}詳しくは画面で見てね` : "";
  return `頼まれた仕事が終わりました。${short}${more}`;
}
