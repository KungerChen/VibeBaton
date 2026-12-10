import './AssistantRoot.css';
import { useEffect, useId, useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import { createPortal } from 'react-dom';
import type { Locale } from '../../i18n/messages';
import { sameWorkspace, subscribeWorkspaceChanged } from '../../lib/workspaceEvents';
import type { GuidedSessionSwitchLock } from '../guided/useGuidedSession';
import { Button } from '../ui/button';
import { assistantModelsFromError, type AssistantApiClient } from './api';
import { AssistantPanel, registerAssistantMemoryPanel } from './AssistantPanel';
import { assistantStore, useAssistantStore, type AssistantConnection, type AssistantStore } from './assistantStore';
import { OfflineGuide } from './OfflineGuide';
import { assistantShortcutLabel } from './shortcut';
import { ASSISTANT_STRINGS } from './strings';
import type { AssistantConfig, AssistantModelsResponse, WorkspaceIdentity } from './types';

type DiscoveryClient = Pick<AssistantApiClient, 'getConfig' | 'getModels' | 'fetchWorkspaceInfo'>;
type ModelOptions = Pick<AssistantModelsResponse, 'providers' | 'clis'>;

export interface AssistantRootProps {
  locale: Locale;
  store?: AssistantStore;
  client?: DiscoveryClient;
  providersVersion?: number;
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

function openDialog(document: Document): HTMLDialogElement | null {
  const dialog = document.activeElement?.closest?.<HTMLDialogElement>('dialog[open]');
  if (dialog) return dialog;
  const dialogs = document.querySelectorAll?.<HTMLDialogElement>('dialog[open]');
  return dialogs?.[dialogs.length - 1] ?? null;
}

function isMemoryDrawer(dialog: HTMLDialogElement | null): boolean {
  return dialog?.hasAttribute('data-assistant-memory-drawer') === true;
}

function focusAssistant(surface: HTMLElement | null) {
  (surface?.querySelector?.<HTMLElement>('textarea:not([disabled]), input[type="search"], button[data-assistant-retry]')
    ?? surface)?.focus({ preventScroll: true });
}

const PANEL_WIDTH_KEY = 'vibebaton.assistant.width';
const DEFAULT_PANEL_WIDTH = 480;
const MIN_PANEL_WIDTH = 384;

/** Keep the docked panel between 24rem and half the window. */
export function clampPanelWidth(width: number, viewport: number): number {
  return Math.round(Math.min(Math.max(width, MIN_PANEL_WIDTH), Math.max(MIN_PANEL_WIDTH, viewport / 2)));
}

function readPanelWidth(): number {
  try {
    const saved = Number(globalThis.localStorage?.getItem(PANEL_WIDTH_KEY));
    return Number.isFinite(saved) && saved > 0 ? saved : DEFAULT_PANEL_WIDTH;
  } catch {
    return DEFAULT_PANEL_WIDTH;
  }
}

function writePanelWidth(width: number) {
  try { globalThis.localStorage?.setItem(PANEL_WIDTH_KEY, String(width)); } catch { /* Storage may be unavailable. */ }
}

export function AssistantRoot({ locale, store = assistantStore, client, providersVersion, lockGuidedSession }: AssistantRootProps) {
  const { open, tier, connection, currentWorkspace, workspaceVerification, activeAnswer, draft, error, messages } = useAssistantStore(store);
  const [attempt, setAttempt] = useState(0);
  const [discovery, setDiscovery] = useState<{
    workspace: WorkspaceIdentity; readiness: AssistantModelsResponse['readiness']; status: 'online' | 'offline' | 'failed';
    providersVersion: number | undefined;
    /** Kept from before the panel was closed; a fresh discovery is replacing it in the background. */
    stale?: boolean;
  } | null>(null);
  const verifiedWorkspace = client && workspaceVerification === 'verified' ? currentWorkspace : null;
  const currentDiscovery = discovery?.workspace === verifiedWorkspace && discovery.providersVersion === providersVersion
    ? discovery : null;
  const verificationFailed = workspaceVerification === 'failed' || currentDiscovery?.status === 'failed';
  const canSend = !client || (currentDiscovery?.status === 'online' && connection !== null);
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
  const [panelWidth, setPanelWidth] = useState(readPanelWidth);

  // On wide screens the open panel docks to the right edge and the page gives it room.
  useEffect(() => {
    if (!outlet) return;
    outlet.setAttribute('data-open', open ? 'true' : 'false');
    outlet.ownerDocument.documentElement?.style?.setProperty?.('--assistant-dock-width', `${panelWidth}px`);
    return () => { outlet.removeAttribute('data-open'); };
  }, [open, outlet, panelWidth]);

  function startResize(event: ReactPointerEvent<HTMLDivElement>) {
    event.preventDefault();
    const view = event.currentTarget.ownerDocument.defaultView;
    if (!view) return;
    const move = (moveEvent: PointerEvent) => setPanelWidth(clampPanelWidth(view.innerWidth - moveEvent.clientX, view.innerWidth));
    const stop = () => {
      view.removeEventListener('pointermove', move);
      view.removeEventListener('pointerup', stop);
      setPanelWidth((width) => { writePanelWidth(width); return width; });
    };
    view.addEventListener('pointermove', move);
    view.addEventListener('pointerup', stop);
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
      const resolved = resolveAssistantConnection(config, options);
      if (snapshot.connection === previousConnection) store.setConnection(resolved);
      setDiscovery({ workspace: verifiedWorkspace, readiness: options.readiness,
        status: resolved ? 'online' : 'offline', providersVersion });
    });
    return () => { current = false; };
  }, [client, currentDiscovery, open, providersVersion, store, verifiedWorkspace]);

  useLayoutEffect(() => {
    const anchor = home.current;
    if (!anchor) return;
    const doc = anchor.ownerDocument;
    const host = doc.createElement('div');
    host.className = 'assistant-root';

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
    place();
    setOutlet(host);
    const observer = typeof MutationObserver === 'undefined' ? null : new MutationObserver((records) => {
      if (records.some(({ target }) => !host.contains(target))) place();
    });
    observer?.observe(doc.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] });
    return () => {
      observer?.disconnect();
      host.parentNode?.removeChild(host);
    };
  }, []);

  useEffect(() => {
    if (!outlet) return;
    const host = outlet;
    const doc = host.ownerDocument;
    const expanded = new Set<HTMLDetailsElement>();

    function trackDivider(event: Event) {
      const detail = event.target as HTMLDetailsElement;
      if (detail.tagName !== 'DETAILS' || !host.contains(detail)) return;
      if (detail.open) expanded.add(detail);
      else expanded.delete(detail);
    }

    function dismissDivider(): boolean {
      const details = Array.from(expanded).filter((detail) => host.contains(detail) && detail.open);
      const last = details.at(-1) ?? surface.current?.querySelector?.<HTMLDetailsElement>('details[open]');
      if (!last) return false;
      expanded.delete(last);
      last.open = false;
      last.querySelector('summary')?.focus();
      return true;
    }

    function dismissAssistant() {
      if (!dismissDivider()) store.setOpen(false);
    }

    function onCancel(event: Event) {
      const dialog = openDialog(doc);
      if (!store.getSnapshot().open || event.target !== dialog || isMemoryDrawer(dialog)) return;
      event.preventDefault();
      event.stopPropagation();
      dismissAssistant();
    }

    function onEscape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || !store.getSnapshot().open || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      const dialog = openDialog(doc);
      if (isMemoryDrawer(dialog)) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat) return;
      // A search input can consume Escape before the browser emits a dialog cancel.
      if (dialog?.requestClose) dialog.requestClose();
      else if (dialog) dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
      else dismissAssistant();
    }

    doc.addEventListener('toggle', trackDivider, true);
    doc.addEventListener('keydown', onEscape, true);
    doc.addEventListener('cancel', onCancel, true);
    return () => {
      doc.removeEventListener('toggle', trackDivider, true);
      doc.removeEventListener('keydown', onEscape, true);
      doc.removeEventListener('cancel', onCancel, true);
    };
  }, [outlet, store]);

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
          && (!dialog || dialog.contains(previous)) ? previous : launcher.current;
        target?.focus({ preventScroll: true });
      }
    });
    return () => { current = false; };
  }, [canSend, open, outlet, showOfflineGuide, workspaceVerification]);

  const label = open ? copy.close : copy.open;
  const shortcut = assistantShortcutLabel();
  const offlineGuide = showOfflineGuide ? <OfflineGuide locale={locale} readiness={currentDiscovery?.readiness ?? []} /> : undefined;
  const composerNotice = client && !canSend && !offline && !activeAnswer && (
    verificationFailed ? <div className="assistant-panel__verification">
      <p className="assistant-panel__error" role="alert">{copy.workspaceCheckFailed}</p>
      <Button variant="outline" size="sm" data-assistant-retry="true" onClick={() => {
        setAttempt((value) => value + 1);
      }}>{copy.retryWorkspaceCheck}</Button>
    </div> : <p className="assistant-panel__status assistant-panel__status--delayed" role="status">{copy.checkingWorkspace}</p>
  );

  return <>
    <div ref={home} />
    {outlet && createPortal(<>
      <Button ref={launcher} className="assistant-root__launcher" size="icon" variant="outline"
        data-assistant-launcher="true" data-term-skip="true" aria-label={label} aria-expanded={open}
        aria-controls={open ? surfaceId : undefined} aria-keyshortcuts={shortcut.replace('Ctrl', 'Control').replace('Cmd', 'Meta')}
        title={`${label} (${shortcut})`} onClick={store.toggle}>
        <span className="assistant-root__launcher-icon" aria-hidden="true">{open ? '×' : '…'}</span>
      </Button>
      {open && <div ref={surface} id={surfaceId} tabIndex={-1} className="assistant-root__surface" data-term-skip="true">
        <div className="assistant-root__resize" role="separator" aria-orientation="vertical" aria-label={copy.resizePanel}
          onPointerDown={startResize} />
        {showPanel ? <AssistantPanel locale={locale} store={store} lockGuidedSession={lockGuidedSession}
          canSend={canSend} verifiedWorkspace={verificationFailed ? null : verifiedWorkspace}
          composerNotice={composerNotice} offlineGuide={offlineGuide}
          onMemoryRequestConsumed={memoryRequested ? () => setMemoryRequested(false) : undefined} /> : offlineGuide}
      </div>}
    </>, outlet)}
  </>;
}
