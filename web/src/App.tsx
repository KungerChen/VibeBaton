import { useEffect, useEffectEvent, useMemo, useRef, useState } from 'react';
import { BatonApiClient, type ApiMode } from './api/client';
import { AttentionBanner } from './components/AttentionBanner';
import { GlossaryDrawer, GuidedWorkbench, ProjectDefaultsModal } from './components/guided';
import { HeaderBar } from './components/HeaderBar';
import { BattleReportModal, useBattleReport } from './components/inspector/BattleReportModal';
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
import { useHashRoute, type Route } from './lib/hashRoute';
import type { StudioMode } from './lib/studioMode';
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
  const { locale, messages } = useI18n();
  const { soundEnabled, soundVolume } = useTheme();
  const [client] = useState(() => new BatonApiClient());
  const initialization = useRef<Promise<ApiMode> | null>(null);
  const [mode, setMode] = useState<ApiMode | null>(null);
  const { route, navigate } = useHashRoute();
  const inLab = route.view === 'lab';
  const studioMode: StudioMode = inLab ? 'pro' : 'guided';
  const [hasOpenedGuided, setHasOpenedGuided] = useState(!inLab);
  const [hasOpenedLab, setHasOpenedLab] = useState(inLab);
  const lastWorkbenchRouteRef = useRef<Exclude<Route, { view: 'none' | 'lab' }>>({ view: 'blueprint' });
  const [glossaryOpen, setGlossaryOpen] = useState(false);
  const [projectDefaultsOpen, setProjectDefaultsOpen] = useState(false);
  const [defaultsVersion, setDefaultsVersion] = useState(0);
  const [labLineup, setLabLineup] = useState<(LabLineupHandoff & { token: number }) | null>(null);
  const { toasts, push } = useToasts();
  const reports = useBattleReport(client, locale, push);

  useEffect(() => {
    if (inLab) setHasOpenedLab(true);
    else setHasOpenedGuided(true);
    if (route.view === 'blueprint' || route.view === 'run') lastWorkbenchRouteRef.current = route;
  }, [route, inLab]);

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
    selectedRunId,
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
  const [liveViewActive, setLiveViewActive] = useState(false);
  const snapshotRunId = typeof liveSnapshot?.run?.id === 'string' ? liveSnapshot.run.id : null;
  const runSynced = runSyncStatus === 'synced' && (!selectedRunId || selectedRunId === snapshotRunId);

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
      setLiveViewActive(false);
      initialSnapshotHydratedRef.current = false;
      return;
    }
    if (!hasOpenedGuided) return;
    runStore.connect();
    return () => runStore.disconnect();
  }, [mode, runStore, hasOpenedGuided]);

  function onAttentionRunAction(action: 'approve' | 'reject' | 'resume', note?: string) {
    if (!runSynced || !runId) return;
    void runStore.changeRun(runId, action, note);
  }

  async function onEnableNotifications() {
    if (typeof window.Notification === 'undefined') return;
    try {
      setNotificationPermission(await window.Notification.requestPermission());
    } catch (error) {
      push(errorMessage(error), 'err');
    }
  }

  const version = client.health?.version;
  const dismissCurrentAttention = () => {
    if (fingerprint) {
      setDismissedFingerprints((current) => recordDismissedFingerprint(fingerprint, current));
      void client.dismissAttention(fingerprint).catch(() => {});
    }
  };
  const attentionBanner = (
    <AttentionBanner
      key={visibleFingerprint}
      alert={visibleAttentionAlert}
      runId={runId}
      locale={locale}
      notificationPermission={notificationPermission}
      busy={controlsBusy}
      controlsDisabled={!runSynced}
      onApprove={() => onAttentionRunAction('approve')}
      onReject={(note) => onAttentionRunAction('reject', note)}
      onResume={() => onAttentionRunAction('resume')}
      onOpenBattleReport={() => { if (runId) void reports.show(runId); }}
      onEnableNotifications={() => void onEnableNotifications()}
      onDismiss={dismissCurrentAttention}
    />
  );

  return (
    <>
      {hasOpenedGuided && (
        <div className="guided-app" hidden={studioMode !== 'guided'}>
          {!inLab && (
            <HeaderBar mode={mode ?? 'demo'} version={typeof version === 'string' ? version : undefined}
              graphName={route.view === 'run' ? route.runId : messages.guided.steps[0].title} liveViewActive={!inLab && liveViewActive}
              onOpenProjectDefaults={() => setProjectDefaultsOpen(true)} onOpenLab={() => navigate({ view: 'lab' })}
              onOpenGlossary={() => setGlossaryOpen(true)} />
          )}
          {!inLab && visibleAttentionAlert ? (
            <div className="guided-app__attention">{attentionBanner}</div>
          ) : null}
          <GuidedWorkbench
            locale={locale}
            client={client}
            apiMode={mode}
            liveSnapshot={liveSnapshot}
            onFollowRun={(followRunId) => {
              setLiveViewActive(true);
              void runStore.followRun(followRunId);
            }}
            onResetSession={dismissCurrentAttention}
            recentRuns={recentRuns}
            syncStatus={runSyncStatus}
            reconnecting={liveReconnecting}
            liveNowSec={liveNowSec}
            controlsBusy={controlsBusy}
            onSelectRun={(id) => void runStore.selectRun(id)}
            onChangeRun={runStore.changeRun}
            onToast={push}
            route={inLab ? null : route}
            onRouteChange={navigate}
            labLineup={labLineup}
            onLabLineupDone={() => setLabLineup(null)}
            onOpenBudget={() => setProjectDefaultsOpen(true)}
            defaultsVersion={defaultsVersion}
          />
        </div>
      )}
      {hasOpenedLab && (
        <LabHost
          client={client}
          apiMode={mode}
          active={inLab}
          sharedRecipeHash={route.view === 'lab' ? route.recipeHash : undefined}
          onLaunchWithLineup={mode === 'local' ? (handoff) => {
            setLabLineup({ ...handoff, token: Date.now() });
            navigate({ view: 'blueprint' });
          } : undefined}
          onToast={push}
          renderHeader={(lab) => (
            <HeaderBar mode={mode ?? 'demo'} version={typeof version === 'string' ? version : undefined}
              graphName={lab.graphName} replayActive={lab.replayActive} inLab
              onBackToWorkbench={() => navigate(lastWorkbenchRouteRef.current)}
              onOpenGuide={lab.onOpenGuide} onOpenGlossary={() => setGlossaryOpen(true)} />
          )}
        />
      )}
      <ProjectDefaultsModal open={!inLab && projectDefaultsOpen} onClose={() => setProjectDefaultsOpen(false)}
        locale={locale} client={client} onToast={push} onSaved={() => setDefaultsVersion((v) => v + 1)} />
      {!inLab && reports.report && <BattleReportModal report={reports.report} locale={locale} onClose={reports.close} onToast={push} />}
      <GlossaryDrawer open={glossaryOpen} onClose={() => setGlossaryOpen(false)} locale={locale} />
      <ToastHost toasts={toasts} />
    </>
  );
}

export default function App() {
  return (
    <ThemeProvider>
      <I18nProvider>
        <AppContent />
      </I18nProvider>
    </ThemeProvider>
  );
}
