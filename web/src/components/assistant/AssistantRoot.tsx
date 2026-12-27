import { openDialog } from '../../lib/topLayerHost';
import { useOverlay } from '../../lib/overlay';
import './AssistantRoot.css';
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';
import { createPortal } from 'react-dom';
import type { LiveRunSnapshot } from '../../types/graph';
import type { Locale } from '../../i18n/messages';
import { sameWorkspace, subscribeWorkspaceChanged } from '../../lib/workspaceEvents';
import type { GuidedSessionSwitchLock } from '../guided/useGuidedSession';
import { X } from 'lucide-react';
import { Button } from '../ui/button';
import { assistantModelsFromError, type AssistantApiClient } from './api';
import { AssistantPanel, registerAssistantMemoryPanel } from './AssistantPanel';
import { assistantStore, useAssistantStore, type AssistantConnection, type AssistantStore } from './assistantStore';
import { assistantChoices, withModelLimits, type AssistantControls } from './AssistantToolbar';
import { OfflineGuide } from './OfflineGuide';
import { PersonaAvatar } from './PersonaAvatar';
import { assistantShortcutLabel } from './shortcut';
import { ASSISTANT_STRINGS } from './strings';
import type { AssistantConfig, AssistantModelsResponse, WorkspaceIdentity } from './types';

type DiscoveryClient = Pick<AssistantApiClient, 'getConfig' | 'getModels' | 'fetchWorkspaceInfo'>
  & Partial<Pick<AssistantApiClient, 'updateConfig'>>;
type ModelOptions = Pick<AssistantModelsResponse, 'providers' | 'clis'>;

export interface AssistantRootProps {
  locale: Locale;
  store?: AssistantStore;
  client?: DiscoveryClient;
  providersVersion?: number;
  liveSnapshot?: LiveRunSnapshot | null;
  lockGuidedSession?(): GuidedSessionSwitchLock | undefined;
}

function httpConnection(config: AssistantConfig, provider: string, baseUrl: string, model: string): AssistantConnection | null {
  const probe = config.probes[baseUrl]?.[model];
  if (!baseUrl || !model || !probe?.plain) return null;
  return {
    channel: 'api', provider, model, effort: config.api.effort ?? null,
    tierDecision: probe.stream_tools ? 'query_on_demand_stream' : probe.tools ? 'query_on_demand_typewriter'
      : probe.sse_text ? 'page_only_stream' : 'page_only',
    dataDestination: URL.canParse(baseUrl) ? new URL(baseUrl).hostname : null,
  };
}

/** Match the server's initial tier using saved probes and ready read-only CLI options. */
export function resolveAssistantConnection(config: AssistantConfig, options: ModelOptions | null): AssistantConnection | null {
  const { api, cli, mode } = config;
  const providers = options?.providers ?? [];
  if (mode === 'api') {
    const baseUrl = api.source === 'custom' ? api.base_url : providers.find(({ name }) => name === api.source)?.base_url;
    return httpConnection(config, api.source, baseUrl ?? '', api.model);
  }
  if (mode === 'default') {
    if (api.source === 'custom') {
      const custom = httpConnection(config, 'custom', api.base_url, api.model);
      if (custom) return custom;
    }
    for (const provider of providers) {
      const models = provider.models.map(({ id }) => id);
      if (provider.name === api.source && !models.includes(api.model)) models.push(api.model);
      for (const model of models) {
        const verified = httpConnection(config, provider.name, provider.base_url ?? '', model);
        if (verified) return verified;
      }
    }
  }
  for (const provider of options?.clis ?? []) {
    if (mode === 'cli' && provider.name !== cli.provider) continue;
    const model = (provider.name === cli.provider && cli.model) || provider.models[0]?.id;
    if (model) return {
      channel: 'cli', provider: provider.name, model, tierDecision: 'cli_page_only', dataDestination: provider.tool,
      effort: provider.name === cli.provider ? cli.effort ?? null : null,
    };
  }
  return null;
}

const hostSyncListeners = new Set<() => void>();

/** Synchronously reparent and re-measure all mounted assistant overlays before paint or dialog unmount. */
export function syncAssistantHost(): void {
  for (const sync of hostSyncListeners) sync();
}

function isMemoryDrawer(dialog: HTMLDialogElement | null): boolean {
  return dialog?.hasAttribute('data-assistant-memory-drawer') === true;
}

function containsDialog(nodes: Iterable<Node> | undefined): boolean {
  if (!nodes) return false;
  for (const node of nodes) {
    if (typeof (node as { tagName?: unknown }).tagName !== 'string') continue;
    const el = node as Element;
    if (el.tagName === 'DIALOG' || el.querySelector?.('dialog') != null) return true;
  }
  return false;
}

