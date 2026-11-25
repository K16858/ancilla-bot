import type { PresenceState } from "./types";

export type FrameSchedulerOptions = {
  element: HTMLElement;
  initialState: PresenceState;
  onTick: (dtSec: number, reducedMotion: boolean) => void;
  onStaticDraw: (reducedMotion: boolean) => void;
};

function targetFpsFor(state: PresenceState, focused: boolean): number {
  switch (state) {
    case "listening":
    case "speaking":
    case "thinking":
    case "notification":
      return focused ? 60 : 24;
    case "working":
      return focused ? 30 : 12;
    case "idle":
    case "offline":
    case "error":
    default:
      return focused ? 24 : 10;
  }
}

/**
 * 24時間常駐を前提とした省電力フレームスケジューラ。
 * 非表示タブ・最小化・画面外では rAF を完全停止し、待機時は FPS を抑えて CPU/GPU 負荷を最小化する。
 */
export class FrameScheduler {
  private readonly element: HTMLElement;
  private readonly onTick: (dtSec: number, reducedMotion: boolean) => void;
  private readonly onStaticDraw: (reducedMotion: boolean) => void;

  private state: PresenceState;
  private started = false;
  private docVisible = typeof document !== "undefined" ? document.visibilityState !== "hidden" : true;
  private windowFocused = typeof document !== "undefined" ? document.hasFocus() : true;
  private intersecting = true;
  private reducedMotion = false;

  private rafId = 0;
  private lastDrawMs = 0;
  private observer: IntersectionObserver | null = null;
  private mql: MediaQueryList | null = null;

  constructor(opts: FrameSchedulerOptions) {
    this.element = opts.element;
    this.state = opts.initialState;
    this.onTick = opts.onTick;
    this.onStaticDraw = opts.onStaticDraw;

    if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
      this.mql = window.matchMedia("(prefers-reduced-motion: reduce)");
      this.reducedMotion = this.mql.matches;
    }
  }

  private handleVisibilityChange = () => {
    this.docVisible = document.visibilityState !== "hidden";
    this.syncLoop();
  };

  private handleFocus = () => {
    this.windowFocused = true;
    this.syncLoop();
  };

  private handleBlur = () => {
    this.windowFocused = false;
    this.syncLoop();
  };

  private handleReducedMotion = (ev: MediaQueryListEvent) => {
    this.reducedMotion = ev.matches;
    this.syncLoop();
  };

  private loop = (nowMs: number) => {
    this.rafId = 0;
    if (!this.shouldRunLoop()) return;

    const minIntervalMs = 1000 / targetFpsFor(this.state, this.windowFocused);
    if (this.lastDrawMs === 0) {
      this.lastDrawMs = nowMs;
      this.onTick(0, this.reducedMotion);
    } else {
      const elapsedMs = nowMs - this.lastDrawMs;
      if (elapsedMs + 1 >= minIntervalMs) {
        this.lastDrawMs = nowMs;
        this.onTick(elapsedMs / 1000, this.reducedMotion);
      }
    }

    if (this.shouldRunLoop()) {
      this.rafId = window.requestAnimationFrame(this.loop);
    }
  };

  private shouldRunLoop(): boolean {
    return (
      this.started &&
      this.docVisible &&
      this.intersecting &&
      !this.reducedMotion
    );
  }

  private syncLoop(): void {
    if (!this.started) return;

    if (!this.docVisible || !this.intersecting) {
      if (this.rafId) {
        window.cancelAnimationFrame(this.rafId);
        this.rafId = 0;
      }
      this.lastDrawMs = 0;
      return;
    }

    if (this.reducedMotion) {
      if (this.rafId) {
        window.cancelAnimationFrame(this.rafId);
        this.rafId = 0;
      }
      this.onStaticDraw(true);
      return;
    }

    if (!this.rafId) {
      this.lastDrawMs = 0;
      this.rafId = window.requestAnimationFrame(this.loop);
    }
  }

  start(): void {
    if (this.started) return;
    this.started = true;

    document.addEventListener("visibilitychange", this.handleVisibilityChange);
    window.addEventListener("focus", this.handleFocus);
    window.addEventListener("blur", this.handleBlur);
    this.mql?.addEventListener("change", this.handleReducedMotion);

    if (typeof IntersectionObserver !== "undefined") {
      this.observer = new IntersectionObserver(
        (entries) => {
          const entry = entries[0];
          if (entry) {
            this.intersecting = entry.isIntersecting;
            this.syncLoop();
          }
        },
        { threshold: 0.01 },
      );
      this.observer.observe(this.element);
    }

    this.onStaticDraw(this.reducedMotion);
    this.syncLoop();
  }

  setState(next: PresenceState): void {
    if (this.state === next) return;
    this.state = next;
    if (this.reducedMotion && this.started && this.docVisible && this.intersecting) {
      this.onStaticDraw(true);
    }
  }

  requestStaticFrame(): void {
    if (this.started && this.docVisible && this.intersecting) {
      this.onStaticDraw(this.reducedMotion);
    }
  }

  stop(): void {
    if (!this.started) return;
    this.started = false;
    if (this.rafId) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = 0;
    }
    document.removeEventListener("visibilitychange", this.handleVisibilityChange);
    window.removeEventListener("focus", this.handleFocus);
    window.removeEventListener("blur", this.handleBlur);
    this.mql?.removeEventListener("change", this.handleReducedMotion);
    this.observer?.disconnect();
    this.observer = null;
  }
}
