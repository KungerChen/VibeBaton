import './AssistantRoot.css';
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import { assistantModelsFromError, type AssistantApiClient } from './api';
import { AssistantPanel } from './AssistantPanel';
import { assistantStore, useAssistantStore, type AssistantConnection, type AssistantStore } from './assistantStore';
import { OfflineGuide } from './OfflineGuide';
import { assistantShortcutLabel } from './shortcut';
import { ASSISTANT_STRINGS } from './strings';
import type { AssistantConfig, AssistantModelsResponse } from './types';

type DiscoveryClient = Pick<AssistantApiClient, 'getConfig' | 'getModels'>;
type ModelOptions = Pick<AssistantModelsResponse, 'providers' | 'clis'>;

export interface AssistantRootProps {
  locale: Locale;
  store?: AssistantStore;
  client?: DiscoveryClient;
  providersVersion?: number;
}

function httpConnection(config: AssistantConfig, provider: string, baseUrl: string, model: string): AssistantConnection | null {
  const probe = config.probes[baseUrl]?.[model];
  if (!baseUrl || !model || !probe?.plain) return null;
  return {
    channel: 'api', provider, model,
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
    if (model) return { channel: 'cli', provider: provider.name, model, tierDecision: 'cli_page_only', dataDestination: provider.tool };
  }
  return null;
}

function openDialog(document: Document): HTMLDialogElement | null {
  const dialog = document.activeElement?.closest?.<HTMLDialogElement>('dialog[open]');
  if (dialog) return dialog;
  const dialogs = document.querySelectorAll?.<HTMLDialogElement>('dialog[open]');
  return dialogs?.[dialogs.length - 1] ?? null;
}

function focusAssistant(surface: HTMLElement | null) {
  (surface?.querySelector?.<HTMLElement>('textarea:not([disabled]), input[type="search"]') ?? surface)?.focus({ preventScroll: true });
}

export function AssistantRoot({ locale, store = assistantStore, client, providersVersion }: AssistantRootProps) {
  const { open, tier } = useAssistantStore(store);
  const [readiness, setReadiness] = useState<AssistantModelsResponse['readiness']>([]);
  const [outlet, setOutlet] = useState<HTMLDivElement | null>(null);
  const home = useRef<HTMLDivElement>(null);
  const launcher = useRef<HTMLButtonElement>(null);
  const surface = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const surfaceId = useId();
  const copy = ASSISTANT_STRINGS[locale];

  useEffect(() => {
    if (!client || !open) return;
    let current = true;
    const connection = store.getSnapshot().connection;
    void Promise.all([client.getConfig(), client.getModels().catch(assistantModelsFromError)]).then(([config, options]) => {
      if (!current) return;
      const snapshot = store.getSnapshot();
      if (!snapshot.activeAnswer && snapshot.connection === connection) {
        store.setConnection(resolveAssistantConnection(config, options));
      }
      setReadiness(options?.readiness ?? []);
    }, () => {});
    return () => { current = false; };
  }, [client, open, providersVersion, store]);

  useLayoutEffect(() => {
    const anchor = home.current;
    if (!anchor) return;
    const doc = anchor.ownerDocument;
    const host = doc.createElement('div');
    host.className = 'assistant-root';

    // Reparent the same portal container so a new dialog preserves the composer and transcript.
    const place = () => {
      const parent = openDialog(doc) ?? anchor;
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
      if (!store.getSnapshot().open || event.target !== openDialog(doc)) return;
      event.preventDefault();
      event.stopPropagation();
      dismissAssistant();
    }

    function onEscape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || !store.getSnapshot().open || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat) return;
      const dialog = openDialog(doc);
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
        if (!opener.current || doc.activeElement === doc.body) {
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
  }, [open, outlet, tier]);

  const label = open ? copy.close : copy.open;
  const shortcut = assistantShortcutLabel();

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
        {tier === 'offline' ? <OfflineGuide locale={locale} readiness={readiness} /> : <AssistantPanel locale={locale} store={store} />}
      </div>}
    </>, outlet)}
  </>;
}
