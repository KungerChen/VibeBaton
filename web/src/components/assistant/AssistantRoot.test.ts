import { act, createElement, useEffect, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import App from '../../App';
import { ApiError, BatonApiClient, type GuidedSessionSnapshot } from '../../api/client';
import { formatRoute } from '../../lib/hashRoute';
import { closeAllOverlays } from '../../lib/overlay';
import { dispatchProjectDefaultsChanged, dispatchWorkspaceChanged, subscribeWorkspaceChanged, WORKSPACE_CHANGED_EVENT } from '../../lib/workspaceEvents';
import { TestDocument, TestElement, TestNode, collectElements, propsOf } from '../../testSupport/reactDom';
import { GuidedWorkbench, type GuidedWorkbenchProps } from '../guided/GuidedWorkbench';
import { AssistantApiClient, assistantApi } from './api';
import { AssistantRoot, resolveAssistantConnection } from './AssistantRoot';
import { assistantStore, createAssistantStore } from './assistantStore';
import type { AssistantConfig, AssistantModelsResponse, CardAction, ChatEvent, ChatRequest, WorkspaceDetails, WorkspaceIdentity } from './types';

let loadedWorkspace: WorkspaceIdentity | undefined;

vi.mock('../guided', async (importOriginal) => ({
  ...await importOriginal<typeof import('../guided')>(),
  GuidedWorkbench: ({ route, onWorkspaceLoaded, onSelectedTaskChange }: GuidedWorkbenchProps) => {
    const [source, setSource] = useState(loadedWorkspace);
    useEffect(() => subscribeWorkspaceChanged(setSource), []);
    useEffect(() => { if (source) onWorkspaceLoaded?.(source); }, [source, onWorkspaceLoaded]);
    return route?.view === 'run' ? createElement('section', null,
      createElement('div', { className: 'bottom-dock', 'data-run': route.runId }),
      createElement('button', { 'data-id': 'live-task-T1', onClick: () => onSelectedTaskChange?.(route.runId, 'T1') }, 'Inspect task'),
      createElement('button', { 'data-id': 'mismatch-task', onClick: () => onSelectedTaskChange?.('other-run', 'T9') }, 'Mismatch task'),
      createElement('button', { 'data-id': 'clear-task', onClick: () => onSelectedTaskChange?.(route.runId, null) }, 'Clear task'),
    ) : null;
  },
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
      return el.closest(withoutDisabled) === el && (withoutDisabled === part || !el.hasAttribute('disabled'));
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

const FIRST_WORKSPACE: WorkspaceDetails = { workspace_key: 'alpha',
  path: '/projects/alpha', generation: 7, is_git_repo: true, has_rfc: true, branch: 'main', has_commits: true,
};
const NEXT_WORKSPACE = { ...FIRST_WORKSPACE, workspace_key: 'beta', path: '/projects/beta', generation: 8 };

function cardPreview(id: string, action: CardAction = 'set_budget_profile') {
  return {
    card_id: id, action, scope: 'project', rows: [], notes: [], status: 'pending', after_repo_read: false,
    relaxing: false, workspace_path: FIRST_WORKSPACE.path, workspace_generation: FIRST_WORKSPACE.generation,
  };
}

function cardReply(...previews: ReturnType<typeof cardPreview>[]): Response {
  return workspaceReply(FIRST_WORKSPACE, previews);
}

function workspaceReply(
  workspace: WorkspaceIdentity,
  previews: ReturnType<typeof cardPreview>[] = [],
  attachments: ReadonlyArray<readonly [string, object]> = [],
): Response {
  const events = [
    ...previews.map((preview) => ['card', preview] as const),
    ...attachments,
    ['done', { text: 'Here are your previews.', stopped: false, tier: 'cli_page_only', references: [],
      usage: null, reported_cost_usd: null, workspace: { path: workspace.path, generation: workspace.generation } }],
  ] as const;
  const stream = events.map(([type, payload]) =>
    `event: ${type}\ndata: ${JSON.stringify({ session_id: 'session-1', ...payload })}\n\n`).join('');
  return new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } });
}

function localAssistant(handle: typeof fetch) {
  const fetch = vi.fn<typeof globalThis.fetch>(async (input, init) => {
    if (input === '/api/assistant/config') return Response.json(CONFIG);
    if (input === '/api/assistant/models') return Response.json({ ...READY_CLI, workspace: store.getSnapshot().currentWorkspace });
    return handle(input, init);
  });
  const client = new AssistantApiClient(fetch);
  const store = createAssistantStore(client);
  return { client, store, fetch };
}

function firstButton(element: TestElement): TestElement | null {
  return collectElements(element, (el) => el.tagName === 'BUTTON')[0] ?? null;
}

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
  // Toolbar popups portal out of the container; only their marker stays inside it.
  function popup(name: string) {
    const element = document.querySelectorAll('.assistant-tools__popup[data-assistant-popup="' + name + '"]')[0];
    assert(element, `Missing ${name} popup`);
    return element;
  }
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
        if (key === 'Tab' && !event.defaultPrevented) {
          const controls = collectElements(document.body, (el) => !el.hasAttribute('disabled') && !el.closest('[inert]')
            && Number(el.getAttribute('tabindex')) >= 0
            && (['BUTTON', 'TEXTAREA', 'INPUT'].includes(el.tagName) || el.tagName === 'A' && el.hasAttribute('href')));
          const index = controls.findIndex((el) => el === document.activeElement);
          controls[index + (event.shiftKey ? -1 : 1)]?.focus();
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
  return { document, container, window, launcher, mutate, press, click, render, query, find, popup };
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  loadedWorkspace = undefined;
  assistantStore.setOpen(false);
  assistantStore.setConnection(null);
  assistantStore.setView({});
  closeAllOverlays();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('AssistantRoot integration', () => {
  test('shows a single loading indicator in the toolbar until the workspace and model are ready', async () => {
    const { render, launcher, click, find, query } = setup();
    const store = createAssistantStore({ startChat: vi.fn() });
    store.setDraft('保留这段草稿');
    let confirmWorkspace!: (workspace: WorkspaceIdentity) => void;
    let finishDiscovery!: (models: AssistantModelsResponse) => void;
    const client = {
      fetchWorkspaceInfo: () => new Promise<WorkspaceIdentity>((resolve) => { confirmWorkspace = resolve; }),
      getConfig: async () => CONFIG,
      getModels: () => new Promise<AssistantModelsResponse>((resolve) => { finishDiscovery = resolve; }),
    };
    await render(createElement(AssistantRoot, { locale: 'zh', store, client }));
    await click(launcher());
    const loading = find('[data-assistant-loading]');
    expect(loading.getAttribute('role')).toBe('status');
    expect(loading.textContent).toContain('正在检查工作区');
    expect(loading.closest('.assistant-panel__actions')).toBeTruthy();
    expect(query('[aria-haspopup="listbox"]')).toBeNull();
    expect(find('textarea').hasAttribute('disabled')).toBe(true);
    await act(async () => { confirmWorkspace(FIRST_WORKSPACE); });
    expect(find('[data-assistant-loading]')).toBe(loading);
    expect(loading.textContent).toContain('正在加载模型');
    await act(async () => { finishDiscovery({ ...READY_CLI, workspace: FIRST_WORKSPACE }); });
    expect(query('[data-assistant-loading]')).toBeNull();
    expect(find('[aria-haspopup="listbox"]').getAttribute('aria-label')).toContain('gpt-6');
    expect(find('textarea').hasAttribute('disabled')).toBe(false);
    expect(store.getSnapshot().draft).toBe('保留这段草稿');
  });

  test.each([200, 400, 502])('shows offline readiness when model discovery responds with %i', async (status) => {
    const { render, click, launcher, find, query } = setup();
    const models: AssistantModelsResponse = {
      ...MODELS,
      workspace: FIRST_WORKSPACE,
      readiness: [
        { provider_id: 'claude_sub', kind: 'cli', provider_ready: false, credential_ready: false },
        { provider_id: 'codex_sub', kind: 'cli', provider_ready: true, credential_ready: false },
        { provider_id: 'workspace_http', kind: 'http', provider_ready: false, credential_ready: false },
        { provider_id: 'gemini_http', kind: 'http', provider_ready: true, credential_ready: false },
      ],
    };
    const client = new AssistantApiClient(async (input) => {
      if (input === '/api/assistant/config') return Response.json(CONFIG);
      if (input === '/api/workspace/info?identity=key') return Response.json(FIRST_WORKSPACE);
      expect(input).toBe('/api/assistant/models');
      return Response.json(status === 200 ? models : { ...models, error: 'Model listing failed' }, { status });
    });

    await render(createElement(AssistantRoot, { locale: 'en', store: createAssistantStore(), client }));
    await click(launcher());

    expect(query('[data-assistant-loading]')).toBeNull();
    expect(find('[data-provider="claude_sub"]').textContent).toContain('Not installed');
    expect(find('[data-provider="codex_sub"]').textContent).toContain('Sign-in needed');
    expect(find('[data-provider="workspace_http"]').textContent).toContain('Check endpoint settings');
    expect(find('[data-provider="gemini_http"]').textContent).toContain('API key needed');
    expect(find('input[type="search"]')).toBeTruthy();
    expect(find('a[href="#/settings/assistant"]')).toBeTruthy();
    expect(query('textarea')).toBeNull();
  });

  test('reloads workspace info on open and after a workspace-changed confirmation conflict', async () => {
    const { render, launcher, click, find, query } = setup();
    let workspace = FIRST_WORKSPACE;
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(workspace);
      if (input === '/api/assistant/chat') return cardReply(cardPreview('budget'));
      expect(input).toBe('/api/assistant/cards/budget/confirm');
      return Response.json({ code: 'CARD_STALE', reason: 'workspace_changed' }, { status: 409 });
    });
    const reads = () => fetch.mock.calls.filter(([url]) => url === '/api/workspace/info?identity=key');
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    expect(reads()).toHaveLength(0);
    await click(launcher());
    expect(reads()).toEqual([['/api/workspace/info?identity=key', { method: 'GET' }]]);
    expect(find('[data-assistant-project]').textContent).toBe('alpha');
    await act(async () => { await store.send('Change the budget'); });

    workspace = NEXT_WORKSPACE;
    const confirm = firstButton(find('[data-card-status="pending"]'));
    assert(confirm);
    await click(confirm);
    expect(reads()).toHaveLength(2);
    expect(store.getSnapshot().currentWorkspace).toEqual({ path: workspace.path, generation: workspace.generation });
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(find('[data-assistant-from-project]').textContent).toBe('From project alpha');
    expect(firstButton(find('[data-card-status="stale"]'))).toBeNull();

    await click(launcher());
    expect(query('[data-assistant-panel]')).toBeNull();
    workspace = { ...FIRST_WORKSPACE, generation: 9 };
    await click(launcher());
    expect(reads()).toHaveLength(3);
    expect(find('[data-assistant-project]').textContent).toBe('alpha');
    expect(firstButton(find('[data-card-status="stale"]'))?.textContent).toBe('Refresh preview');
  });

  test.each(['retry', 'reopen'])('recovers the assistant and mounted workbench after a stale card read fails via %s', async (recovery) => {
    const { render, launcher, click, find, query, window } = setup();
    let workspace = FIRST_WORKSPACE;
    let workspaceUnavailable = false;
    const { client, store } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') {
        if (workspaceUnavailable) throw new TypeError('Workspace info unavailable');
        return Response.json(workspace);
      }
      if (input === '/api/assistant/chat') return cardReply(cardPreview('budget'));
      expect(input).toBe('/api/assistant/cards/budget/confirm');
      return Response.json({ code: 'CARD_STALE', reason: 'workspace_changed' }, { status: 409 });
    });
    const workbench = new BatonApiClient();
    vi.spyOn(workbench, 'getWorkspaceInfo').mockImplementation(async () => workspace);
    const getSession = vi.spyOn(workbench, 'getGuidedSession').mockImplementation(async (): Promise<GuidedSessionSnapshot> => ({
      workspace, workspace_path: workspace.path, schema_version: 1, active_stage: 'blueprint',
      brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false,
        guided_input: workspace === FIRST_WORKSPACE ? 'Saved draft A' : 'Saved draft B' },
      workflow: { mode: 'overnight', lineup: { roles: {}, model_overrides: {} }, preset: null,
        panel_enabled: false, launch_request_id: null },
      active_run_id: null, open_human_gate: null, open_drawer: null,
    }));
    const changed = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, changed);
    await render(createElement('div', null,
      createElement(GuidedWorkbench, { locale: 'en', client: workbench, apiMode: 'local', liveSnapshot: null,
        onFollowRun: vi.fn(), onWorkspaceLoaded: store.noteLoadedWorkspace }),
      createElement(AssistantRoot, { locale: 'en', store, client }),
    ));
    const workbenchDraft = () => propsOf(find('.guided-brainstorm__input')).value;
    expect(workbenchDraft()).toBe('Saved draft A');
    await click(launcher());
    await act(async () => { await store.send('Change the budget'); });

    workspace = NEXT_WORKSPACE;
    workspaceUnavailable = true;
    const confirm = firstButton(find('[data-card-status="pending"]'));
    assert(confirm);
    await click(confirm);

    expect(find('.assistant-panel__input').hasAttribute('disabled')).toBe(true);
    expect(find('button[data-assistant-retry]').textContent).toBe('Retry workspace check');
    expect(workbenchDraft()).toBe('Saved draft A');
    expect(changed).not.toHaveBeenCalled();

    workspaceUnavailable = false;
    if (recovery === 'retry') {
      await click(find('button[data-assistant-retry]'));
    } else {
      await click(launcher());
      await click(launcher());
    }

    expect(query('button[data-assistant-retry]')).toBeNull();
    expect(find('.assistant-panel__input').hasAttribute('disabled')).toBe(false);
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(workbenchDraft()).toBe('Saved draft B');
    expect(getSession).toHaveBeenCalledTimes(2);
    expect(changed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      detail: { path: NEXT_WORKSPACE.path, generation: NEXT_WORKSPACE.generation },
    }));
  });

  test('blocks both run entrances while reopening fails and restores them only in the verified source project', async () => {
    const { render, launcher, click, find, query } = setup();
    let workspace = FIRST_WORKSPACE;
    let pendingRead: Promise<WorkspaceIdentity> | null = null;
    const run = '#/run/run-alpha/signoff';
    const settings = '#/settings/providers';
    const { client, store } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(pendingRead ? await pendingRead : workspace);
      expect(input).toBe('/api/assistant/chat');
      return workspaceReply(workspace, [], [
        ['navigate', { route: run, label: 'Sign-Off' }],
        ['boundary', { code: 'BOUNDARY_FINAL_MERGE', title: 'Final sign-off required', reason: 'Main is protected.',
          alternative: 'Review in Sign-Off.', entry_route: run }],
        ['navigate', { route: settings, label: 'Providers' }],
        ['boundary', { code: 'BOUNDARY_CREDENTIALS', title: 'Credentials are protected', reason: 'Keys are private.',
          alternative: 'Manage them in settings.', entry_route: settings }],
      ]);
    });
    const runEntrance = 'a.assistant-navigate-link';
    const boundary = () => find('[data-boundary-code="BOUNDARY_FINAL_MERGE"]') as ElementWithQueries;
    const assertLinks = () => {
      const href = formatRoute({ view: 'run', runId: 'run-alpha', stage: 'signoff', workspaceKey: FIRST_WORKSPACE.workspace_key });
      expect(find(runEntrance).getAttribute('href')).toBe(href);
      expect(boundary().querySelector('a.assistant-boundary-card__entry')?.getAttribute('href')).toBe(href);
    };
    const assertBlocked = () => {
      expect(collectElements(find('[data-assistant-panel]'), (el) => el.tagName === 'A'
        && Boolean(el.getAttribute('href')?.startsWith(run)))).toHaveLength(0);
      expect(find('p[data-navigate-elsewhere]').textContent).toContain(FIRST_WORKSPACE.path);
      expect(boundary().querySelector('p[data-navigate-elsewhere]')?.textContent).toContain(FIRST_WORKSPACE.path);
      expect(query('a[href="#/settings/providers"]')).toBeTruthy();
      expect(query('a.assistant-boundary-card__entry[href="#/settings/providers"]')).toBeTruthy();
    };
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    await act(async () => { await store.send('Show sign-off and settings'); });
    assertLinks();

    await click(launcher());
    workspace = NEXT_WORKSPACE;
    let rejectRead!: (cause: Error) => void;
    pendingRead = new Promise((_resolve, reject) => { rejectRead = reject; });
    await click(launcher());
    expect(find('.assistant-panel__input').hasAttribute('disabled')).toBe(true);
    assertBlocked();
    await act(async () => { rejectRead(new TypeError('Workspace info unavailable')); });
    expect(find('button[data-assistant-retry]')).toBeTruthy();
    assertBlocked();

    pendingRead = null;
    await click(find('button[data-assistant-retry]'));
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    assertBlocked();

    await click(launcher());
    workspace = { ...FIRST_WORKSPACE, generation: 9 };
    await click(launcher());
    assertLinks();
  });

  test('requires a fresh workspace read after reopening and rediscovers models behind the last result', async () => {
    const { render, launcher, click, find, query } = setup();
    const fetchWorkspaceInfo = vi.fn().mockResolvedValueOnce(FIRST_WORKSPACE).mockResolvedValueOnce(FIRST_WORKSPACE)
      .mockRejectedValueOnce(new Error('Workspace info unavailable')).mockResolvedValue(NEXT_WORKSPACE);
    let finishAlphaDiscovery!: (models: AssistantModelsResponse) => void;
    let finishBetaDiscovery!: (models: AssistantModelsResponse) => void;
    const getModels = vi.fn().mockResolvedValueOnce({ ...READY_CLI, workspace: FIRST_WORKSPACE })
      .mockReturnValueOnce(new Promise((resolve) => { finishAlphaDiscovery = resolve; }))
      .mockReturnValueOnce(new Promise((resolve) => { finishBetaDiscovery = resolve; }))
      .mockResolvedValueOnce({ ...READY_CLI, workspace: NEXT_WORKSPACE });
    const client = { getConfig: async () => CONFIG, getModels, fetchWorkspaceInfo };
    await render(createElement(AssistantRoot, { locale: 'en', store: createAssistantStore(), client }));
    await click(launcher());
    expect(find('textarea').hasAttribute('disabled')).toBe(false);

    await click(launcher());
    await click(launcher());
    expect(query('[data-assistant-loading]')).toBeNull();
    // Same project: the composer works from the last discovery while the fresh one is still pending.
    expect(getModels).toHaveBeenCalledTimes(2);
    expect(find('textarea').hasAttribute('disabled')).toBe(false);
    expect(find('[data-assistant-destination]').textContent).toContain('Codex');
    await act(async () => { finishAlphaDiscovery({ ...READY_CLI, workspace: FIRST_WORKSPACE }); });
    expect(find('textarea').hasAttribute('disabled')).toBe(false);

    await click(launcher());
    await click(launcher());
    expect(find('textarea').hasAttribute('disabled')).toBe(true);
    expect(query('[data-assistant-destination]')).toBeNull();
    expect(find('[data-assistant-tier]').getAttribute('data-assistant-tier')).toBe('offline');
    expect(query('[data-assistant-loading]')).toBeNull();
    expect(getModels).toHaveBeenCalledTimes(2);
    await click(find('button[data-assistant-retry]'));
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(find('textarea').hasAttribute('disabled')).toBe(true);

    expect(find('[data-assistant-loading]').textContent).toContain('Loading models');
    await act(async () => { finishBetaDiscovery({ ...READY_CLI, workspace: FIRST_WORKSPACE }); });
    expect(find('textarea').hasAttribute('disabled')).toBe(true);
    expect(query('[data-assistant-destination]')).toBeNull();
    await click(find('button[data-assistant-retry]'));
    expect(find('textarea').hasAttribute('disabled')).toBe(false);
    expect(find('[data-assistant-destination]').textContent).toContain('Codex');
    expect(fetchWorkspaceInfo).toHaveBeenCalledTimes(6);
  });

  test('rediscovers before enabling the composer when the providers changed while the panel was closed', async () => {
    const { render, launcher, click, find } = setup();
    let finishChanged!: (models: AssistantModelsResponse) => void;
    const getModels = vi.fn().mockResolvedValueOnce({ ...READY_CLI, workspace: FIRST_WORKSPACE })
      .mockReturnValueOnce(new Promise((resolve) => { finishChanged = resolve; }));
    const client = { getConfig: async () => CONFIG, getModels, fetchWorkspaceInfo: async () => FIRST_WORKSPACE };
    const store = createAssistantStore();
    const root = (providersVersion: number) => createElement(AssistantRoot, { locale: 'en', store, client, providersVersion });
    await render(root(1));
    await click(launcher());
    expect(find('textarea').hasAttribute('disabled')).toBe(false);

    await click(launcher());
    await render(root(2));
    await click(launcher());
    expect(getModels).toHaveBeenCalledTimes(2);
    expect(find('textarea').hasAttribute('disabled')).toBe(true);
    await act(async () => { finishChanged({ ...READY_CLI, workspace: FIRST_WORKSPACE }); });
    expect(find('textarea').hasAttribute('disabled')).toBe(false);
  });

  test('blocks the composer when the background rediscovery finds no usable model', async () => {
    const { render, launcher, click, find, query } = setup();
    const getModels = vi.fn().mockResolvedValueOnce({ ...READY_CLI, workspace: FIRST_WORKSPACE })
      .mockResolvedValueOnce({ ...MODELS, workspace: FIRST_WORKSPACE });
    const client = { getConfig: async () => CONFIG, getModels, fetchWorkspaceInfo: async () => FIRST_WORKSPACE };
    await render(createElement(AssistantRoot, { locale: 'en', store: createAssistantStore(), client }));
    await click(launcher());
    expect(find('textarea').hasAttribute('disabled')).toBe(false);

    await click(launcher());
    await click(launcher());
    expect(getModels).toHaveBeenCalledTimes(2);
    expect(query('textarea:not([disabled])')).toBeNull();
    expect(query('[data-assistant-destination]')).toBeNull();
  });

  test('keeps the input after a stale send and waits for an explicit resend to the new destination', async () => {
    const { render, launcher, click, find, query, window } = setup();
    const switched = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);
    let workspace = FIRST_WORKSPACE;
    const requests: ChatRequest[] = [];
    const probe = { plain: true, sse_text: false, tools: false, stream_tools: false, checked_at: 'now' };
    const alphaUrl = 'https://alpha.example.test/v1';
    const betaUrl = 'https://beta.example.test/v1';
    const client = new AssistantApiClient(async (url, init) => {
      if (url === '/api/workspace/info?identity=key') return Response.json(workspace);
      if (url === '/api/assistant/config') return Response.json({
        ...CONFIG, mode: 'api', api: { ...CONFIG.api, source: 'shared', model: 'fixture-model' },
        probes: { [alphaUrl]: { 'fixture-model': probe }, [betaUrl]: { 'fixture-model': probe } },
      });
      if (url === '/api/assistant/models') return Response.json({ ...MODELS, workspace, providers: [{
        name: 'shared', base_url: workspace === FIRST_WORKSPACE ? alphaUrl : betaUrl, models: [],
      }] });
      expect(url).toBe('/api/assistant/chat');
      const request = JSON.parse(init?.body as string) as ChatRequest;
      requests.push(request);
      const expected = request.expected_workspace;
      return expected && (expected.path !== workspace.path || expected.generation !== workspace.generation)
        ? Response.json({ code: 'WORKSPACE_CHANGED', error: 'Workspace changed' }, { status: 409 })
        : workspaceReply(workspace);
    });
    const store = createAssistantStore(client);
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    expect(find('[data-assistant-destination]').textContent).toContain('alpha.example.test');
    const value = ' Show current status. ';
    await act(async () => { (propsOf(find('textarea')).onChange as (event: unknown) => void)({ currentTarget: { value } }); });

    workspace = NEXT_WORKSPACE;
    await click(find('[data-primary="true"]'));

    expect(requests).toEqual([{
      message: value.trim(), session_id: null, view: {}, expected_workspace: { path: FIRST_WORKSPACE.path, generation: 7 },
    }]);
    expect(query('[data-role="user"]')).toBeNull();
    expect(propsOf(find('textarea')).value).toBe(value);
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(find('[data-assistant-destination]').textContent).toContain('beta.example.test');
    expect(switched).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ detail: { path: NEXT_WORKSPACE.path, generation: 8 } }));
    expect(find('[data-primary="true"]').hasAttribute('disabled')).toBe(false);

    await click(find('[data-primary="true"]'));
    expect(requests).toHaveLength(2);
    expect(requests[1].expected_workspace).toEqual({ path: NEXT_WORKSPACE.path, generation: 8 });
    expect(find('[data-role="user"]').textContent).toBe(value.trim());
    expect(propsOf(find('textarea')).value).toBe('');
  });

  test.each(['/api/workspace/info?identity=key', '/api/assistant/models'])(
    'keeps offline tools and retries when %s cannot be reached', async (failedUrl) => {
      const { render, launcher, click, find, query } = setup();
      let workspace = FIRST_WORKSPACE;
      let unavailable = false;
      const client = new AssistantApiClient(async (url) => {
        if (unavailable && url === failedUrl) throw new TypeError('Network unavailable');
        if (url === '/api/workspace/info?identity=key') return Response.json(workspace);
        if (url === '/api/assistant/config') return Response.json(CONFIG);
        expect(url).toBe('/api/assistant/models');
        return Response.json({ ...(workspace === FIRST_WORKSPACE ? MODELS : READY_CLI), workspace, readiness: [
          { provider_id: workspace === FIRST_WORKSPACE ? 'alpha_http' : 'beta_http', kind: 'http', provider_ready: false, credential_ready: false },
        ] });
      });
      await render(createElement(AssistantRoot, { locale: 'en', store: createAssistantStore(client), client }));
      await click(launcher());
      expect(find('[data-provider="alpha_http"]')).toBeTruthy();
      await click(launcher());

      unavailable = true;
      workspace = NEXT_WORKSPACE;
      await click(launcher());
      expect(find('textarea').hasAttribute('disabled')).toBe(true);
      expect(query('[data-provider]')).toBeNull();
      expect(find('a[href="#/settings/assistant"]')).toBeTruthy();
      const search = find('input[type="search"]');
      await act(async () => { (propsOf(search).onChange as (event: unknown) => void)({ currentTarget: { value: 'milestone' } }); });
      expect(find('.offline-guide__definition').textContent).toContain('Milestone');

      unavailable = false;
      await click(find('button[data-assistant-retry]'));
      expect(find('textarea').hasAttribute('disabled')).toBe(false);
      expect(find('[data-assistant-project]').textContent).toBe('beta');
    },
  );

  test('labels active streamed evidence with its starting workspace until it finishes', async () => {
    const { render, launcher, click, find, query } = setup();
    let workspace = FIRST_WORKSPACE;
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const response = new Response(new ReadableStream<Uint8Array>({ start: (controller) => { stream = controller; } }),
      { headers: { 'Content-Type': 'text/event-stream' } });
    const { client, store } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(workspace);
      expect(input).toBe('/api/assistant/chat');
      return response;
    });
    function emit(type: string, payload: object) {
      stream.enqueue(new TextEncoder().encode(
        `event: ${type}\ndata: ${JSON.stringify({ session_id: 'streaming', ...payload })}\n\n`,
      ));
    }
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    let answer!: Promise<void>;
    await act(async () => {
      answer = store.send('Show the gate evidence');
      emit('status', { phase: 'starting', workspace: FIRST_WORKSPACE });
      emit('status', { phase: 'answering', tier: 'query_on_demand_stream', channel: 'api', provider: 'fixture', model: 'model' });
    });
    expect(query('[data-assistant-from-project]')).toBeNull();
    await act(async () => { workspace = NEXT_WORKSPACE; dispatchWorkspaceChanged(workspace); });
    await act(async () => { emit('delta', { text: 'Alpha gate passed.' }); });

    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(find('[data-active-answer]').textContent).toContain('Alpha gate passed.');
    const origin = find('[data-assistant-from-project]');
    expect(origin.closest('[data-active-answer]')).toBe(find('[data-active-answer]'));
    expect(origin.textContent).toBe('From project alpha');

    await act(async () => {
      emit('done', { text: 'Alpha gate passed.', stopped: false, tier: 'query_on_demand_stream',
        references: [], usage: null, reported_cost_usd: null, workspace: FIRST_WORKSPACE });
      stream.close();
      await answer;
    });
    expect(query('[data-active-answer]')).toBeNull();
    expect(find('[data-assistant-from-project]').textContent).toBe('From project alpha');
  });

  test('keeps old cards and exposes the offline tools in the destination workspace', async () => {
    const { render, launcher, click, find, query } = setup();
    let workspace = FIRST_WORKSPACE;
    const client = new AssistantApiClient(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(workspace);
      if (input === '/api/assistant/config') return Response.json(CONFIG);
      if (input === '/api/assistant/models') return Response.json(workspace === FIRST_WORKSPACE
        ? { ...READY_CLI, workspace }
        : { ...MODELS, workspace, readiness: [
          { provider_id: 'codex_sub', kind: 'cli', provider_ready: true, credential_ready: false },
        ] });
      expect(input).toBe('/api/assistant/chat');
      return cardReply(cardPreview('budget'));
    });
    const store = createAssistantStore(client);
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    await act(async () => { await store.send('Change the budget'); });
    await act(async () => { workspace = NEXT_WORKSPACE; dispatchWorkspaceChanged(workspace); });

    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(find('[data-assistant-from-project]').textContent).toBe('From project alpha');
    expect(find('[data-card-status="stale"]').textContent).toContain('Change budget profile');
    expect(Boolean(query('textarea'))).toBe(false);
    const search = find('input[type="search"]');
    await act(async () => {
      (propsOf(search).onChange as (event: { currentTarget: { value: string } }) => void)({
        currentTarget: { value: 'milestone' },
      });
    });
    expect(find('.offline-guide__definition').textContent).toContain('Milestone');
    expect(find('[data-provider="codex_sub"]').textContent).toContain('Sign-in needed');
    expect(find('a[href="#/settings/assistant"]').textContent).toBe('Set up the assistant');
  });

  test('dispatches the executed switch receipt and updates the header and old previews', async () => {
    const { render, launcher, click, find, window } = setup();
    const switched = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(FIRST_WORKSPACE);
      if (input === '/api/assistant/chat') return cardReply(cardPreview('budget'), cardPreview('switch', 'switch_workspace'));
      expect(input).toBe('/api/assistant/cards/switch/confirm');
      return Response.json({ status: 'executed', receipt: NEXT_WORKSPACE });
    });
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    await act(async () => { await store.send('Switch projects'); });
    expect(switched).not.toHaveBeenCalled();

    const confirm = find('[data-primary="true"]');
    expect(confirm.closest('[aria-label="Switch workspace"]')).toBeTruthy();
    await click(confirm);

    expect(fetch).toHaveBeenCalledWith('/api/assistant/cards/switch/confirm', { method: 'POST' });
    expect(switched).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ detail: {
      path: NEXT_WORKSPACE.path, generation: NEXT_WORKSPACE.generation,
    } }));
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(find('[data-card-status="executed"]').textContent).toContain(NEXT_WORKSPACE.path);
    expect(firstButton(find('[data-card-status="stale"]'))).toBeNull();
    expect(find('[data-primary="true"]').getAttribute('aria-label')).toBe('Send');
  });

  test('waits for queued Guided edits to save before posting a workspace confirmation', async () => {
    const { render, launcher, click, find } = setup();
    let finishSave!: () => void;
    const saved = new Promise<void>((resolve) => { finishSave = resolve; });
    const flushGuidedSession = vi.fn().mockRejectedValueOnce(new Error('Draft could not be saved')).mockReturnValueOnce(saved);
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(FIRST_WORKSPACE);
      if (input === '/api/assistant/chat') return cardReply(cardPreview('switch', 'switch_workspace'));
      expect(input).toBe('/api/assistant/cards/switch/confirm');
      return Response.json({ status: 'executed', receipt: NEXT_WORKSPACE });
    });
    const confirmations = () => fetch.mock.calls.filter(([url]) => url === '/api/assistant/cards/switch/confirm');
    const release = vi.fn();
    await render(createElement(AssistantRoot, { locale: 'en', store, client,
      lockGuidedSession: () => ({ flush: flushGuidedSession, release }) }));
    await click(launcher());
    await act(async () => { await store.send('Switch to beta'); });

    await click(find('[data-primary="true"]'));
    expect(confirmations()).toHaveLength(0);
    expect(find('[data-card-status="pending"]').textContent).toContain('The assistant could not finish this request.');
    expect(release).toHaveBeenCalledOnce();

    await click(find('[data-primary="true"]'));
    expect(confirmations()).toHaveLength(0);
    expect(find('[data-card-status="executing"]')).toBeTruthy();
    expect(release).toHaveBeenCalledOnce();
    await act(async () => finishSave());
    expect(confirmations()).toHaveLength(1);
    expect(find('[data-card-status="executed"]')).toBeTruthy();
    expect(release).toHaveBeenCalledTimes(2);
  });

  test('reconciles the current workspace when the source draft save discovers a switch', async () => {
    const { render, launcher, click, find, window } = setup();
    const switched = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);
    let workspace = FIRST_WORKSPACE;
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(workspace);
      expect(input).toBe('/api/assistant/chat');
      return cardReply(cardPreview('switch', 'switch_workspace'));
    });
    const flushGuidedSession = vi.fn().mockRejectedValue(new ApiError(409, 'Workspace changed', { code: 'WORKSPACE_CHANGED' }));
    await render(createElement(AssistantRoot, { locale: 'en', store, client,
      lockGuidedSession: () => ({ flush: flushGuidedSession, release() {} }) }));
    await click(launcher());
    await act(async () => { await store.send('Switch to beta'); });

    workspace = NEXT_WORKSPACE;
    await click(find('[data-primary="true"]'));

    expect(fetch.mock.calls.filter(([url]) => String(url).endsWith('/confirm'))).toHaveLength(0);
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(firstButton(find('[data-card-status="stale"]'))).toBeNull();
    expect(switched).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ detail: {
      path: workspace.path, generation: workspace.generation,
    } }));
  });

  test('updates old cards on a manual workspace switch without reopening the panel', async () => {
    const { render, launcher, click, find } = setup();
    const { client, store } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(FIRST_WORKSPACE);
      expect(input).toBe('/api/assistant/chat');
      return cardReply(cardPreview('budget'));
    });
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    await act(async () => { await store.send('Change the budget'); });

    await act(async () => { dispatchWorkspaceChanged(NEXT_WORKSPACE); });
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(firstButton(find('[data-card-status="stale"]'))).toBeNull();

    await act(async () => { dispatchWorkspaceChanged({ ...FIRST_WORKSPACE, generation: 9 }); });
    expect(find('[data-assistant-project]').textContent).toBe('alpha');
    expect(firstButton(find('[data-card-status="stale"]'))?.textContent).toBe('Refresh preview');
  });

  test('discovers the hostname again for the same HTTP provider and ignores older discoveries', async () => {
    const { render, launcher, click, find, query } = setup();
    const alpha = 'https://alpha.example/v1';
    const beta = 'https://beta.example/v1';
    const gamma = 'https://gamma.example/v1';
    const model = { id: 'fixture', label: 'Fixture', efforts: [] };
    const probe = { plain: true, sse_text: true, tools: true, stream_tools: true, timestamp: '', reason: '' };
    const config: AssistantConfig = { ...CONFIG, mode: 'api', api: { ...CONFIG.api, source: 'shared', model: model.id },
      probes: Object.fromEntries([alpha, beta, gamma].map((url) => [url, { [model.id]: probe }])) };
    const gammaWorkspace = { ...NEXT_WORKSPACE, path: '/projects/gamma', generation: 9 };
    const options = (url: string, workspace: WorkspaceIdentity) => ({
      ...MODELS, workspace, source: 'shared', providers: [{ name: 'shared', base_url: url, models: [model] }],
    });
    let finishBeta!: (models: AssistantModelsResponse) => void;
    const getModels = vi.fn().mockResolvedValueOnce(options(alpha, FIRST_WORKSPACE))
      .mockReturnValueOnce(new Promise((resolve) => { finishBeta = resolve; }))
      .mockResolvedValueOnce(options(gamma, gammaWorkspace));
    const client = { getModels, getConfig: async () => config, fetchWorkspaceInfo: async () => FIRST_WORKSPACE };
    await render(createElement(AssistantRoot, { locale: 'en', store: createAssistantStore(), client }));
    await click(launcher());
    expect(find('[data-assistant-destination]').textContent).toContain('alpha.example');

    await act(async () => { dispatchWorkspaceChanged(NEXT_WORKSPACE); });
    expect(Boolean(query('[data-assistant-destination]'))).toBe(false);
    expect(find('textarea').hasAttribute('disabled')).toBe(true);
    expect(getModels).toHaveBeenCalledTimes(2);
    await act(async () => { dispatchWorkspaceChanged(gammaWorkspace); });
    expect(find('[data-assistant-project]').textContent).toBe('gamma');
    expect(find('[data-assistant-destination]').textContent).toContain('gamma.example');
    expect(find('textarea').hasAttribute('disabled')).toBe(false);
    await act(async () => { finishBeta(options(beta, NEXT_WORKSPACE)); });
    expect(find('[data-assistant-destination]').textContent).toContain('gamma.example');
  });

  test('preserves new source edits when retrying a confirmation that never reached Studio', async () => {
    const { render, launcher, click, find } = setup();
    let workspace = FIRST_WORKSPACE;
    let queuedDraft = '';
    const drafts = new Map([[FIRST_WORKSPACE.path, 'Original draft'], [NEXT_WORKSPACE.path, 'Destination draft']]);
    const flushGuidedSession = vi.fn(async () => {
      if (queuedDraft) drafts.set(workspace.path, queuedDraft);
      queuedDraft = '';
    });
    let confirmations = 0;
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(workspace);
      if (input === '/api/assistant/chat') return cardReply(cardPreview('switch', 'switch_workspace'));
      expect(input).toBe('/api/assistant/cards/switch/confirm');
      if (++confirmations === 1) throw new TypeError('Request did not reach Studio');
      queuedDraft = ''; // Switching unmounts the source workbench and discards its in-memory queue.
      workspace = NEXT_WORKSPACE;
      return Response.json({ status: 'executed', receipt: workspace });
    });
    await render(createElement(AssistantRoot, { locale: 'en', store, client,
      lockGuidedSession: () => ({ flush: flushGuidedSession, release() {} }) }));
    await click(launcher());
    await act(async () => { await store.send('Switch to beta'); });
    await click(find('[data-primary="true"]'));
    expect(find('[data-assistant-project]').textContent).toBe('alpha');
    queuedDraft = 'Edited in alpha after the first confirmation';

    await click(find('[data-primary="true"]'));
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(fetch.mock.calls.filter(([url]) => String(url).endsWith('/confirm'))).toHaveLength(2);
    expect(flushGuidedSession).toHaveBeenCalledTimes(2);
    await act(async () => { dispatchWorkspaceChanged({ ...FIRST_WORKSPACE, generation: 9 }); });
    expect(find('[data-assistant-project]').textContent).toBe('alpha');
    expect(drafts.get(FIRST_WORKSPACE.path)).toBe('Edited in alpha after the first confirmation');
    expect(drafts.get(NEXT_WORKSPACE.path)).toBe('Destination draft');
  });

  test('recovers a lost switch receipt after Cancel even when workspace info is unavailable', async () => {
    const { render, launcher, click, find, window } = setup();
    let workspace = FIRST_WORKSPACE;
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') {
        if (workspace === NEXT_WORKSPACE) throw new TypeError('Workspace info unavailable');
        return Response.json(workspace);
      }
      if (input === '/api/assistant/chat') return cardReply(cardPreview('switch', 'switch_workspace'));
      if (input === '/api/assistant/cards/switch/dismiss') return Response.json({ status: 'executed' });
      expect(input).toBe('/api/assistant/cards/switch/confirm');
      if (workspace === FIRST_WORKSPACE) {
        workspace = NEXT_WORKSPACE;
        throw new TypeError('Receipt lost');
      }
      return Response.json({ status: 'executed', receipt: NEXT_WORKSPACE, replayed: true, workspace });
    });
    const switched = vi.fn();
    const flushGuidedSession = vi.fn(async () => {});
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);
    await render(createElement(AssistantRoot, { locale: 'en', store, client,
      lockGuidedSession: () => ({ flush: flushGuidedSession, release() {} }) }));
    await click(launcher());
    await act(async () => { await store.send('Switch to beta'); });
    await click(find('[data-primary="true"]'));
    expect(find('[data-assistant-project]').textContent).toBe('alpha');
    const cancel = collectElements(find('[data-card-status="pending"]'), (el) => el.tagName === 'BUTTON' && el.textContent === 'Cancel')[0];
    await click(cancel);

    expect(fetch.mock.calls.filter(([url]) => String(url).endsWith('/confirm'))).toHaveLength(2);
    expect(flushGuidedSession).toHaveBeenCalledTimes(1);
    expect(find('[data-card-status="executed"]').textContent).toContain(NEXT_WORKSPACE.path);
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(switched).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ detail: {
      path: NEXT_WORKSPACE.path, generation: NEXT_WORKSPACE.generation,
    } }));
  });

  test.each([false, true])('replays a lost workspace receipt (first workspace read fails: %s)', async (failWorkspaceRead) => {
    const { render, launcher, click, find, window } = setup();
    let workspace = FIRST_WORKSPACE;
    let workspaceReadFailed = false;
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') {
        if (workspace === NEXT_WORKSPACE && failWorkspaceRead && !workspaceReadFailed) {
          workspaceReadFailed = true;
          throw new TypeError('Workspace status unavailable');
        }
        return Response.json(workspace);
      }
      if (input === '/api/assistant/chat') return cardReply(cardPreview('switch', 'switch_workspace'));
      expect(input).toBe('/api/assistant/cards/switch/confirm');
      if (workspace === FIRST_WORKSPACE) {
        workspace = NEXT_WORKSPACE;
        throw new TypeError('Connection lost after switching');
      }
      return Response.json({ status: 'executed', receipt: NEXT_WORKSPACE, replayed: true });
    });
    const flushGuidedSession = vi.fn(async () => {});
    const switched = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);
    await render(createElement(AssistantRoot, { locale: 'en', store, client,
      lockGuidedSession: () => ({ flush: flushGuidedSession, release() {} }) }));
    await click(launcher());
    await act(async () => { await store.send('Switch to beta'); });
    await click(find('[data-primary="true"]'));
    expect(find('[data-assistant-project]').textContent).toBe(failWorkspaceRead ? 'alpha' : 'beta');
    await click(launcher());
    await click(launcher());
    expect(find('[data-assistant-project]').textContent).toBe('beta');

    const retry = firstButton(find('[data-card-status="pending"]'));
    assert(retry);
    await click(retry);
    expect(find('[data-card-status="executed"]').textContent).toContain(NEXT_WORKSPACE.path);
    expect(fetch.mock.calls.filter(([url]) => url === '/api/assistant/cards/switch/confirm')).toHaveLength(2);
    expect(flushGuidedSession).toHaveBeenCalledTimes(1);
    expect(switched).toHaveBeenCalledTimes(1);
  });

  test('shows a replayed switch receipt while the workbench follows the workspace selected later', async () => {
    const { render, launcher, click, find, window } = setup();
    const finalWorkspace = { ...NEXT_WORKSPACE, path: '/projects/gamma', generation: 9 };
    let workspace = FIRST_WORKSPACE;
    const { client, store } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(workspace);
      if (input === '/api/assistant/chat') return cardReply(cardPreview('switch', 'switch_workspace'));
      expect(input).toBe('/api/assistant/cards/switch/confirm');
      if (workspace === FIRST_WORKSPACE) {
        workspace = NEXT_WORKSPACE;
        throw new TypeError('Connection lost after switching');
      }
      return Response.json({ status: 'executed', receipt: NEXT_WORKSPACE, replayed: true });
    });
    const switched = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    await act(async () => { await store.send('Switch to beta'); });
    await click(find('[data-primary="true"]'));
    expect(find('[data-assistant-project]').textContent).toBe('beta');

    workspace = finalWorkspace;
    await click(find('[data-primary="true"]'));

    expect(find('[data-card-status="executed"]').textContent).toContain(NEXT_WORKSPACE.path);
    expect(find('[data-assistant-project]').textContent).toBe('gamma');
    expect(switched).toHaveBeenCalledTimes(2);
    expect(switched).toHaveBeenLastCalledWith(expect.objectContaining({ detail: {
      path: finalWorkspace.path, generation: finalWorkspace.generation,
    } }));
  });

  test('tabs between the composer and the pending and stale card controls in transcript order', async () => {
    const { render, launcher, click, find, press, document } = setup();
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=key') return Response.json(FIRST_WORKSPACE);
      if (input === '/api/assistant/chat') return cardReply(cardPreview('budget'), cardPreview('limits', 'set_project_limits'));
      expect(input).toBe('/api/assistant/cards/budget/confirm');
      return Response.json({ code: 'CARD_STALE', reason: 'state_changed' }, { status: 409 });
    });
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    await act(async () => { await store.send('Show budget and limit previews'); });
    const confirm = firstButton(find('[aria-label="Change budget profile"]'));
    assert(confirm);
    await click(confirm);
    expect(fetch.mock.calls.filter(([url]) => url === '/api/workspace/info?identity=key')).toHaveLength(1);
    const composer = find('textarea');
    await act(async () => { composer.focus(); });

    for (const label of ['Cancel', 'Confirm', 'Refresh preview']) {
      expect((await press('Tab', { shiftKey: true })).event.defaultPrevented).toBe(false);
      expect(document.activeElement?.textContent).toBe(label);
    }
    for (const label of ['Confirm', 'Cancel']) {
      await press('Tab');
      expect(document.activeElement?.textContent).toBe(label);
    }
    await press('Tab');
    expect(document.activeElement).toBe(composer);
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

  test('opens the current project drawer offline and closes it before the assistant on Escape', async () => {
    const { document, render, launcher, click, find, mutate, press } = setup();
    const client = new AssistantApiClient(async (path) => {
      if (path === '/api/workspace/info?identity=key') return Response.json(FIRST_WORKSPACE);
      if (path === '/api/assistant/config') return Response.json(CONFIG);
      if (path === '/api/assistant/models') return Response.json({ ...MODELS, workspace: FIRST_WORKSPACE });
      return new Response(null, { status: 404 });
    });
    const readMemory = vi.spyOn(assistantApi, 'fetchMemory').mockResolvedValue({
      items: [], used_chars: 0, limit_chars: 3000, skipped_count: 0, workspace: FIRST_WORKSPACE,
    });
    vi.spyOn(assistantApi, 'fetchLogs').mockResolvedValue([]);
    await render(createElement(AssistantRoot, { locale: 'en', store: createAssistantStore(client), client }));
    await click(launcher());
    const entry = find('button[aria-haspopup="dialog"]');
    await click(entry);
    await act(async () => { await vi.dynamicImportSettled(); });
    const [drawer] = document.querySelectorAll('dialog[open]');
    assert(drawer);
    await mutate(drawer, () => {});
    expect(drawer.textContent).toContain('Project alpha');
    expect(readMemory).toHaveBeenCalledExactlyOnceWith({ path: FIRST_WORKSPACE.path, generation: FIRST_WORKSPACE.generation });
    expect(drawer.contains(launcher())).toBe(false);
    await click(collectElements(drawer, (element) => element.getAttribute('role') === 'tab')[0]);
    await press('Escape');
    expect(document.querySelectorAll('dialog[open]')).toEqual([]);
    expect(launcher().getAttribute('aria-expanded')).toBe('true');
    expect(entry.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(entry);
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

  test('refreshes the loaded workbench when the first assistant open discovers another tab switched projects', async () => {
    const { window, render, launcher, click, find, query } = setup('#/run/run-alpha/build');
    loadedWorkspace = FIRST_WORKSPACE;
    const streams: Array<{ close: ReturnType<typeof vi.fn> }> = [];
    vi.stubGlobal('EventSource', class extends EventTarget {
      close = vi.fn();
      constructor() { super(); streams.push(this); }
    });
    const api = BatonApiClient.prototype;
    vi.spyOn(api, 'init').mockResolvedValue('local');
    vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(api, 'getInbox').mockResolvedValue({ window: 20, items: [] });
    vi.spyOn(api, 'getBriefing').mockRejectedValue(new Error('No briefing'));
    vi.spyOn(api, 'listRuns').mockResolvedValue([]);
    vi.spyOn(assistantApi, 'getConfig').mockResolvedValue(CONFIG);
    vi.spyOn(assistantApi, 'getModels').mockResolvedValue({ ...READY_CLI, workspace: NEXT_WORKSPACE });
    const fetchWorkspaceInfo = vi.spyOn(assistantApi, 'fetchWorkspaceInfo').mockResolvedValue(NEXT_WORKSPACE);
    const switched = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);

    await render(createElement(App));
    expect(query('[data-run="run-alpha"]')).toBeTruthy();
    expect(fetchWorkspaceInfo).not.toHaveBeenCalled();
    expect(streams).toHaveLength(1);
    await click(launcher());

    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(window.location.hash).toBe('#/blueprint');
    expect(query('[data-run="run-alpha"]')).toBeNull();
    expect(streams[0].close).toHaveBeenCalledOnce();
    expect(streams).toHaveLength(2);
    expect(switched).toHaveBeenCalledOnce();
  });

  test('resets the run route and reconnects the stream when Studio changes workspaces', async () => {
    const { window, render, query } = setup('#/run/run-alpha/build');
    loadedWorkspace = FIRST_WORKSPACE;
    const streams: Array<{ close: ReturnType<typeof vi.fn> }> = [];
    vi.stubGlobal('EventSource', class extends EventTarget {
      close = vi.fn();
      constructor() { super(); streams.push(this); }
    });
    const api = BatonApiClient.prototype;
    vi.spyOn(api, 'init').mockResolvedValue('local');
    vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(api, 'getInbox').mockResolvedValue({ window: 20, items: [] });
    vi.spyOn(api, 'getBriefing').mockRejectedValue(new Error('No briefing'));
    const listRuns = vi.spyOn(api, 'listRuns').mockResolvedValue([]);
    await render(createElement(App));
    expect(query('[data-run="run-alpha"]')).toBeTruthy();
    expect(streams).toHaveLength(1);

    await act(async () => { dispatchWorkspaceChanged(NEXT_WORKSPACE); });

    expect(window.location.hash).toBe('#/blueprint');
    expect(query('[data-run="run-alpha"]')).toBeNull();
    expect(assistantStore.getSnapshot().view.run_id).toBeNull();
    expect(streams[0].close).toHaveBeenCalledTimes(1);
    expect(streams).toHaveLength(2);
    expect(listRuns).toHaveBeenCalledTimes(2);
  });

  test.each([
    ['navigate', 'before'], ['boundary', 'before'], ['navigate', 'during'], ['boundary', 'during'],
  ] as const)('keeps an open answer for the %s link when a same-ID switch happens %s activation', async (entry, timing) => {
    const { render, launcher, click, find, query, window } = setup();
    Object.assign(window, { localStorage: { getItem: (key: string) => key === 'vibebaton.guided.typewriter' ? 'off' : null } });
    const runId = 'run-shared';
    const route = { view: 'run', runId, stage: 'signoff' } as const;
    const hash = formatRoute(route);
    const linkedHash = formatRoute({ ...route, workspaceKey: FIRST_WORKSPACE.workspace_key });
    let workspace = FIRST_WORKSPACE;
    loadedWorkspace = FIRST_WORKSPACE;
    assistantStore.setCurrentWorkspace(FIRST_WORKSPACE);
    assistantStore.newConversation();
    const runReads: Array<WorkspaceIdentity | null> = [];
    const streams: string[] = [];
    let switchOnRunRead = timing === 'during';
    let checks = 0;
    vi.stubGlobal('EventSource', class extends EventTarget {
      constructor(url: string) { super(); streams.push(url); }
      close() {}
    });
    vi.stubGlobal('fetch', async (input: string) => {
      const url = new URL(input, 'http://localhost');
      switch (url.pathname) {
        case '/api/health': return Response.json({ status: 'ok' });
        case '/api/runs': return Response.json({ runs: [] });
        case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
        case '/api/inbox': return Response.json({ window: 20, items: [] });
        case '/api/workspace/info': checks += 1; return Response.json(workspace);
        case '/api/assistant/config': return Response.json(CONFIG);
        case '/api/assistant/models': return Response.json({ ...READY_CLI, workspace });
        case '/api/assistant/chat': return workspaceReply(FIRST_WORKSPACE, [], [
          ['navigate', { route: hash, label: 'Sign-Off' }],
          ['boundary', { code: 'BOUNDARY_FINAL_MERGE', title: 'Final sign-off required',
            reason: 'Main is protected.', alternative: 'Review in Sign-Off.', entry_route: hash }],
        ]);
        case `/api/runs/${runId}`: {
          const expected = JSON.parse(url.searchParams.get('expected_workspace') ?? 'null') as WorkspaceIdentity | null;
          runReads.push(expected);
          if (switchOnRunRead) { switchOnRunRead = false; workspace = NEXT_WORKSPACE; }
          // Like the real HTTP fixture, both projects have this ID and an unbound read would return B.
          if (expected && (expected.path !== workspace.path || expected.generation !== workspace.generation)) {
            return Response.json({ code: 'WORKSPACE_CHANGED' }, { status: 409 });
          }
          return Response.json({ run: { id: runId, repo_path: workspace.path }, milestones: [], tasks: [], events: [], quotas: [] });
        }
        default: return Response.json({ error: 'Unavailable in fixture' }, { status: 404 });
      }
    });

    const anchorClass = entry === 'navigate' ? 'assistant-navigate-link' : 'assistant-boundary-card__entry';
    const openRun = async () => {
      const link = find(`a.${anchorClass}`);
      expect(link.getAttribute('href')).toBe(linkedHash);
      await click(link);
      // The test DOM lacks native anchor navigation. Follow the real href as a browser does.
      await act(async () => {
        window.location.hash = link.getAttribute('href')!;
        window.dispatchEvent(new Event('hashchange'));
      });
    };
    await render(createElement(App));
    await click(launcher());
    await act(async () => { await assistantStore.send('Show the sign-off view'); });
    expect(find(`[data-role="assistant"]`).textContent).toContain('Here are your previews.');
    const openingChecks = checks;
    if (timing === 'before') workspace = NEXT_WORKSPACE;
    expect(find('a.assistant-navigate-link')).toBeTruthy();
    expect(find('a.assistant-boundary-card__entry')).toBeTruthy();

    await openRun();
    expect(checks).toBeGreaterThan(openingChecks);
    expect(window.location.hash).toBe('#/blueprint');
    expect(query(`[data-run="${runId}"]`)).toBeNull();
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(find('[data-role="assistant"]').textContent).toContain('Here are your previews.');
    for (const className of ['assistant-navigate-link', 'assistant-boundary-card__entry']) {
      expect(find(`p.${className}[data-navigate-elsewhere]`).textContent).toContain(FIRST_WORKSPACE.path);
    }
    expect(runReads).toEqual(timing === 'before' ? [] : [{ path: FIRST_WORKSPACE.path, generation: 7 }]);

    workspace = { ...FIRST_WORKSPACE, generation: 9 };
    await act(async () => { dispatchWorkspaceChanged(workspace); });
    await openRun();
    expect(window.location.hash).toBe(linkedHash);
    expect(query(`[data-run="${runId}"]`)).toBeTruthy();
    const restored = { path: workspace.path, generation: workspace.generation };
    expect(runReads.at(-1)).toEqual(restored);
    const stream = new URL(streams.at(-1)!, 'http://localhost');
    expect(JSON.parse(stream.searchParams.get('expected_workspace')!)).toEqual(restored);
  });

  test.each(['before', 'after'] as const)('keeps the assistant and manual limit edits when saving %s the refresh', async (saveTiming) => {
    const { render, launcher, click, find } = setup('#/settings/workflow');
    loadedWorkspace = FIRST_WORKSPACE;
    const baseline = { max_invocations: 25, max_model_minutes: 0, max_reported_cost_usd: 5 };
    let limits = { ...baseline };
    let delayNextConfigRead: Promise<void> | undefined;
    const fetch = vi.fn<typeof globalThis.fetch>(async (path, init) => {
      switch (path) {
        case '/api/health': return Response.json({ status: 'ok' });
        case '/api/runs': return Response.json({ runs: [] });
        case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
        case '/api/inbox': return Response.json({ window: 20, items: [] });
        case '/api/config/roles': {
          const snapshot = limits;
          if (delayNextConfigRead) {
            const ready = delayNextConfigRead;
            delayNextConfigRead = undefined;
            await ready;
          }
          return Response.json({ roles: {}, providers: {}, budget_profile: 'balanced', limits: snapshot });
        }
        case '/api/workspace/info':
        case '/api/workspace/info?identity=key': return Response.json(FIRST_WORKSPACE);
        case '/api/assistant/config': return Response.json(CONFIG);
        case '/api/assistant/models': return Response.json({ ...READY_CLI, workspace: FIRST_WORKSPACE });
        case '/api/assistant/chat': return cardReply(cardPreview('assistant-limits', 'set_project_limits'));
        case '/api/assistant/cards/assistant-limits/confirm':
          limits = { ...limits, max_invocations: 12 };
          return Response.json({ status: 'executed', receipt: { limits } });
        case '/api/config/limits':
          limits = { ...limits, ...JSON.parse(String(init?.body)) };
          return Response.json({ limits });
        default: return Response.json({ error: 'Unavailable in fixture' }, { status: 404 });
      }
    });
    vi.stubGlobal('fetch', fetch);
    vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
    await act(async () => { assistantStore.newConversation(); });
    await render(createElement(App));
    // The settings pages load on demand.
    await act(async () => { await import('../settings/SettingsCentre'); });
    const calls = (path: string) => fetch.mock.calls.filter(([url]) => url === path);
    const field = (key: string) => find(`[data-limit-field="${key}"]`);
    const minutes = field('max_model_minutes');
    expect(propsOf(field('max_invocations')).value).toBe('25');
    await act(async () => {
      const onChange = propsOf(minutes).onChange as (event: unknown) => void;
      onChange({ currentTarget: { value: '44' } });
      const event: { currentTarget: { value: string } | null } = { currentTarget: { value: '45' } };
      onChange(event);
      // React clears currentTarget after the handler, before deferred state updates run.
      event.currentTarget = null;
    });
    const readsBefore = calls('/api/config/roles').length;
    await act(async () => { dispatchProjectDefaultsChanged({ ...FIRST_WORKSPACE, generation: FIRST_WORKSPACE.generation - 1 }); });
    expect(calls('/api/config/roles')).toHaveLength(readsBefore);
    await click(launcher());
    await act(async () => { await assistantStore.send('Lower the invocation ceiling'); });
    let deliverConfig: (() => void) | undefined;
    if (saveTiming === 'before') delayNextConfigRead = new Promise<void>((resolve) => { deliverConfig = resolve; });
    // The unsaved limit keeps the settings save bar up, which has a primary of its own.
    await click(firstButton(find('[data-card-status="pending"]'))!);

    expect(find('[data-card-status="executed"]')).toBeTruthy();
    expect(calls('/api/config/roles')).toHaveLength(readsBefore + 1);
    expect(field('max_model_minutes')).toBe(minutes);
    expect(propsOf(minutes).value).toBe('45');
    expect(propsOf(field('max_invocations')).value).toBe(saveTiming === 'before' ? '25' : '12');
    await act(async () => {
      (propsOf(find('form[data-run-limits]')).onSubmit as (event: unknown) => void)({ preventDefault() {} });
    });
    expect(calls('/api/config/limits')).toEqual([['/api/config/limits', expect.objectContaining({
      method: 'PATCH', body: JSON.stringify({ max_model_minutes: 45 }),
    })]]);
    await act(async () => { deliverConfig?.(); });
    expect(limits).toEqual({ ...baseline, max_invocations: 12, max_model_minutes: 45 });
    expect(propsOf(field('max_invocations')).value).toBe('12');
    expect(propsOf(minutes).value).toBe('45');
  });

  test.each([
    ['Win32', { ctrlKey: true }],
    ['MacIntel', { metaKey: true }],
  ])('toggles with the Studio shortcut in the workbench, Lab and Settings on %s', async (platform, modifiers) => {
    const { document, window, launcher, find, query, mutate, click, press, render } = setup('#/blueprint', platform);
    const api = BatonApiClient.prototype;
    vi.spyOn(api, 'init').mockResolvedValue('local');
    vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(api, 'getInbox').mockResolvedValue({ window: 20, items: [] });
    vi.spyOn(api, 'listRuns').mockResolvedValue([]);
    vi.spyOn(assistantApi, 'getConfig').mockResolvedValue(CONFIG);
    vi.spyOn(assistantApi, 'getModels').mockResolvedValue({ ...READY_CLI, workspace: FIRST_WORKSPACE });
    vi.spyOn(assistantApi, 'fetchWorkspaceInfo').mockResolvedValue(FIRST_WORKSPACE);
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
    await click(find('[data-id="live-task-T1"]'));
    expect(assistantStore.getSnapshot().view).toEqual({ route: '#/run/r1/build', run_id: 'r1', task_id: 'T1', locale: 'en' });
    // Visiting Lab and returning to the same run must keep the selected task while GuidedWorkbench stays mounted.
    await act(async () => {
      window.location.hash = '#/lab';
      window.dispatchEvent(new Event('hashchange'));
    });
    expect(assistantStore.getSnapshot().view.task_id).toBeNull();
    await act(async () => {
      window.location.hash = '#/run/r1/build';
      window.dispatchEvent(new Event('hashchange'));
    });
    expect(assistantStore.getSnapshot().view.task_id).toBe('T1');
    // A task update tagged with another run must not leak onto the current route's run_id.
    await click(find('[data-id="mismatch-task"]'));
    expect(assistantStore.getSnapshot().view.task_id).toBeNull();
    await click(find('[data-id="live-task-T1"]'));
    await click(find('[data-id="clear-task"]'));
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

  test('reparents an open assistant into and out of Settings synchronously without MutationObserver', async () => {
    const { render, click, launcher, find, query } = setup('#/blueprint');
    const api = BatonApiClient.prototype;
    vi.spyOn(api, 'init').mockResolvedValue('local');
    vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(api, 'getInbox').mockResolvedValue({ window: 20, items: [] });
    vi.spyOn(api, 'listRuns').mockResolvedValue([]);
    vi.spyOn(assistantApi, 'getConfig').mockResolvedValue(CONFIG);
    vi.spyOn(assistantApi, 'getModels').mockResolvedValue({ ...READY_CLI, workspace: FIRST_WORKSPACE });
    vi.spyOn(assistantApi, 'fetchWorkspaceInfo').mockResolvedValue(FIRST_WORKSPACE);
    await render(createElement(App));
    await click(launcher());
    expect(find('[data-assistant-panel]')).toBeTruthy();
    await act(async () => {
      find('.assistant-root__surface').dispatchEvent(new Event('animationend', { bubbles: true }));
    });
    expect(find('.assistant-root__surface').getAttribute('data-entering')).toBeNull();

    // Open Settings without triggering MutationObserver: host moves into the modal synchronously.
    await act(async () => {
      window.location.hash = '#/settings/preferences';
      window.dispatchEvent(new Event('hashchange'));
    });
    const settings = find('dialog[data-settings-centre]');
    expect(settings.contains(launcher())).toBe(true);
    expect(launcher().isConnected).toBe(true);
    expect(find('.assistant-root__surface').getAttribute('data-entering')).toBeNull();

    // Close Settings without triggering MutationObserver: host returns before dialog detaches.
    await act(async () => {
      window.location.hash = '#/blueprint';
      window.dispatchEvent(new Event('hashchange'));
    });
    expect(query('dialog[data-settings-centre]')).toBeNull();
    expect(launcher().isConnected).toBe(true);
    expect(find('[data-assistant-panel]')).toBeTruthy();
  });
});

describe('docked panel width', () => {
  test('menus use the probed destination, save choices and consume Escape before the panel', async () => {
    const { render, click, launcher, find, query, press, document, popup } = setup();
    const base = 'https://api.example.test';
    const probe = { plain: true, stream_tools: false, tools: false, sse_text: true, timestamp: '', reason: '' };
    const config: AssistantConfig = { ...CONFIG, mode: 'cli', cli: { provider: 'codex_sub', model: 'gpt-6', effort: null },
      probes: { [base]: { verified: probe } } };
    const models = { ...READY_CLI, workspace: FIRST_WORKSPACE, providers: [{
      name: 'fixture', base_url: base, models: [
        { id: 'verified', label: 'Verified', efforts: ['low', 'high'], context_window: 256_000 },
        { id: 'unverified', label: 'Unverified', efforts: [] },
      ],
    }] };
    let saved = config;
    const client = {
      fetchWorkspaceInfo: async () => FIRST_WORKSPACE, getConfig: async () => saved, getModels: async () => models,
      updateConfig: vi.fn(async (patch: Partial<AssistantConfig>) => {
        saved = { ...saved, ...patch, api: { ...saved.api, ...patch.api } };
        return saved;
      }),
    };
    const store = createAssistantStore({ startChat: vi.fn() });
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    const trigger = find('[aria-haspopup="listbox"]');
    await click(trigger);
    const listbox = () => {
      const el = document.body.querySelectorAll('[role="listbox"]')[0];
      assert(el, 'Missing [role="listbox"]');
      return el;
    };
    const menu = listbox();
    expect(menu.textContent).not.toContain('unverified');
    const groups = collectElements(menu, (el) => (el.getAttribute('class') ?? '').split(/\s+/).includes('model-picker__group'));
    expect(groups.map((group) => [...group.childNodes].map((part) => part.textContent)))
      .toContainEqual(['OpenAI Codex', 'Codex']);
    expect(menu.textContent).toContain('api.example.test');
    const unchecked = () => collectElements(listbox(), (el) => el.getAttribute('role') === 'option'
      && el.getAttribute('aria-selected') === 'false')[0];
    expect(menu.textContent).toContain('256K');
    expect(menu.textContent).toContain('0%');
    await press('Escape');
    expect(document.body.querySelectorAll('[role="listbox"]')).toHaveLength(0);
    expect(document.activeElement).toBe(trigger);
    expect(store.getSnapshot().open).toBe(true);
    await click(trigger);
    await click(unchecked());
    expect(client.updateConfig).toHaveBeenCalledWith({ mode: 'api', api: { source: 'fixture', model: 'verified', effort: null } });
    expect(store.getSnapshot().connection).toMatchObject({ provider: 'fixture', model: 'verified', window_tokens: 256_000 });
    await click(find('[data-assistant-control="effort"]'));
    const rows = collectElements(popup('effort'), (el) => el.getAttribute('role') === 'menuitemradio');
    expect(rows).toHaveLength(3);
    await click(rows[2]);
    expect(store.getSnapshot().connection?.effort).toBe('high');
    await press('.', { code: 'Period', shiftKey: true, ctrlKey: true });
    expect(store.getSnapshot().connection?.effort).toBeNull();
    for (const name of ['quota', 'context']) {
      const button = find('[data-assistant-control="' + name + '"]');
      await click(button);
      expect(find('[data-assistant-popup]').getAttribute('data-assistant-popup')).toBe(name);
      await press('Escape');
      expect(document.activeElement).toBe(button);
      expect(store.getSnapshot().open).toBe(true);
    }
    await press('Escape');
    expect(store.getSnapshot().open).toBe(false);
  });

  test('the model picker portals as a marked dialog, keeps inside focus, selects, and closes before the panel on outside click and Escape', async () => {
    const { render, click, launcher, find, query, press, document } = setup();
    const base = 'https://api.example.test';
    const probe = { plain: true, stream_tools: false, tools: false, sse_text: true, timestamp: '', reason: '' };
    const config: AssistantConfig = { ...CONFIG, mode: 'cli', cli: { provider: 'codex_sub', model: 'gpt-6', effort: null },
      probes: { [base]: { verified: probe } } };
    const models: AssistantModelsResponse = { ...READY_CLI, workspace: FIRST_WORKSPACE, providers: [{
      name: 'fixture', base_url: base, models: [
        { id: 'verified', label: 'Verified', efforts: ['low', 'high'], context_window: 256_000 },
        { id: 'unverified', label: 'Unverified', efforts: [] },
      ],
    }] };
    let saved = config;
    const updateConfig = vi.fn(async (patch: Partial<AssistantConfig>) => {
      saved = { ...saved, ...patch, api: { ...saved.api, ...patch.api } };
      return saved;
    });
    const client = {
      fetchWorkspaceInfo: async () => FIRST_WORKSPACE, getConfig: async () => saved, getModels: async () => models,
      updateConfig,
    };
    const store = createAssistantStore({ startChat: vi.fn() });
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    await click(launcher());
    const trigger = find('[aria-haspopup="listbox"]');
    const modelPopup = () => document.querySelectorAll('.model-picker__popover[data-assistant-popup="model"]')[0];
    const search = () => {
      const current = modelPopup();
      return current ? collectElements(current, (el) => el.getAttribute('role') === 'combobox')[0] : undefined;
    };
    const options = () => collectElements(modelPopup(), (el) => el.getAttribute('role') === 'option');

    await click(trigger);
    const popup = modelPopup();
    assert(popup, 'Missing model picker popup');
    expect(popup.getAttribute('role')).toBe('dialog');
    expect(popup.getAttribute('data-assistant-popup')).toBe('model');
    expect(popup.className).toContain('ui-popover');
    expect(popup.className).toContain('model-picker__popover');
    expect(document.body.contains(popup)).toBe(true);
    const panel = find('[data-assistant-panel]');
    expect(panel.contains(popup)).toBe(false);
    expect(find('.assistant-root').contains(popup)).toBe(false);
    const listbox = collectElements(popup, (el) => el.getAttribute('role') === 'listbox')[0];
    assert(listbox, 'Missing model picker listbox');
    expect(search()?.closest('[data-assistant-popup]')).toBe(popup);
    expect(listbox.closest('[data-assistant-popup]')).toBe(popup);
    expect(document.activeElement).toBe(search());

    const option = options().find((el) => el.textContent.includes('Verified'));
    assert(option, 'Missing verified model option');
    expect(option.closest('[data-assistant-popup]')).toBe(popup);
    await click(option);
    await act(async () => { await Promise.resolve(); });
    expect(updateConfig).toHaveBeenCalledWith({ mode: 'api', api: { source: 'fixture', model: 'verified', effort: null } });
    expect(store.getSnapshot().connection).toMatchObject({ provider: 'fixture', model: 'verified', window_tokens: 256_000 });
    expect(modelPopup()).toBeUndefined();
    expect(document.activeElement).toBe(trigger);
    expect(store.getSnapshot().open).toBe(true);
    expect(query('[data-assistant-panel]')).not.toBeNull();

    await click(trigger);
    expect(modelPopup()).toBeTruthy();
    await act(async () => {
      find('.assistant-root').dispatchEvent(new Event('pointerdown', { bubbles: true }));
      await Promise.resolve();
    });
    expect(modelPopup()).toBeUndefined();
    expect(document.activeElement).toBe(trigger);
    expect(store.getSnapshot().open).toBe(true);
    expect(query('[data-assistant-panel]')).not.toBeNull();

    await click(trigger);
    expect(modelPopup()).toBeTruthy();
    expect(document.activeElement).toBe(search());
    await press('Escape');
    expect(modelPopup()).toBeUndefined();
    expect(document.querySelectorAll('[data-assistant-popup]')).toHaveLength(0);
    expect(document.activeElement).toBe(trigger);
    expect(store.getSnapshot().open).toBe(true);
    expect(query('[data-assistant-panel]')).not.toBeNull();
    await press('Escape');
    expect(store.getSnapshot().open).toBe(false);
    expect(query('[data-assistant-panel]')).toBeNull();
    expect(document.activeElement).toBe(launcher());
  });

  test.each([
    { model: 'deepseek-v4.1-flash', efforts: ['low', 'high', 'max'], chosen: 'max', locale: 'zh' as const },
    { model: 'deepseek-v4.1-flash', efforts: ['low', 'high', 'max'], chosen: 'max', locale: 'en' as const },
    { model: 'extended', efforts: ['none', 'minimal', 'medium', 'xhigh', 'ultra'], chosen: 'xhigh', locale: 'zh' as const },
  ])('uses every advertised effort for $model in the $locale menu and shortcut', async ({ model, efforts, chosen, locale }) => {
    const { render, click, launcher, find, press, popup } = setup();
    const base = 'https://api.example.test';
    const probe = { plain: true, stream_tools: false, tools: false, sse_text: true, timestamp: '', reason: '' };
    const source = 'opencode_http';
    const config: AssistantConfig = { ...CONFIG, mode: 'api', api: { ...CONFIG.api, source, model },
      probes: { [base]: { [model]: probe } } };
    const models = { ...MODELS, workspace: FIRST_WORKSPACE, providers: [{ name: source, base_url: base,
      models: [{ id: model, label: model, efforts: [...efforts, chosen] }] }] };
    const client = {
      fetchWorkspaceInfo: async () => FIRST_WORKSPACE, getConfig: async () => config, getModels: async () => models,
      updateConfig: vi.fn(async (patch: Partial<AssistantConfig>) => ({ ...config, api: { ...config.api, ...patch.api } })),
    };
    const store = createAssistantStore({ startChat: vi.fn() });
    await render(createElement(AssistantRoot, { locale, store, client }));
    await click(launcher());
    await click(find('[data-assistant-control="effort"]'));
    const rows = collectElements(popup('effort'), (el) => el.getAttribute('role') === 'menuitemradio');
    expect(rows).toHaveLength(efforts.length + 1);
    const index = efforts.indexOf(chosen);
    if (chosen === 'max') {
      const row = rows[index + 1];
      expect(row.textContent).toContain('Max');
      expect(row.childNodes.at(-1)?.textContent).toBe(locale === 'zh' ? '适合复杂推理' : 'For complex reasoning');
    }
    await click(rows[index + 1]);
    expect(client.updateConfig).toHaveBeenLastCalledWith({ mode: 'api', api: { source, model, effort: chosen } });
    expect(store.getSnapshot().connection?.effort).toBe(chosen);
    await press('.', { code: 'Period', shiftKey: true, ctrlKey: true });
    expect(store.getSnapshot().connection?.effort).toBe(efforts[index + 1] ?? null);
  });

  test('keyboard resize steps by 16px, pointer capture ends on blur, double click restores 480', async () => {
    const { render, click, launcher, find, press, document } = setup();
    const store = createAssistantStore();
    store.setConnection(resolveAssistantConnection(CONFIG, READY_CLI));
    await render(createElement(AssistantRoot, { store, locale: 'en' }));
    await click(launcher());
    const view = new EventTarget();
    Object.assign(document.defaultView, { addEventListener: view.addEventListener.bind(view),
      removeEventListener: view.removeEventListener.bind(view), innerWidth: 1440 });
    const handle = find('[role="separator"]');
    await click(handle);
    expect(handle.getAttribute('tabindex')).toBe('0');
    await press('ArrowRight');
    expect(handle.getAttribute('aria-valuenow')).toBe('464');
    const releasePointerCapture = vi.fn();
    Object.assign(handle, { setPointerCapture: vi.fn(), releasePointerCapture, hasPointerCapture: () => true });
    const drag = (type: string, x: number) => act(async () => {
      handle.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }),
        { pointerId: 17, button: 0, clientX: x }));
    });
    await drag('pointerdown', 500);
    await drag('pointermove', 700);
    expect(handle.getAttribute('aria-valuenow')).toBe('320');
    await act(async () => { view.dispatchEvent(new Event('blur')); });
    expect(releasePointerCapture).toHaveBeenCalledWith(17);
    await drag('pointermove', 420);
    expect(handle.getAttribute('aria-valuenow')).toBe('320');
    await act(async () => { handle.dispatchEvent(new Event('dblclick', { bubbles: true })); });
    expect(handle.getAttribute('aria-valuenow')).toBe('480');
  });

  test('the title bar and the grip move the panel, which stays in the window and remembers its place', async () => {
    const { render, click, launcher, find, press, document } = setup();
    const saved = new Map<string, string>();
    vi.stubGlobal('localStorage', { getItem: (key: string) => saved.get(key) ?? null,
      setItem: (key: string, value: string) => { saved.set(key, value); }, removeItem: (key: string) => { saved.delete(key); } });
    const store = createAssistantStore();
    store.setConnection(resolveAssistantConnection(CONFIG, READY_CLI));
    await render(createElement(AssistantRoot, { store, locale: 'en' }));
    await click(launcher());
    const surface = find('.assistant-root__surface');
    let box = { left: 944, top: 164, right: 1424, bottom: 864, width: 480, height: 700 };
    const holdPanel = vi.fn();
    Object.assign(surface, { setPointerCapture: holdPanel, getBoundingClientRect: () => box });
    Object.assign(surface.parentNode as object, { getBoundingClientRect: () => ({ left: 0, top: 0, right: 1440, bottom: 900, width: 1440, height: 900 }) });
    const drag = (target: { dispatchEvent(event: Event): boolean }, type: string, clientX: number, clientY: number) => act(async () => {
      target.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), { pointerId: 3, button: 0, clientX, clientY }));
    });
    const place = () => saved.get('vibebaton.assistant.position');
    const header = find('.assistant-panel__header');
    Object.assign(header, { setPointerCapture: vi.fn() });
    await drag(header, 'pointerdown', 1000, 180);
    await drag(header, 'pointermove', 1001, 181);
    await drag(header, 'pointerup', 1001, 181);
    expect(place()).toBeUndefined();
    await drag(header, 'pointerdown', 1000, 180);
    await drag(header, 'pointermove', 800, 230);
    await drag(header, 'pointerup', 800, 230);
    expect(JSON.parse(place()!)).toEqual({ end: 216, top: 214 });
    expect(surface.getAttribute('data-moved')).toBe('true');
    // The browser reports a double click on the element that holds the pointer, so that must be the title bar.
    expect(holdPanel).not.toHaveBeenCalled();
    await act(async () => { header.dispatchEvent(new Event('dblclick', { bubbles: true })); });
    expect(place()).toBeUndefined();
    expect(surface.hasAttribute('data-moved')).toBe(false);
    box = { ...box, left: 744, right: 1224, top: 214 };
    await drag(header, 'pointerdown', 800, 230);
    await drag(header, 'pointermove', -5000, 5000);
    await drag(header, 'pointerup', -5000, 5000);
    expect(JSON.parse(place()!)).toEqual({ end: 952, top: 572 });
    await click(find('.assistant-root__move'));
    await press('ArrowUp');
    expect(JSON.parse(place()!)).toEqual({ end: 216, top: 198 });
    await press('Home');
    expect(place()).toBeUndefined();
    expect(surface.hasAttribute('data-moved')).toBe(false);
    expect(document.activeElement).toBe(find('.assistant-root__move'));
  });

  test('cleans up an in-progress move when closed mid-drag so reopening accepts a new drag and pointerId', async () => {
    const { render, click, launcher, find, query, press, document } = setup();
    const saved = new Map<string, string>();
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => saved.get(key) ?? null,
      setItem: (key: string, value: string) => { saved.set(key, value); },
      removeItem: (key: string) => { saved.delete(key); },
    });
    const view = new EventTarget();
    Object.assign(document.defaultView, {
      addEventListener: view.addEventListener.bind(view),
      removeEventListener: view.removeEventListener.bind(view),
      innerWidth: 1440,
    });
    const store = createAssistantStore();
    store.setConnection(resolveAssistantConnection(CONFIG, READY_CLI));
    await render(createElement(AssistantRoot, { store, locale: 'en' }));
    await click(launcher());

    const viewport = { left: 0, top: 0, right: 1440, bottom: 900, width: 1440, height: 900 };
    const drag = (target: { dispatchEvent(event: Event): boolean }, type: string, pointerId: number, clientX: number, clientY: number) => act(async () => {
      target.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), { pointerId, button: 0, clientX, clientY }));
    });
    const place = () => saved.get('vibebaton.assistant.position');

    const firstSurface = find('.assistant-root__surface');
    Object.assign(firstSurface, { getBoundingClientRect: () => ({ left: 944, top: 164, right: 1424, bottom: 864, width: 480, height: 700 }) });
    Object.assign(firstSurface.parentNode as object, { getBoundingClientRect: () => viewport });
    const firstHeader = find('.assistant-panel__header');
    const firstRelease = vi.fn();
    Object.assign(firstHeader, { setPointerCapture: vi.fn(), releasePointerCapture: firstRelease, hasPointerCapture: () => true });

    await drag(firstHeader, 'pointerdown', 3, 1000, 180);
    await drag(firstHeader, 'pointermove', 3, 900, 210);
    expect(firstSurface.dataset.moving).toBe('true');

    // Close mid-drag via Escape without pointerup.
    await press('Escape');
    expect(query('[data-assistant-panel]')).toBeNull();
    expect(firstRelease).toHaveBeenCalledWith(3);
    expect(firstSurface.dataset.moving).toBeUndefined();
    expect(JSON.parse(place()!)).toEqual({ end: 116, top: 194 });

    // Reopen and start a fresh drag with a new pointerId (e.g. touch/pen).
    await click(launcher());
    const nextSurface = find('.assistant-root__surface');
    Object.assign(nextSurface, { getBoundingClientRect: () => ({ left: 844, top: 194, right: 1324, bottom: 894, width: 480, height: 700 }) });
    Object.assign(nextSurface.parentNode as object, { getBoundingClientRect: () => viewport });
    const nextHeader = find('.assistant-panel__header');
    const nextCapture = vi.fn();
    const nextRelease = vi.fn();
    Object.assign(nextHeader, { setPointerCapture: nextCapture, releasePointerCapture: nextRelease, hasPointerCapture: () => true });

    await drag(nextHeader, 'pointerdown', 9, 900, 210);
    await drag(nextHeader, 'pointermove', 9, 820, 250);
    expect(nextSurface.dataset.moving).toBe('true');
    await drag(nextHeader, 'pointerup', 9, 820, 250);

    expect(nextCapture).toHaveBeenCalledWith(9);
    expect(nextRelease).toHaveBeenCalledWith(9);
    expect(nextSurface.dataset.moving).toBeUndefined();
    expect(JSON.parse(place()!)).toEqual({ end: 196, top: 234 });
  });

  test('cleans up an in-progress move on window blur and releases pointer capture', async () => {
    const { render, click, launcher, find, document } = setup();
    const saved = new Map<string, string>();
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => saved.get(key) ?? null,
      setItem: (key: string, value: string) => { saved.set(key, value); },
      removeItem: (key: string) => { saved.delete(key); },
    });
    const view = new EventTarget();
    Object.assign(document.defaultView, {
      addEventListener: view.addEventListener.bind(view),
      removeEventListener: view.removeEventListener.bind(view),
      innerWidth: 1440,
    });
    const store = createAssistantStore();
    store.setConnection(resolveAssistantConnection(CONFIG, READY_CLI));
    await render(createElement(AssistantRoot, { store, locale: 'en' }));
    await click(launcher());

    const surface = find('.assistant-root__surface');
    let box = { left: 944, top: 164, right: 1424, bottom: 864, width: 480, height: 700 };
    Object.assign(surface, { getBoundingClientRect: () => box });
    Object.assign(surface.parentNode as object, { getBoundingClientRect: () => ({ left: 0, top: 0, right: 1440, bottom: 900, width: 1440, height: 900 }) });
    const header = find('.assistant-panel__header');
    const setPointerCapture = vi.fn();
    const releasePointerCapture = vi.fn();
    Object.assign(header, { setPointerCapture, releasePointerCapture, hasPointerCapture: () => true });
    const drag = (type: string, pointerId: number, clientX: number, clientY: number) => act(async () => {
      header.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), { pointerId, button: 0, clientX, clientY }));
    });
    const place = () => saved.get('vibebaton.assistant.position');

    await drag('pointerdown', 5, 1000, 180);
    await drag('pointermove', 5, 920, 220);
    expect(surface.dataset.moving).toBe('true');

    await act(async () => { view.dispatchEvent(new Event('blur')); });
    expect(releasePointerCapture).toHaveBeenCalledWith(5);
    expect(surface.dataset.moving).toBeUndefined();
    expect(JSON.parse(place()!)).toEqual({ end: 96, top: 204 });

    // Stale pointermove after blur is ignored.
    await drag('pointermove', 5, 700, 300);
    expect(JSON.parse(place()!)).toEqual({ end: 96, top: 204 });

    // A subsequent drag with a new pointerId works cleanly.
    box = { left: 864, top: 204, right: 1344, bottom: 904, width: 480, height: 700 };
    await drag('pointerdown', 6, 900, 220);
    await drag('pointermove', 6, 850, 240);
    await drag('pointerup', 6, 850, 240);
    expect(setPointerCapture).toHaveBeenCalledWith(6);
    expect(releasePointerCapture).toHaveBeenCalledWith(6);
    expect(JSON.parse(place()!)).toEqual({ end: 146, top: 224 });
  });

  test('keeps the resize range at 320–480 px', async () => {
    const { clampPanelWidth } = await import('./AssistantRoot');
    expect(clampPanelWidth(200, 1600)).toBe(320);
    expect(clampPanelWidth(360, 1600)).toBe(360);
    expect(clampPanelWidth(1200, 1600)).toBe(480);
    expect(clampPanelWidth(900, 700)).toBe(480);
  });

  test('auto-fits floating card width to right-side whitespace consistently across Settings toggle', async () => {
    const { computeFloatingPanelWidth, settingsCenterRightEdge } = await import('./AssistantRoot');
    // 1920px viewport: centered Settings right edge is 1536 -> gap = 1920 - 1536 - 32 = 352px.
    expect(computeFloatingPanelWidth(1920, 1280, null)).toBe(352);
    expect(computeFloatingPanelWidth(1920, settingsCenterRightEdge(1920), null)).toBe(352);
    // 2560px viewport: Sign-Off panel right edge (1848) and Settings right edge (1856) are both capped at 480px.
    expect(computeFloatingPanelWidth(2560, 1848, null)).toBe(480);
    expect(computeFloatingPanelWidth(2560, settingsCenterRightEdge(2560), null)).toBe(480);
    // Very wide whitespace is capped at 480px.
    expect(computeFloatingPanelWidth(2800, 1200, null)).toBe(480);
    // Narrow right whitespace (< 320px) falls back to default 480px.
    expect(computeFloatingPanelWidth(1400, 1150, null)).toBe(480);
    // Missing measurement falls back to clamped default width.
    expect(computeFloatingPanelWidth(1600, null, null)).toBe(480);
    expect(computeFloatingPanelWidth(700, null, null)).toBe(480);
    // Explicit saved width overrides auto-fit while staying clamped.
    expect(computeFloatingPanelWidth(1920, 1280, 520)).toBe(480);
    expect(computeFloatingPanelWidth(1920, 1280, 1200)).toBe(480);
  });

  test.each(['AssistantRoot.css', 'AssistantPanel.css', 'assistantMetrics.css'])(
    '%s lets Always on override the OS reduced-motion preference', async (sheet) => {
      const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
      const css = readFileSync(new URL(sheet, import.meta.url), 'utf8');
      const reduced = css.split('@media (prefers-reduced-motion: reduce) {')[1]?.split('\n}')[0];
      expect(reduced).toContain('animation: none');
      for (const rule of reduced.split('}')) {
        const [selectors, declarations] = rule.split('{');
        if (!declarations) continue;
        for (const selector of selectors.split(',')) {
          expect(selector.trim()).toMatch(/^:root:not\(\[data-motion=['"]full['"]\]\)/);
        }
      }
    },
  );

  test('AssistantRoot.css floats in the viewport, tracks dock height, and coexists with glossary and inbox', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./AssistantRoot.css', import.meta.url), 'utf8');
    const inboxCss = readFileSync(new URL('../guided/DecisionInbox.css', import.meta.url), 'utf8');
    expect(css).not.toMatch(/\.settings-centre\s*>\s*\.assistant-root\s*\{[^}]*position:\s*absolute/);
    expect(css).not.toContain('padding-inline-end: var(--assistant-dock-width');
    expect(css).toContain('var(--bottom-dock-body-height, 280px)');
    expect(css).not.toContain(':not(dialog .assistant-root)');
    expect(css).toContain('var(--assistant-panel-width, 30rem)');
    expect(css).toContain('.guided-workbench__session-bar');
    expect(css).toContain('--assistant-surface-top-measured');
    expect(css).toContain(".assistant-root__surface[data-entering='true']");
    // The top bar has the button. Over a dialog, such as the glossary, the floating one keeps its default corner.
    expect(css).toContain(':root:has(.header-bar__assistant) :not(dialog) > .assistant-root > .assistant-root__launcher { display: none; }');
    for (const rule of css.match(/^#root:has\(.*\.bottom-dock.*$/gm) ?? []) expect(rule).toContain(':not(dialog) > .assistant-root');
    expect(css).not.toMatch(/\.glossary-drawer:has\(>\s*\.assistant-root\)/);
    expect(inboxCss).toContain('.decision-inbox__popover');
    expect(inboxCss).not.toContain("#root:has(.assistant-root[data-open='true']) .decision-inbox__popover");
    const rootSource = readFileSync(new URL('./AssistantRoot.tsx', import.meta.url), 'utf8');
    expect(rootSource).toContain("'.decision-inbox__popover'");
  });

  test('computeGlossaryAssistantBounds fits the floating assistant into the open bottom-right detail space', async () => {
    const { computeGlossaryAssistantBounds } = await import('./AssistantRoot');
    expect(computeGlossaryAssistantBounds(1600, 900, { top: 60, width: 460 }, 340)).toEqual({
      width: 428,
      top: 376,
    });
    // Long term description caps top at 55% of viewport height so the chat stays usable.
    expect(computeGlossaryAssistantBounds(1600, 900, { top: 60, width: 460 }, 780)).toEqual({
      width: 428,
      top: 495,
    });
    expect(computeGlossaryAssistantBounds(1600, 900, { top: 60, width: 320 }, null)).toEqual({
      width: 320,
      top: 76,
    });
  });

  test('computeFloatingSurfaceTop clears top header and session bar obstacles', async () => {
    const { computeFloatingSurfaceTop } = await import('./AssistantRoot');
    expect(computeFloatingSurfaceTop([])).toBeNull();
    expect(computeFloatingSurfaceTop([0, Number.NaN])).toBeNull();
    // Header (44px) + session bar (bottom 92.2px) -> ceil 93 + 16px inset = 109px.
    expect(computeFloatingSurfaceTop([44, 92.2])).toBe(109);
  });

  test('selectRightContentEdge ignores hidden panels and keeps consistent edge with settings open', async () => {
    const { selectRightContentEdge } = await import('./AssistantRoot');
    // Hidden setup panel (0x0) is ignored; visible sign-off panel edge (1380) is used.
    expect(selectRightContentEdge([
      { right: 0, width: 0, height: 0 },
      { right: 1380, width: 896, height: 700 },
    ])).toBe(1380);
    // When both sign-off panel and Settings dialog are visible, the rightmost edge wins.
    expect(selectRightContentEdge([
      { right: 1380, width: 896, height: 700 },
      { right: 1536, width: 1152, height: 768 },
    ])).toBe(1536);
    expect(selectRightContentEdge([{ right: 500, width: 0, height: 200 }])).toBeNull();
  });

  test('skips floating bounds measurement on DOM mutations while closed and coalesces via rAF when open', async () => {
    const { render, click, launcher, mutate, document } = setup();
    const header = document.createElement('header');
    header.className = 'header-bar';
    const getRect = vi.fn(() => ({ top: 0, bottom: 44, left: 0, right: 1440, width: 1440, height: 44 }));
    Object.assign(header, { getBoundingClientRect: getRect });
    document.body.appendChild(header);

    const pendingRafs = new Map<number, FrameRequestCallback>();
    let nextRafId = 1;
    const cancelRaf = vi.fn((id: number) => { pendingRafs.delete(id); });
    const requestRaf = vi.fn((cb: FrameRequestCallback) => {
      const id = nextRafId++;
      pendingRafs.set(id, cb);
      return id;
    });
    Object.assign(document.defaultView, {
      requestAnimationFrame: requestRaf,
      cancelAnimationFrame: cancelRaf,
    });

    const store = createAssistantStore();
    store.setConnection(resolveAssistantConnection(CONFIG, READY_CLI));
    await render(createElement(AssistantRoot, { store, locale: 'en' }));
    getRect.mockClear();
    requestRaf.mockClear();

    // Unrelated DOM mutations while closed must not trigger layout measurements.
    const unrelated = document.createElement('div');
    await mutate(document.body, () => { document.body.appendChild(unrelated); });
    await mutate(unrelated, () => { unrelated.textContent = 'streaming chunk'; });
    expect(getRect).not.toHaveBeenCalled();
    expect(requestRaf).not.toHaveBeenCalled();

    // Opening a dialog while closed still reparents the launcher synchronously without measuring bounds.
    const launcherEl = launcher();
    const dialog = document.createElement('dialog');
    await mutate(dialog, () => {
      dialog.setAttribute('open', '');
      document.body.appendChild(dialog);
    });
    expect(dialog.contains(launcherEl)).toBe(true);
    expect(getRect).not.toHaveBeenCalled();

    // Opening the panel measures bounds; subsequent mutations coalesce into a single rAF.
    await click(launcherEl);
    getRect.mockClear();
    requestRaf.mockClear();
    await mutate(unrelated, () => { unrelated.textContent = 'chunk 1'; });
    await mutate(unrelated, () => { unrelated.textContent = 'chunk 2'; });
    expect(requestRaf).toHaveBeenCalledTimes(1);
    expect(getRect).not.toHaveBeenCalled();

    await act(async () => {
      const callbacks = [...pendingRafs.values()];
      pendingRafs.clear();
      for (const cb of callbacks) cb(16);
    });
    expect(getRect).toHaveBeenCalledTimes(1);
  });
});
