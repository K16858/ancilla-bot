import { useCallback, useEffect, useRef, useState } from "react";
import {
  BusyError,
  cancelChat,
  endCompanionSession,
  sendCompanionChat,
  ServiceUnavailableError,
  synthesizeVoice,
  transcribeVoice,
  Unauthorized,
} from "./api";
import {
  playChime,
  playWav,
  speakFallback,
  stopAllPlayback,
} from "./audio/audioEngine";
import {
  acquireMicStream,
  isMicSupported,
  startUtteranceCapture,
} from "./audio/vadRecorder";
import { FILLER_PHRASES, splitSpeechChunks } from "./speechChunks";
import type { AudioSignalBus } from "./presence";
import type { AudioBands } from "./presence/types";
import type { CompanionState, DndSettings, Emotion, SubtitleTurn } from "./types";

type ActiveSubtitle = {
  role: "user" | "assistant";
  text: string;
};

type UseCompanionChatArgs = {
  settings: DndSettings;
  audioBus: AudioSignalBus;
  onStateChange: (next: CompanionState) => void;
  onUnauthorized: () => void;
};

const MAX_HISTORY_TURNS = 60;

function makeTurn(
  role: "user" | "assistant",
  text: string,
  emotion?: Emotion | null,
): SubtitleTurn {
  return {
    id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    role,
    text,
    emotion,
    at: Date.now(),
  };
}

