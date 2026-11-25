import type { AudioSignalBus } from "./audioBus";
import { PRESENCE_STATES, type PresenceFrame, type PresenceState } from "./types";

function damp(current: number, target: number, lambda: number, dtSec: number): number {
  if (lambda <= 0) return target;
  return current + (target - current) * (1 - Math.exp(-lambda * dtSec));
}

function envelope(
  current: number,
  target: number,
  attackSec: number,
  releaseSec: number,
  dtSec: number,
): number {
  const tau = target > current ? attackSec : releaseSec;
  return damp(current, target, 1 / Math.max(0.001, tau), dtSec);
}

/**
 * AIの離散状態を滑らかな重み・位相・音量エンベロープへ変換するコントローラ。
 * DOM や描画 API に依存せず、2D Canvas / Live2D / VRM の共通タイムラインとして動作する。
 */
export class PresenceAnimationController {
  private targetState: PresenceState;
  private weights: Record<PresenceState, number>;
  private timeSec = 0;
  private orbitPhase = 0;
  private workPhase = 0;
  private inputLevel = 0;
  private outputLevel = 0;
  private bands: [number, number, number, number] = [0, 0, 0, 0];
  private notificationTimerSec = 0;
  private sustainedRippleCooldownSec = 0;
  private luminance = 1;
  private errorTone = 0;
  private readonly frame: PresenceFrame;

  constructor(initialState: PresenceState = "idle") {
    this.targetState = initialState;
    this.weights = {
      idle: 0,
      listening: 0,
      thinking: 0,
      speaking: 0,
      working: 0,
      notification: 0,
      error: 0,
      offline: 0,
    };
    this.weights[initialState] = 1;
    this.luminance = initialState === "offline" ? 0.38 : initialState === "error" ? 0.72 : 1;
    this.errorTone = initialState === "error" ? 1 : 0;

    this.frame = {
      timeSec: 0,
      dtSec: 0,
      state: initialState,
      weights: this.weights,
      breath: 0.5,
      audioLevel: 0,
      inputLevel: 0,
      outputLevel: 0,
      bands: this.bands,
      orbitPhase: 0,
      workPhase: 0,
      notificationPulse: 0,
      luminance: this.luminance,
      errorTone: this.errorTone,
      reducedMotion: false,
    };
  }

  getState(): PresenceState {
    return this.targetState;
  }

  setTargetState(next: PresenceState): void {
    if (this.targetState === next) return;
    this.targetState = next;
    if (next === "notification") {
      this.triggerNotificationPulse();
    }
  }

  triggerNotificationPulse(): void {
    this.notificationTimerSec = 1.6;
    this.sustainedRippleCooldownSec = 1.75;
  }

  step(
    rawDtSec: number,
    audioBus: AudioSignalBus,
    reducedMotion: boolean,
  ): PresenceFrame {
    const dtSec = Math.min(0.08, Math.max(0, rawDtSec));
    this.timeSec += dtSec;

    const rate = 1 / 0.36;
    for (const s of PRESENCE_STATES) {
      const target = s === this.targetState ? 1 : 0;
      this.weights[s] = damp(this.weights[s], target, rate, dtSec);
    }

    const sig = audioBus.read();
    this.inputLevel = envelope(this.inputLevel, sig.inputLevel, 0.055, 0.22, dtSec);
    this.outputLevel = envelope(this.outputLevel, sig.outputLevel, 0.05, 0.2, dtSec);

    const activeSrcBands =
      sig.source === "tts" || this.outputLevel >= this.inputLevel
        ? sig.outputBands
        : sig.inputBands;
    for (let i = 0; i < 4; i++) {
      this.bands[i] = envelope(this.bands[i], activeSrcBands[i], 0.055, 0.22, dtSec);
    }

    if (this.targetState === "notification") {
      if (this.notificationTimerSec <= 0) {
        this.sustainedRippleCooldownSec -= dtSec;
        if (this.sustainedRippleCooldownSec <= 0) {
          this.notificationTimerSec = 1.6;
          this.sustainedRippleCooldownSec = 1.75;
        }
      }
    }
    if (this.notificationTimerSec > 0) {
      this.notificationTimerSec = Math.max(0, this.notificationTimerSec - dtSec);
    }

    const motionScale = reducedMotion ? 0 : 1;
    this.orbitPhase += dtSec * (0.45 + this.weights.thinking * 1.15) * motionScale;
    this.workPhase += dtSec * (0.25 + this.weights.working * 0.72) * motionScale;

    const targetLuminance =
      this.weights.offline * 0.38 +
      this.weights.error * 0.72 +
      (1 - this.weights.offline - this.weights.error) * 1;
    this.luminance = damp(this.luminance, targetLuminance, 4.5, dtSec);
    this.errorTone = damp(this.errorTone, this.targetState === "error" ? 1 : 0, 5.5, dtSec);

    const notificationPulse =
      this.notificationTimerSec > 0 ? this.notificationTimerSec / 1.6 : 0;

    const breath = reducedMotion
      ? 0.5
      : 0.5 + 0.5 * Math.sin((this.timeSec * Math.PI * 2) / 5.2);

    this.frame.timeSec = this.timeSec;
    this.frame.dtSec = dtSec;
    this.frame.state = this.targetState;
    this.frame.breath = breath;
    this.frame.inputLevel = this.inputLevel;
    this.frame.outputLevel = this.outputLevel;
    this.frame.audioLevel = Math.max(this.inputLevel, this.outputLevel);
    this.frame.orbitPhase = this.orbitPhase;
    this.frame.workPhase = this.workPhase;
    this.frame.notificationPulse = notificationPulse;
    this.frame.luminance = this.luminance;
    this.frame.errorTone = this.errorTone;
    this.frame.reducedMotion = reducedMotion;

    return this.frame;
  }

  snapToTarget(audioBus: AudioSignalBus, reducedMotion: boolean): PresenceFrame {
    for (const s of PRESENCE_STATES) {
      this.weights[s] = s === this.targetState ? 1 : 0;
    }
    this.luminance =
      this.targetState === "offline" ? 0.38 : this.targetState === "error" ? 0.72 : 1;
    this.errorTone = this.targetState === "error" ? 1 : 0;
    return this.step(0, audioBus, reducedMotion);
  }
}
