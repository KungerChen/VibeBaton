import './App.css';
import { useEffect, useEffectEvent, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react';
import { BatonApiClient, type ApiMode, type BriefingResponse, type InboxResponse } from './api/client';
import { AssistantRoot, assistantApi, assistantStore, isAssistantShortcut } from './components/assistant';
import { DecisionInbox, GlossaryDrawer, GuidedWorkbench } from './components/guided';
import { taskIdFromNodeId } from './components/guided/GuidedWorkbench';
import { OvernightBriefingDialog } from './components/guided/OvernightBriefingDialog';
import { SettingsCentre } from './components/settings/SettingsCentre';
import type { LineupDraft } from './components/guided/GuidedBrainstormStep';
import { isDockMounted, openDockTab } from './components/guided/BottomDock';
import { setTypewriterOn, useTypewriterPref } from './components/guided/typewriterStore';
import { buildPaletteCommands, CommandPalette, isPaletteBlocked, paletteShortcutAction } from './components/palette';
import { TermLensRoot, closeTermLensPopover } from './components/term/TermLensRoot';
import { setTermLensOn, toggleTermLens, useTermLensStore } from './components/term/termStore';
import { HeaderBar } from './components/HeaderBar';
import { LabHost } from './components/lab/LabHost';
import type { LabLineupHandoff } from './components/lab/labLineup';
import { ToastHost, useToasts } from './components/ui/Toast';
import {
  buildAlertFingerprint,
  deriveAttentionAlert,
  dispatchBrowserNotification,
  formatAttentionDocumentTitle,
  playAttentionChime,
  readDismissedFingerprints,
  recordDismissedFingerprint,
  shouldAnnounceAttentionEpisode,
} from './engine/attentionAlerts';
import { isRunStatusActive, useLiveClock } from './engine/liveClock';
import { I18nProvider, useI18n } from './i18n';
import { formatRoute, parseHash, useHashRoute, type Route, type SettingsSection } from './lib/hashRoute';
import { createRunStore, useRunStore, type RunStore } from './state/runStore';
import { ThemeProvider, useTheme } from './theme';
import type { LiveRunSnapshot } from './types/graph';

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function wasPausedByRejection(snapshot: LiveRunSnapshot | null): boolean {
  const run = snapshot?.run;
  if (run?.status !== 'PAUSED' || typeof run.human_decision !== 'string') return false;
  try {
    const decision = JSON.parse(run.human_decision) as { decision?: unknown; at?: unknown } | null;
    if (decision?.decision !== 'reject' || typeof decision.at !== 'number') return false;
    // The decision and the event recording it both update the run timestamp.
    const lastEvent = snapshot?.events.at(-1);
    return decision.at === run.updated_at
      || (lastEvent?.kind === 'human_decision' && lastEvent.created_at === run.updated_at);
  } catch {
    return false;
  }
}


function AppContent() {
  const { locale, messages, setLocale } = useI18n();
  const { theme, setTheme, motionPreference, setMotionPreference, soundEnabled, setSoundEnabled, soundVolume } = useTheme();
  const { on: termLens } = useTermLensStore();
  const typewriter = useTypewriterPref();
  const [client] = useState(() => new BatonApiClient());
  const initialization = useRef<Promise<ApiMode> | null>(null);
  const [mode, setMode] = useState<ApiMode | null>(null);
  const { route, navigate } = useHashRoute();
  type BaseRoute = Exclude<Route, { view: 'settings' }>;
  const [baseRoute, setBaseRoute] = useState<BaseRoute>(() => {
    if (route.view !== 'settings') return route;
    const savedHash = window.history?.state?.settingsBase;
    const saved = parseHash(typeof savedHash === 'string' ? savedHash : '');
    return saved.view === 'settings' ? { view: 'none' } : saved;
  });
  const baseRouteRef = useRef(baseRoute);
  const effectiveRoute = route.view === 'settings' ? baseRoute : route;
  const inLab = effectiveRoute.view === 'lab';
  const guidedView = useRef<HTMLDivElement>(null);
  const [hasOpenedGuided, setHasOpenedGuided] = useState(!inLab);
  const [hasOpenedLab, setHasOpenedLab] = useState(inLab);
  const lastWorkbenchRouteRef = useRef<Exclude<Route, { view: 'none' | 'lab' | 'settings' }>>({ view: 'blueprint' });
  const [glossaryState, setGlossaryState] = useState<{ open: boolean; termId?: string }>({ open: false });
  const openGlossary = (termId?: string) => setGlossaryState({ open: true, termId });
  const [paletteOpen, setPaletteOpen] = useState(false);
  const paletteOpenRef = useRef(paletteOpen);
  paletteOpenRef.current = paletteOpen;
  const followedRunRef = useRef<{ runId: string; stage: 'build' | 'signoff' } | null>(null);
  const [, refreshPaletteTargets] = useReducer((version: number) => version + 1, 0);
  const [providersVersion, setProvidersVersion] = useState(0);
  const wasInSettings = useRef(route.view === 'settings');
  const resetActionRef = useRef<(() => Promise<boolean>) | null>(null);
  const lineupDraftRef = useRef<LineupDraft | null>(null);
  const pricingWrite = useRef<Promise<void> | null>(null);
  const [defaultsVersion, setDefaultsVersion] = useState(0);
  const [labLineup, setLabLineup] = useState<(LabLineupHandoff & { token: number }) | null>(null);
  const [inboxState, setInboxState] = useState<InboxResponse>({ window: 20, items: [] });
  const inboxRequests = useRef({ sent: 0, applied: 0 });
  const [briefing, setBriefing] = useState<BriefingResponse | null>(null);
  const [briefingOpen, setBriefingOpen] = useState(false);
  const briefingRequests = useRef({ sent: 0, applied: 0 });
  const { toasts, push } = useToasts();

  useEffect(() => {
    if (inLab) setHasOpenedLab(true);
    else setHasOpenedGuided(true);
    if (effectiveRoute.view === 'blueprint' || effectiveRoute.view === 'run') lastWorkbenchRouteRef.current = effectiveRoute;
    if (route.view !== 'settings') {
      baseRouteRef.current = route;
      setBaseRoute(route);
      if (wasInSettings.current) {
        setDefaultsVersion((v) => v + 1);
        setProvidersVersion((v) => v + 1);
      }
    }
    wasInSettings.current = route.view === 'settings';
  }, [route, effectiveRoute, inLab]);

  function openSettings(section: SettingsSection) {
    const switching = route.view === 'settings';
    const base = switching ? baseRouteRef.current : route;
    baseRouteRef.current = base;
    setBaseRoute(base);
    const baseHash = base.view === 'none' ? '' : formatRoute(base);
    navigate({ view: 'settings', section }, {
      replace: switching,
      state: { settingsBase: baseHash, settingsFrom: switching ? window.history.state?.settingsFrom : baseHash },
    });
  }

  function closeSettings() {
    const base = baseRouteRef.current;
    const target = base.view === 'none' ? { view: 'blueprint' } as const : base;
    if (window.history.state?.settingsFrom === formatRoute(target)) {
      window.history.back();
    } else {
      navigate(target, { replace: true });
    }
  }

  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if ((event.target as Element | null)?.closest?.('input, textarea, select, [contenteditable="true"]')) return;
      if (event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.repeat && (event.code === 'KeyT' || event.key?.toLowerCase() === 't')) {
        event.preventDefault();
        toggleTermLens();
      }
    };
    window.addEventListener?.('keydown', shortcut);
    return () => window.removeEventListener?.('keydown', shortcut);
  }, []);

  function openPalette() {
    closeTermLensPopover();
    setPaletteOpen(true);
  }

  useEffect(() => {
    function onGlobalShortcut(event: KeyboardEvent) {
      if (isAssistantShortcut(event)) {
        event.preventDefault();
        event.stopPropagation();
        if (paletteOpenRef.current) setPaletteOpen(false);
        assistantStore.toggle();
        return;
      }
      const action = paletteShortcutAction(event, paletteOpenRef.current,
        () => isPaletteBlocked(typeof document !== 'undefined' ? document.body : null));
      if (action !== 'none') {
        event.preventDefault();
        event.stopPropagation();
      }
      if (action === 'open') {
        closeTermLensPopover();
        setPaletteOpen(true);
      }
      if (action === 'close') setPaletteOpen(false);
    }
    window.addEventListener?.('keydown', onGlobalShortcut, true);
    return () => window.removeEventListener?.('keydown', onGlobalShortcut, true);
  }, []);

  useLayoutEffect(() => {
    const workbench = guidedView.current;
    const selectedRun = effectiveRoute.view === 'run' ? effectiveRoute : null;
    const hash = route.view === 'none' ? '' : formatRoute(route);
    const syncView = () => {
      let taskId: string | null = null;
      // The dock identifies the rendered run while a route can already point at the next one.
      if (selectedRun && workbench?.querySelector?.('.bottom-dock')?.getAttribute('data-run') === selectedRun.runId) {
        if (selectedRun.stage === 'build') {
          const nodeId = workbench.querySelector('.guided-relay__node--selected')?.getAttribute('data-id');
          taskId = nodeId ? taskIdFromNodeId(nodeId) : null;
        } else {
          taskId = workbench.querySelector('.node-detail-drawer__task-id')?.textContent ?? null;
        }
      }
      assistantStore.setView({ route: hash, run_id: selectedRun?.runId ?? null, task_id: taskId, locale });
    };
    syncView();
    if (!selectedRun || !workbench || typeof MutationObserver === 'undefined') return;
    const observer = new MutationObserver(syncView);
    observer.observe(workbench, {
      subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class', 'data-id', 'data-run'],
    });
    return () => observer.disconnect();
  }, [route, effectiveRoute, locale]);

  useEffect(() => {
    if (mode === 'demo' && route.view === 'none') navigate({ view: 'lab' }, { replace: true });
  }, [mode, route.view, navigate]);

  const runStoreRef = useRef<RunStore | null>(null);
  if (runStoreRef.current === null) {
    runStoreRef.current = createRunStore({
      client,
      onError: (error) => push(errorMessage(error), 'err'),
      onStreamSnapshot: (snapshot) => {
        if (initialSnapshotHydratedRef.current) return;
        const streamRunId = typeof snapshot.run?.id === 'string' ? snapshot.run.id : null;
        const initialFingerprint = buildAlertFingerprint(streamRunId, deriveAttentionAlert(snapshot));
        if (initialFingerprint) {
          announcedFingerprints.current.add(initialFingerprint);
        }
        initialSnapshotHydratedRef.current = true;
      },
    });
  }
  const runStore = runStoreRef.current;
  const {
    snapshot: liveSnapshot,
    recentRuns,
    syncStatus: runSyncStatus,
    reconnecting: liveReconnecting,
    controlsBusy,
  } = useRunStore(runStore);
  const attentionAlert = useMemo(() => deriveAttentionAlert(liveSnapshot), [liveSnapshot]);
  const run = liveSnapshot?.run;
  const runId = typeof run?.run_id === 'string' ? run.run_id : typeof run?.id === 'string' ? run.id : null;
  const fingerprint = buildAlertFingerprint(runId, attentionAlert);
  const [dismissedFingerprints, setDismissedFingerprints] = useState<Set<string>>(() => readDismissedFingerprints());
  const [dismissedReady, setDismissedReady] = useState(false);
  const announcedFingerprints = useRef(new Set<string>());
  const initialSnapshotHydratedRef = useRef(false);
  const [notificationPermission, setNotificationPermission] = useState<NotificationPermission | 'unsupported'>(
    () => typeof window === 'undefined' ? 'unsupported' : (window.Notification?.permission ?? 'unsupported'),
  );
  // Rejecting a decision pauses the run and resolves the attention episode in the same update.
  const visibleFingerprint = dismissedReady && fingerprint && !dismissedFingerprints.has(fingerprint) && !wasPausedByRejection(liveSnapshot)
    ? fingerprint
    : null;
  const visibleAttentionAlert = visibleFingerprint ? attentionAlert : null;
  const baseTitle = messages.docTitle;
  const isSelectedRunActive = isRunStatusActive(liveSnapshot?.run?.status);
  const liveNowSec = useLiveClock(isSelectedRunActive, liveSnapshot?.telemetry?.server_now);
  const liveRunStatus = run?.status;

  const refreshInbox = useEffectEvent(() => {
    const requests = inboxRequests.current;
    const requestId = ++requests.sent;
    void client.getInbox().then((response) => {
      if (requestId <= requests.applied) return;
      requests.applied = requestId;
      setInboxState(response);
    }, () => {});
  });

  const refreshBriefing = useEffectEvent(async () => {
    const requests = briefingRequests.current;
    const requestId = ++requests.sent;
    try {
      const response = await client.getBriefing();
      if (requestId <= requests.applied) return;
      requests.applied = requestId;
      setBriefing(response);
    } catch {
      // Briefing availability must not interrupt the rest of the workbench.
    }
  });

  useEffect(() => {
    if (mode === 'local') {
      refreshInbox();
      void refreshBriefing();
    }
  }, [mode, recentRuns, liveRunStatus]);

  useEffect(() => {
    if (mode !== 'local') return;
    const inboxSequence = inboxRequests.current;
    const briefingSequence = briefingRequests.current;
    // A hidden tab does not poll. When it shows again the inbox is read here and the briefing by the listener below.
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'hidden') return;
      refreshInbox();
      void refreshBriefing();
    }, 5000);
    const onVisibility = () => {
      if (document.visibilityState !== 'hidden') refreshInbox();
    };
    document.addEventListener?.('visibilitychange', onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener?.('visibilitychange', onVisibility);
      inboxSequence.applied = inboxSequence.sent;
      briefingSequence.applied = briefingSequence.sent;
    };
  }, [mode]);

  useEffect(() => {
    if (mode !== 'local') return;
    let sent = false;
    const leave = () => {
      if (sent) return;
      sent = true;
      client.recordBriefingLeave();
    };
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') {
        leave();
      } else {
        sent = false;
        void refreshBriefing();
      }
    };
    document.addEventListener?.('visibilitychange', onVisibility);
    window.addEventListener?.('pagehide', leave);
    return () => {
      document.removeEventListener?.('visibilitychange', onVisibility);
      window.removeEventListener?.('pagehide', leave);
    };
  }, [client, mode]);

  function openBriefing() {
    closeTermLensPopover();
    setBriefingOpen(true);
    void refreshBriefing();
  }

  async function markBriefingRead(runId?: string) {
    try {
      if (runId === undefined) await client.markBriefingSeen();
      else await client.markBriefingSeen(runId);
      await refreshBriefing();
    } catch (error) {
      push(errorMessage(error), 'err');
    }
  }

  const announceAttention = useEffectEvent((episode: string) => {
    if (!visibleAttentionAlert || !shouldAnnounceAttentionEpisode(episode, announcedFingerprints.current, initialSnapshotHydratedRef.current)) {
      return;
    }
    announcedFingerprints.current.add(episode);
    dispatchBrowserNotification(visibleAttentionAlert, locale, notificationPermission, window.Notification);
    playAttentionChime(visibleAttentionAlert.category, soundEnabled, soundVolume);
  });

  const updateAttentionTitle = useEffectEvent((tickOdd: boolean) => {
    document.title = formatAttentionDocumentTitle(baseTitle, visibleAttentionAlert, locale, tickOdd);
  });

  useEffect(() => {
    if (!visibleFingerprint) return;
    announceAttention(visibleFingerprint);
    let tickOdd = true;
    const tick = () => {
      updateAttentionTitle(tickOdd);
      tickOdd = !tickOdd;
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => {
      window.clearInterval(timer);
      document.title = baseTitle;
    };
  }, [baseTitle, visibleFingerprint]);

  useEffect(() => {
    if (mode === null || !hasOpenedGuided) return;
    if (mode !== 'local') {
      setDismissedReady(true);
      return;
    }
    let active = true;
    setDismissedReady(false);
    void client.getDismissedAttention().then(
      (serverFingerprints) => {
        if (!active || serverFingerprints.length === 0) return;
        setDismissedFingerprints((current) => {
          let next = current;
          for (const item of serverFingerprints) {
            next = recordDismissedFingerprint(item, next);
          }
          return next;
        });
      },
      () => {},
    ).finally(() => {
      if (active) setDismissedReady(true);
    });
    return () => { active = false; };
  }, [client, mode, hasOpenedGuided]);

  useEffect(() => {
    let active = true;
    void (initialization.current ??= client.init()).then(
      (nextMode) => { if (active) setMode(nextMode); },
      (error) => { if (active) push(errorMessage(error), 'err'); },
    );
    return () => { active = false; };
  }, [client, push]);

  useEffect(() => {
    if (mode !== 'local') {
      runStore.reset();
      initialSnapshotHydratedRef.current = false;
      return;
    }
    if (!hasOpenedGuided) return;
    runStore.connect();
    return () => runStore.disconnect();
  }, [mode, runStore, hasOpenedGuided]);

  async function onEnableNotifications() {
    if (typeof window.Notification === 'undefined') return;
    try {
      setNotificationPermission(await window.Notification.requestPermission());
    } catch (error) {
      push(errorMessage(error), 'err');
    }
  }

  const dismissCurrentAttention = () => {
    if (fingerprint) {
      setDismissedFingerprints((current) => recordDismissedFingerprint(fingerprint, current));
      void client.dismissAttention(fingerprint).catch(() => {});
    }
  };
  const commands = paletteOpen ? buildPaletteCommands({
    serverConnected: mode === 'local', inLab, followedRun: followedRunRef.current, dockMounted: isDockMounted(),
    shownRun: effectiveRoute.view === 'run' ? { runId: effectiveRoute.runId, stage: effectiveRoute.stage } : null,
    recentRuns,
    inboxItems: inboxState.items,
    prefs: { termLens, theme, locale, sound: soundEnabled, motion: motionPreference, typewriter },
  }, {
    navigate: (next) => navigate(next),
    backToWorkbench: () => navigate(lastWorkbenchRouteRef.current),
    openSettings,
    openDockTab: (tab) => {
      if (route.view === 'settings') closeSettings();
      openDockTab(tab);
    },
    openGlossary,
    openBriefing,
    toggleAssistant: assistantStore.toggle,
    setTermLens: setTermLensOn,
    setTheme: (next) => setTheme(next),
    setLocale,
    setSound: setSoundEnabled,
    setMotion: setMotionPreference,
    setTypewriter: setTypewriterOn,
  }) : [];
  return (
    <>
      {hasOpenedGuided && (
        <div ref={guidedView} className="guided-app" hidden={inLab}>
          {!inLab && (
            <HeaderBar mode={mode ?? 'demo'}
              graphName={effectiveRoute.view === 'run' ? effectiveRoute.runId : messages.guided.steps[0].title}
              inbox={mode === 'local' ? (
                <DecisionInbox locale={locale} items={inboxState.items} window={inboxState.window}
                  briefing={{ attention: briefing?.has_attention ?? false, onOpen: openBriefing }}
                  onOpen={(item) => navigate({ view: 'run', runId: item.run_id, stage: item.target.stage })} />
              ) : undefined}
              onOpenSettings={() => openSettings('preferences')} onOpenLab={() => navigate({ view: 'lab' })}
              onOpenPalette={openPalette}
              onOpenGlossary={() => openGlossary()} />
          )}
          <GuidedWorkbench
            active={!inLab}
            locale={locale}
            client={client}
            apiMode={mode}
            liveSnapshot={liveSnapshot}
            onFollowRun={(id) => void runStore.followRun(id)}
            onResetSession={dismissCurrentAttention}
            recentRuns={recentRuns}
            syncStatus={runSyncStatus}
            reconnecting={liveReconnecting}
            liveNowSec={liveNowSec}
            controlsBusy={controlsBusy}
            onSelectRun={(id) => void runStore.selectRun(id)}
            onChangeRun={runStore.changeRun}
            onToast={push}
            route={inLab ? null : effectiveRoute}
            onRouteChange={(next, opts) => {
              if (route.view === 'settings') {
                baseRouteRef.current = next;
                setBaseRoute(next);
              } else navigate(next, opts);
            }}
            labLineup={labLineup}
            onLabLineupDone={() => setLabLineup(null)}
            onOpenBudget={() => openSettings('project')}
            onOpenExpressionStyle={() => openSettings('preferences')}
            onOpenProviders={() => openSettings('providers')}
            resetActionRef={resetActionRef}
            lineupDraftRef={lineupDraftRef}
            followedRunRef={followedRunRef}
            onPaletteTargetsChange={paletteOpen ? refreshPaletteTargets : undefined}
            providersVersion={providersVersion}
            defaultsVersion={defaultsVersion}
          />
        </div>
      )}
      {hasOpenedLab && (
        <LabHost
          client={client}
          apiMode={mode}
          active={inLab}
          sharedRecipeHash={effectiveRoute.view === 'lab' ? effectiveRoute.recipeHash : undefined}
          onLaunchWithLineup={mode === 'local' ? (handoff) => {
            setLabLineup({ ...handoff, token: Date.now() });
            navigate({ view: 'blueprint' });
          } : undefined}
          onToast={push}
          renderHeader={(lab) => (
            <HeaderBar mode={mode ?? 'demo'}
              graphName={lab.graphName} replayActive={lab.replayActive} inLab
              onBackToWorkbench={() => navigate(lastWorkbenchRouteRef.current)}
              onOpenPalette={openPalette}
              onOpenSettings={() => openSettings('preferences')} onOpenGuide={lab.onOpenGuide} onOpenGlossary={() => openGlossary()} />
          )}
        />
      )}
      {route.view === 'settings' && <SettingsCentre section={route.section} onNavigate={openSettings}
        onClose={() => { setPaletteOpen(false); closeSettings(); }}
        client={client} mode={mode} permission={notificationPermission} requestPermission={onEnableNotifications}
        running={run?.status === 'RUNNING' || recentRuns.some(({ status }) => status === 'RUNNING')}
        onDefaultsSaved={() => setDefaultsVersion((v) => v + 1)} onToast={push} pricingWrite={pricingWrite} lineup={lineupDraftRef.current}
        resetSession={hasOpenedGuided ? () => resetActionRef.current?.() ?? Promise.resolve(false) : undefined} />}
      <GlossaryDrawer open={glossaryState.open} initialTermId={glossaryState.termId}
        onClose={() => setGlossaryState({ open: false })} locale={locale} />
      {mode === 'local' && (
        <OvernightBriefingDialog
          open={briefingOpen}
          locale={locale}
          briefing={briefing}
          onClose={() => setBriefingOpen(false)}
          onOpenRun={(nextRunId, stage) => {
            setBriefingOpen(false);
            navigate({ view: 'run', runId: nextRunId, stage });
          }}
          onOpenItem={(item) => {
            setBriefingOpen(false);
            navigate({ view: 'run', runId: item.run_id, stage: item.target.stage });
          }}
          onMarkRead={markBriefingRead}
        />
      )}
      <CommandPalette open={paletteOpen} commands={commands} locale={locale} exclusive={route.view !== 'settings'}
        onOpenTerm={openGlossary} onClose={() => setPaletteOpen(false)} />
      <AssistantRoot locale={locale} client={mode === 'local' ? assistantApi : undefined} providersVersion={providersVersion} />
      <ToastHost toasts={toasts} />
    </>
  );
}

export default function App() {
  return (
    <ThemeProvider>
      <I18nProvider>
        <AppContent />
        <TermLensRoot />
      </I18nProvider>
    </ThemeProvider>
  );
}
