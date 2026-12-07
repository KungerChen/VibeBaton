import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import App from '../../App';
import { BatonApiClient } from '../../api/client';
import { closeAllOverlays } from '../../lib/overlay';
import { TestDocument, TestElement, TestNode, collectElements } from '../../testSupport/reactDom';
import type { GuidedWorkbenchProps } from '../guided/GuidedWorkbench';
import { AssistantApiClient, assistantApi } from './api';
import { AssistantRoot, resolveAssistantConnection } from './AssistantRoot';
import { assistantStore, createAssistantStore } from './assistantStore';
import type { AssistantConfig, AssistantModelsResponse, ChatEvent } from './types';

vi.mock('../guided', async (importOriginal) => ({
  ...await importOriginal<typeof import('../guided')>(),
  GuidedWorkbench: ({ route }: GuidedWorkbenchProps) => route?.view === 'run' ? createElement('section', null,
    createElement('div', { className: 'bottom-dock', 'data-run': route.runId }),
    createElement('button', { 'data-id': 'live-task-T1' }, 'Inspect task'),
  ) : null,
}));
vi.mock('../lab/LabHost', () => ({ LabHost: () => null }));

class ElementWithQueries extends TestElement {
  constructor(tag: string, doc: TestDocument) {
    super(tag, doc);
    if (tag === 'input') {
      Object.defineProperty(this, 'type', {
        get: () => this.getAttribute('type'),
        set: (type: string) => this.setAttribute('type', type),
      });
    }
    if (tag === 'dialog' || tag === 'details') {
      Object.defineProperty(this, 'open', {
        get: () => this.hasAttribute('open'),
        set: (open: boolean) => open ? this.setAttribute('open', '') : this.removeAttribute('open'),
      });
    }
  }

  // React's Node test environment runs the input event polyfill.
  attachEvent() {}
  detachEvent() {}
  override focus() {
    const previous = this.ownerDocument.activeElement;
    if (previous === this) return;
    previous?.dispatchEvent(new Event('focusout', { bubbles: true }));
    super.focus();
    this.dispatchEvent(new Event('focusin', { bubbles: true }));
  }

  override removeChild(node: TestNode) {
    if (node instanceof TestElement && node.contains(this.ownerDocument.activeElement)) this.ownerDocument.body.focus();
    return super.removeChild(node);
  }

  requestClose() {
    if (this.open && this.dispatchEvent(new Event('cancel', { cancelable: true }))) this.close();
  }

  querySelector(selector: string) {
    const selectors = selector.split(',').map((part) => part.trim());
    return collectElements(this, (el) => el !== this && selectors.some((part) => {
      const withoutDisabled = part.replace(':not([disabled])', '');
      return el.closest(withoutDisabled) === el && (withoutDisabled === part || !el.disabled);
    }))[0] ?? null;
  }
}

class AssistantDocument extends TestDocument {
  override createElement(tag: string) { return new ElementWithQueries(tag, this); }
  querySelectorAll(selector: string) { return collectElements(this.body, (el) => el.closest(selector) === el); }
}

const CONFIG: AssistantConfig = {
  mode: 'default', cli: { provider: '', model: '', effort: null },
  api: { source: 'custom', base_url: '', model: '', effort: null, headers: {} },
  probes: {}, api_key_masked: '',
  advanced: { context_window_tokens: 128_000, compact_ratio: 0.8, tool_call_cap: 50, max_message_chars: 100_000, session_idle_hours: 24 },
};
const MODELS: AssistantModelsResponse = { source: 'custom', providers: [], models: [], allow_manual: true, clis: [], readiness: [] };
const READY_CLI: AssistantModelsResponse = {
  ...MODELS, clis: [{ name: 'codex_sub', tool: 'Codex', args: [], models: [{ id: 'gpt-6', label: 'GPT-6', efforts: [] }] }],
};

let root: Root | undefined;