function waitAbortable(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const id = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(id);
      resolve();
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

const FILLER_DELAY_MS = 1000;

type Synth = { ok: true; wav: ArrayBuffer } | { ok: false; err: unknown };

function synth(text: string, signal: AbortSignal): Promise<Synth> {
  return synthesizeVoice(text, signal).then(
    (wav): Synth => ({ ok: true, wav }),
    (err): Synth => ({ ok: false, err }),
  );
}

export function useCompanionChat({
  settings,
  audioBus,
  onStateChange,
  onUnauthorized,
}: UseCompanionChatArgs) {
  const [turns, setTurns] = useState<SubtitleTurn[]>([]);
  const [activeSubtitle, setActiveSubtitle] = useState<ActiveSubtitle | null>(null);
  const [emotion, setEmotion] = useState<Emotion | null>(null);
  const [silenceLeftSec, setSilenceLeftSec] = useState<number | null>(null);
  const [micAvailable, setMicAvailable] = useState<boolean>(() => isMicSupported());
  const [statusNote, setStatusNote] = useState<string>("");
  const [chatError, setChatError] = useState<string>("");

  const sessionEpochRef = useRef<number>(0);
  const turnAbortRef = useRef<AbortController | null>(null);
  const finishRecRef = useRef<(() => void) | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const silenceIntervalRef = useRef<number | null>(null);
  const typingActiveRef = useRef<boolean>(false);
  const resetNextTurnRef = useRef<boolean>(false);
  const settingsRef = useRef<DndSettings>(settings);
  settingsRef.current = settings;

  const clearSilenceTimer = useCallback(() => {
    if (silenceIntervalRef.current !== null) {
      window.clearInterval(silenceIntervalRef.current);
      silenceIntervalRef.current = null;
    }
    setSilenceLeftSec(null);
  }, []);

  const stopMicStream = useCallback(() => {
    const stream = micStreamRef.current;
    micStreamRef.current = null;
    if (stream) {
      for (const track of stream.getTracks()) {
        track.stop();
      }
    }
  }, []);

  const abortCurrentTurn = useCallback((): number => {
    const epoch = ++sessionEpochRef.current;
    clearSilenceTimer();
    finishRecRef.current = null;
    turnAbortRef.current?.abort();
    turnAbortRef.current = null;
    stopAllPlayback();
    audioBus.clearAll();
    return epoch;
  }, [audioBus, clearSilenceTimer]);

  const exitToStandby = useCallback(
    (notifyCore: boolean) => {
      abortCurrentTurn();
      stopMicStream();
      typingActiveRef.current = false;
      setActiveSubtitle(null);
      setEmotion(null);
      setStatusNote("");
      setChatError("");
      onStateChange("standby");
      if (notifyCore) {
        resetNextTurnRef.current = true;
        void endCompanionSession().catch(() => {});
      }
    },
    [abortCurrentTurn, onStateChange, stopMicStream],
  );

  useEffect(() => {
    if (!settings.voiceOutputEnabled) {
      stopAllPlayback();
      audioBus.clearOutput();
    }
  }, [audioBus, settings.voiceOutputEnabled]);

  useEffect(() => {
    return () => {
      sessionEpochRef.current += 1;
      clearSilenceTimer();
      turnAbortRef.current?.abort();
      stopAllPlayback();
      audioBus.clearAll();
      stopMicStream();
    };
  }, [audioBus, clearSilenceTimer, stopMicStream]);

  const startIdleCountdown = useCallback(
    (epoch: number) => {
      clearSilenceTimer();
      const total = Math.max(4, settingsRef.current.silenceTimeoutSec);
      let left = total;
      setSilenceLeftSec(left);
      silenceIntervalRef.current = window.setInterval(() => {
        if (sessionEpochRef.current !== epoch) {
          clearSilenceTimer();
          return;
        }
        if (typingActiveRef.current) return;
        left -= 1;
        setSilenceLeftSec(Math.max(0, left));
        if (left <= 0) {
          exitToStandby(true);
        }
      }, 1000);
    },
    [clearSilenceTimer, exitToStandby],
  );

  const ensureMicStream = useCallback(async (): Promise<MediaStream | null> => {
    if (micStreamRef.current) {
      const live = micStreamRef.current.getTracks().some((t) => t.readyState === "live");
      if (live) return micStreamRef.current;
      micStreamRef.current = null;
    }
    if (!isMicSupported()) {
      setMicAvailable(false);
      return null;
    }
    try {
      const stream = await acquireMicStream();
      micStreamRef.current = stream;
      setMicAvailable(true);
      return stream;
    } catch {
      setMicAvailable(false);
      return null;
    }
  }, []);

  const runListenTurnRef = useRef<(epoch: number, isFollowUp: boolean) => Promise<void>>(
    async () => {},
  );

  const submitUtterance = useCallback(
    async (userText: string, epoch: number) => {
      if (sessionEpochRef.current !== epoch) return;
      const clean = userText.trim();
      if (!clean) {
        await runListenTurnRef.current(epoch, true);
        return;
      }

      clearSilenceTimer();
      setStatusNote("");
      setChatError("");
      setActiveSubtitle({ role: "user", text: clean });
      setTurns((prev) => [...prev, makeTurn("user", clean)].slice(-MAX_HISTORY_TURNS));
      setEmotion("thinking");
      onStateChange("thinking");

      const ctrl = new AbortController();
      turnAbortRef.current = ctrl;

      // 返事が 1 秒たっても来なければ、Core がキャッシュしている相づちを流す（返事が先に来たら流さない）
      let replied = false;
      let filler: Promise<void> = Promise.resolve();
      const fillerTimer = window.setTimeout(() => {
        if (!settingsRef.current.voiceOutputEnabled) return;
        const phrase = FILLER_PHRASES[Math.floor(Math.random() * FILLER_PHRASES.length)];
        filler = (async () => {
          const r = await synth(phrase, ctrl.signal);
          if (!r.ok || replied || ctrl.signal.aborted) return;
          await playWav(r.wav, (lvl, bands) => audioBus.setOutput(lvl, bands), ctrl.signal).catch(() => {});
        })();
      }, FILLER_DELAY_MS);
      // 中断（待機に戻る・アンマウント）でも相づちのタイマーを止める
      ctrl.signal.addEventListener("abort", () => window.clearTimeout(fillerTimer), { once: true });

      try {
        const useReset = resetNextTurnRef.current;
        resetNextTurnRef.current = false;
        const res = await sendCompanionChat(clean, {
          resetPending: useReset,
          signal: ctrl.signal,
        });
        replied = true;
        window.clearTimeout(fillerTimer);
        if (sessionEpochRef.current !== epoch) return;

        const nextEmotion = res.emotion ?? "neutral";
        setTurns((prev) =>
          [...prev, makeTurn("assistant", res.reply, nextEmotion)].slice(-MAX_HISTORY_TURNS),
        );
        setActiveSubtitle({ role: "assistant", text: res.reply });
        setEmotion(nextEmotion);
        onStateChange("speaking");

        if (settingsRef.current.voiceOutputEnabled) {
          // 塊ごとに順に合成し、再生中に次の 1 塊だけ先に合成する（同時 2 本は遅くなる）
          const chunks = splitSpeechChunks(res.reply);
          const onLevel = (lvl: number, bands?: AudioBands) => audioBus.setOutput(lvl, bands);
          let pending = chunks.length ? synth(chunks[0], ctrl.signal) : null;
          await filler; // 相づちの再生と重ならないようにする
          for (let i = 0; pending; i++) {
            const cur = await pending;
            if (ctrl.signal.aborted || sessionEpochRef.current !== epoch) return;
            if (!cur.ok) {
              if (cur.err instanceof Unauthorized) throw cur.err;
              if (!(cur.err instanceof ServiceUnavailableError)) {
                setStatusNote(
                  `音声合成に失敗しました: ${cur.err instanceof Error ? cur.err.message : "不明なエラー"}`,
                );
              }
              await speakFallback(chunks.slice(i).join(""), onLevel, ctrl.signal);
              break;
            }
            pending = i + 1 < chunks.length ? synth(chunks[i + 1], ctrl.signal) : null;
            await playWav(cur.wav, onLevel, ctrl.signal);
            if (ctrl.signal.aborted || sessionEpochRef.current !== epoch) return;
          }
        } else {
          await waitAbortable(1400, ctrl.signal);
        }

        if (sessionEpochRef.current !== epoch) return;
        audioBus.clearOutput();

        if (res.end_conversation) {
          if (settingsRef.current.voiceOutputEnabled) {
            playChime("done");
          }
          exitToStandby(false);
          return;
        }
        await runListenTurnRef.current(epoch, true);
      } catch (err) {
        window.clearTimeout(fillerTimer);
        if (ctrl.signal.aborted || sessionEpochRef.current !== epoch) return;
        if (err instanceof Unauthorized) {
          exitToStandby(false);
          onUnauthorized();
          return;
        }
        setEmotion("sorry");
        if (err instanceof BusyError) {
          setStatusNote("他のチャネルで会話中です。少し待ってから話しかけてください。");
          setChatError("conversation busy");
        } else {
          const msg = err instanceof Error ? err.message : "応答の取得に失敗しました";
          setStatusNote(msg);
          setChatError(msg);
        }
        onStateChange("idle_in_chat");
        startIdleCountdown(epoch);
      }
    },
    [audioBus, clearSilenceTimer, exitToStandby, onStateChange, onUnauthorized, startIdleCountdown],
  );

  const runListenTurn = useCallback(
    async (epoch: number, isFollowUp: boolean) => {
      if (sessionEpochRef.current !== epoch) return;
      onStateChange(isFollowUp ? "idle_in_chat" : "listening");
      if (isFollowUp) {
        startIdleCountdown(epoch);
      } else {
        clearSilenceTimer();
      }

      const stream = await ensureMicStream();
      if (sessionEpochRef.current !== epoch) return;

      if (!stream) {
        setStatusNote("マイクが利用できないため、テキスト入力をご利用ください。");
        onStateChange("idle_in_chat");
        if (!isFollowUp) {
          startIdleCountdown(epoch);
        }
        return;
      }

      const ctrl = new AbortController();
      turnAbortRef.current = ctrl;

      const captureTimeoutMs = isFollowUp
        ? 3_600_000
        : Math.max(settingsRef.current.silenceTimeoutSec, 12) * 1000;

      const { promise, finishNow } = startUtteranceCapture(stream, {
        noSpeechTimeoutMs: captureTimeoutMs,
        silenceAfterSpeechMs: settingsRef.current.vadSilenceSec * 1000,
        onSpeechStart: () => {
          if (sessionEpochRef.current !== epoch) return;
          clearSilenceTimer();
          setStatusNote("");
          setChatError("");
          onStateChange("listening");
        },
        onLevel: (lvl, bands) => {
          if (sessionEpochRef.current === epoch) {
            audioBus.setInput(lvl, bands);
          }
        },
        signal: ctrl.signal,
      });
      finishRecRef.current = finishNow;

      const captured = await promise;
      finishRecRef.current = null;
      audioBus.clearInput();
      if (sessionEpochRef.current !== epoch) return;

      if (captured.status === "aborted") return;
      if (captured.status === "timeout") {
        exitToStandby(isFollowUp);
        return;
      }

      clearSilenceTimer();
      onStateChange("thinking");
      setEmotion("thinking");

      try {
        const transcript = await transcribeVoice(
          captured.blob,
          captured.mimeType,
          settingsRef.current.sttPrompt,
          ctrl.signal,
        );
        if (sessionEpochRef.current !== epoch) return;
        if (!transcript) {
          setStatusNote("聞き取れませんでした。もう一度どうぞ。");
          setEmotion("neutral");
          onStateChange("idle_in_chat");
          startIdleCountdown(epoch);
          return;
        }
        await submitUtterance(transcript, epoch);
      } catch (err) {
        if (ctrl.signal.aborted || sessionEpochRef.current !== epoch) return;
        if (err instanceof Unauthorized) {
          exitToStandby(false);
          onUnauthorized();
          return;
        }
        if (err instanceof ServiceUnavailableError) {
          setMicAvailable(false);
          setStatusNote("音声認識 (STT) が未設定のため、テキスト入力で会話できます。");
        } else {
          const msg = `音声認識に失敗しました: ${err instanceof Error ? err.message : "不明なエラー"}`;
          setStatusNote(msg);
          setChatError(msg);
        }
        setEmotion("sorry");
        onStateChange("idle_in_chat");
        startIdleCountdown(epoch);
      }
    },
    [
      audioBus,
      clearSilenceTimer,
      ensureMicStream,
      exitToStandby,
      onStateChange,
      onUnauthorized,
      startIdleCountdown,
      submitUtterance,
    ],
  );

  runListenTurnRef.current = runListenTurn;

  const startChat = useCallback(async () => {
    const epoch = abortCurrentTurn();
    setEmotion("happy");
    setStatusNote("");
    setChatError("");
    if (settingsRef.current.voiceOutputEnabled) {
      playChime("listen");
    }
    await runListenTurn(epoch, false);
  }, [abortCurrentTurn, runListenTurn]);

  const finishListeningNow = useCallback(() => {
    finishRecRef.current?.();
  }, []);

  const cancelThinking = useCallback(() => {
    const epoch = abortCurrentTurn();
    void cancelChat().catch(() => {});
    setEmotion("neutral");
    setStatusNote("応答を中断しました。");
    setChatError("");
    onStateChange("idle_in_chat");
    startIdleCountdown(epoch);
  }, [abortCurrentTurn, onStateChange, startIdleCountdown]);

  const interruptSpeaking = useCallback(() => {
    const epoch = abortCurrentTurn();
    setStatusNote("");
    setChatError("");
    if (settingsRef.current.voiceOutputEnabled) {
      playChime("listen");
    }
    void runListenTurn(epoch, false);
  }, [abortCurrentTurn, runListenTurn]);

  const listenAgain = useCallback(() => {
    const epoch = abortCurrentTurn();
    setStatusNote("");
    setChatError("");
    if (settingsRef.current.voiceOutputEnabled) {
      playChime("listen");
    }
    void runListenTurn(epoch, false);
  }, [abortCurrentTurn, runListenTurn]);

  const submitText = useCallback(
    (text: string) => {
      const clean = text.trim();
      if (!clean) return;
      const epoch = abortCurrentTurn();
      typingActiveRef.current = false;
      void submitUtterance(clean, epoch);
    },
    [abortCurrentTurn, submitUtterance],
  );

  const setTypingActive = useCallback((active: boolean) => {
    typingActiveRef.current = active;
  }, []);

  const clearHistory = useCallback(() => {
    setTurns([]);
    setActiveSubtitle(null);
  }, []);

  return {
    turns,
    activeSubtitle,
    emotion,
    silenceLeftSec,
    micAvailable,
    statusNote,
    chatError,
    startChat,
    finishListeningNow,
    cancelThinking,
    interruptSpeaking,
    listenAgain,
    submitText,
    setTypingActive,
    clearHistory,
    exitToStandby,
  };
}
