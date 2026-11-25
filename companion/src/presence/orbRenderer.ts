import type { PresenceFrame, PresenceRenderer } from "./types";

const VERTEX_COUNT = 48;
const PARTICLE_COUNT = 22;

type ParticleSeed = {
  theta: number;
  phi: number;
  speed: number;
  size: number;
  orbitScale: number;
};

function buildSeeds(): ParticleSeed[] {
  const seeds: ParticleSeed[] = [];
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < PARTICLE_COUNT; i++) {
    const y = 1 - (i / (PARTICLE_COUNT - 1)) * 2;
    const phi = Math.acos(Math.max(-1, Math.min(1, y)));
    seeds.push({
      theta: i * goldenAngle,
      phi,
      speed: 0.65 + ((i * 7) % 11) * 0.07,
      size: 1.05 + ((i * 3) % 5) * 0.25,
      orbitScale: 0.72 + ((i * 5) % 9) * 0.045,
    });
  }
  return seeds;
}

function clampByte(n: number): number {
  return n < 0 ? 0 : n > 255 ? 255 : Math.round(n);
}

/** モノクロ基調でエラー時のみ控えめなロゼ・アッシュを混ぜる。 */
function toneRgba(errorTone: number, baseLuma: number, alpha: number): string {
  const r = clampByte(baseLuma * (1 - errorTone) + (baseLuma * 0.85 + 48) * errorTone);
  const g = clampByte(baseLuma * (1 - errorTone) + baseLuma * 0.48 * errorTone);
  const b = clampByte(baseLuma * (1 - errorTone) + baseLuma * 0.5 * errorTone);
  const a = alpha < 0 ? 0 : alpha > 1 ? 1 : alpha;
  return `rgba(${r}, ${g}, ${b}, ${a.toFixed(3)})`;
}

/**
 * モノクロームの彫刻的な発光・変形オーブ（2D Canvas 実装）。
 * 将来 Live2D / VRM レンダラーへ差し替える場合も PresenceRenderer 契約のみを実装すればよい。
 */
