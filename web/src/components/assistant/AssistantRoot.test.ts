import { act, createElement, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import App from '../../App';
import { ApiError, BatonApiClient, type GuidedSessionSnapshot } from '../../api/client';
import { formatRoute } from '../../lib/hashRoute';
import { closeAllOverlays } from '../../lib/overlay';
import { dispatchProjectDefaultsChanged, dispatchWorkspaceChanged, WORKSPACE_CHANGED_EVENT } from '../../lib/workspaceEvents';
import { TestDocument, TestElement, TestNode, collectElements, propsOf } from '../../testSupport/reactDom';
import { GuidedWorkbench, type GuidedWorkbenchProps } from '../guided/GuidedWorkbench';
import { AssistantApiClient, assistantApi } from './api';
import { AssistantRoot, resolveAssistantConnection } from './AssistantRoot';
import { assistantStore, createAssistantStore } from './assistantStore';
import type { AssistantConfig, AssistantModelsResponse, CardAction, ChatEvent, ChatRequest, WorkspaceDetails, WorkspaceIdentity } from './types';

let loadedWorkspace: WorkspaceIdentity | undefined;

vi.mock('../guided', async (importOriginal) => ({
  ...await importOriginal<typeof import('../guided')>(),
  GuidedWorkbench: ({ route, onWorkspaceLoaded }: GuidedWorkbenchProps) => {
    useEffect(() => { if (loadedWorkspace) onWorkspaceLoaded?.(loadedWorkspace); }, [onWorkspaceLoaded]);
    return route?.view === 'run' ? createElement('section', null,
      createElement('div', { className: 'bottom-dock', 'data-run': route.runId }),
      createElement('button', { 'data-id': 'live-task-T1' }, 'Inspect task'),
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

const FIRST_WORKSPACE: WorkspaceDetails = {
  path: '/projects/alpha', generation: 7, is_git_repo: true, has_rfc: true, branch: 'main', has_commits: true,
};
const NEXT_WORKSPACE = { ...FIRST_WORKSPACE, path: '/projects/beta', generation: 8 };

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
          const controls = collectElements(document.body, (el) => !el.hasAttribute('disabled') && Number(el.getAttribute('tabindex')) >= 0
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
  return { document, container, window, launcher, mutate, press, click, render, query, find };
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
      if (input === '/api/workspace/info?identity=1') return Response.json(FIRST_WORKSPACE);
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

  test('reloads workspace info on open and after a workspace-changed confirmation conflict', async () => {
    const { render, launcher, click, find, query } = setup();
    let workspace = FIRST_WORKSPACE;
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=1') return Response.json(workspace);
      if (input === '/api/assistant/chat') return cardReply(cardPreview('budget'));
      expect(input).toBe('/api/assistant/cards/budget/confirm');
      return Response.json({ code: 'CARD_STALE', reason: 'workspace_changed' }, { status: 409 });
    });
    const reads = () => fetch.mock.calls.filter(([url]) => url === '/api/workspace/info?identity=1');
    await render(createElement(AssistantRoot, { locale: 'en', store, client }));
    expect(reads()).toHaveLength(0);
    await click(launcher());
    expect(reads()).toEqual([['/api/workspace/info?identity=1', { method: 'GET' }]]);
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
      if (input === '/api/workspace/info?identity=1') {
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
      if (input === '/api/workspace/info?identity=1') return Response.json(pendingRead ? await pendingRead : workspace);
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
      const href = formatRoute({ view: 'run', runId: 'run-alpha', stage: 'signoff', workspacePath: FIRST_WORKSPACE.path });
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
    expect(getModels).toHaveBeenCalledTimes(2);
    await click(find('button[data-assistant-retry]'));
    expect(find('[data-assistant-project]').textContent).toBe('beta');
    expect(find('textarea').hasAttribute('disabled')).toBe(true);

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
      if (url === '/api/workspace/info?identity=1') return Response.json(workspace);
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

  test.each(['/api/workspace/info?identity=1', '/api/assistant/models'])(
    'keeps offline tools and retries when %s cannot be reached', async (failedUrl) => {
      const { render, launcher, click, find, query } = setup();
      let workspace = FIRST_WORKSPACE;
      let unavailable = false;
      const client = new AssistantApiClient(async (url) => {
        if (unavailable && url === failedUrl) throw new TypeError('Network unavailable');
        if (url === '/api/workspace/info?identity=1') return Response.json(workspace);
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
    const client = new AssistantApiClient(async (input) => {
      if (input === '/api/workspace/info?identity=1') return Response.json(workspace);
      if (input === '/api/assistant/config') return Response.json(CONFIG);
      if (input === '/api/assistant/models') return Response.json({ ...READY_CLI, workspace });
      expect(input).toBe('/api/assistant/chat');
      return response;
    });
    const store = createAssistantStore(client);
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
      if (input === '/api/workspace/info?identity=1') return Response.json(workspace);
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
      if (input === '/api/workspace/info?identity=1') return Response.json(FIRST_WORKSPACE);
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
    expect(find('[data-primary="true"]').textContent).toBe('Send');
  });

  test('waits for queued Guided edits to save before posting a workspace confirmation', async () => {
    const { render, launcher, click, find } = setup();
    let finishSave!: () => void;
    const saved = new Promise<void>((resolve) => { finishSave = resolve; });
    const flushGuidedSession = vi.fn().mockRejectedValueOnce(new Error('Draft could not be saved')).mockReturnValueOnce(saved);
    const { client, store, fetch } = localAssistant(async (input) => {
      if (input === '/api/workspace/info?identity=1') return Response.json(FIRST_WORKSPACE);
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
      if (input === '/api/workspace/info?identity=1') return Response.json(workspace);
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
      if (input === '/api/workspace/info?identity=1') return Response.json(FIRST_WORKSPACE);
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
      if (input === '/api/workspace/info?identity=1') return Response.json(workspace);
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
      if (input === '/api/workspace/info?identity=1') {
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
      if (input === '/api/workspace/info?identity=1') {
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
      if (input === '/api/workspace/info?identity=1') return Response.json(workspace);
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
      if (input === '/api/workspace/info?identity=1') return Response.json(FIRST_WORKSPACE);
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
    expect(fetch.mock.calls.filter(([url]) => url === '/api/workspace/info?identity=1')).toHaveLength(1);
    const composer = find('textarea');
    composer.focus();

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
      if (path === '/api/workspace/info?identity=1') return Response.json(FIRST_WORKSPACE);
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
    const linkedHash = formatRoute({ ...route, workspacePath: FIRST_WORKSPACE.path });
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
    const { render, launcher, click, find } = setup('#/settings/project');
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
        case '/api/workspace/info?identity=1': return Response.json(FIRST_WORKSPACE);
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
    await click(find('[data-primary="true"]'));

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
    const { document, window, launcher, find, query, mutate, press, render } = setup('#/blueprint', platform);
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

describe('docked panel width', () => {
  test('stays between 24rem and half the window', async () => {
    const { clampPanelWidth } = await import('./AssistantRoot');
    expect(clampPanelWidth(200, 1600)).toBe(384);
    expect(clampPanelWidth(500, 1600)).toBe(500);
    expect(clampPanelWidth(1200, 1600)).toBe(800);
    expect(clampPanelWidth(900, 700)).toBe(384);
  });
});