function setup(hash = '#/blueprint', platform = 'Win32') {
  const document = new AssistantDocument();
  Object.assign(document.defaultView, { getSelection: () => ({ anchorNode: null, anchorOffset: 0, focusNode: null, focusOffset: 0 }) });
  const location = { hash, search: '' };
  const window = Object.assign(new TestNode(0, 'window'), {
    location, HTMLIFrameElement: class {}, matchMedia: () => ({ matches: true }), setInterval, clearInterval,
    history: { state: null, replaceState: (_state: unknown, _title: string, hash: string) => { location.hash = hash; } },
  });
  window.appendChild(document);
  const mutations = new Set<(records: { target: TestNode }[]) => void>();
  vi.stubGlobal('MutationObserver', class {
    constructor(private readonly callback: (records: { target: TestNode }[]) => void) {}
    observe() { mutations.add(this.callback); }
    disconnect() { mutations.delete(this.callback); }
  });
  vi.stubGlobal('window', window);
  vi.stubGlobal('document', document);
  vi.stubGlobal('navigator', { platform });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  document.body.appendChild(container);
  const app = root = createRoot(container as unknown as HTMLElement);
  const query = (selector: string) => container.querySelector(selector);
  function find(selector: string) {
    const element = query(selector);
    assert(element, `Missing ${selector}`);
    return element;
  }
  const launcher = () => find('[data-assistant-launcher]');
  const mutate = (target: TestNode, change: () => void) => act(async () => {
    change();
    for (const callback of mutations) callback([{ target }]);
  });
  async function press(key: string, modifiers: Partial<KeyboardEventInit> = {}) {
    const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key, ...modifiers });
    let cancel: Event | undefined;
    const recordCancel = (event: Event) => { cancel = event; };
    await act(async () => {
      document.addEventListener('cancel', recordCancel, true);
      try {
        (document.activeElement ?? document.body).dispatchEvent(event);
        // Model the default action of Escape for a native dialog.
        if (key === 'Escape' && !event.defaultPrevented) {
          (document.querySelectorAll('dialog[open]').at(-1) as ElementWithQueries | undefined)?.requestClose();
        }
      } finally {
        document.removeEventListener('cancel', recordCancel, true);
      }
    });
    return { event, cancel };
  }
  const click = (target: TestElement) => act(async () => {
    target.focus();
    target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
  const render = (node: Parameters<Root['render']>[0]) => act(async () => app.render(node));
  return { document, container, window, launcher, mutate, press, click, render, query, find };
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  assistantStore.setOpen(false);
  assistantStore.setConnection(null);
  assistantStore.setView({});
  closeAllOverlays();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('AssistantRoot integration', () => {
  test.each([200, 400, 502])('shows offline readiness when model discovery responds with %i', async (status) => {
    const { render, click, launcher, find, query } = setup();
    const models: AssistantModelsResponse = {
      ...MODELS,
      readiness: [
        { provider_id: 'claude_sub', kind: 'cli', provider_ready: false, credential_ready: false },
        { provider_id: 'codex_sub', kind: 'cli', provider_ready: true, credential_ready: false },
        { provider_id: 'workspace_http', kind: 'http', provider_ready: false, credential_ready: false },
        { provider_id: 'gemini_http', kind: 'http', provider_ready: true, credential_ready: false },
      ],
    };
    const client = new AssistantApiClient(async (input) => {
      if (input === '/api/assistant/config') return Response.json(CONFIG);
      expect(input).toBe('/api/assistant/models');
      return Response.json(status === 200 ? models : { ...models, error: 'Model listing failed' }, { status });
    });

    await render(createElement(AssistantRoot, { locale: 'en', store: createAssistantStore(), client }));
    await click(launcher());

    expect(find('[data-provider="claude_sub"]').textContent).toContain('Not installed');
    expect(find('[data-provider="codex_sub"]').textContent).toContain('Sign-in needed');
    expect(find('[data-provider="workspace_http"]').textContent).toContain('Check endpoint settings');
    expect(find('[data-provider="gemini_http"]').textContent).toContain('API key needed');
    expect(find('input[type="search"]')).toBeTruthy();
    expect(find('a[href="#/settings/assistant"]')).toBeTruthy();
    expect(query('textarea')).toBeNull();
  });

  test('moves the same launcher into a dialog opened later and cancels its first Escape', async () => {
    const { document, container, launcher, mutate, click, press, render } = setup();
    const store = createAssistantStore();
    await render(createElement(AssistantRoot, { locale: 'en', store }));
    const button = launcher();
    const dialog = document.createElement('dialog');
    container.appendChild(dialog);
    await mutate(dialog, () => dialog.showModal());
    expect(dialog.contains(button)).toBe(true);

    await click(button);
    const search = dialog.querySelector('input[type="search"]');
    assert(search, 'Offline guide search is inside the dialog');
    expect(document.activeElement).toBe(search);
    expect(button.getAttribute('aria-expanded')).toBe('true');
    expect((await press('Escape')).cancel?.defaultPrevented).toBe(true);
    expect(dialog.open).toBe(true);
    expect(document.activeElement).toBe(button);
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect((await press('Escape')).cancel?.defaultPrevented).toBe(false);
    expect(dialog.open).toBe(false);
    await mutate(dialog, () => {});
    expect(launcher()).toBe(button);
    expect(dialog.contains(button)).toBe(false);
  });

  test('closes expanded dividers in reverse order before closing the panel', async () => {
    const { document, container, render, press, click, find, query } = setup();
    let emit!: (event: ChatEvent) => void;
    const store = createAssistantStore({ startChat: (_, onEvent) => {
      emit = onEvent;
      return { finished: Promise.resolve(), stop: async () => null };
    } });
    const connection = resolveAssistantConnection(CONFIG, READY_CLI);
    assert(connection);
    store.setConnection(connection);
    const sent = store.send('Explain the run');
    for (const kind of ['cleared', 'compacted'] as const) {
      emit({ session_id: 's1', type: 'status', phase: 'context', divider: { kind, archived_messages: [], note: '' } });
    }
    await sent;
    await render(createElement(AssistantRoot, { locale: 'en', store }));
    await click(find('[data-assistant-launcher]'));
    const first = find('[data-context-divider="cleared"]') as ElementWithQueries;
    const second = find('[data-context-divider="compacted"]') as ElementWithQueries;
    for (const detail of [second, first]) {
      await click(detail.querySelector('summary')!);
      await act(async () => { detail.dispatchEvent(new Event('toggle')); });
    }
    expect(first.open && second.open).toBe(true);
    expect(collectElements(container, (el) => el.getAttribute('data-primary') === 'true')).toHaveLength(1);

    await press('Escape');
    expect(first.open).toBe(false);
    expect(second.open).toBe(true);
    expect(document.activeElement).toBe(first.querySelector('summary'));
    await press('Escape');
    expect(second.open).toBe(false);
    expect(query('[data-assistant-panel]')).not.toBeNull();
    await press('Escape');
    expect(query('[data-assistant-panel]')).toBeNull();
  });

  test.each([
    ['Win32', { ctrlKey: true }],
    ['MacIntel', { metaKey: true }],
  ])('toggles with the Studio shortcut in the workbench, Lab and Settings on %s', async (platform, modifiers) => {
    const { document, window, launcher, find, query, mutate, press, render } = setup('#/blueprint', platform);
    const api = BatonApiClient.prototype;
    vi.spyOn(api, 'init').mockResolvedValue('local');
    vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(api, 'getInbox').mockResolvedValue({ window: 20, items: [] });
    vi.spyOn(api, 'listRuns').mockResolvedValue([]);
    vi.spyOn(assistantApi, 'getConfig').mockResolvedValue(CONFIG);
    vi.spyOn(assistantApi, 'getModels').mockResolvedValue(READY_CLI);
    await render(createElement(App));

    for (const hash of ['#/blueprint', '#/lab', '#/run/r1/build', '#/run/r1/signoff']) {
      await act(async () => {
        window.location.hash = hash;
        window.dispatchEvent(new Event('hashchange'));
      });
      expect((await press('/', modifiers)).event.defaultPrevented).toBe(true);
      expect(find('[data-assistant-panel]')).toBeTruthy();
      expect(assistantStore.getSnapshot().view.route).toBe(hash);
      await press('/', { ...modifiers, repeat: true });
      expect(launcher().getAttribute('aria-expanded')).toBe('true');
      await press('/', modifiers);
      expect(launcher().getAttribute('aria-expanded')).toBe('false');
    }

    await act(async () => {
      window.location.hash = '#/run/r1/build';
      window.dispatchEvent(new Event('hashchange'));
    });
    const node = find('[data-id="live-task-T1"]');
    await mutate(node, () => { node.className = 'guided-relay__node--selected'; });
    expect(assistantStore.getSnapshot().view).toEqual({ route: '#/run/r1/build', run_id: 'r1', task_id: 'T1', locale: 'en' });
    await mutate(node, () => { node.className = ''; });
    expect(assistantStore.getSnapshot().view.task_id).toBeNull();

    await act(async () => {
      window.location.hash = '#/settings/preferences';
      window.dispatchEvent(new Event('hashchange'));
    });
    const settings = find('dialog[data-settings-centre]');
    await mutate(settings, () => {});
    const origin = find('[data-settings-nav="preferences"]');
    origin.focus();
    await press('/', modifiers);
    expect(settings.contains(launcher())).toBe(true);
    expect(document.activeElement).toBe(find('textarea'));
    expect((await press('Escape')).cancel?.defaultPrevented).toBe(true);
    expect(query('[data-assistant-panel]')).toBeNull();
    expect(settings.open).toBe(true);
    expect(document.activeElement).toBe(origin);
    await press('Escape');
    expect(query('dialog[data-settings-centre]')).toBeNull();
  });
});
