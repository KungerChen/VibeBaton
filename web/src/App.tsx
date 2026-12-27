import './App.css';
import { lazy, Suspense, useCallback, useEffect, useEffectEvent, useMemo, useReducer, useRef, useState, useSyncExternalStore } from 'react';
import { ApiError, BatonApiClient, takeLoginCodeFromUrl, type ApiMode, type InboxBriefingResponse, type InboxResponse, type NotificationSettings, type SceneModeResponse } from './api/client';
import { AssistantRoot, assistantApi, assistantStore, isAssistantShortcut } from './components/assistant';
import { AssistantHeaderButton } from './components/assistant/AssistantHeaderButton';
import { openAssistantMemory } from './components/assistant/AssistantPanel';
import { ASSISTANT_STRINGS } from './components/assistant/strings';
import { DecisionInbox, GuidedWorkbench } from './components/guided';
import { recoveryRoute } from './components/guided/recoveryCopy';
import { decisionLocatorToRoute } from './lib/decisionLocator';
import { openDecisionInbox } from './components/guided/DecisionInbox';
import { shortRunId } from './components/guided/ContextDrawer';
import type { ReviewSettings } from './components/guided/reviewSeparation';
import { LaunchPolicySlot } from './components/guided/LaunchPolicySlot';
import type { ModelUpgradeSession } from './components/guided/GuidedWorkbench';
import { SceneModeOffer } from './components/guided/SceneModeOffer';
import { SettingsCentreOverlay } from './components/settings/SettingsCentre.overlay';
import type { SettingsEntry } from './components/settings/settingsEntry';
import type { SettingsCentreProps } from './components/settings/SettingsCentre';
import { clearProjectCache, invalidateProjectRoles } from './components/settings/projectCache';
import type { LineupDraft } from './components/guided/GuidedBrainstormStep';
import type { BlueprintDraft, GuidedSessionSwitchLock } from './components/guided/useGuidedSession';
import { isDockMounted, openDockTab } from './components/guided/BottomDock';
import { isPaletteBlocked, paletteShortcutAction } from './components/palette/shortcut';
import { buildPaletteCommands } from './components/palette/registry';
import { PaletteLauncher } from './components/palette/PaletteLauncher';
import { TermLensRoot, closeTermLensPopover } from './components/term/TermLensRoot';
import { toggleTermLens } from './components/term/termStore';
import { HeaderBar } from './components/HeaderBar';
import type { LabLineupHandoff } from './components/lab/labLineup';
import { PageErrorBoundary } from './components/ui/PageErrorBoundary';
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
import { I18nProvider, useI18n } from './i18n';
import type { Locale } from './i18n/messages';
import { formatRoute, parseHash, useHashRoute, type Route, type RunRoute, type SettingsSection } from './lib/hashRoute';
import {
  dispatchLanding, expireLanding, hasLandingParams, LANDING_TIMEOUT_MS, landingParentLabel,
  setLandingNavigator, setLandingNotifier, type LandingNotice,
} from './lib/locationLanding';
import { registerOverlayLandings } from './lib/overlayLanding';
import { useMobileViewport } from './lib/mobileViewport';
import { trustSystemAnimations } from './lib/motion';
import { hasActiveOverlay } from './lib/overlay';
import { isWorkspaceIdentity, sameWorkspace, subscribeProjectDefaultsChanged, subscribeWorkspaceChanged, type WorkspaceIdentity } from './lib/workspaceEvents';
import { createRunStore, useRunStore } from './state/runStore';
import { leftRunLink, runToReloadAfterLink } from './lib/runLinkReload';
import { ThemeProvider, useTheme } from './theme';
import type { LiveRunSnapshot } from './types/graph';

const SettingsCentre = lazy(() => import('./components/settings/SettingsCentre'));
const GlossaryDrawer = lazy(() => import('./components/guided/GlossaryDrawer').then(({ GlossaryDrawer }) => ({ default: GlossaryDrawer })));
const RemoteLoginView = lazy(() => import('./components/guided/RemoteLoginView').then(({ RemoteLoginView }) => ({ default: RemoteLoginView })));
const MobileWorkbench = lazy(() => import('./components/guided/MobileWorkbench').then(({ MobileWorkbench }) => ({ default: MobileWorkbench })));
// Inside the settings window, so its close button and navigation keep working when a section cannot load.
function SettingsContent(props: SettingsCentreProps) {
  const { locale } = useI18n();
  return <PageErrorBoundary locale={locale}><SettingsCentre {...props} /></PageErrorBoundary>;
}
const LabHost = lazy(() => import('./components/lab/LabHost').then(({ LabHost }) => ({ default: LabHost })));

const BLUEPRINT_ROUTE = { view: 'blueprint' } as const;
export const REMOTE_AUTH_LOCK_STORAGE_KEY = 'vibebaton.remoteAuthLockedAt';

