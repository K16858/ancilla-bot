import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  cancelTimer,
  clearToken,
  createTimer,
  fetchApprovals,
  fetchIncidents,
  fetchMe,
  fetchNotifications,
  fetchTimers,
  getToken,
  stopTimer,
  streamCompanion,
  synthesizeVoice,
  Unauthorized,
} from "./api";
import {
  playChime,
  playWav,
  speakFallback,
  startAlarmLoop,
  stopAllPlayback,
} from "./audio/audioEngine";
import { NoopWakeWordEngine } from "./audio/wakeWord";
import { ActivitySheet, type ActivityTab } from "./components/ActivitySheet";
import { AmbientCompanionView } from "./components/AmbientCompanionView";
import { LoginView } from "./components/LoginView";
import { SettingsModal } from "./components/SettingsModal";
import { UnlockView } from "./components/UnlockView";
import {
  classifyNotification,
  isDndActive,
  loadSettings,
  isJobReport,
  jobReportSpeech,
  notificationSummarySpeech,
  saveSettings,
} from "./notifications";
import {
  createAudioSignalBus,
  resolvePresenceState,
  type PresenceTaskSummary,
} from "./presence";
import { computeClockOffsetMs, formatCountdown, hasLocalTimerExpired, remainingSeconds, sortTimers } from "./timers";
import type {
  AlertContext,
  ApprovalItem,
  CompanionState,
  ConnState,
  DndSettings,
  IncidentItem,
  Me,
  NotificationItem,
  TimerItem,
} from "./types";
import { useCompanionChat } from "./useCompanionChat";

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [authChecking, setAuthChecking] = useState<boolean>(() => Boolean(getToken()));
  const [state, setState] = useState<CompanionState>("uninitialized");
  const [conn, setConn] = useState<ConnState>("connecting");
  const [online, setOnline] = useState<boolean>(() =>
    typeof navigator !== "undefined" ? navigator.onLine : true,
  );
  const [now, setNow] = useState<Date>(() => new Date());
  const [clockOffsetMs, setClockOffsetMs] = useState<number>(0);
  const [timers, setTimers] = useState<TimerItem[]>([]);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [incidents, setIncidents] = useState<IncidentItem[]>([]);
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const [unreadCount, setUnreadCount] = useState<number>(0);
  const [activeToast, setActiveToast] = useState<NotificationItem | null>(null);
  const [notificationSeq, setNotificationSeq] = useState<number>(0);
  const [notificationActive, setNotificationActive] = useState<boolean>(false);
  const [settings, setSettings] = useState<DndSettings>(() => loadSettings());
  const [bannerError, setBannerError] = useState<string>("");
  const [alertContext, setAlertContext] = useState<AlertContext | null>(null);
  const [activityOpen, setActivityOpen] = useState<boolean>(false);
  const [activityTab, setActivityTab] = useState<ActivityTab>("history");
  const [settingsOpen, setSettingsOpen] = useState<boolean>(false);
  const [textOpen, setTextOpen] = useState<boolean>(false);

  const audioBus = useMemo(() => createAudioSignalBus(), []);
  const wakeWordEngine = useMemo(() => new NoopWakeWordEngine(), []);

  const settingsRef = useRef(settings);
  settingsRef.current = settings;
  const stateRef = useRef(state);
  stateRef.current = state;
  const alertContextRef = useRef(alertContext);
  alertContextRef.current = alertContext;
  const clockOffsetRef = useRef(clockOffsetMs);
  clockOffsetRef.current = clockOffsetMs;

  const alarmStopRef = useRef<(() => void) | null>(null);
  const alertAbortRef = useRef<AbortController | null>(null);
  const autoReturnTimerRef = useRef<number | null>(null);
  const notifPulseTimerRef = useRef<number | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const triggeredTimerIdsRef = useRef<Set<string>>(new Set());
  const dismissedTimerIdsRef = useRef<Set<string>>(new Set());
  // 会話中・アラート中に届いた仕事の報告。state が standby に戻ったら 1 件ずつ読み上げる
  const jobReportQueueRef = useRef<NotificationItem[]>([]);

  const dndActive = useMemo(() => isDndActive(settings, now), [settings, now]);

  const pulseNotificationOrb = useCallback(() => {
    setNotificationSeq((n) => n + 1);
    setNotificationActive(true);
    if (notifPulseTimerRef.current !== null) {
      window.clearTimeout(notifPulseTimerRef.current);
    }
    notifPulseTimerRef.current = window.setTimeout(() => {
      notifPulseTimerRef.current = null;
      setNotificationActive(false);
    }, 1600);
  }, []);

  const clearAlertMedia = useCallback(() => {
    if (autoReturnTimerRef.current !== null) {
      window.clearTimeout(autoReturnTimerRef.current);
      autoReturnTimerRef.current = null;
    }
    alarmStopRef.current?.();
    alarmStopRef.current = null;
    alertAbortRef.current?.abort();
    alertAbortRef.current = null;
    stopAllPlayback();
    audioBus.clearOutput();
  }, [audioBus]);

  useEffect(() => {
    const onOnline = () => setOnline(true);
    const onOffline = () => setOnline(false);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      if (notifPulseTimerRef.current !== null) window.clearTimeout(notifPulseTimerRef.current);
      if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current);
      clearAlertMedia();
      audioBus.clearAll();
      void wakeWordEngine.stop();
    };
  }, [audioBus, clearAlertMedia, wakeWordEngine]);

  const handleLogout = useCallback(() => {
    clearAlertMedia();
    audioBus.clearAll();
    clearToken();
    jobReportQueueRef.current = [];
    setMe(null);
    setState("uninitialized");
    setTimers([]);
    setApprovals([]);
    setIncidents([]);
    setNotifications([]);
    setUnreadCount(0);
    setActiveToast(null);
    setAlertContext(null);
    setActivityOpen(false);
    setSettingsOpen(false);
    setTextOpen(false);
    setBannerError("");
  }, [audioBus, clearAlertMedia]);

  const chat = useCompanionChat({
    settings,
    audioBus,
    onStateChange: setState,
    onUnauthorized: handleLogout,
  });
  const chatRef = useRef(chat);
  chatRef.current = chat;

  const prevMicRef = useRef(chat.micAvailable);
  useEffect(() => {
    const inChat =
      state === "listening" ||
      state === "thinking" ||
      state === "speaking" ||
      state === "idle_in_chat";
    if (inChat && !chat.micAvailable && prevMicRef.current) {
      setTextOpen(true);
    }
    prevMicRef.current = chat.micAvailable;
  }, [chat.micAvailable, state]);

  const speakAlertSpeech = useCallback(
    async (text: string, signal: AbortSignal) => {
      if (!settingsRef.current.voiceOutputEnabled) return;
      try {
        const wav = await synthesizeVoice(text, signal);
        if (signal.aborted) return;
        await playWav(
          wav,
          (lvl, bands) => audioBus.setOutput(lvl, bands),
          signal,
        );
      } catch (err) {
        if (signal.aborted) return;
        if (err instanceof Unauthorized) {
          handleLogout();
          return;
        }
        await speakFallback(
          text,
          (lvl, bands) => audioBus.setOutput(lvl, bands),
          signal,
        );
      } finally {
        audioBus.clearOutput();
      }
    },
    [audioBus, handleLogout],
  );

  const stopAlert = useCallback(async () => {
    const ctx = alertContextRef.current;
    clearAlertMedia();
    setAlertContext(null);
    setState("standby");

    if (ctx?.kind === "timer") {
      for (const t of ctx.timers) {
        dismissedTimerIdsRef.current.add(t.id);
        try {
          await stopTimer(t.id);
        } catch {
          if (t.status === "running") {
            window.setTimeout(() => {
              void stopTimer(t.id).catch(() => {});
            }, 1100);
          }
        }
      }
      try {
        const payload = await fetchTimers(false);
        setTimers(payload.timers);
        setClockOffsetMs(computeClockOffsetMs(payload.server_now));
      } catch {
        // SSE will sync
      }
    }
  }, [clearAlertMedia]);

  const triggerTimerAlert = useCallback(
    (firingList: TimerItem[]) => {
      if (firingList.length === 0) return;
      for (const t of firingList) {
        triggeredTimerIdsRef.current.add(t.id);
      }

      if (alertContextRef.current?.kind === "timer") {
        setAlertContext({ kind: "timer", timers: firingList });
        return;
      }

      if (
        stateRef.current === "listening" ||
        stateRef.current === "thinking" ||
        stateRef.current === "speaking" ||
        stateRef.current === "idle_in_chat"
      ) {
        chatRef.current.exitToStandby(true);
      }

      clearAlertMedia();
      setActivityOpen(false);
      setSettingsOpen(false);
      setAlertContext({ kind: "timer", timers: firingList });
      setState("alerting");
      pulseNotificationOrb();

      alarmStopRef.current = startAlarmLoop();
      const ctrl = new AbortController();
      alertAbortRef.current = ctrl;
      const labels = firingList
        .map((t) => (t.label ? `${t.label}のタイマー` : "タイマー"))
        .join("、");
      void speakAlertSpeech(`${labels}の時間です。`, ctrl.signal);
    },
    [clearAlertMedia, pulseNotificationOrb, speakAlertSpeech],
  );

  const triggerNotificationInterrupt = useCallback(
    async (item: NotificationItem) => {
      if (alertContextRef.current?.kind === "timer") return;

      if (
        stateRef.current === "listening" ||
        stateRef.current === "thinking" ||
        stateRef.current === "speaking" ||
        stateRef.current === "idle_in_chat"
      ) {
        chatRef.current.exitToStandby(true);
      }

      clearAlertMedia();
      setActivityOpen(false);
      setSettingsOpen(false);
      setAlertContext({ kind: "notification", notification: item });
      setState("alerting");
      pulseNotificationOrb();

      if (!settingsRef.current.muteNotificationSound && settingsRef.current.voiceOutputEnabled) {
        playChime("notify");
      }

      const ctrl = new AbortController();
      alertAbortRef.current = ctrl;
      await speakAlertSpeech(isJobReport(item) ? jobReportSpeech(item) : notificationSummarySpeech(item), ctrl.signal);
      if (ctrl.signal.aborted) return;

      autoReturnTimerRef.current = window.setTimeout(() => {
        if (alertContextRef.current?.kind === "notification") {
          void stopAlert();
        }
      }, 10000);
    },
    [clearAlertMedia, pulseNotificationOrb, speakAlertSpeech, stopAlert],
  );

  useEffect(() => {
    if (state !== "standby" || jobReportQueueRef.current.length === 0) return;
    if (isDndActive(settingsRef.current, new Date())) {
      jobReportQueueRef.current = []; // おやすみ中は声にしない（バッジだけが残る）
      return;
    }
    // タイマーのアラート中は取り出さない（triggerNotificationInterrupt が黙って捨てるため）。終わると alertContext が変わって再実行される
    if (alertContext?.kind === "timer") return;
    const next = jobReportQueueRef.current.shift();
    if (next) void triggerNotificationInterrupt(next);
  }, [state, alertContext, triggerNotificationInterrupt]);

  useEffect(() => {
    const token = getToken();
    if (!token) {
      setAuthChecking(false);
      return;
    }
    const ctrl = new AbortController();
    fetchMe(token, ctrl.signal)
      .then((info) => setMe(info))
      .catch(() => {
        clearToken();
        setMe(null);
      })
      .finally(() => setAuthChecking(false));
    return () => ctrl.abort();
  }, []);

  const checkExpiredTimers = useCallback(
    (curNow: Date) => {
      if (!me || stateRef.current === "uninitialized") return;
      const offset = clockOffsetRef.current;
      const activeIds = new Set(timers.map((t) => t.id));
      for (const tid of Array.from(dismissedTimerIdsRef.current)) {
        if (!activeIds.has(tid)) dismissedTimerIdsRef.current.delete(tid);
      }
      const due = timers.filter(
        (t) =>
          !dismissedTimerIdsRef.current.has(t.id) &&
          (t.status === "firing" || hasLocalTimerExpired(t, offset, curNow.getTime())),
      );
      const hasNew = due.some((t) => !triggeredTimerIdsRef.current.has(t.id));
      if (due.length > 0 && (hasNew || alertContextRef.current?.kind !== "timer")) {
        triggerTimerAlert(due);
      }
    },
    [me, timers, triggerTimerAlert],
  );

  // 可視状態に応じた時計・タイマー更新（非表示かつタイマーなし時は setNow をスキップ）
  useEffect(() => {
    const tick = () => {
      const hidden = typeof document !== "undefined" && document.hidden;
      const hasTimers = timers.some((t) => t.status === "running" || t.status === "firing");
      if (hidden && !hasTimers) return;
      const curNow = new Date();
      if (!hidden) {
        setNow(curNow);
      }
      checkExpiredTimers(curNow);
    };
    const onVisibility = () => {
      if (!document.hidden) {
        const curNow = new Date();
        setNow(curNow);
        checkExpiredTimers(curNow);
      }
    };
    const id = window.setInterval(tick, 1000);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [checkExpiredTimers, timers]);

  useEffect(() => {
    saveSettings(settings);
  }, [settings]);

  const applyTimersPayload = useCallback(
    (nextTimers: TimerItem[], serverNowIso: string) => {
      const offset = computeClockOffsetMs(serverNowIso);
      setTimers(nextTimers);
      setClockOffsetMs(offset);

      const ids = new Set(nextTimers.map((t) => t.id));
      for (const tid of Array.from(triggeredTimerIdsRef.current)) {
        if (!ids.has(tid)) triggeredTimerIdsRef.current.delete(tid);
      }
      for (const tid of Array.from(dismissedTimerIdsRef.current)) {
        if (!ids.has(tid)) dismissedTimerIdsRef.current.delete(tid);
      }

      const firingOrExpired = nextTimers.filter(
        (t) =>
          !dismissedTimerIdsRef.current.has(t.id) &&
          (t.status === "firing" || hasLocalTimerExpired(t, offset)),
      );
      if (firingOrExpired.length > 0) {
        triggerTimerAlert(firingOrExpired);
      } else if (alertContextRef.current?.kind === "timer") {
        clearAlertMedia();
        setAlertContext(null);
        setState("standby");
      }
    },
    [clearAlertMedia, triggerTimerAlert],
  );

  const syncTimers = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const payload = await fetchTimers(false, signal);
        applyTimersPayload(payload.timers, payload.server_now);
      } catch {
        // handled by SSE
      }
    },
    [applyTimersPayload],
  );

  const syncApprovals = useCallback(async (signal?: AbortSignal) => {
    try {
      const list = await fetchApprovals(signal);
      setApprovals(Array.isArray(list) ? list : []);
    } catch {
      // ignore if endpoint unavailable
    }
  }, []);

  const syncIncidents = useCallback(async (signal?: AbortSignal) => {
    try {
      const list = await fetchIncidents(signal);
      setIncidents(Array.isArray(list) ? list : []);
    } catch {
      // ignore if endpoint unavailable
    }
  }, []);

  useEffect(() => {
    if (!me || state === "uninitialized") return;

    const ctrl = new AbortController();
    let cancelled = false;

    const start = async () => {
      await Promise.all([
        syncTimers(ctrl.signal),
        syncApprovals(ctrl.signal),
        syncIncidents(ctrl.signal),
      ]);
      let initialNotifId = 0;
      try {
        const recent = await fetchNotifications(0, 30, ctrl.signal);
        if (!cancelled) {
          setNotifications(recent);
          initialNotifId = recent.reduce((max, item) => Math.max(max, item.id), 0);
        }
      } catch {
        // ignore
      }
      if (cancelled) return;

      await streamCompanion(
        {
          onConnected: () => {
            setBannerError("");
            void Promise.all([
              syncTimers(ctrl.signal),
              syncApprovals(ctrl.signal),
              syncIncidents(ctrl.signal),
            ]);
          },
          onConn: (c) => setConn(c),
          onUnauthorized: () => handleLogout(),
          onTimersChanged: (payload) => {
            applyTimersPayload(payload.timers, payload.server_now);
          },
          onTimerFired: (timer) => {
            if (!dismissedTimerIdsRef.current.has(timer.id)) {
              triggerTimerAlert([timer]);
            }
            void syncTimers(ctrl.signal);
          },
          onApprovalsChanged: () => {
            void syncApprovals(ctrl.signal);
          },
          onIncidentsChanged: () => {
            void syncIncidents(ctrl.signal);
          },
          onNotification: (item) => {
            setNotifications((prev) => {
              if (prev.some((x) => x.id === item.id)) return prev;
              return [item, ...prev].slice(0, 100);
            });
            const curSettings = settingsRef.current;
            const dnd = isDndActive(curSettings, new Date());
            const action = classifyNotification(item, dnd);
            if (action === "ignore") return;
            setUnreadCount((c) => c + 1);
            if (action === "interrupt") {
              if (isJobReport(item) && stateRef.current !== "standby") {
                jobReportQueueRef.current.push(item);
              } else {
                void triggerNotificationInterrupt(item);
              }
            } else if (action === "toast") {
              pulseNotificationOrb();
              setActiveToast(item);
              if (toastTimerRef.current !== null) {
                window.clearTimeout(toastTimerRef.current);
              }
              toastTimerRef.current = window.setTimeout(() => {
                toastTimerRef.current = null;
                setActiveToast(null);
              }, 6000);
              if (!dnd && !curSettings.muteNotificationSound && curSettings.voiceOutputEnabled) {
                playChime("notify");
              }
            }
          },
        },
        ctrl.signal,
        initialNotifId,
      );
    };

    void start();
    return () => {
      cancelled = true;
      ctrl.abort();
    };
  }, [
    me,
    state === "uninitialized",
    syncTimers,
    syncApprovals,
    syncIncidents,
    applyTimersPayload,
    triggerTimerAlert,
    triggerNotificationInterrupt,
    pulseNotificationOrb,
    handleLogout,
  ]);

  const handleCreateTimer = async (durationSec: number, label: string) => {
    await createTimer(durationSec, label);
    await syncTimers();
  };

  const handleCancelTimer = async (id: string) => {
    try {
      await cancelTimer(id);
      await syncTimers();
    } catch (err) {
      setBannerError(err instanceof Error ? err.message : "タイマー取消に失敗しました");
    }
  };

  const beginConversation = useCallback(() => {
    setBannerError("");
    if (!chatRef.current.micAvailable) {
      setTextOpen(true);
    }
    void chatRef.current.startChat();
  }, []);

  const handlePrimaryVoiceAction = useCallback(() => {
    if (alertContextRef.current) return;
    const cur = stateRef.current;
    if (cur === "standby") {
      beginConversation();
    } else if (cur === "listening") {
      chatRef.current.finishListeningNow();
    } else if (cur === "thinking") {
      chatRef.current.cancelThinking();
    } else if (cur === "speaking") {
      chatRef.current.interruptSpeaking();
    } else if (cur === "idle_in_chat") {
      if (chatRef.current.micAvailable) {
        chatRef.current.listenAgain();
      } else {
        setTextOpen(true);
      }
    }
  }, [beginConversation]);

  const runningTimers = useMemo(
    () => sortTimers(timers.filter((t) => t.status === "running")),
    [timers],
  );

  const taskSummary = useMemo<PresenceTaskSummary | null>(() => {
    const activeCount = runningTimers.length + approvals.length + incidents.length;
    if (activeCount === 0) return null;
    if (runningTimers.length > 0) {
      const lead = runningTimers[0];
      return {
        activeCount,
        primaryLabel: lead.label || "タイマー",
        primaryMeta: formatCountdown(remainingSeconds(lead, clockOffsetMs, now.getTime())),
        kind: "timer",
      };
    }
    if (approvals.length > 0) {
      return {
        activeCount,
        primaryLabel: `承認待ち: ${approvals[0].tool}`,
        kind: "approval",
      };
    }
    return {
      activeCount,
      primaryLabel: `${incidents[0].subject} (${incidents[0].severity})`,
      kind: "incident",
    };
  }, [approvals, clockOffsetMs, incidents, now, runningTimers]);

  const activeTaskCount = runningTimers.length + approvals.length + incidents.length;
  const presenceState = resolvePresenceState({
    companionState: state,
    conn,
    online,
    micAvailable: chat.micAvailable,
    hasActiveTasks: activeTaskCount > 0,
    hasError: Boolean(bannerError || chat.chatError),
    alertContext,
    notificationActive,
  });

  const timeLabel = useMemo(
    () =>
      now.toLocaleTimeString("ja-JP", {
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }),
    [now],
  );

  if (authChecking) {
    return (
      <main className="ambient-shell">
        <div className="ambient-center">
          <p className="muted">接続を確認しています…</p>
        </div>
      </main>
    );
  }

  if (!me) {
    return (
      <LoginView
        onLoggedIn={(info) => {
          setMe(info);
          setState("uninitialized");
        }}
      />
    );
  }

  if (state === "uninitialized") {
    return (
      <UnlockView
        me={me}
        audioBus={audioBus}
        onUnlocked={() => setState("standby")}
        onLogout={handleLogout}
      />
    );
  }

  return (
    <>
      <AmbientCompanionView
        conn={conn}
        online={online}
        companionState={state}
        presenceState={presenceState}
        audioBus={audioBus}
        emotion={chat.emotion}
        notificationSeq={notificationSeq}
        workingIntensity={Math.min(1, activeTaskCount * 0.4)}
        timeLabel={timeLabel}
        activeSubtitle={chat.activeSubtitle}
        statusNote={bannerError || chat.statusNote}
        silenceLeftSec={chat.silenceLeftSec}
        alertContext={alertContext}
        activeToast={activeToast}
        taskSummary={taskSummary}
        dndActive={dndActive}
        voiceOutputEnabled={settings.voiceOutputEnabled}
        micAvailable={chat.micAvailable}
        unreadCount={unreadCount}
        textOpen={textOpen}
        onOrbActivate={handlePrimaryVoiceAction}
        onMicAction={handlePrimaryVoiceAction}
        onEndConversation={() => {
          setTextOpen(false);
          chat.exitToStandby(true);
        }}
        onToggleVoiceOutput={() =>
          setSettings((prev) => ({
            ...prev,
            voiceOutputEnabled: !prev.voiceOutputEnabled,
          }))
        }
        onToggleTextOpen={() => setTextOpen((v) => !v)}
        onSubmitText={chat.submitText}
        onTypingActiveChange={chat.setTypingActive}
        onDismissToast={() => setActiveToast(null)}
        onStopAlert={() => void stopAlert()}
        onOpenTasksSheet={() => {
          setUnreadCount(0);
          setActivityTab("tasks");
          setActivityOpen(true);
        }}
        onOpenHistorySheet={() => {
          setUnreadCount(0);
          setActivityTab("history");
          setActivityOpen(true);
        }}
        onOpenSettings={() => setSettingsOpen(true)}
      />

      <ActivitySheet
        open={activityOpen}
        activeTab={activityTab}
        onTabChange={setActivityTab}
        onClose={() => setActivityOpen(false)}
        turns={chat.turns}
        onClearHistory={chat.clearHistory}
        me={me}
        nowMs={now.getTime()}
        clockOffsetMs={clockOffsetMs}
        timers={timers}
        approvals={approvals}
        incidents={incidents}
        notifications={notifications}
        onCreateTimer={handleCreateTimer}
        onCancelTimer={handleCancelTimer}
      />

      <SettingsModal
        open={settingsOpen}
        me={me}
        settings={settings}
        dndActive={dndActive}
        wakeWordName={wakeWordEngine.name}
        onChange={setSettings}
        onClose={() => setSettingsOpen(false)}
        onLogout={handleLogout}
      />
    </>
  );
}