function isDialogMutation(record: MutationRecord): boolean {
  const target = record.target as Element | null;
  if (record.type === 'attributes') {
    return record.attributeName === 'open' && target?.tagName === 'DIALOG';
  }
  if (record.type === 'childList') {
    return containsDialog(record.addedNodes) || containsDialog(record.removedNodes);
  }
  return target?.tagName === 'DIALOG' || containsDialog(record.addedNodes) || containsDialog(record.removedNodes);
}

function focusAssistant(surface: HTMLElement | null) {
  (surface?.querySelector?.<HTMLElement>('textarea:not([disabled]), input[type="search"], button[data-assistant-retry]')
    ?? surface)?.focus({ preventScroll: true });
}

const PANEL_WIDTH_KEY = 'vibebaton.assistant.width';
const DEFAULT_PANEL_WIDTH = 480;
const MIN_PANEL_WIDTH = 320;
const FLOATING_INSET_PX = 16;
const GLOSSARY_CONTENT_GAP_PX = 36;
const MIN_FLOATING_GAP_PX = 320;
const MAX_AUTO_FLOATING_WIDTH_PX = DEFAULT_PANEL_WIDTH;

/** Keep the floating panel within its design range. CSS fits smaller screens. */
export function clampPanelWidth(width: number, viewport: number): number {
  return Math.round(Math.min(Math.max(width, MIN_PANEL_WIDTH), Math.max(MIN_PANEL_WIDTH, Math.min(DEFAULT_PANEL_WIDTH, viewport - 2 * FLOATING_INSET_PX))));
}

/** Right edge of a centered Settings dialog (`min(72rem, 92vw, 100% - 1.5rem)`) so width stays identical before/after Settings opens. */
export function settingsCenterRightEdge(viewportWidth: number): number {
  const settingsWidth = Math.min(1152, viewportWidth * 0.92, Math.max(0, viewportWidth - 24));
  return (viewportWidth + settingsWidth) / 2;
}

const PANEL_POSITION_KEY = 'vibebaton.assistant.position';
/** Where the user dragged the panel: its distance from the window's right and top edges. */
export interface PanelPosition { end: number; top: number }
const EDGE_PX = 8;
/** Room the panel keeps below its top edge, so the composer never leaves the window. */
const MIN_PANEL_HEIGHT = 320;

/** Keep the whole panel inside the window. CSS repeats this for a window that shrinks later. */
export function clampPanelPosition({ end, top }: PanelPosition, panelWidth: number, viewport: { width: number; height: number }): PanelPosition {
  const fit = (value: number, room: number) => Math.round(Math.max(EDGE_PX, Math.min(value, room - EDGE_PX)));
  return { end: fit(end, viewport.width - panelWidth), top: fit(top, viewport.height - MIN_PANEL_HEIGHT) };
}

function readPanelPosition(): PanelPosition | null {
  try {
    const saved = JSON.parse(globalThis.localStorage?.getItem(PANEL_POSITION_KEY) ?? 'null') as PanelPosition | null;
    return saved && Number.isFinite(saved.end) && Number.isFinite(saved.top) ? { end: saved.end, top: saved.top } : null;
  } catch {
    return null;
  }
}

function writePanelPosition(position: PanelPosition | null) {
  try {
    if (position) globalThis.localStorage?.setItem?.(PANEL_POSITION_KEY, JSON.stringify(position));
    else globalThis.localStorage?.removeItem?.(PANEL_POSITION_KEY);
  } catch { /* Storage may be unavailable. */ }
}

/** Fit the floating card to the right-side whitespace when wide enough, unless the user resized it. */
export function computeFloatingPanelWidth(
  viewportWidth: number,
  contentRight: number | null,
  savedWidth: number | null,
): number {
  if (savedWidth !== null) return clampPanelWidth(savedWidth, viewportWidth);
  if (contentRight !== null && Number.isFinite(contentRight) && viewportWidth > 0) {
    const effectiveRight = Math.max(contentRight, settingsCenterRightEdge(viewportWidth));
    const gap = Math.floor(viewportWidth - effectiveRight - FLOATING_INSET_PX * 2);
    if (gap >= MIN_FLOATING_GAP_PX) {
      return Math.min(gap, MAX_AUTO_FLOATING_WIDTH_PX, Math.max(MIN_FLOATING_GAP_PX, Math.floor(viewportWidth / 2)));
    }
  }
  return clampPanelWidth(DEFAULT_PANEL_WIDTH, viewportWidth);
}