interface OpenedRunLink {
  runId: string;
  workspace: WorkspaceIdentity & { workspace_key?: string };
  client: BatonApiClient;
  snapshot: LiveRunSnapshot;
}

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
  const { soundEnabled, soundVolume } = useTheme();
  const [client] = useState(() => new BatonApiClient());
  const initialization = useRef<Promise<ApiMode> | null>(null);
  const [mode, setMode] = useState<ApiMode | null>(null);
  const [authRequired, setAuthRequired] = useState(false);
  const modeRef = useRef<ApiMode | null>(mode);
  modeRef.current = mode;
  const authRequiredRef = useRef(authRequired);
  authRequiredRef.current = authRequired;
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  const sessionReloadRef = useRef<Promise<void> | null>(null);
  const reloadSession = useCallback(async () => {
    if (sessionReloadRef.current) return sessionReloadRef.current;
    const run = (async () => {
      const nextMode = await client.init();
      if (!mountedRef.current) return;
      const nextAuthRequired = client.authRequired === true;
      modeRef.current = nextMode;
      authRequiredRef.current = nextAuthRequired;
      setMode(nextMode);
      setAuthRequired(nextAuthRequired);
    })().finally(() => {
      if (sessionReloadRef.current === run) sessionReloadRef.current = null;
    });
    sessionReloadRef.current = run;
    return run;
  }, [client]);
  const handleAuthLost = useCallback(() => {
    if (authRequiredRef.current) return;
    void reloadSession().catch(() => {});
  }, [reloadSession]);
  useEffect(() => client.subscribeAuthLost(handleAuthLost), [client, handleAuthLost]);
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== REMOTE_AUTH_LOCK_STORAGE_KEY || event.newValue === null) return;
      if (modeRef.current !== 'local' || authRequiredRef.current) return;
      void reloadSession().catch(() => {});
    };
    window.addEventListener?.('storage', onStorage);
    return () => window.removeEventListener?.('storage', onStorage);
  }, [reloadSession]);
  // Resizing unmounts the desktop workbench. Keep its pending drafts only within this login.
  const draftRecovery = useMemo(() => new Map<string, BlueprintDraft>(), [client, mode, authRequired]);
  const [blueprintPending, setBlueprintPending] = useState(false);
  const isMobileViewport = useMobileViewport();
  const { route, navigate, origins } = useHashRoute();
  type BaseRoute = Exclude<Route, { view: 'settings' }>;
  const [baseRoute, setBaseRoute] = useState<BaseRoute>(() => {
    if (route.view !== 'settings') return route;
    const savedHash = window.history?.state?.settingsBase;
    const saved = parseHash(typeof savedHash === 'string' ? savedHash : '');
    return saved.view === 'settings' ? { view: 'none' } : saved;
  });
  const baseRouteRef = useRef(baseRoute);
  const requestedView = route.view === 'settings' ? baseRoute : route;
  const linkedRun = requestedView.view === 'run' && (requestedView.workspacePath || requestedView.workspaceKey) ? requestedView : null;
  // Only the identity check follows internal replacements. Landing still tracks each displayed route.
  const lookup = linkedRun && (origins.get(linkedRun) ?? linkedRun);
  const [openedRun, setOpenedRun] = useState<OpenedRunLink | null>(null);
  const activeRunLink = linkedRun && openedRun && openedRun.runId === linkedRun.runId
    && (linkedRun.workspaceKey ? openedRun.workspace.workspace_key === linkedRun.workspaceKey : openedRun.workspace.path === linkedRun.workspacePath) ? openedRun : null;
  const openingRunLink = linkedRun !== null && activeRunLink === null;
  const effectiveRoute = openingRunLink ? BLUEPRINT_ROUTE : requestedView;
  const inLab = effectiveRoute.view === 'lab';
  const guidedView = useRef<HTMLDivElement>(null);
  const [selectedTask, setSelectedTask] = useState<{ runId: string | null; taskId: string | null }>({ runId: null, taskId: null });
  const handleSelectedTaskChange = useCallback((runId: string | null, taskId: string | null) => {
    setSelectedTask({ runId, taskId });
  }, []);
  const [hasOpenedGuided, setHasOpenedGuided] = useState(!inLab);
  const [hasOpenedLab, setHasOpenedLab] = useState(inLab);
  const lastWorkbenchRouteRef = useRef<Exclude<Route, { view: 'none' | 'lab' | 'settings' }>>({ view: 'blueprint' });
  // Null until the first open, then the drawer stays mounted so closing can hand focus back.
  const [glossaryState, setGlossaryState] = useState<{ open: boolean; termId?: string } | null>(null);
  const openGlossary = useCallback((termId?: string) => setGlossaryState({ open: true, termId }), []);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [settingsIndex, setSettingsIndex] = useState<readonly SettingsEntry[]>([]);
  useEffect(() => {
    if (paletteOpen) void import('./components/settings/searchIndex').then(({ SETTINGS_ENTRIES }) => setSettingsIndex(SETTINGS_ENTRIES), () => {});
  }, [paletteOpen]);
  const paletteOpenRef = useRef(paletteOpen);
  paletteOpenRef.current = paletteOpen;
  const followedRunRef = useRef<{ runId: string; stage: 'build' | 'signoff' } | null>(null);
  const [, refreshPaletteTargets] = useReducer((version: number) => version + 1, 0);
  const [providersVersion, setProvidersVersion] = useState(0);
  const wasInSettings = useRef(route.view === 'settings');
  const lockGuidedSessionRef = useRef<(() => GuidedSessionSwitchLock) | null>(null);
  const lineupDraftRef = useRef<LineupDraft | null>(null);
  const pricingWrite = useRef<Promise<void> | null>(null);
  const [defaultsVersion, setDefaultsVersion] = useState(0);
  const [notificationSettings, setNotificationSettings] = useState<NotificationSettings | null>(null);
  const notificationSettingsSeq = useRef(0);
  const [reviewSeparation, setReviewSeparation] = useState<ReviewSettings>();
  const [subscriptionOnly, setSubscriptionOnly] = useState<boolean>();
  const [workspaceChangeCount, setWorkspaceChangeCount] = useState(0);
  const [labLineup, setLabLineup] = useState<(LabLineupHandoff & { token: number }) | null>(null);
  const [inboxSnapshot, setInboxSnapshot] = useState<InboxBriefingResponse>();
  const inboxState = inboxSnapshot?.inbox ?? { window: 20, items: [] };
  const inboxWorkspaceKey = inboxSnapshot?.workspace_key;
  const briefing = inboxSnapshot?.briefing ?? null;
  const inboxRequests = useRef({ sent: 0, applied: 0 });
  const lastInboxSerializedRef = useRef<string | null>(null);
  const [briefingFailed, setBriefingFailed] = useState(false);
  const refreshRequested = useRef(false);
  useEffect(() => {
    if (mode !== 'local' || authRequired || refreshRequested.current) return;
    refreshRequested.current = true;
    void client.refreshModelCatalogInBackground?.().catch(() => {});
  }, [client, mode, authRequired]);

  const [sceneMode, setSceneMode] = useState<SceneModeResponse | null>(null);
  const [sceneOfferAllowed, setSceneOfferAllowed] = useState(false);
  const [sceneOfferHidden, setSceneOfferHidden] = useState(false);
  const sceneModeRequests = useRef({ sent: 0, applied: 0, workspace: 0, write: 0 });
  const [upgradeSkipped, setUpgradeSkipped] = useState<ReadonlySet<string>>(() => new Set());
  const [upgradeFailedDismissals, setUpgradeFailedDismissals] = useState<ReadonlySet<string>>(() => new Set());
  const upgradeSession = useMemo<ModelUpgradeSession>(() => ({
    skipped: upgradeSkipped,
    onSkip: (fingerprints) => setUpgradeSkipped((previous) => new Set([...previous, ...fingerprints])),
    failedDismissals: upgradeFailedDismissals,
    onDismissFailed: (ids) => setUpgradeFailedDismissals(new Set(ids)),
  }), [upgradeSkipped, upgradeFailedDismissals]);
  const { toasts, push, dismiss } = useToasts();
  const landingRequested = hasLandingParams(route);
  const [readyRunLanding, setReadyRunLanding] = useState<RunRoute | null>(null);
  const runLandingDeadline = useRef<{ hash: string; expiresAt: number } | null>(null);
  const runStageReady = readyRunLanding === route;

  const showLandingNote = useEffectEvent(({ route, locationId, reason }: LandingNotice) => {
    const parent = landingParentLabel(route, locationId, locale);
    push(messages.landing.unavailable
      .replace('{reason}', () => reason === 'handled' ? messages.landing.no_decision
        : reason === 'policy_changed' ? messages.approvalPolicy.decisionChanged
        : reason === 'workspace_changed' ? ASSISTANT_STRINGS[locale].workspaceCheckFailed : messages.landing[reason])
      .replace('{parent}', () => parent), 'err');
  });

  const cleanLanding = useEffectEvent<typeof navigate>((next, opts) => navigate(next, { ...opts, from: linkedRun ?? undefined }));
  useEffect(() => {
    setLandingNavigator((next, opts) => cleanLanding(next, opts));
    setLandingNotifier((note) => showLandingNote(note));
    return () => {
      setLandingNotifier();
      setLandingNavigator();
    };
  }, [navigate]);

  function clearRunRoute() {
    if (route.view === 'run') navigate(BLUEPRINT_ROUTE, { replace: true });
    if (route.view === 'settings' && baseRouteRef.current.view === 'run') {
      baseRouteRef.current = BLUEPRINT_ROUTE;
      setBaseRoute(BLUEPRINT_ROUTE);
      window.history.replaceState({ ...window.history.state, settingsBase: formatRoute(BLUEPRINT_ROUTE) }, '', formatRoute(route));
    }
  }

  const rejectRunLink = useEffectEvent((message: string) => {
    clearRunRoute();
    push(message, 'err');
  });

  const isCurrentRoute = useEffectEvent((source: RunRoute) => route === source);
  useEffect(() => {
    const sourceId = linkedRun?.workspacePath ?? linkedRun?.workspaceKey;
    if (!linkedRun || !sourceId) {
      setOpenedRun(null);
      return;
    }
    if (mode === null || authRequired) return;
    const copy = ASSISTANT_STRINGS[locale];
    const { runId } = linkedRun;
    const sourceHint = copy.navigateOtherProject.replace('{project}', () => sourceId);
    let active = true;
    async function openRunLink() {
      const workspace = mode === 'local' ? await assistantStore.refreshWorkspaceInfo() : null;
      if (!active) return;
      if (!workspace) { rejectRunLink(copy.workspaceCheckFailed); return; }
      if ((linkedRun?.workspaceKey ? workspace.workspace_key : workspace.path) !== sourceId) { rejectRunLink(sourceHint); return; }
      const scopedClient = client.withRunWorkspace(workspace);
      try {
        const snapshot = await (scopedClient.withRecentRunEvents?.() ?? scopedClient).getRun(runId);
        if (!active) return;
        if (!sameWorkspace(workspace, assistantStore.getSnapshot().currentWorkspace)) {
          rejectRunLink(sourceHint);
          return;
        }
        if (linkedRun?.workspacePath && workspace.workspace_key && isCurrentRoute(linkedRun)) {
          navigate({ ...linkedRun, workspacePath: undefined, workspaceKey: workspace.workspace_key }, { replace: true, state: window.history.state, from: linkedRun });
        }
        setOpenedRun((previous) => previous?.runId === runId && sameWorkspace(previous.workspace, workspace)
          ? previous : { runId, workspace, client: scopedClient, snapshot });
      } catch (error) {
        if (error instanceof ApiError && error.code === 'WORKSPACE_CHANGED') {
          if (active) await assistantStore.refreshWorkspaceInfo();
          if (active) rejectRunLink(sourceHint);
        } else if (active) rejectRunLink(errorMessage(error));
      }
    }
    void openRunLink();
    return () => { active = false; };
  }, [client, lookup, locale, mode, authRequired]);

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

  function openSettings(section: SettingsSection, query?: Readonly<Record<string, string>>) {
    const switching = route.view === 'settings';
    const base = switching ? baseRouteRef.current : route;
    baseRouteRef.current = base;
    setBaseRoute(base);
    const baseHash = base.view === 'none' ? '' : formatRoute(base);
    const params = mode === 'local' ? query : undefined;
    navigate({ view: 'settings', section, params }, {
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

  const globalShortcutsEnabledRef = useRef(false);
  globalShortcutsEnabledRef.current = !(mode === 'local' && authRequired) && !isMobileViewport;

  useEffect(() => {
    if (mode === 'local' && authRequired) {
      setPaletteOpen(false);
      setGlossaryState(null);
      closeTermLensPopover();
    }
  }, [mode, authRequired]);

  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (!globalShortcutsEnabledRef.current) return;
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
      if (!globalShortcutsEnabledRef.current) return;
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

  useEffect(() => {
    const selectedRun = effectiveRoute.view === 'run' ? effectiveRoute : null;
    const hash = route.view === 'none' ? '' : formatRoute(route);
    assistantStore.setView({
      route: hash,
      run_id: selectedRun?.runId ?? null,
      task_id: selectedRun && selectedTask.runId === selectedRun.runId ? selectedTask.taskId : null,
      locale,
    });
  }, [route, effectiveRoute, selectedTask, locale]);

  useEffect(() => {
    if (mode === 'demo' && route.view === 'none') navigate({ view: 'lab' }, { replace: true });
  }, [mode, route.view, navigate]);

  // Keep the stream, history, controls and approval forms on the same workspace as the displayed run.
  const [runWorkspace, setRunWorkspace] = useState<WorkspaceIdentity | null>();
  const noteRunWorkspace = useCallback((workspace: WorkspaceIdentity) => {
    if (!isWorkspaceIdentity(workspace)) return;
    assistantStore.noteLoadedWorkspace(workspace);
    setRunWorkspace(previous => sameWorkspace(previous ?? null, workspace) ? previous : workspace);
  }, []);
  // Mobile does not mount the desktop session reader. Verify its source before opening the run.
  useEffect(() => {
    if (!isMobileViewport || mode !== 'local' || authRequired || linkedRun || runWorkspace !== undefined) return;
    let current = true;
    void assistantStore.refreshWorkspaceInfo().then(workspace => { if (current) setRunWorkspace(workspace); });
    return () => { current = false; };
  }, [isMobileViewport, mode, authRequired, linkedRun, runWorkspace]);
  const runClient = useMemo(() => activeRunLink?.client ?? (runWorkspace ? client.withRunWorkspace(runWorkspace) : undefined),
    [activeRunLink, runWorkspace, client]);
  const runReady = runClient && !openingRunLink;
  const pendingRun = useRef<{ id: string; follow: boolean } | null>(null);
  const runStore = useMemo(() => createRunStore({
    client: runClient ?? client,
    initialSnapshot: activeRunLink?.snapshot,
    onError: (error) => {
      if (error instanceof ApiError && error.code === 'WORKSPACE_CHANGED') {
        void assistantStore.refreshWorkspaceInfo();
      } else push(errorMessage(error), 'err');
    },
    onStreamError: () => {
      void assistantStore.refreshWorkspaceInfo();
      handleAuthLost();
    },
    onStreamSnapshot: (snapshot) => {
      if (initialSnapshotHydratedRef.current) return;
      const streamRunId = typeof snapshot.run?.id === 'string' ? snapshot.run.id : null;
      const initialFingerprint = buildAlertFingerprint(streamRunId, deriveAttentionAlert(snapshot));
      if (initialFingerprint) {
        announcedFingerprints.current.add(initialFingerprint);
      }
      initialSnapshotHydratedRef.current = true;
    },
  }), [client, runClient, activeRunLink, push, handleAuthLost]);
  const showRun = useCallback((id: string, follow = false) => {
    if (openingRunLink) return;
    // Restoring a session can select its run in the same render that reports its workspace.
    if (!runClient) { pendingRun.current = { id, follow }; return; }
    if (follow) void runStore.followRun(id);
    else void runStore.selectRun(id, true);
  }, [openingRunLink, runClient, runStore]);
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
  const liveRunStatus = run?.status;

  const refreshInboxBriefing = useEffectEvent(async () => {
    const requests = inboxRequests.current;
    const requestId = ++requests.sent;
    try {
      const response = await client.getInboxBriefing();
      if (requestId <= requests.applied) return;
      const activeKey = assistantStore.getSnapshot().currentWorkspace?.workspace_key;
      if (activeKey && response.workspace_key && response.workspace_key !== activeKey) return;
      requests.applied = requestId;
      const serialized = JSON.stringify(response);
      if (serialized !== lastInboxSerializedRef.current) {
        lastInboxSerializedRef.current = serialized;
        setInboxSnapshot(response);
      }
      setBriefingFailed(false);
    } catch {
      if (requestId > requests.applied) setBriefingFailed(true);
      // Snapshot availability must not interrupt or clear the rest of the workbench.
    }
  });

  // Reloading the same list, or one where only the elapsed time moved on, is no reason to read the briefing again.
  const runListContent = useMemo(() => JSON.stringify(recentRuns, (key, value) => key === 'elapsed_sec' ? undefined : value), [recentRuns]);
  useEffect(() => {
    if (mode === 'local' && !authRequired) {
      void refreshInboxBriefing();
    }
  }, [mode, authRequired, runListContent, liveRunStatus, workspaceChangeCount]);

  function applyScene(updated: SceneModeResponse) {
    const requests = sceneModeRequests.current;
    if (requests.workspace !== workspaceChangeCount) return;
    requests.write++;
    requests.applied = requests.sent;
    setSceneMode(updated);
  }

  const lastSceneRefresh = useRef(0);
  const refreshSceneMode = useEffectEvent(() => {
    if (mode !== 'local' || authRequired || typeof client.getSceneMode !== 'function') return;
    lastSceneRefresh.current = Date.now();
    const requests = sceneModeRequests.current;
    const requestId = ++requests.sent;
    void client.getSceneMode().then((response) => {
      if (requestId <= requests.applied) return;
      requests.applied = requestId;
      setSceneMode(response);
      setSceneOfferAllowed(response.state === 'unset' && response.eligible
        && !hasActiveOverlay() && !isPaletteBlocked(typeof document !== 'undefined' ? document.body : null));
    }, () => {});
  });

  useEffect(() => {
    refreshSceneMode();
  }, [client, mode, authRequired, defaultsVersion, providersVersion, workspaceChangeCount]);

  useEffect(() => {
    if (mode !== 'local' || authRequired || typeof client.getNotificationSettings !== 'function') return;
    const seq = ++notificationSettingsSeq.current;
    void client.getNotificationSettings().then((res) => {
      if (seq === notificationSettingsSeq.current) setNotificationSettings(res);
    }, () => {});
  }, [client, mode, authRequired, defaultsVersion, workspaceChangeCount]);

  useEffect(() => {
    if (mode !== 'local' || authRequired) return;
    const inboxSequence = inboxRequests.current;
    // A hidden tab does not poll. One request refreshes the inbox and briefing on return.
    const refreshVisible = () => { if (document.visibilityState !== 'hidden') void refreshInboxBriefing(); };
    const timer = window.setInterval(refreshVisible, 5000);
    const maybeRefreshScene = () => {
      if (document.visibilityState !== 'hidden' && Date.now() - lastSceneRefresh.current >= 60_000) refreshSceneMode();
    };
    const onVisibility = () => {
      refreshVisible();
      maybeRefreshScene();
    };
    document.addEventListener?.('visibilitychange', onVisibility);
    window.addEventListener?.('focus', maybeRefreshScene);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener?.('visibilitychange', onVisibility);
      window.removeEventListener?.('focus', maybeRefreshScene);
      inboxSequence.applied = inboxSequence.sent;
    };
  }, [mode, authRequired]);

  const briefingWorkspace = useSyncExternalStore(
    assistantStore.subscribe, () => assistantStore.getSnapshot().currentWorkspace ?? undefined, () => undefined,
  );
  useEffect(() => {
    if (mode !== 'local' || authRequired) return;
    let sent = false;
    const leave = () => {
      if (sent) return;
      sent = true;
      client.recordBriefingLeave(briefingWorkspace);
    };
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') {
        leave();
      } else {
        sent = false;
      }
    };
    document.addEventListener?.('visibilitychange', onVisibility);
    window.addEventListener?.('pagehide', leave);
    return () => {
      document.removeEventListener?.('visibilitychange', onVisibility);
      window.removeEventListener?.('pagehide', leave);
    };
  }, [client, mode, authRequired, briefingWorkspace]);

  function openBriefing() {
    closeTermLensPopover();
    openDecisionInbox('briefing');
    void refreshInboxBriefing();
  }

  function openInboxItem(item: InboxResponse['items'][number]) {
    const wk = inboxWorkspaceKey ?? assistantStore.getSnapshot().currentWorkspace?.workspace_key;
    if (item.kind === 'failed') {
      navigate({ ...recoveryRoute(item.run_id), workspaceKey: wk });
      return;
    }
    navigate(item.decision_id && wk
      ? decisionLocatorToRoute({ workspaceKey: wk, runId: item.run_id, decisionId: item.decision_id, policyVersion: item.policy_version })
      : { view: 'run', runId: item.run_id, stage: item.target.stage });
  }

  async function archiveInboxItem(item: { run_id: string }, undo = false) {
    if (!isWorkspaceIdentity(inboxSnapshot?.workspace)) return;
    const { inbox } = messages.guided;
    const source = client.withRunWorkspace(inboxSnapshot.workspace);
    try {
      await (undo ? source.unarchiveRun(item.run_id) : source.archiveRun(item.run_id));
      void refreshInboxBriefing();
      if (runReady) void runStore.refresh();
      push(undo ? inbox.unarchivedToast : inbox.archivedToast, 'ok', {
        // The same short ID the inbox row shows.
        detail: shortRunId(item.run_id),
        action: undo ? undefined : { label: messages.settings.layout.undo, run: () => void archiveInboxItem(item, true) },
      });
    } catch (error) {
      const changed = error instanceof ApiError && error.code === 'WORKSPACE_CHANGED';
      push(changed ? inbox.projectChanged : errorMessage(error), 'err', {
        detail: shortRunId(item.run_id),
        action: undo && !changed ? { label: messages.settings.layout.retry, run: () => void archiveInboxItem(item, true) } : undefined,
      });
    }
  }

  const openLandingBriefing = useEffectEvent(openBriefing);
  useEffect(() => registerOverlayLandings({
    openGlossary,
    openBriefing: () => openLandingBriefing(),
    openAssistantMemory,
    openInbox: openDecisionInbox,
  }), [openGlossary]);

  useEffect(() => {
    if (!landingRequested || mode === null || authRequired || openingRunLink || route.view === 'none') {
      runLandingDeadline.current = null;
      return;
    }
    const env = { local: mode === 'local', onLab: inLab };
    if (route.view !== 'run' || route.invalidParams || !env.local) {
      runLandingDeadline.current = null;
      return dispatchLanding(route, env);
    }

    // The workbench confirms the stage after it switches runs and clears the previous selection.
    const hash = window.location.hash;
    if (runLandingDeadline.current?.hash !== hash) {
      runLandingDeadline.current = { hash, expiresAt: Date.now() + LANDING_TIMEOUT_MS };
    }
    const remainingMs = runLandingDeadline.current.expiresAt - Date.now();
    if (runStageReady && remainingMs > 0) return dispatchLanding(route, env, remainingMs);
    const timer = setTimeout(() => {
      if (window.location.hash === hash) expireLanding(route);
    }, Math.max(0, remainingMs));
    return () => clearTimeout(timer);
  }, [route, landingRequested, mode, authRequired, openingRunLink, inLab, runStageReady]);

  async function markBriefingRead(runId?: string) {
    try {
      await client.markBriefingSeen(runId, briefingWorkspace);
      await refreshInboxBriefing();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409 && error.code === 'WORKSPACE_CHANGED') {
        void assistantStore.refreshWorkspaceInfo();
      }
      push(errorMessage(error), 'err');
    }
  }

  const announceAttention = useEffectEvent((episode: string) => {
    if (!visibleAttentionAlert || !shouldAnnounceAttentionEpisode(episode, announcedFingerprints.current, initialSnapshotHydratedRef.current)) {
      return;
    }
    announcedFingerprints.current.add(episode);
    const source = assistantStore.getSnapshot().currentWorkspace;
    const wk = inboxWorkspaceKey ?? source?.workspace_key;
    const match = runId ? inboxState.items.find((it) => it.run_id === runId && it.decision_id) : undefined;
    const clickRoute = visibleAttentionAlert.category === 'failed' && runId
      ? { ...recoveryRoute(runId), workspaceKey: wk }
      : match && match.decision_id && wk
        ? decisionLocatorToRoute({ workspaceKey: wk, runId: match.run_id, decisionId: match.decision_id, policyVersion: match.policy_version })
        : null;
    const NotificationCtor = clickRoute && window.Notification ? class extends window.Notification {
      constructor(title: string, options?: NotificationOptions) {
        super(title, options);
        this.onclick = () => {
          window.focus();
          if (clickRoute) navigate(clickRoute);
        };
      }
    } : window.Notification;
    dispatchBrowserNotification(visibleAttentionAlert, locale, notificationPermission, NotificationCtor, notificationSettings);
    playAttentionChime(visibleAttentionAlert.category, soundEnabled, soundVolume, undefined, notificationSettings);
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
    if (mode !== 'local' || authRequired) {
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
  }, [client, mode, authRequired, hasOpenedGuided]);

  useEffect(() => {
    let active = true;
    void (initialization.current ??= client.init()).then(
      (nextMode) => {
        if (!active) return;
        setMode(nextMode);
        setAuthRequired(client.authRequired === true);
      },
      (error) => { if (active) push(errorMessage(error), 'err'); },
    );
    return () => { active = false; };
  }, [client, push]);

  // Before a sign-in the server does not say it, so this looks again after one.
  useEffect(() => { if (client.health?.system_animates === true) trustSystemAnimations(); }, [client, mode, authRequired]);

  // A signed-in phone that scans again has no use for the code. Left in the address, it would undo the next Lock.
  // Checked at every address: going back can bring up one from before the session was known.
  useEffect(() => { if (mode === 'local' && !authRequired) takeLoginCodeFromUrl('pair'); }, [mode, authRequired, route]);

  const signOutRemote = useCallback(async () => {
    try {
      await client.logoutRemote();
    } catch (error) {
      push(errorMessage(error), 'err');
    } finally {
      try {
        window.localStorage?.setItem(REMOTE_AUTH_LOCK_STORAGE_KEY, String(Date.now()));
      } catch {
        // Ignore restricted storage errors (e.g. private browsing).
      }
      await reloadSession().catch(() => {});
    }
  }, [client, push, reloadSession]);

  const changeWorkspace = useEffectEvent(() => {
    // A run URL and the run stream belong to the workspace that was active before the switch.
    lastWorkbenchRouteRef.current = BLUEPRINT_ROUTE;
    if (!openingRunLink) clearRunRoute();
    clearProjectCache(client);
    setLabLineup(null);
    inboxRequests.current.applied = inboxRequests.current.sent;
    lastInboxSerializedRef.current = null;
    setInboxSnapshot(undefined);
    setRunWorkspace(undefined);
    pendingRun.current = null;
    initialSnapshotHydratedRef.current = false;
    runStore.reset();
    const requests = sceneModeRequests.current;
    requests.workspace++;
    requests.applied = requests.sent;
    setSceneMode(null);
    setSceneOfferHidden(false);
    setSubscriptionOnly(undefined);
    setReviewSeparation(undefined);
    setWorkspaceChangeCount((count) => count + 1);
  });

  useEffect(() => subscribeWorkspaceChanged(() => changeWorkspace()), []);
  useEffect(() => subscribeProjectDefaultsChanged((workspace) => {
    if (!sameWorkspace(assistantStore.getSnapshot().currentWorkspace, workspace)) return;
    invalidateProjectRoles(client);
    setDefaultsVersion((version) => version + 1);
  }), [client]);

  // Leaving a source-bound run link (e.g. picking another run from history) rebuilds the run store.
  // The new store follows the latest run by default, so load the run the route already shows.
  const routedRunIdRef = useRef<string | null>(null);
  routedRunIdRef.current = requestedView.view === 'run' && !linkedRun ? requestedView.runId : null;
  const leftRunLinkRef = useRef(false);
  const previousRunLinkRef = useRef(activeRunLink);
  if (previousRunLinkRef.current !== activeRunLink) {
    leftRunLinkRef.current = leftRunLink(previousRunLinkRef.current, activeRunLink);
    previousRunLinkRef.current = activeRunLink;
  }

  useEffect(() => {
    if (mode !== 'local' || authRequired) {
      runStore.reset();
      initialSnapshotHydratedRef.current = false;
      return;
    }
    if (!hasOpenedGuided || !runReady) return;
    runStore.connect();
    const pending = pendingRun.current;
    const reload = activeRunLink ? null : pending?.id ?? runToReloadAfterLink(leftRunLinkRef.current, routedRunIdRef.current);
    pendingRun.current = null;
    leftRunLinkRef.current = false;
    if (reload) showRun(reload, pending?.follow);
    return () => runStore.disconnect();
  }, [mode, authRequired, runStore, hasOpenedGuided, workspaceChangeCount, runReady, activeRunLink, showRun]);

  // The desktop workbench loads the run its address names. The mobile page replaces it, so the same has to happen here.
  // The run stays pinned: a newer one starting elsewhere must not take the page over under the same address.
  const mobileRunId = isMobileViewport && !openingRunLink ? routedRunIdRef.current : null;
  useEffect(() => {
    if (mode !== 'local' || authRequired || !mobileRunId || !runReady) return;
    const { selectedRunId, followLatest } = runStore.getState();
    if (selectedRunId !== mobileRunId || followLatest) void runStore.selectRun(mobileRunId, true);
  }, [mode, authRequired, runStore, mobileRunId, runReady]);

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
    settings: settingsIndex,
    recentRuns,
    inboxItems: inboxState.items.map((item) => ({
      ...item,
      workspaceKey: inboxWorkspaceKey ?? briefingWorkspace?.workspace_key,
    })),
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
  }) : [];
  // Only a run that is on screen, loaded and current offers its tasks.
  const paletteTasks = mode === 'local' && runReady && runSyncStatus === 'synced' && route.view === 'run'
    && liveSnapshot?.run?.id === route.runId ? { route, snapshot: liveSnapshot, navigate } : null;
  if (mode === 'local' && authRequired) {
    return (
      <>
        <Suspense fallback={<div role="status">{locale === 'zh' ? '正在加载…' : 'Loading…'}</div>}>
          <RemoteLoginView
            client={client}
            locale={locale}
            onChangeLocale={setLocale}
            onAuthenticated={reloadSession}
          />
        </Suspense>
        <ToastHost toasts={toasts} onDismiss={dismiss} />
      </>
    );
  }
  let mobileView = null;
  if (mode === 'local' && !authRequired && isMobileViewport && !inLab && route.view !== 'settings') {
    // Never show one run under another's address: its buttons would act on the wrong run.
    const mobileSnapshot = !runReady || (mobileRunId && liveSnapshot?.run?.id !== mobileRunId) ? null : liveSnapshot;
    const mobileLoad = !runClient ? (runWorkspace === null ? 'failed' : 'loading')
      : !mobileRunId || mobileSnapshot ? undefined : runSyncStatus === 'error' ? 'failed' : 'loading';
    const isRemote = client.remoteAuthInfo?.is_remote === true;
    const allowRemoteFinalize = client.remoteAuthInfo?.allow_remote_finalize === true;
    mobileView = (
      <>
        <Suspense fallback={<div role="status">{locale === 'zh' ? '正在加载…' : 'Loading…'}</div>}>
          <MobileWorkbench
            client={runClient ?? client}
            locale={locale}
            snapshot={mobileSnapshot}
            load={openingRunLink ? 'loading' : mobileLoad}
            onRetryLoad={() => { if (!runClient) setRunWorkspace(undefined); else if (mobileRunId) showRun(mobileRunId); }}
            recentRuns={recentRuns}
            inboxItems={inboxState.items}
            controlsBusy={controlsBusy}
            reconnecting={liveReconnecting}
            isRemoteSession={isRemote}
            allowRemoteFinalize={allowRemoteFinalize}
            onChangeLocale={setLocale}
            onSelectRun={(id) => { if (!openingRunLink) navigate({ view: 'run', runId: id, stage: 'build', workspaceKey: linkedRun?.workspaceKey }); }}
            onChangeRun={runReady ? runStore.changeRun : async () => false}
            onRunUpdated={runReady ? async (id) => {
              const { selectedRunId, followLatest } = runStore.getState();
              if (selectedRunId !== id) return true;
              await runStore.selectRun(id, !followLatest);
              const state = runStore.getState();
              return state.selectedRunId !== id || state.syncStatus !== 'error';
            } : undefined}
            onOpenSettings={() => openSettings('preferences')}
            onSignOut={signOutRemote}
            onToast={push}
          />
        </Suspense>
        <ToastHost toasts={toasts} onDismiss={dismiss} />
      </>
    );
  }
  const hideGuided = inLab || !!mobileView;
  const desktopWorkspaces = (
    <>
      {hasOpenedGuided && (!mobileView || blueprintPending) && (
        <div ref={guidedView} className="guided-app" hidden={hideGuided}>
          {!hideGuided && (
            <HeaderBar mode={mode ?? 'demo'}
              assistant={<AssistantHeaderButton />}
              graphName={effectiveRoute.view === 'run' ? effectiveRoute.runId : messages.guided.steps[0].title}
              inbox={mode === 'local' ? (
                <DecisionInbox locale={locale} items={inboxState.items} window={inboxState.window}
                  briefing={{
                    attention: briefing?.has_attention ?? false,
                    data: briefing,
                    failed: briefingFailed && briefing === null,
                    client,
                    workspaceKey: inboxWorkspaceKey ?? briefingWorkspace?.workspace_key,
                    onOpen: openBriefing,
                    onOpenRun: (nextRunId, stage) => navigate({ view: 'run', runId: nextRunId, stage }),
                    onMarkRead: markBriefingRead,
                  }}
                  onArchive={inboxSnapshot ? archiveInboxItem : undefined}
                  onOpen={openInboxItem} />
              ) : undefined}
              onOpenSettings={() => openSettings('preferences')} onOpenLab={() => navigate({ view: 'lab' })}
              onOpenPalette={openPalette}
              onOpenGlossary={() => openGlossary()} />
          )}
          <GuidedWorkbench
            draftRecovery={draftRecovery}
            onBlueprintPending={setBlueprintPending}
            reviewSeparation={reviewSeparation} setReviewSeparation={setReviewSeparation}
            subscriptionOnly={subscriptionOnly}
            onResetSubscriptionOnly={() => setSubscriptionOnly(undefined)}
            policySlot={(props) => <LaunchPolicySlot {...props} locale={locale} onToggle={setSubscriptionOnly} />}
            active={!hideGuided && route.view !== 'settings'}
            locale={locale}
            client={client}
            runClient={runClient}
            runWorkspace={activeRunLink?.workspace}
            apiMode={mode}
            onWorkspaceLoaded={noteRunWorkspace}
            liveSnapshot={runReady ? liveSnapshot : null}
            onFollowRun={(id) => { setSubscriptionOnly(undefined); showRun(id, true); }}
            onResetSession={() => { setSubscriptionOnly(undefined); dismissCurrentAttention(); }}
            recentRuns={recentRuns}
            syncStatus={runSyncStatus}
            reconnecting={liveReconnecting}
            controlsBusy={controlsBusy}
            onSelectRun={showRun}
            onSelectedTaskChange={handleSelectedTaskChange}
            onChangeRun={runReady ? runStore.changeRun : undefined}
            onRunArchivedChange={() => { void refreshInboxBriefing(); }}
            onToast={push}
            route={hideGuided || openingRunLink ? null : effectiveRoute}
            landingPending={landingRequested}
            onRunLandingReady={setReadyRunLanding}
            onRouteChange={(next, opts) => {
              if (openingRunLink) return;
              const correction = opts.replace && linkedRun?.workspaceKey && next.view === 'run'
                && next.runId === linkedRun.runId && next.workspaceKey === linkedRun.workspaceKey && next.stage !== linkedRun.stage;
              if (route.view === 'settings') {
                if (correction && lookup) origins.set(next, lookup);
                baseRouteRef.current = next;
                setBaseRoute(next);
              } else {
                // A stage correction carries the same landing deadline to the new address.
                const deadline = runLandingDeadline.current;
                if (deadline?.hash === window.location.hash && hasLandingParams(next)) deadline.hash = formatRoute(next);
                navigate(next, correction ? { ...opts, from: linkedRun } : opts);
              }
            }}
            labLineup={labLineup}
            onLabLineupDone={() => setLabLineup(null)}
            onOpenBudget={() => openSettings('workflow', { group: 'roles' })}
            onOpenPricing={() => openSettings('workflow', { dialog: 'pricing' })}
            sceneTable={sceneMode?.state === 'on' ? sceneMode.table : null}
            onSceneModeUpdated={applyScene}
            sceneOffer={mode === 'local' && !authRequired && !hideGuided && !openingRunLink && !landingRequested
              && route.view !== 'settings' && !paletteOpen && !glossaryState?.open && sceneOfferAllowed
              && !sceneOfferHidden && sceneMode?.eligible && sceneMode.state === 'unset' ? (
                <SceneModeOffer locale={locale} sceneMode={sceneMode} onHide={() => setSceneOfferHidden(true)}
                  onChoose={async state => {
                    const requests = sceneModeRequests.current;
                    const write = ++requests.write;
                    const updated = await client.updateSceneMode({ state, expected_workspace: briefingWorkspace });
                    if (write === requests.write) applyScene(updated);
                  }} />
              ) : null}
            onOpenSceneSettings={() => openSettings('workflow', { group: 'lineups' })}
            onOpenExpressionStyle={() => openSettings('personalization', { group: 'expression' })}
            onOpenProviders={() => openSettings('providers', { group: 'tools' })}
            lockGuidedSessionRef={lockGuidedSessionRef}
            lineupDraftRef={lineupDraftRef}
            followedRunRef={followedRunRef}
            onPaletteTargetsChange={paletteOpen ? refreshPaletteTargets : undefined}
            providersVersion={providersVersion}
            defaultsVersion={defaultsVersion}
            upgradeSession={upgradeSession}
          />
        </div>
      )}
      {!mobileView && hasOpenedLab && (
        <PageErrorBoundary active={inLab} locale={locale} onBack={() => navigate(lastWorkbenchRouteRef.current)}>
          <Suspense fallback={<div role="status">{locale === 'zh' ? '正在加载实验室…' : 'Loading Lab…'}</div>}>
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
                  assistant={<AssistantHeaderButton />}
                  graphName={lab.graphName} replayActive={lab.replayActive} inLab
                  onBackToWorkbench={() => navigate(lastWorkbenchRouteRef.current)}
                  onOpenPalette={openPalette}
                  onOpenSettings={() => openSettings('preferences')} onOpenGuide={lab.onOpenGuide} onOpenGlossary={() => openGlossary()} />
              )}
            />
          </Suspense>
        </PageErrorBoundary>
      )}
    </>
  );
  if (mobileView) return <>{desktopWorkspaces}{mobileView}</>;
  return (
    <>
      {desktopWorkspaces}
      {route.view === 'settings' && <SettingsCentreOverlay content={SettingsContent} key={workspaceChangeCount} section={route.section} onNavigate={openSettings}
        onClose={() => { setPaletteOpen(false); closeSettings(); }}
        client={client} mode={mode} permission={notificationPermission} requestPermission={onEnableNotifications}
        landingPending={landingRequested}
        running={run?.status === 'RUNNING' || recentRuns.some(({ status }) => status === 'RUNNING')}
        defaultsVersion={defaultsVersion} onDefaultsSaved={() => setDefaultsVersion((v) => v + 1)}
        onToast={push} pricingWrite={pricingWrite} lineup={lineupDraftRef.current} />}
      {glossaryState && (
        <Suspense fallback={null}>
          <GlossaryDrawer open={glossaryState.open} initialTermId={glossaryState.termId}
            onClose={() => setGlossaryState({ open: false })} locale={locale} />
        </Suspense>
      )}
      {paletteOpen && <PaletteLauncher commands={commands} tasks={paletteTasks} locale={locale} exclusive={route.view !== 'settings'}
        onOpenTerm={openGlossary} onClose={() => setPaletteOpen(false)} />}
      <AssistantRoot locale={locale} client={mode === 'local' ? assistantApi : undefined} providersVersion={providersVersion}
        liveSnapshot={openingRunLink ? null : liveSnapshot}
        lockGuidedSession={() => lockGuidedSessionRef.current?.()} />
      <ToastHost toasts={toasts} onDismiss={dismiss} />
    </>
  );
}

function GuardedApp() {
  const { locale } = useI18n();
  return (
    <PageErrorBoundary locale={locale}>
      <AppContent />
      <TermLensRoot />
    </PageErrorBoundary>
  );
}

export default function App() {
  return (
    <ThemeProvider>
      <I18nProvider>
        <GuardedApp />
      </I18nProvider>
    </ThemeProvider>
  );
}