export function createOrbRenderer(): PresenceRenderer {
  let canvas: HTMLCanvasElement | null = null;
  let ctx: CanvasRenderingContext2D | null = null;
  let host: HTMLElement | null = null;
  let cssWidth = 0;
  let cssHeight = 0;
  let dpr = 1;

  // 毎フレームの GC 負荷を避けるための事前確保バッファ
  const xs = new Float32Array(VERTEX_COUNT);
  const ys = new Float32Array(VERTEX_COUNT);
  const seeds = buildSeeds();

  const traceHarmonicContour = (
    c: CanvasRenderingContext2D,
    cx: number,
    cy: number,
    baseRadius: number,
    frame: PresenceFrame,
    layerIndex: number,
  ) => {
    const t = frame.timeSec;
    const wListen = frame.weights.listening;
    const wSpeak = frame.weights.speaking;
    const wWork = frame.weights.working;
    const wNotif = frame.weights.notification;
    const wOff = frame.weights.offline;
    const motionDamp = frame.reducedMotion ? 0 : Math.max(0.18, 1 - wOff * 0.82);

    const b0 = frame.bands[0];
    const b1 = frame.bands[1];
    const b2 = frame.bands[2];
    const b3 = frame.bands[3];

    const layerScale = layerIndex === 0 ? 1 : layerIndex === 1 ? 0.94 : 0.87;
    const layerPhase = layerIndex * 1.45;
    const listenAmp = wListen * frame.inputLevel;
    const speakAmp = wSpeak * frame.outputLevel;
    // 通知時の読み上げ音声（alert + TTS）も有機的にオーブへ反映する
    const alertVoiceAmp = wNotif * frame.outputLevel;

    for (let i = 0; i < VERTEX_COUNT; i++) {
      const a = (i / VERTEX_COUNT) * Math.PI * 2;
      const idleDrift =
        motionDamp *
        (0.014 * Math.sin(a * 2 + t * 0.55 + layerPhase) +
          0.008 * Math.cos(a * 3 - t * 0.38 + layerPhase));

      const listenWave =
        listenAmp *
        (0.11 * Math.sin(a * 3 + t * 3.8 + layerPhase) +
          0.068 * (0.4 + b1) * Math.cos(a * 5 - t * 5.1 + layerPhase) +
          0.044 * (0.3 + b2) * Math.sin(a * 7 + t * 6.4));

      const speakWave =
        (speakAmp + alertVoiceAmp * 0.85) *
        (0.12 * Math.sin(a * 2 + t * 2.9 + layerPhase) +
          0.08 * (0.4 + b1) * Math.cos(a * 3 - t * 3.7 + layerPhase) +
          0.05 * (0.3 + b3) * Math.sin(a * 5 + t * 4.9));

      const workRipple =
        wWork * motionDamp * 0.015 * Math.sin(a * 4 - frame.workPhase * 1.5 + layerPhase);

      const totalMod =
        1 +
        0.025 * (b0 * (listenAmp + speakAmp)) +
        idleDrift +
        listenWave +
        speakWave +
        workRipple;

      const r = baseRadius * layerScale * totalMod;
      xs[i] = cx + Math.cos(a) * r;
      ys[i] = cy + Math.sin(a) * r;
    }

    c.beginPath();
    const firstMidX = (xs[VERTEX_COUNT - 1] + xs[0]) * 0.5;
    const firstMidY = (ys[VERTEX_COUNT - 1] + ys[0]) * 0.5;
    c.moveTo(firstMidX, firstMidY);
    for (let i = 0; i < VERTEX_COUNT; i++) {
      const next = i + 1 < VERTEX_COUNT ? i + 1 : 0;
      const midX = (xs[i] + xs[next]) * 0.5;
      const midY = (ys[i] + ys[next]) * 0.5;
      c.quadraticCurveTo(xs[i], ys[i], midX, midY);
    }
    c.closePath();
  };

  return {
    id: "monochrome-orb-2d",

    mount(container: HTMLElement) {
      host = container;
      const el = document.createElement("canvas");
      el.className = "orb-canvas";
      el.setAttribute("aria-hidden", "true");
      container.appendChild(el);
      canvas = el;
      ctx = el.getContext("2d", { alpha: true });
    },

    resize(width: number, height: number, nextDpr: number) {
      cssWidth = Math.max(1, width);
      cssHeight = Math.max(1, height);
      dpr = Math.min(2, Math.max(1, nextDpr || 1));
      if (!canvas) return;
      canvas.width = Math.round(cssWidth * dpr);
      canvas.height = Math.round(cssHeight * dpr);
      canvas.style.width = `${cssWidth}px`;
      canvas.style.height = `${cssHeight}px`;
    },

    render(frame: PresenceFrame) {
      const c = ctx;
      if (!c || cssWidth <= 0 || cssHeight <= 0) return;

      c.setTransform(dpr, 0, 0, dpr, 0, 0);
      c.clearRect(0, 0, cssWidth, cssHeight);

      const cx = cssWidth * 0.5;
      const cy = cssHeight * 0.5;
      const minDim = Math.min(cssWidth, cssHeight);

      const wIdle = frame.weights.idle;
      const wListen = frame.weights.listening;
      const wThink = frame.weights.thinking;
      const wSpeak = frame.weights.speaking;
      const wWork = frame.weights.working;
      const wNotif = frame.weights.notification;
      const lum = frame.luminance;
      const err = frame.errorTone;

      const breathRadiusFactor =
        1 +
        wIdle * 0.036 * (frame.breath - 0.5) +
        wSpeak * frame.outputLevel * 0.08 +
        wListen * frame.inputLevel * 0.055 +
        frame.notificationPulse * 0.055;

      const R = minDim * 0.275 * breathRadiusFactor;

      // 1. 周囲の柔らかなモノクロ光暈
      const haloRadius = R * (1.72 + frame.audioLevel * 0.35 + frame.notificationPulse * 0.25);
      const haloGrad = c.createRadialGradient(cx, cy, R * 0.15, cx, cy, haloRadius);
      const haloPeak = (0.14 + frame.audioLevel * 0.12 + wNotif * 0.08) * lum;
      haloGrad.addColorStop(0, toneRgba(err, 224, haloPeak));
      haloGrad.addColorStop(0.55, toneRgba(err, 175, haloPeak * 0.34));
      haloGrad.addColorStop(1, toneRgba(err, 120, 0));
      c.fillStyle = haloGrad;
      c.beginPath();
      c.arc(cx, cy, haloRadius, 0, Math.PI * 2);
      c.fill();

      // 2. Notification パルス波紋（2重の細い拡大リング）
      if (frame.notificationPulse > 0.004) {
        const progress = 1 - frame.notificationPulse;
        for (let rIdx = 0; rIdx < 2; rIdx++) {
          const p = (progress + rIdx * 0.26) % 1;
          const ringAlpha = Math.sin(p * Math.PI) * 0.42 * frame.notificationPulse * lum;
          if (ringAlpha > 0.005) {
            c.strokeStyle = toneRgba(err, 242, ringAlpha);
            c.lineWidth = 1;
            c.beginPath();
            c.arc(cx, cy, R * (1.02 + p * 0.72), 0, Math.PI * 2);
            c.stroke();
          }
        }
      }

      // 3. Working 外周リング（極細の目盛りリングと滑らかな進捗アーク）
      if (wWork > 0.01) {
        const workRadius = R * 1.3;
        c.save();
        c.strokeStyle = toneRgba(err, 200, 0.14 * wWork * lum);
        c.lineWidth = 0.75;
        c.setLineDash([1.5, 5.5]);
        c.beginPath();
        c.arc(cx, cy, workRadius, 0, Math.PI * 2);
        c.stroke();
        c.setLineDash([]);

        const arcStart = frame.workPhase - Math.PI * 0.5;
        c.strokeStyle = toneRgba(err, 238, 0.56 * wWork * lum);
        c.lineWidth = 1.25;
        c.lineCap = "round";
        c.beginPath();
        c.arc(cx, cy, workRadius, arcStart, arcStart + Math.PI * 0.42);
        c.stroke();
        c.restore();
      }

      // 4. Thinking 背面粒子 & 極細オービタルリング
      if (wThink > 0.01) {
        for (let i = 0; i < seeds.length; i++) {
          const s = seeds[i];
          const lon = s.theta + frame.orbitPhase * s.speed;
          const sinPhi = Math.sin(s.phi);
          const x3 = sinPhi * Math.cos(lon);
          const y3 = Math.cos(s.phi);
          const z3 = sinPhi * Math.sin(lon);
          if (z3 >= 0) continue;
          const orbitR = R * 1.12 * s.orbitScale;
          const px = cx + x3 * orbitR;
          const py = cy + (y3 * 0.78 + z3 * 0.25) * orbitR;
          const pAlpha = (0.14 + (z3 + 1) * 0.16) * wThink * lum;
          c.fillStyle = toneRgba(err, 235, pAlpha);
          c.beginPath();
          c.arc(px, py, s.size * 0.8, 0, Math.PI * 2);
          c.fill();
        }

        c.save();
        c.translate(cx, cy);
        c.rotate(frame.orbitPhase * 0.45);
        c.scale(1, 0.38);
        c.strokeStyle = toneRgba(err, 236, 0.26 * wThink * lum);
        c.lineWidth = 0.9;
        c.beginPath();
        c.arc(0, 0, R * 1.24, 0, Math.PI * 2);
        c.stroke();
        c.restore();

        c.save();
        c.translate(cx, cy);
        c.rotate(-frame.orbitPhase * 0.34 + 0.95);
        c.scale(1, 0.32);
        c.strokeStyle = toneRgba(err, 215, 0.2 * wThink * lum);
        c.lineWidth = 0.85;
        c.beginPath();
        c.arc(0, 0, R * 1.32, 0, Math.PI * 2);
        c.stroke();
        c.restore();
      }

      // 5. 音声発話・聴取時の微細な共鳴エコー輪郭
      const voicePresence = Math.max(wListen * frame.inputLevel, (wSpeak + wNotif * 0.8) * frame.outputLevel);
      if (voicePresence > 0.025) {
        for (let e = 0; e < 2; e++) {
          const echoAlpha = voicePresence * (0.2 - e * 0.08) * lum;
          traceHarmonicContour(c, cx, cy, R * (1.1 + e * 0.095), frame, e + 1);
          c.strokeStyle = toneRgba(err, 236, echoAlpha);
          c.lineWidth = 0.8;
          c.stroke();
        }
      }

      // 6. 球体コア層（彫刻的な黒鉛〜アラバスター階調）
      traceHarmonicContour(c, cx, cy, R, frame, 0);
      const coreGrad = c.createRadialGradient(
        cx - R * 0.24,
        cy - R * 0.28,
        R * 0.06,
        cx,
        cy,
        R * 1.1,
      );
      const centerBrightness = (0.34 + wIdle * 0.08 * frame.breath + frame.audioLevel * 0.24 + wNotif * 0.16) * lum;
      coreGrad.addColorStop(0, toneRgba(err, 245, Math.min(0.95, 0.48 + centerBrightness * 0.55)));
      coreGrad.addColorStop(0.42, toneRgba(err, 128, (0.58 + frame.audioLevel * 0.14) * lum));
      coreGrad.addColorStop(0.84, toneRgba(err, 36, 0.92));
      coreGrad.addColorStop(1, toneRgba(err, 215, (0.28 + frame.audioLevel * 0.18) * lum));
      c.fillStyle = coreGrad;
      c.fill();

      // 7. 重層半透明メンブレン（液体金属・フロストガラスのような奥行き）
      c.save();
      c.globalCompositeOperation = "lighter";
      for (let layer = 1; layer <= 2; layer++) {
        traceHarmonicContour(c, cx, cy, R, frame, layer);
        const layerGrad = c.createRadialGradient(
          cx + (layer === 1 ? R * 0.16 : -R * 0.18),
          cy + (layer === 1 ? -R * 0.12 : R * 0.18),
          R * 0.05,
          cx,
          cy,
          R * 0.96,
        );
        const layerAlpha = (layer === 1 ? 0.19 : 0.15) * lum * (1 + frame.audioLevel * 0.35);
        layerGrad.addColorStop(0, toneRgba(err, 244, Math.min(0.36, layerAlpha)));
        layerGrad.addColorStop(0.65, toneRgba(err, 190, Math.min(0.2, layerAlpha * 0.45)));
        layerGrad.addColorStop(1, toneRgba(err, 160, 0));
        c.fillStyle = layerGrad;
        c.fill();
      }
      c.restore();

      // 8. 内部核の控えめな発光とエッジの極細スペキュラ輪郭
      const nucleusAlpha = (0.24 + wIdle * 0.14 * frame.breath + frame.audioLevel * 0.26 + wNotif * 0.22) * lum;
      const nucleusGrad = c.createRadialGradient(
        cx - R * 0.16,
        cy - R * 0.18,
        0,
        cx - R * 0.1,
        cy - R * 0.12,
        R * 0.56,
      );
      nucleusGrad.addColorStop(0, toneRgba(err, 250, Math.min(0.75, nucleusAlpha)));
      nucleusGrad.addColorStop(1, toneRgba(err, 240, 0));
      c.fillStyle = nucleusGrad;
      c.beginPath();
      c.arc(cx - R * 0.12, cy - R * 0.14, R * 0.56, 0, Math.PI * 2);
      c.fill();

      traceHarmonicContour(c, cx, cy, R, frame, 0);
      c.strokeStyle = toneRgba(err, 238, (0.34 + frame.audioLevel * 0.28 + wNotif * 0.22) * lum);
      c.lineWidth = 1;
      c.stroke();

      // 9. Thinking 前面粒子（手前側を横切る銀色の微粒子）
      if (wThink > 0.01) {
        for (let i = 0; i < seeds.length; i++) {
          const s = seeds[i];
          const lon = s.theta + frame.orbitPhase * s.speed;
          const sinPhi = Math.sin(s.phi);
          const x3 = sinPhi * Math.cos(lon);
          const y3 = Math.cos(s.phi);
          const z3 = sinPhi * Math.sin(lon);
          if (z3 < 0) continue;
          const orbitR = R * 1.14 * s.orbitScale;
          const px = cx + x3 * orbitR;
          const py = cy + (y3 * 0.78 + z3 * 0.25) * orbitR;
          const pAlpha = (0.35 + z3 * 0.55) * wThink * lum;
          c.fillStyle = toneRgba(err, 246, pAlpha);
          c.beginPath();
          c.arc(px, py, s.size * (0.9 + z3 * 0.45), 0, Math.PI * 2);
          c.fill();
        }
      }
    },

    dispose() {
      if (canvas && host && canvas.parentElement === host) {
        host.removeChild(canvas);
      }
      canvas = null;
      ctx = null;
      host = null;
    },
  };
}