/** Pick the rightmost edge among visible content panels (ignoring hidden setup/stage panels). */
export function selectRightContentEdge(
  rects: ReadonlyArray<{ right: number; width: number; height: number }>,
): number | null {
  let maxRight: number | null = null;
  for (const rect of rects) {
    if (rect.width > 0 && rect.height > 0 && Number.isFinite(rect.right)) {
      maxRight = maxRight === null ? rect.right : Math.max(maxRight, rect.right);
    }
  }
  return maxRight;
}

function measureRightContentEdge(doc: Document): number | null {
  const selectors = [
    'dialog.settings-centre[open]',
    '.guided-app:not([hidden]) .guided-workbench__panel',
  ];
  const rects: Array<{ right: number; width: number; height: number }> = [];
  for (const selector of selectors) {
    const matches = doc.querySelectorAll?.<HTMLElement>(selector);
    if (!matches) continue;
    for (const element of matches) {
      const rect = element.getBoundingClientRect?.();
      if (rect) rects.push(rect);
    }
  }
  return selectRightContentEdge(rects);
}

/** Place the floating card below all visible top bars and workbench notices so nothing gets covered. */
export function computeFloatingSurfaceTop(topObstaclesBottom: readonly number[]): number | null {
  const valid = topObstaclesBottom.filter((bottom) => Number.isFinite(bottom) && bottom > 0);
  return valid.length > 0 ? Math.ceil(Math.max(...valid)) + FLOATING_INSET_PX : null;
}

function measureTopObstaclesBottom(doc: Document): number[] {
  const selectors = [
    '.header-bar',
    '.decision-inbox__popover',
    '.guided-app:not([hidden]) .guided-workbench__session-bar',
    '.guided-app:not([hidden]) .guided-workbench__notice',
    '.guided-app:not([hidden]) .guided-workbench__paused',
  ];
  const bottoms: number[] = [];
  for (const selector of selectors) {
    const matches = doc.querySelectorAll?.<HTMLElement>(selector);
    if (!matches) continue;
    for (const element of matches) {
      const rect = element.getBoundingClientRect?.();
      if (rect && rect.height > 0 && rect.top < 240) bottoms.push(rect.bottom);
    }
  }
  return bottoms;
}

/** Fit the floating assistant into the open bottom-right space of the glossary detail pane. */
export function computeGlossaryAssistantBounds(
  viewportWidth: number,
  viewportHeight: number,
  detailRect: { top: number; width: number },
  contentBottom: number | null,
): { width: number; top: number | null } {
  const maxWidth = clampPanelWidth(DEFAULT_PANEL_WIDTH, viewportWidth);
  const width = Math.min(maxWidth, Math.max(MIN_FLOATING_GAP_PX, Math.floor(detailRect.width - FLOATING_INSET_PX * 2)));
  const minTop = Math.ceil(detailRect.top) + FLOATING_INSET_PX;
  if (contentBottom !== null && Number.isFinite(contentBottom) && contentBottom > 0) {
    const desiredTop = Math.ceil(contentBottom) + GLOSSARY_CONTENT_GAP_PX;
    const maxTop = viewportHeight > 0
      ? Math.max(minTop, Math.floor(viewportHeight * 0.55))
      : desiredTop;
    return { width, top: Math.min(desiredTop, maxTop) };
  }
  return { width, top: minTop };
}

function measureGlossaryAssistantBounds(
  doc: Document,
  vw: number,
  vh: number,
): { width: number; top: number | null } | null {
  const detail = doc.querySelector?.<HTMLElement>('dialog.glossary-drawer[open] .glossary-drawer__detail');
  if (!detail) return null;
  const detailRect = detail.getBoundingClientRect?.();
  if (!detailRect || detailRect.width <= 0) return null;
  const contentBottom = detail.lastElementChild?.getBoundingClientRect?.()?.bottom ?? null;
  return computeGlossaryAssistantBounds(vw, vh, detailRect, contentBottom);
}

function readSavedPanelWidth(): number | null {
  try {
    const raw = globalThis.localStorage?.getItem(PANEL_WIDTH_KEY);
    if (raw === null || raw === undefined || raw.trim() === '') return null;
    const saved = Number(raw);
    return Number.isFinite(saved) && saved > 0 ? saved : null;
  } catch {
    return null;
  }
}

function writePanelWidth(width: number | null) {
  try {
    if (width === null) globalThis.localStorage?.removeItem?.(PANEL_WIDTH_KEY);
    else globalThis.localStorage?.setItem?.(PANEL_WIDTH_KEY, String(width));
  } catch { /* Storage may be unavailable. */ }
}

