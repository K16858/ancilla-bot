import { useEffect, useRef } from "react";
import {
  createOrbRenderer,
  FrameScheduler,
  PresenceAnimationController,
  type AudioSignalBus,
  type PresenceRenderer,
  type PresenceRendererFactory,
  type PresenceState,
} from "../presence";
import type { Emotion } from "../types";

export type PresenceVisualizerProps = {
  state: PresenceState;
  audioBus: AudioSignalBus;
  emotion?: Emotion | null;
  notificationSeq?: number;
  workingIntensity?: number;
  rendererFactory?: PresenceRendererFactory;
  interactive?: boolean;
  ariaLabel?: string;
  onActivate?: () => void;
};

/**
 * 独立した中央ビジュアライザーコンポーネント。
 * rendererFactory を差し替えるだけで 2D Orb から Live2D / VRM へ置換できる。
 */
export function PresenceVisualizer({
  state,
  audioBus,
  emotion = null,
  notificationSeq = 0,
  workingIntensity = 0,
  rendererFactory = createOrbRenderer,
  interactive = false,
  ariaLabel = "Ancilla に話しかける",
  onActivate,
}: PresenceVisualizerProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const controllerRef = useRef<PresenceAnimationController | null>(null);
  const schedulerRef = useRef<FrameScheduler | null>(null);
  const rendererRef = useRef<PresenceRenderer | null>(null);
  const factoryRef = useRef(rendererFactory);
  factoryRef.current = rendererFactory;

  const prevNotifSeqRef = useRef(notificationSeq);
  const workingIntensityRef = useRef(workingIntensity);
  workingIntensityRef.current = workingIntensity;

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    const renderer = factoryRef.current();
    rendererRef.current = renderer;
    renderer.mount(host);

    const controller = new PresenceAnimationController(state);
    controllerRef.current = controller;

    const measure = () => {
      const rect = host.getBoundingClientRect();
      renderer.resize(rect.width, rect.height, window.devicePixelRatio || 1);
    };
    measure();

    const scheduler = new FrameScheduler({
      element: host,
      initialState: state,
      onTick: (dtSec, reducedMotion) => {
        const frame = controller.step(dtSec, audioBus, reducedMotion);
        renderer.render(frame);
      },
      onStaticDraw: (reducedMotion) => {
        const frame = controller.snapToTarget(audioBus, reducedMotion);
        renderer.render(frame);
      },
    });
    schedulerRef.current = scheduler;

    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(() => {
        measure();
        scheduler.requestStaticFrame();
      });
      resizeObserver.observe(host);
    }

    scheduler.start();

    return () => {
      resizeObserver?.disconnect();
      scheduler.stop();
      renderer.dispose();
      schedulerRef.current = null;
      controllerRef.current = null;
      rendererRef.current = null;
    };
  }, [audioBus, rendererFactory]);

  useEffect(() => {
    controllerRef.current?.setTargetState(state);
    schedulerRef.current?.setState(state);
  }, [state]);

  useEffect(() => {
    if (notificationSeq !== prevNotifSeqRef.current) {
      prevNotifSeqRef.current = notificationSeq;
      controllerRef.current?.triggerNotificationPulse();
      schedulerRef.current?.requestStaticFrame();
    }
  }, [notificationSeq]);

  const stageNode = (
    <div
      ref={hostRef}
      className="visualizer-host"
      data-presence={state}
      data-emotion={emotion ?? undefined}
      data-working-intensity={workingIntensityRef.current > 0 ? "active" : undefined}
    />
  );

  if (interactive && onActivate) {
    return (
      <button
        type="button"
        className="visualizer-trigger"
        onClick={onActivate}
        aria-label={ariaLabel}
      >
        {stageNode}
      </button>
    );
  }

  return stageNode;
}
