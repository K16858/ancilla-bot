import { useState } from "react";
import { unlockAudio } from "../audio/audioEngine";
import type { AudioSignalBus } from "../presence";
import type { Me } from "../types";
import { AncillaBrand } from "./AncillaBrand";
import { PresenceVisualizer } from "./PresenceVisualizer";

type UnlockViewProps = {
  me: Me;
  audioBus: AudioSignalBus;
  onUnlocked: () => void;
  onLogout: () => void;
};

type NavigatorWithWakeLock = Navigator & {
  wakeLock?: { request(type: "screen"): Promise<unknown> };
};

export function UnlockView({ me, audioBus, onUnlocked, onLogout }: UnlockViewProps) {
  const [busy, setBusy] = useState(false);

  const handleStart = async () => {
    setBusy(true);
    try {
      await unlockAudio();
    } catch {
      // 音声デバイスが使えない環境でも進行する
    } finally {
      setBusy(false);
    }
    try {
      void (navigator as NavigatorWithWakeLock).wakeLock?.request("screen")?.catch(() => {});
    } catch {
      // WakeLock が使えない環境でも進行する
    }
    onUnlocked();
  };

  return (
    <main className="ambient-shell">
      <header className="ambient-header">
        <div className="brand-cluster">
          <AncillaBrand />
          <span className="muted unlock-role">
            {me.name} · {me.role}
          </span>
        </div>
        <button type="button" className="ghost-btn compact-btn" onClick={onLogout}>
          トークン変更
        </button>
      </header>

      <section className="ambient-center">
        <PresenceVisualizer
          state="idle"
          audioBus={audioBus}
          interactive
          ariaLabel="タップして開始"
          onActivate={() => void handleStart()}
        />
      </section>

      <section className="ambient-readout">
        <p className="state-caption">音声再生と常駐表示の準備が整っています</p>
        <button
          type="button"
          className="primary-btn"
          onClick={() => void handleStart()}
          disabled={busy}
        >
          {busy ? "準備中…" : "タップして開始"}
        </button>
      </section>

      <footer className="ambient-footer" />
    </main>
  );
}