export function AssistantRoot({ locale, store = assistantStore, client, providersVersion, liveSnapshot, lockGuidedSession }: AssistantRootProps) {
  const { open, profile, tier, connection, currentWorkspace, workspaceVerification, activeAnswer, draft, error, messages } = useAssistantStore(store);
  const [attempt, setAttempt] = useState(0);
  const [discovery, setDiscovery] = useState<{
    workspace: WorkspaceIdentity; readiness: AssistantModelsResponse['readiness']; status: 'online' | 'offline' | 'failed';
    providersVersion: number | undefined;
    config?: AssistantConfig;
    options?: AssistantModelsResponse;
    /** Kept from before the panel was closed; a fresh discovery is replacing it in the background. */
    stale?: boolean;
  } | null>(null);
  const verifiedWorkspace = client && workspaceVerification === 'verified' ? currentWorkspace : null;
  const currentDiscovery = discovery?.workspace === verifiedWorkspace && discovery.providersVersion === providersVersion
    ? discovery : null;
  const verificationFailed = workspaceVerification === 'failed' || currentDiscovery?.status === 'failed';
  const [savingModel, setSavingModel] = useState(false);
  const canSend = !savingModel && (!client || (currentDiscovery?.status === 'online' && connection !== null));
  const offline = client ? currentDiscovery?.status === 'offline'
    || (currentDiscovery?.status === 'online' && tier === 'offline' && error?.code !== 'WORKSPACE_CHANGED')
    : tier === 'offline';
  const showOfflineGuide = (offline || verificationFailed) && activeAnswer === null;
  const showPanel = !showOfflineGuide || verificationFailed || verifiedWorkspace !== null || messages.length > 0 || draft.length > 0;
  const [outlet, setOutlet] = useState<HTMLDivElement | null>(null);
  const [memoryRequested, setMemoryRequested] = useState(false);
  const home = useRef<HTMLDivElement>(null);
  const launcher = useRef<HTMLButtonElement>(null);
  const surface = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const surfaceId = useId();
  const [savedPanelWidth, setSavedPanelWidth] = useState<number | null>(readSavedPanelWidth);
  const [autoPanelWidth, setAutoPanelWidth] = useState<number>(() => {
    const vw = typeof window !== 'undefined' && Number.isFinite(window.innerWidth) && window.innerWidth > 0
      ? window.innerWidth : DEFAULT_PANEL_WIDTH * 2;
    return computeFloatingPanelWidth(vw, null, null);
  });
  const [surfaceTop, setSurfaceTop] = useState<number | null>(null);
  const [glossaryWidthOverride, setGlossaryWidthOverride] = useState<number | null>(null);
  const [entering, setEntering] = useState(false);
  const prevOpen = useRef(open);
  useLayoutEffect(() => {
    const wasOpenBefore = prevOpen.current;
    prevOpen.current = open;
    if (open && !wasOpenBefore) setEntering(true);
    else if (!open) setEntering(false);
  }, [open]);
  const panelWidth = savedPanelWidth !== null
    ? clampPanelWidth(
      savedPanelWidth,
      typeof window !== 'undefined' && Number.isFinite(window.innerWidth) && window.innerWidth > 0
        ? window.innerWidth : Math.max(DEFAULT_PANEL_WIDTH * 2, savedPanelWidth),
    )
    : glossaryWidthOverride ?? autoPanelWidth;

  const updateFloatingBounds = useCallback((doc: Document) => {
    const view = doc.defaultView;
    const vw = view && Number.isFinite(view.innerWidth) && view.innerWidth > 0
      ? view.innerWidth : DEFAULT_PANEL_WIDTH * 2;
    const vh = view && Number.isFinite(view.innerHeight) && view.innerHeight > 0
      ? view.innerHeight : 0;
    const glossaryBounds = measureGlossaryAssistantBounds(doc, vw, vh);
    if (glossaryBounds) {
      setGlossaryWidthOverride(glossaryBounds.width);
      setAutoPanelWidth(glossaryBounds.width);
      setSurfaceTop(glossaryBounds.top);
      return;
    }
    setGlossaryWidthOverride(null);
    setAutoPanelWidth(computeFloatingPanelWidth(vw, measureRightContentEdge(doc), null));
    setSurfaceTop(computeFloatingSurfaceTop(measureTopObstaclesBottom(doc)));
  }, []);

  // Size and position the floating card to clear top bars and fit right-side whitespace without pushing content.
  useEffect(() => {
    if (!outlet) return;
    outlet.setAttribute('data-open', open ? 'true' : 'false');
    const style = outlet.ownerDocument.documentElement?.style;
    style?.setProperty?.('--assistant-panel-width', `${panelWidth}px`);
    style?.setProperty?.('--assistant-dock-width', `${panelWidth}px`);
    if (surfaceTop !== null) style?.setProperty?.('--assistant-surface-top-measured', `${surfaceTop}px`);
    else style?.removeProperty?.('--assistant-surface-top-measured');
    return () => {
      outlet.removeAttribute('data-open');
      style?.removeProperty?.('--assistant-surface-top-measured');
    };
  }, [open, outlet, panelWidth, surfaceTop]);

  useEffect(() => {
    if (!outlet) return;
    const doc = outlet.ownerDocument;
    const view = doc.defaultView;
    updateFloatingBounds(doc);
    const onResize = () => updateFloatingBounds(doc);
    view?.addEventListener?.('resize', onResize);
    return () => { view?.removeEventListener?.('resize', onResize); };
  }, [open, outlet, updateFloatingBounds]);

  const drag = useRef<{ handle: HTMLDivElement; id: number; origin: number; width: number } | null>(null);
  const finishResize = useCallback(() => {
    const active = drag.current;
    if (!active) return;
    drag.current = null;
    delete active.handle.dataset.dragging;
    active.handle.ownerDocument.defaultView?.removeEventListener('blur', finishResize);
    if (active.handle.hasPointerCapture?.(active.id)) active.handle.releasePointerCapture(active.id);
  }, []);
  useLayoutEffect(() => finishResize, [open, outlet, finishResize]);

  function startResize(event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || drag.current) return;
    const handle = event.currentTarget;
    event.preventDefault();
    handle.focus({ preventScroll: true });
    handle.setPointerCapture(event.pointerId);
    handle.dataset.dragging = 'true';
    drag.current = { handle, id: event.pointerId, origin: event.clientX, width: panelWidth };
    handle.ownerDocument.defaultView?.addEventListener('blur', finishResize);
  }

  function resize(width: number) {
    const next = clampPanelWidth(width, outlet?.ownerDocument.defaultView?.innerWidth || DEFAULT_PANEL_WIDTH * 2);
    setSavedPanelWidth(next);
    writePanelWidth(next);
  }

  function moveResize(event: ReactPointerEvent<HTMLDivElement>) {
    const active = drag.current;
    if (active?.id === event.pointerId) resize(active.width + active.origin - event.clientX);
  }

  function endResize(event: ReactPointerEvent<HTMLDivElement>) {
    if (drag.current?.id === event.pointerId) finishResize();
  }

  const [position, setPosition] = useState<PanelPosition | null>(readPanelPosition);
  const moving = useRef<{
    area: Element;
    host: HTMLDivElement;
    id: number;
    x: number;
    y: number;
    start: PanelPosition;
    last: PanelPosition | null;
  } | null>(null);
  const finishMove = useCallback(() => {
    const active = moving.current;
    if (!active) return;
    moving.current = null;
    delete active.host.dataset.moving;
    active.host.ownerDocument.defaultView?.removeEventListener?.('blur', finishMove);
    if (active.area.hasPointerCapture?.(active.id)) active.area.releasePointerCapture(active.id);
    if (active.last) writePanelPosition(active.last);
  }, []);
  useLayoutEffect(() => finishMove, [open, outlet, finishMove]);

  function measurePosition(): { at: PanelPosition; width: number; viewport: { width: number; height: number } } | null {
    const box = surface.current?.getBoundingClientRect?.();
    const root = outlet?.getBoundingClientRect?.();
    return box && root ? { at: { end: root.right - box.right, top: box.top - root.top }, width: box.width, viewport: root } : null;
  }

  function move(to: PanelPosition): PanelPosition | null {
    const now = measurePosition();
    if (!now) return null;
    const next = clampPanelPosition(to, now.width, now.viewport);
    setPosition(next);
    return next;
  }

  function putBack() {
    setPosition(null);
    writePanelPosition(null);
  }

  /** The title bar and the grip move the panel. Buttons in the title bar keep their own clicks. */
  function moveArea(target: EventTarget): Element | null {
    const element = target as Element;
    return element.closest?.('.assistant-root__move')
      ?? (element.closest?.('button, a, input') ? null : element.closest?.('.assistant-panel__header') ?? null);
  }

  function startMove(event: ReactPointerEvent<HTMLDivElement>) {
    const area = moveArea(event.target);
    if (event.button !== 0 || moving.current || !area) return;
    const now = measurePosition();
    if (!now || now.viewport.width <= 600) return;
    event.preventDefault();
    const host = event.currentTarget;
    // Captured by the pressed part, not the panel: a double click is reported on whatever holds the pointer.
    area.setPointerCapture(event.pointerId);
    host.dataset.moving = 'true';
    moving.current = { area, host, id: event.pointerId, x: event.clientX, y: event.clientY, start: now.at, last: null };
    host.ownerDocument.defaultView?.addEventListener?.('blur', finishMove);
  }

  function dragMove(event: ReactPointerEvent<HTMLDivElement>) {
    const active = moving.current;
    if (active?.id !== event.pointerId) return;
    const [dx, dy] = [event.clientX - active.x, event.clientY - active.y];
    // A click on the title bar is not a move.
    if (!active.last && Math.hypot(dx, dy) < 4) return;
    active.last = move({ end: active.start.end - dx, top: active.start.top + dy });
  }

  function endMove(event: ReactPointerEvent<HTMLDivElement>) {
    if (moving.current?.id === event.pointerId) finishMove();
  }

  function moveByKey(event: ReactKeyboardEvent<HTMLButtonElement>) {
    const step = ({ ArrowLeft: [16, 0], ArrowRight: [-16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16] } as Record<string, number[]>)[event.key];
    if (event.altKey || (!step && event.key !== 'Home')) return;
    event.preventDefault();
    event.stopPropagation();
    if (!step) return putBack();
    const now = measurePosition();
    if (now) writePanelPosition(move({ end: now.at.end + step[0], top: now.at.top + step[1] }));
  }
  const copy = ASSISTANT_STRINGS[locale];

  const wasOpen = useRef(false);
  useEffect(() => {
    const reopened = open && !wasOpen.current;
    wasOpen.current = open;
    if (!open || !client) return;
    // Reopening keeps the last working model discovery, so the composer is ready as soon as the
    // workspace read confirms the same project. A retry or a workspace conflict starts over.
    setDiscovery((current) => (reopened && current?.status === 'online' ? { ...current, stale: true } : null));
    void store.refreshWorkspaceInfo(client);
  }, [attempt, client, open, store]);
  useEffect(() => subscribeWorkspaceChanged(store.setCurrentWorkspace), [store]);
  useEffect(() => {
    if (error?.code !== 'WORKSPACE_CHANGED') return;
    setAttempt((value) => value + 1);
  }, [error]);

  useEffect(() => {
    if (workspaceVerification === 'failed') setDiscovery(null);
  }, [workspaceVerification]);

  useEffect(() => registerAssistantMemoryPanel(() => {
    if (!showPanel) return 'unavailable';
    setMemoryRequested(true);
    store.setOpen(true);
    return 'pending';
  }), [showPanel, store]);

  useEffect(() => {
    if (!open) setMemoryRequested(false);
  }, [open]);

  useEffect(() => {
    if (!client || !open || !verifiedWorkspace || (currentDiscovery && !currentDiscovery.stale)) return;
    let current = true;
    const previousConnection = store.getSnapshot().connection;
    void Promise.all([client.getConfig().catch(() => null), client.getModels().catch(assistantModelsFromError)]).then(([config, options]) => {
      const snapshot = store.getSnapshot();
      if (!current || snapshot.workspaceVerification !== 'verified' || snapshot.currentWorkspace !== verifiedWorkspace) return;
      const workspace = options?.workspace;
      if (!config || !options || !workspace || !sameWorkspace(workspace, verifiedWorkspace)) {
        store.setConnection(null);
        setDiscovery({ workspace: verifiedWorkspace, status: 'failed', readiness: [], providersVersion });
        if (workspace && !sameWorkspace(workspace, verifiedWorkspace)) void store.refreshWorkspaceInfo(client);
        return;
      }
      const resolved = withModelLimits(resolveAssistantConnection(config, options), config, options);
      if (snapshot.connection === previousConnection) store.setConnection(resolved);
      setDiscovery({ workspace: verifiedWorkspace, config, options, readiness: options.readiness,
        status: resolved ? 'online' : 'offline', providersVersion });
    });
    return () => { current = false; };
  }, [client, currentDiscovery, open, providersVersion, store, verifiedWorkspace]);

  const controls: AssistantControls | undefined = currentDiscovery?.config && currentDiscovery.options && client?.updateConfig
    ? {
      choices: assistantChoices(currentDiscovery.config, currentDiscovery.options, connection),
      async select(choice, effort) {
        const { options, workspace } = currentDiscovery;
        const snapshot = store.getSnapshot();
        if (!options || savingModel || snapshot.activeAnswer || snapshot.busyCardId
            || snapshot.compactPhase === 'compacting' || snapshot.currentWorkspace !== workspace) return;
        setSavingModel(true);
        try {
          const selection = { model: choice.id, effort };
          const config = await client.updateConfig!(choice.channel === 'cli'
            ? { mode: 'cli', cli: { provider: choice.provider, ...selection } }
            : { mode: 'api', api: { source: choice.provider, ...selection } });
          if (store.getSnapshot().currentWorkspace !== workspace) return;
          const next = withModelLimits(resolveAssistantConnection(config, options), config, options);
          if (!next) throw new Error('Assistant model is unavailable');
          store.setConnection(next);
          if (next.model !== snapshot.connection?.model || next.provider !== snapshot.connection?.provider) {
            void store.compactIfNeeded();
          }
          setDiscovery((current) => current === currentDiscovery ? { ...current, config } : current);
        } finally {
          setSavingModel(false);
        }
      },
    } : undefined;

  const openRef = useRef(open);
  openRef.current = open;

  useLayoutEffect(() => {
    const anchor = home.current;
    if (!anchor) return;
    const doc = anchor.ownerDocument;
    const view = doc.defaultView;
    const host = doc.createElement('div');
    host.className = 'assistant-root';

    let boundsRaf: number | null = null;
    const cancelPendingBounds = () => {
      if (boundsRaf === null) return;
      if (typeof view?.cancelAnimationFrame === 'function') view.cancelAnimationFrame(boundsRaf);
      else if (typeof globalThis.cancelAnimationFrame === 'function') globalThis.cancelAnimationFrame(boundsRaf);
      boundsRaf = null;
    };
    const scheduleFloatingBounds = () => {
      if (!openRef.current) return;
      const run = () => {
        boundsRaf = null;
        if (openRef.current) updateFloatingBounds(doc);
      };
      if (typeof view?.requestAnimationFrame === 'function') {
        if (boundsRaf !== null) return;
        boundsRaf = view.requestAnimationFrame(run);
        return;
      }
      if (typeof globalThis.requestAnimationFrame === 'function') {
        if (boundsRaf !== null) return;
        boundsRaf = globalThis.requestAnimationFrame(run);
        return;
      }
      updateFloatingBounds(doc);
    };

    // Reparent the same portal container so a new dialog preserves the composer and transcript.
    const place = () => {
      const dialog = openDialog(doc);
      // The memory drawer is opened by the assistant and owns its modal surface.
      if (isMemoryDrawer(dialog)) {
        if (!host.isConnected) anchor.appendChild(host);
        return;
      }
      const parent = dialog ?? anchor;
      if (host.parentNode !== parent) parent.appendChild(host);
    };
    const sync = () => {
      cancelPendingBounds();
      place();
      updateFloatingBounds(doc);
    };
    sync();
    setOutlet(host);
    hostSyncListeners.add(sync);
    const observer = typeof MutationObserver === 'undefined' ? null : new MutationObserver((records) => {
      let hasExternal = false;
      let hasDialog = false;
      for (const record of records) {
        if (host.contains(record.target)) continue;
        hasExternal = true;
        if (isDialogMutation(record)) hasDialog = true;
      }
      if (hasDialog) place();
      if (hasExternal && openRef.current) scheduleFloatingBounds();
    });
    observer?.observe(doc.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open', 'hidden'] });
    return () => {
      cancelPendingBounds();
      hostSyncListeners.delete(sync);
      observer?.disconnect();
      host.parentNode?.removeChild(host);
    };
  }, [updateFloatingBounds]);

  const expanded = useRef(new Set<HTMLDetailsElement>()).current;
  useOverlay('assistant', open && !!outlet, () => {
    if (!outlet || outlet.querySelector?.('[data-assistant-popup]') ||
        outlet.querySelector?.('[data-assistant-ghost="true"]')) return false;
    const last = Array.from(expanded).reverse().find(detail => outlet.contains(detail) && detail.open)
      ?? surface.current?.querySelector?.<HTMLDetailsElement>('details[open]');
    if (last) {
      expanded.delete(last);
      last.open = false;
      last.querySelector('summary')?.focus();
      return false;
    }
    store.setOpen(false);
  }, 'assistant', null);

  useEffect(() => {
    if (!outlet) return;
    const host = outlet;
    const doc = host.ownerDocument;

    function trackDivider(event: Event) {
      const detail = event.target as HTMLDetailsElement;
      if (detail.tagName !== 'DETAILS' || !host.contains(detail)) return;
      if (detail.open) expanded.add(detail);
      else expanded.delete(detail);
    }

    doc.addEventListener('toggle', trackDivider, true);
    return () => {
      expanded.clear();
      doc.removeEventListener('toggle', trackDivider, true);
    };
  }, [expanded, outlet]);

  useEffect(() => {
    if (!outlet) return;
    let current = true;
    // The palette restores focus as it closes. Use that control as the assistant's opener.
    queueMicrotask(() => {
      if (!current) return;
      const doc = outlet.ownerDocument;
      if (open) {
        if (!opener.current || doc.activeElement === doc.body || doc.activeElement === surface.current) {
          opener.current ??= (doc.activeElement as HTMLElement | null) ?? launcher.current;
          focusAssistant(surface.current);
        }
      } else if (opener.current) {
        const previous = opener.current;
        opener.current = null;
        const dialog = openDialog(doc);
        const target = previous.isConnected && previous !== doc.body && !previous.closest?.('[hidden], dialog:not([open])')
          && (!dialog || dialog.contains(previous)) ? previous
          : (!dialog && doc.querySelector?.<HTMLElement>('[data-assistant-header]')) || launcher.current;
        target?.focus({ preventScroll: true });
      }
    });
    return () => { current = false; };
  }, [canSend, open, outlet, showOfflineGuide, workspaceVerification]);

  const label = open ? copy.close : copy.open;
  const shortcut = assistantShortcutLabel();
  const offlineGuide = showOfflineGuide ? <OfflineGuide locale={locale} readiness={currentDiscovery?.readiness ?? []} /> : undefined;
  const loadingLabel = client && !currentDiscovery && !verificationFailed && !activeAnswer
    ? (verifiedWorkspace ? copy.loadingModels : copy.checkingWorkspace)
    : undefined;
  const composerNotice = client && verificationFailed && !activeAnswer && (
    <div className="assistant-panel__verification">
      <p className="assistant-panel__error" role="alert">{copy.workspaceCheckFailed}</p>
      <Button variant="outline" size="sm" data-assistant-retry="true" onClick={() => {
        setAttempt((value) => value + 1);
      }}>{copy.retryWorkspaceCheck}</Button>
    </div>
  );

  return <>
    <div ref={home} />
    {outlet && createPortal(<>
      <Button ref={launcher} className="assistant-root__launcher" size="icon" variant="outline"
        data-assistant-launcher="true" data-term-skip="true" aria-label={label} aria-expanded={open}
        aria-controls={open ? surfaceId : undefined} aria-keyshortcuts={shortcut.replace('Ctrl', 'Control').replace('Cmd', 'Meta')}
        title={`${label} (${shortcut})`} onClick={store.toggle}>
        {open ? <X size={18} aria-hidden="true" /> : <PersonaAvatar avatar={profile?.avatar ?? 'default'} name="" size={28} />}
      </Button>
      {open && <div ref={surface} id={surfaceId} tabIndex={-1} className="assistant-root__surface" data-term-skip="true"
        data-entering={entering ? 'true' : undefined} onAnimationEnd={() => setEntering(false)}
        data-moved={position ? 'true' : undefined}
        style={position ? { '--assistant-moved-end': `${position.end}px`, '--assistant-moved-top': `${position.top}px` } as CSSProperties : undefined}
        onPointerDown={startMove} onPointerMove={dragMove} onPointerUp={endMove} onPointerCancel={endMove} onLostPointerCapture={endMove}
        onDoubleClick={(event) => { if (moveArea(event.target)) putBack(); }}>
        <button type="button" className="assistant-root__move" aria-label={copy.movePanel} title={copy.movePanelHint} onKeyDown={moveByKey} />
        <div className="assistant-root__resize" role="separator" aria-orientation="vertical" aria-label={copy.resizePanel}
          title={locale === 'zh' ? '拖拽或 ←/→ 调宽（双击恢复 480px）' : 'Drag or use ←/→ to resize. Double-click for 480px.'}
          tabIndex={0} aria-valuemin={MIN_PANEL_WIDTH} aria-valuemax={DEFAULT_PANEL_WIDTH} aria-valuenow={panelWidth}
          onPointerDown={startResize} onPointerMove={moveResize} onPointerUp={endResize}
          onLostPointerCapture={endResize} onPointerCancel={endResize}
          onDoubleClick={() => resize(DEFAULT_PANEL_WIDTH)}
          onKeyDown={(event) => {
            if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
            event.preventDefault();
            event.stopPropagation();
            resize(panelWidth + (event.key === 'ArrowLeft' ? 16 : -16));
          }} />
        {showPanel ? <AssistantPanel locale={locale} store={store} controls={controls} liveSnapshot={verifiedWorkspace ? liveSnapshot : null}
          lockGuidedSession={lockGuidedSession}
          canSend={canSend} verifiedWorkspace={verificationFailed ? null : verifiedWorkspace}
          loadingLabel={loadingLabel} composerNotice={composerNotice} offlineGuide={offlineGuide}
          onMemoryRequestConsumed={memoryRequested ? () => setMemoryRequested(false) : undefined} /> : offlineGuide}
      </div>}
    </>, outlet)}
  </>;
}
