import type { AlertContext, CompanionState, ConnState } from "../types";

export type PresenceState =
  | "idle"
  | "listening"
  | "thinking"
  | "speaking"
  | "working"
  | "notification"
  | "error"
  | "offline";

export const PRESENCE_STATES: readonly PresenceState[] = [
  "idle",
  "listening",
  "thinking",
  "speaking",
  "working",
  "notification",
  "error",
  "offline",
] as const;

export type AudioBands = readonly [number, number, number, number];

export type AudioSignalSnapshot = {
  inputLevel: number;
  outputLevel: number;
  inputBands: AudioBands;
  outputBands: AudioBands;
  source: "none" | "mic" | "tts";
};

export type PresenceTaskSummary = {
  activeCount: number;
  primaryLabel: string;
  primaryMeta?: string;
  kind: "timer" | "approval" | "incident";
};

export type PresenceStateInput = {
  companionState: CompanionState;
  conn: ConnState;
  online: boolean;
  micAvailable: boolean;
  hasActiveTasks: boolean;
  hasError: boolean;
  alertContext: AlertContext | null;
  notificationActive: boolean;
};

/** レンダラー非依存のフレーム状態。Live2D / VRM / WebGL 実装も同じ契約で駆動できる。 */
export interface PresenceFrame {
  timeSec: number;
  dtSec: number;
  state: PresenceState;
  weights: Readonly<Record<PresenceState, number>>;
  breath: number;
  audioLevel: number;
  inputLevel: number;
  outputLevel: number;
  bands: AudioBands;
  orbitPhase: number;
  workPhase: number;
  notificationPulse: number;
  luminance: number;
  errorTone: number;
  reducedMotion: boolean;
}

export interface PresenceRenderer {
  readonly id: string;
  mount(container: HTMLElement): void;
  resize(width: number, height: number, dpr: number): void;
  render(frame: PresenceFrame): void;
  dispose(): void;
}

export type PresenceRendererFactory = () => PresenceRenderer;
