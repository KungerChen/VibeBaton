import { act, createElement, Fragment, StrictMode, useCallback, useState, type ReactElement } from 'react';
import { createRoot } from 'react-dom/client';
import { assert, expect, test, vi } from 'vitest';
import App from './App';
import { assistantStore } from './components/assistant/assistantStore';
import { NavigateLink } from './components/assistant/NavigateLink';
import { GuidedWorkbench } from './components/guided';
import { SETTINGS_COPY } from './components/settings/copy';
import type { GuidedWorkbenchProps } from './components/guided/GuidedWorkbench';
import { GlossaryDrawer, type GlossaryDrawerProps } from './components/guided/GlossaryDrawer';
import { RemoteLoginView, type RemoteLoginViewProps } from './components/guided/RemoteLoginView';
import appSource from './App.tsx?raw';
import { HeaderBar } from './components/HeaderBar';
import type { HeaderBarProps } from './components/types';
import * as hashRoute from './lib/hashRoute';
import { LANDING_TIMEOUT_MS } from './lib/locationLanding';
import { MESSAGES } from './i18n/messages';
import { collectElements, propsOf, TestDocument } from './testSupport/reactDom';

vi.mock('./components/guided', () => ({
  DecisionInbox: () => null,
  GuidedWorkbench: vi.fn((_props: GuidedWorkbenchProps) => null),
}));
vi.mock('./components/guided/GlossaryDrawer', () => ({ GlossaryDrawer: vi.fn((_props: GlossaryDrawerProps) => null) }));
vi.mock('./components/assistant/PersonaAvatar', () => ({ PersonaAvatar: () => null }));
vi.mock('./components/guided/RemoteLoginView', () => ({ RemoteLoginView: vi.fn((_props: RemoteLoginViewProps) => null) }));
vi.mock('./components/HeaderBar', () => ({ HeaderBar: vi.fn((_props: HeaderBarProps) => null) }));

const noop = () => {};

const inboxWorkspace = { path: '/project-a', generation: 1 };
async function fetchLandingApp(path: string) {
  switch (path) {
    case '/api/config/roles': return Response.json({ roles: {}, providers: {}, model_catalog: [], budget_profile: 'balanced' });
    case '/api/health': return Response.json({ status: 'ok' });
    case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
    case '/api/runs': return Response.json({ runs: [] });
    case '/api/inbox-briefing': return Response.json({
      workspace: inboxWorkspace, workspace_key: 'wk-a', inbox: { window: 20, items: [] },
      briefing: { window: 20, cursor: null, has_attention: false, runs: [] },
    });
    default: throw new Error(`Unexpected request ${path}`);
  }
}

test.each([
  ['local', 'onOpenPricing', '?dialog=pricing', 'settings-pricing'],
  ['local', 'onOpenSceneSettings', '?group=lineups', 'settings-lineups'],
  ['local', 'onOpenExpressionStyle', '?group=expression', 'settings-expression'],
  ['local', 'onOpenProviders', '?group=tools', 'settings-tools'],
  ['local', 'onOpenBudget', '?group=roles', 'settings-roles'],
  ['demo', 'onOpenPricing', '', null],
] as const)('%s %s opens the settings target and preserves Back', async (mode, action, query, id) => {
  const document = new TestDocument();
  const container = document.createElement('div');
  document.body.appendChild(container);
  const getElementById = (key: string) => collectElements(container, (el) => el.getAttribute('id') === key)[0] ?? null;
  Object.assign(document, { getElementById });
  const entries = [{ hash: '#/blueprint', state: null as unknown }];
  const history = {
    get state() { return entries.at(-1)!.state; },
    pushState(state: unknown, _: string, hash: string) { entries.push({ state, hash }); },
    replaceState(state: unknown, _: string, hash: string) { entries[entries.length - 1] = { state, hash }; },
    back() {
      if (entries.length > 1) entries.pop();
      window.dispatchEvent(new Event('popstate'));
    },
  };
  const location = { get hash() { return entries.at(-1)!.hash; } };
  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', Object.assign(new EventTarget(), {
    document, location, history, setInterval, clearInterval, HTMLIFrameElement: class {},
    localStorage: { getItem: () => 'zh' },
  }));
  vi.stubGlobal('fetch', (path: string) => mode === 'demo' && path === '/api/health'
    ? Promise.resolve(Response.json({ status: 'offline' })) : fetchLandingApp(path));
  vi.stubGlobal('EventSource', class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });
  const root = createRoot(container as unknown as HTMLElement);
  try {
    await act(async () => root.render(createElement(App)));
    const path = '#/settings/' + (action === 'onOpenExpressionStyle' ? 'personalization'
      : action === 'onOpenProviders' ? 'providers' : 'workflow');
    const props = vi.mocked(GuidedWorkbench).mock.calls.at(-1)![0];
    expect(props.apiMode).toBe(mode);
    await act(async () => {
      props[action]!();
      // 落点处理完成后，路由会在当前历史项中清除查询参数。
      expect(location.hash).toBe(path + query);
    });
    await act(async () => { await vi.dynamicImportSettled(); });
    // The pricing dialog is a chunk of its own, asked for once the settings page is there.
    await act(async () => { await vi.dynamicImportSettled(); });
    if (id) {
      const target = getElementById(id);
      assert(target);
      expect(target.getAttribute('data-location-highlight')).toBe('true');
      if (query === '?dialog=pricing') expect(target.className).toContain('pricing-modal');
    } else {
      // Without a local server the page only says what it needs.
      expect(container.textContent).toContain(MESSAGES.zh.settings.localOnly);
      expect(getElementById('settings-pricing')).toBeNull();
    }
    expect(location.hash).toBe(path);
    expect(vi.mocked(GuidedWorkbench).mock.lastCall?.[0].active).toBe(false);
    await act(async () => history.back());
    expect(location.hash).toBe('#/blueprint');
    if (id) expect(getElementById(id)).toBeNull();
  } finally {
    await act(async () => root.unmount());
    vi.mocked(GuidedWorkbench).mockClear();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});

test.each([
  {
    name: 'an invalid landing is consumed with a replace navigation and the existing toast',
    address: '#/blueprint?panel=unknown', page: '#/blueprint',
    note: '无法打开目标位置：参数无效，已停留在蓝图', wait: false,
  },
  {
    name: 'a run landing expires if its stage never resolves',
    address: '#/run/r1/build?task=T1', page: '#/run/r1/build',
    note: '无法打开目标位置：加载超时，已停留在施工', wait: true,
  },
])('$name', async ({ address, page, note, wait }) => {
  const document = new TestDocument();
  const location = { hash: address };
  const historyState = { settingsBase: '#/lab' };
  const replaceState = vi.fn((_state: unknown, _title: string, hash: string) => { location.hash = hash; });
  const browser = Object.assign(new EventTarget(), {
    location, setInterval, clearInterval, HTMLIFrameElement: class HTMLIFrameElement {},
    history: { state: historyState, replaceState },
    localStorage: { getItem: () => 'zh' },
  });
  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', browser);
  vi.stubGlobal('fetch', fetchLandingApp);
  vi.stubGlobal('EventSource', class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });

  const container = document.createElement('div');
  const root = createRoot(container as unknown as HTMLElement);
  try {
    await act(async () => root.render(createElement(StrictMode, null, createElement(App))));
    if (wait) {
      await act(async () => { await vi.advanceTimersByTimeAsync(LANDING_TIMEOUT_MS - 1); });
      expect(location.hash).toBe(address);
      expect(replaceState).not.toHaveBeenCalled();
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    }

    expect(location.hash).toBe(page);
    expect(replaceState).toHaveBeenCalledExactlyOnceWith(historyState, '', page);
    const toasts = collectElements(container, (el) => el.className.includes('toast-host__item--err'));
    expect(toasts.map((el) => el.textContent)).toEqual([note]);
  } finally {
    await act(async () => root.unmount());
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});

test('opening a glossary address strips React route state and replaces the current history entry', async () => {
  const document = new TestDocument();
  const container = document.createElement('div');
  document.body.appendChild(container);
  const glossary = () => collectElements(container, (el) => el.open && el.closest('dialog.glossary-drawer') === el)[0];
  Object.assign(document, { querySelector: (selector: string) => selector === 'dialog.glossary-drawer[open]' ? glossary() ?? null : null });

  const entries = ['#/lab', '#/blueprint?overlay=glossary&term=rfc'];
  const state = { settingsBase: '#/lab', settingsFrom: '#/blueprint' };
  const history = {
    state,
    get length() { return entries.length; },
    replaceState: vi.fn((_state: unknown, _title: string, hash: string) => { entries[entries.length - 1] = hash; }),
    pushState: vi.fn((_state: unknown, _title: string, hash: string) => { entries.push(hash); }),
  };
  const location = {
    get hash() { return entries.at(-1)!; },
    set hash(hash: string) { entries.push(hash); },
  };
  type Navigate = ReturnType<typeof hashRoute.useHashRoute>['navigate'];
  const hook = vi.spyOn(hashRoute, 'useHashRoute').mockImplementation(function useTestHashRoute() {
    const [route, setRoute] = useState(() => hashRoute.parseHash(location.hash));
    const navigate = useCallback<Navigate>((next, opts) => {
      const hash = hashRoute.formatRoute(next);
      if (opts?.replace) history.replaceState(opts.state, '', hash);
      else history.pushState(opts?.state, '', hash);
      setRoute(hashRoute.parseHash(hash));
    }, []);
    return { route, navigate };
  });
  const actual = await vi.importActual<typeof import('./components/guided/GlossaryDrawer')>('./components/guided/GlossaryDrawer');
  vi.mocked(GlossaryDrawer).mockImplementation(actual.GlossaryDrawer);

  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', Object.assign(new EventTarget(), {
    location, history, setInterval, clearInterval, HTMLIFrameElement: class HTMLIFrameElement {},
    localStorage: { getItem: () => 'en' },
  }));
  vi.stubGlobal('fetch', fetchLandingApp);
  vi.stubGlobal('EventSource', class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });

  const root = createRoot(container as unknown as HTMLElement);
  try {
    await act(async () => root.render(createElement(StrictMode, null, createElement(App))));
    await act(async () => { await vi.dynamicImportSettled(); });
    expect(glossary()?.getAttribute('data-glossary-term')).toBe('rfc');
    expect(glossary()?.getAttribute('data-location-highlight')).toBe('true');
    expect(history.replaceState).toHaveBeenCalledExactlyOnceWith(state, '', '#/blueprint');
    expect(history.pushState).not.toHaveBeenCalled();
    expect(history.length).toBe(2);
    expect(entries).toEqual(['#/lab', '#/blueprint']);
    expect(window.location.hash).toBe('#/blueprint');
    expect(hook.mock.results.at(-1)?.value.route).toEqual(hashRoute.parseHash(window.location.hash));
  } finally {
    await act(async () => root.unmount());
    vi.mocked(GlossaryDrawer).mockReset();
    hook.mockRestore();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});

test('the inbox and briefing are not polled while the tab is hidden and are read again once it shows', async () => {
  const fetchImpl = vi.fn<typeof fetch>(async (path) => {
    switch (path) {
      case '/api/health': return Response.json({ status: 'ok' });
      case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
      case '/api/runs': return Response.json({ runs: [] });
      case '/api/inbox-briefing': return Response.json({
        workspace: { path: '/project-a', generation: 1 }, workspace_key: 'wk-a',
        inbox: { window: 20, items: [] }, briefing: { window: 20, cursor: null, has_attention: false, runs: [] },
      });
      case '/api/inbox': return Response.json({ window: 20, items: [] });
      case '/api/briefing': return Response.json({ window: 20, cursor: null, has_attention: false, runs: [] });
      case '/api/briefing/seen': return Response.json({ cursor: null, run_id: null });
      default: throw new Error(`Unexpected request ${path}`);
    }
  });
  const reads = (path: string) => fetchImpl.mock.calls.filter(([url]) => url === path).length;

  const visibility = new Set<() => void>();
  const documentObj = {
    visibilityState: 'visible' as DocumentVisibilityState,
    documentElement: { dataset: {} },
    addEventListener: (type: string, listener: () => void) => { if (type === 'visibilitychange') visibility.add(listener); },
    removeEventListener: (_type: string, listener: () => void) => { visibility.delete(listener); },
    createElement: (tag: string) => new AppNode(tag),
  };
  class AppNode {
    readonly nodeType = 1;
    readonly ownerDocument = documentObj;
    constructor(readonly tagName: string) {}
    addEventListener() {}
    appendChild() {}
    removeChild() {}
    setAttribute() {}
    removeAttribute() {}
  }
  const show = async (state: DocumentVisibilityState) => {
    documentObj.visibilityState = state;
    await act(async () => { visibility.forEach((listener) => listener()); });
  };

  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('fetch', fetchImpl);
  vi.stubGlobal('document', documentObj);
  vi.stubGlobal('window', {
    location: { hash: '#/blueprint' }, setInterval, clearInterval, HTMLIFrameElement: class HTMLIFrameElement {},
    addEventListener: noop, removeEventListener: noop, localStorage: { getItem: () => null },
  });
  vi.stubGlobal('EventSource', class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });

  const root = createRoot(new AppNode('DIV') as unknown as HTMLElement);
  try {
    await act(async () => root.render(createElement(App)));
    const initial = reads('/api/inbox-briefing');
    expect(initial).toBeGreaterThan(0);
    expect(reads('/api/inbox')).toBe(0);
    expect(reads('/api/briefing')).toBe(0);

    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(reads('/api/inbox-briefing')).toBe(initial + 1);

    const source = { path: '/project-a', generation: 1 };
    await act(async () => { assistantStore.setCurrentWorkspace(source); });
    await act(async () => {
      assistantStore.setCurrentWorkspace({ path: '/project-b', generation: 2 });
      documentObj.visibilityState = 'hidden';
      visibility.forEach((listener) => listener());
    });
    expect(fetchImpl).toHaveBeenCalledWith('/api/briefing/seen', expect.objectContaining({
      body: JSON.stringify({ expected_workspace: source }),
    }));
    expect(reads('/api/briefing/seen')).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(reads('/api/inbox-briefing')).toBe(initial + 1);

    await show('visible');
    const afterShow = reads('/api/inbox-briefing');
    expect(afterShow).toBe(initial + 2);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(reads('/api/inbox-briefing')).toBe(afterShow + 1);
    expect(reads('/api/briefing/seen')).toBe(1);
  } finally {
    await act(async () => root.unmount());
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});

test('assistant run links follow the latest workspace check and never use the unbound store while waiting', async () => {
  const source = { path: '/project-a', generation: 1 };
  const target = { path: '/project-b', generation: 2 };
  const document = new TestDocument();
  const location = { hash: '#/blueprint' };
  const browser = Object.assign(new EventTarget(), {
    location, setInterval, clearInterval, HTMLIFrameElement: class HTMLIFrameElement {},
    history: { state: null, replaceState: (_state: unknown, _title: string, hash: string) => { location.hash = hash; } },
    localStorage: { getItem: () => null },
  });
  const workspaceReads: ((response: Response) => void)[] = [];
  let workspace = source;
  const fetchImpl = vi.fn<typeof fetch>(async (input) => {
    const url = new URL(String(input), 'http://studio.test');
    const expected = url.searchParams.get('expected_workspace');
    switch (url.pathname) {
      case '/api/health': return Response.json({ status: 'ok' });
      case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
      case '/api/runs': return Response.json({ runs: [] });
      case '/api/inbox-briefing': return Response.json({
        workspace: { path: '/project-a', generation: 1 }, workspace_key: 'wk-a',
        inbox: { window: 20, items: [] }, briefing: { window: 20, cursor: null, has_attention: false, runs: [] },
      });
      case '/api/inbox': return Response.json({ window: 20, items: [] });
      case '/api/briefing': return Response.json({ window: 20, cursor: null, has_attention: false, runs: [] });
      case '/api/workspace/info':
        return new Promise<Response>((resolve) => { workspaceReads.push(resolve); });
      case '/api/assistant/config':
      case '/api/assistant/models': return Response.json({}, { status: 503 });
      case '/api/runs/current/control':
      case '/api/runs/current/retry':
      case '/api/runs/current/resolve': return Response.json({ run_id: 'current' });
      case '/api/runs/current':
      case '/api/runs/first':
      case '/api/runs/second':
        if (expected && expected !== JSON.stringify(workspace)) {
          return Response.json({ code: 'WORKSPACE_CHANGED' }, { status: 409 });
        }
        return Response.json({ run: { id: url.pathname.split('/').at(-1), repo_path: workspace.path },
          tasks: [], milestones: [], events: [], quotas: [] });
      default: throw new Error(`Unexpected request ${input}`);
    }
  });
  const readRun = (id: string) => fetchImpl.mock.calls.map(([input]) => new URL(String(input), 'http://studio.test'))
    .filter((url) => url.pathname === `/api/runs/${id}`);

  let stream: EventTarget;
  function publish(id: string) {
    const data = JSON.stringify({ run: { id }, tasks: [], milestones: [], events: [], quotas: [] });
    stream.dispatchEvent(new MessageEvent('snapshot', { data }));
  }
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('fetch', fetchImpl);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', browser);
  vi.stubGlobal('EventSource', class extends EventTarget {
    constructor() { super(); stream = this; }
    close() {}
  });

  const container = document.createElement('div');
  const root = createRoot(container as unknown as HTMLElement);
  async function clickLink(label: string) {
    const link = collectElements(container, (el) => el.tagName === 'A' && el.textContent.trim() === label)[0];
    assert(link);
    await act(async () => {
      assert(link.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })));
      // The test DOM has no default anchor navigation.
      location.hash = link.attributes.href;
      browser.dispatchEvent(new Event('hashchange'));
    });
  }

  try {
    assistantStore.setCurrentWorkspace(source);
    await act(async () => root.render(createElement(Fragment, null, createElement(App),
      ...['first', 'second'].map((id) => createElement(NavigateLink, {
        key: id, locale: 'en', label: id, route: { view: 'run', runId: id, stage: 'signoff' },
        sourceWorkspace: source, verifiedWorkspace: { ...source, workspace_key: 'alpha' },
      })))));
    const workbench = () => vi.mocked(GuidedWorkbench).mock.calls.at(-1)![0];
    expect(workbench().onChangeRun).toBeUndefined();
    await act(async () => {
      workbench().onWorkspaceLoaded!(source);
      workbench().onFollowRun('current');
    });
    expect(readRun('current').map(url => url.searchParams.get('expected_workspace'))).toEqual([JSON.stringify(source)]);
    for (const action of ['pause', 'resume', 'retry', 'approve'] as const) {
      await act(async () => { expect(await workbench().onChangeRun!('current', action)).toBe(true); });
    }
    const operations = fetchImpl.mock.calls.filter(([, options]) => options?.method === 'POST')
      .map(([url]) => new URL(String(url), 'http://studio.test')).filter(url => url.pathname.startsWith('/api/runs/current/'));
    expect(operations.map(url => url.searchParams.get('expected_workspace'))).toEqual(Array(4).fill(JSON.stringify(source)));
    await act(async () => { publish('current'); publish('next'); });
    expect(workbench().liveSnapshot?.run?.id).toBe('next');
    await act(async () => { publish('current'); workbench().onSelectRun!('current'); });
    await act(async () => { publish('next'); });
    expect(workbench().liveSnapshot?.run?.id).toBe('current');
    await clickLink('Open first');
    expect(workspaceReads).toHaveLength(1);
    const launcher = collectElements(container, (el) => el.attributes['data-assistant-launcher'] === 'true')[0];
    assert(launcher);
    await act(async () => { launcher.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(workspaceReads).toHaveLength(2);
    expect(readRun('first')).toEqual([]);
    await act(async () => { workspaceReads[1](Response.json({ ...source, workspace_key: 'alpha' })); });
    expect(readRun('first').map((url) => url.searchParams.get('expected_workspace'))).toEqual([JSON.stringify(source)]);
    await act(async () => { workspaceReads[0](Response.json({ ...source, workspace_key: 'alpha' })); });
    expect(location.hash).toContain('/first/');
    expect(readRun('first')).toHaveLength(1);

    workspace = target;
    await clickLink('Open second');
    expect(workspaceReads).toHaveLength(3);
    expect(readRun('second')).toEqual([]);
    await act(async () => { workspaceReads[2](Response.json({ ...target, workspace_key: 'beta' })); });
    expect(location.hash).toBe('#/blueprint');
    expect(readRun('second')).toEqual([]);

    async function openLegacy(path: string, index: number) {
      await act(async () => {
        location.hash = '#/run/second/signoff?workspace=' + encodeURIComponent(path);
        browser.dispatchEvent(new Event('hashchange'));
      });
      await act(async () => { workspaceReads[index](Response.json({ ...target, workspace_key: 'beta' })); });
    }
    await openLegacy(source.path, 3);
    expect(location.hash).toBe('#/blueprint');
    expect(readRun('second')).toEqual([]);
    await openLegacy(target.path, 4);
    expect(location.hash).toBe('#/run/second/signoff?ws=beta');
    expect(readRun('second')[0].searchParams.get('expected_workspace')).toBe(JSON.stringify(target));
  } finally {
    await act(async () => { assistantStore.setOpen(false); });
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('inbox locator uses /api/inbox-briefing workspace_key without refreshWorkspaceInfo, and pagehide deduplicates leave', async () => {
  const item = {
    id: 'run-1|waiting_human|M1|T1', run_id: 'run-1', kind: 'waiting_human', severity: 'warning',
    title: 'Decision', message: 'Check', target: { stage: 'build', milestone_id: 'M1', task_id: 'T1' },
    created_at: 10, decision_id: 'dec-B', policy_version: 2,
  };
  const winListeners = new Map<string, Set<() => void>>();
  const docListeners = new Map<string, Set<() => void>>();
  const location = { hash: '#/blueprint' };
  const add = (m: Map<string, Set<() => void>>) => (t: string, fn: () => void) => {
    if (!m.has(t)) m.set(t, new Set());
    m.get(t)!.add(fn);
  };
  const doc = {
    visibilityState: 'visible' as DocumentVisibilityState,
    documentElement: { dataset: {} },
    addEventListener: add(docListeners),
    removeEventListener: (t: string, fn: () => void) => docListeners.get(t)?.delete(fn),
    createTextNode: (text: string) => ({ nodeType: 3, textContent: text }),
    createElementNS: (_ns: string, tag: string) => doc.createElement(tag),
    createElement: (tag: string) => ({ nodeType: 1, tagName: tag, ownerDocument: doc, addEventListener() {}, appendChild() {}, removeChild() {}, setAttribute() {}, removeAttribute() {} }),
  };
  const fetchImpl = vi.fn<typeof fetch>(async (path) => {
    switch (path) {
      case '/api/health': return Response.json({ status: 'ok' });
      case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
      case '/api/runs': return Response.json({ runs: [] });
      case '/api/inbox-briefing': return Response.json({
        workspace: { path: '/repo', generation: 1 }, workspace_key: 'snapkey',
        inbox: { window: 20, items: [item] },
        briefing: { window: 20, cursor: { event_id: 1, at: 10 }, has_attention: true, runs: [] },
      });
      case '/api/briefing/seen': return Response.json({ cursor: { event_id: 1, at: 10 }, run_id: null });
      case '/api/workspace/info': return Response.json({ path: '/repo', generation: 1, workspace_key: 'snapkey' });
      default:
        return String(path).startsWith('/api/runs/run-1')
          ? Response.json({ run: { id: 'run-1', status: 'WAITING_HUMAN' }, milestones: [], tasks: [], events: [] })
          : Response.json({});
    }
  });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('fetch', fetchImpl);
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', {
    location, setInterval, clearInterval, HTMLIFrameElement: class {},
    history: { state: null, replaceState: (_s: unknown, _t: string, h: string) => { location.hash = h; }, pushState: (_s: unknown, _t: string, h: string) => { location.hash = h; } },
    addEventListener: add(winListeners),
    removeEventListener: (t: string, fn: () => void) => winListeners.get(t)?.delete(fn),
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  });
  vi.stubGlobal('EventSource', class { addEventListener() {} removeEventListener() {} close() {} });
  const root = createRoot(doc.createElement('DIV') as unknown as HTMLElement);
  try {
    assistantStore.setCurrentWorkspace({ path: '/repo', generation: 0 });
    await act(async () => root.render(createElement(App)));
    await act(async () => { await Promise.resolve(); });
    // Trigger visibilitychange(hidden) followed by pagehide -> only 1 leave request!
    await act(async () => {
      assistantStore.setCurrentWorkspace({ path: '/repo', generation: 1 });
      doc.visibilityState = 'hidden';
      docListeners.get('visibilitychange')?.forEach((fn) => fn());
      winListeners.get('pagehide')?.forEach((fn) => fn());
    });
    expect(fetchImpl.mock.calls.filter(([u]) => u === '/api/briefing/seen')).toHaveLength(1);
    expect(location.hash).toBe('#/blueprint');
    // Verify snapkey from /api/inbox-briefing enters the hash route when opening an inbox item (34a note #1).
    const headerCalls = vi.mocked(HeaderBar).mock.calls;
    const lastInbox = headerCalls[headerCalls.length - 1]?.[0]?.inbox as { props: {
      onOpen(x: typeof item): void; onArchive(x: typeof item): Promise<void>;
    } };
    const reads = () => fetchImpl.mock.calls.filter(([path]) => path === '/api/inbox-briefing').length;
    const before = reads();
    await act(async () => { await lastInbox.props.onArchive(item); });
    const archive = fetchImpl.mock.calls.find(([url]) => String(url).startsWith('/api/runs/run-1/archive'));
    expect(new URL(String(archive?.[0]), 'http://studio.test').searchParams.get('expected_workspace'))
      .toBe(JSON.stringify({ path: '/repo', generation: 1 }));
    expect(reads()).toBe(before + 1);
    expect(typeof lastInbox?.props?.onOpen).toBe('function');
    await act(async () => { lastInbox?.props?.onOpen?.(item); });
    expect(location.hash).toContain('snapkey');
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('the mobile page shows the run its address names, not the latest one, and the picker updates the address', async () => {
  const document = new TestDocument();
  const location = { hash: '#/run/old/build' };
  const workspace = { path: '/repo', generation: 1 };
  const runSources: (string | null)[] = [];
  let verify: (response: Response) => void;
  const snapshot = (id: string) => ({ run: { id, status: 'COMPLETED' }, tasks: [], milestones: [], events: [], quotas: [] });
  let source: { emit(type: string, data: unknown): void; onerror?: () => void } | undefined;
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', Object.assign(new EventTarget(), {
    location, setInterval, clearInterval, innerWidth: 375, HTMLIFrameElement: class {},
    history: { state: null, pushState: (_state: unknown, _title: string, hash: string) => { location.hash = hash; } },
    localStorage: { getItem: () => 'zh' },
  }));
  vi.stubGlobal('fetch', async (input: string) => {
    const url = new URL(input, 'http://studio.test');
    const path = url.pathname;
    if (path === '/api/workspace/info') return new Promise<Response>(resolve => { verify = resolve; });
    if (path.startsWith('/api/runs')) runSources.push(url.searchParams.get('expected_workspace'));
    const run = /^\/api\/runs\/(old|new)$/.exec(path)?.[1];
    if (run) return Response.json(snapshot(run));
    if (path === '/api/runs') return Response.json({ runs: ['new', 'old'].map((id) => ({ id, status: 'COMPLETED' })) });
    return /^\/api\/runs\//.test(path) ? Response.json({ error: 'none' }, { status: 404 }) : fetchLandingApp(path);
  });
  vi.stubGlobal('EventSource', class {
    listeners = new Map<string, (event: { data: string }) => void>();
    constructor(path: string) {
      runSources.push(new URL(path, 'http://studio.test').searchParams.get('expected_workspace'));
      source = this;
    }
    addEventListener(type: string, listener: (event: { data: string }) => void) { this.listeners.set(type, listener); }
    emit(type: string, data: unknown) { this.listeners.get(type)?.({ data: JSON.stringify(data) }); }
    removeEventListener() {}
    close() {}
  });
  const container = document.createElement('div');
  const root = createRoot(container as unknown as HTMLElement);
  const shown = () => collectElements(container, (el) => el.hasAttribute('data-mobile-workbench'))[0]?.getAttribute('data-run-id');
  try {
    await act(async () => root.render(createElement(App)));
    expect(runSources).toEqual([]);
    await act(async () => { verify(Response.json({}, { status: 503 })); });
    await act(async () => { await vi.dynamicImportSettled(); });
    const retry = collectElements(container, el => el.hasAttribute('data-mobile-run-retry'))[0];
    assert(retry);
    await act(async () => { (propsOf(retry).onClick as () => void)(); });
    expect(runSources).toEqual([]);
    await act(async () => { verify(Response.json(workspace)); });
    await act(async () => { source!.emit('snapshot', snapshot('new')); });
    // The mobile page loads on demand.
    await vi.waitFor(async () => { await act(async () => {}); expect(shown()).toBe('old'); });
    const picker = collectElements(container, (el) => el.tagName === 'SELECT')[0];
    await act(async () => { (propsOf(picker).onChange as (event: unknown) => void)({ target: { value: 'new' } }); });
    expect(location.hash).toBe('#/run/new/build');
    expect(shown()).toBe('new');
    // A newer run starting elsewhere does not take the page over under this address.
    await act(async () => { source!.emit('snapshot', { ...snapshot('newer'), run: { id: 'newer', status: 'RUNNING' } }); });
    expect([location.hash, shown()]).toEqual(['#/run/new/build', 'new']);
    expect(new Set(runSources)).toEqual(new Set([JSON.stringify(workspace)]));
    await act(async () => { source!.onerror!(); });
    await act(async () => { verify(Response.json(workspace)); });
    expect(container.textContent).toContain(MESSAGES.zh.guided.remoteAccess.mobileReconnecting);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

async function openToastApp(hash: string, answer: (path: string, init?: RequestInit) => Response | undefined, query?: EventTarget) {
  const document = new TestDocument();
  const container = document.createElement('div');
  document.body.appendChild(container);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', Object.assign(new EventTarget(), {
    location: { hash }, setInterval, clearInterval, HTMLIFrameElement: class {}, localStorage: { getItem: () => 'en' },
    ...(query && { matchMedia: () => query }),
  }));
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => answer(path, init) ?? fetchLandingApp(path));
  vi.stubGlobal('EventSource', class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });
  const root = createRoot(container as unknown as HTMLElement);
  await act(async () => root.render(createElement(App)));
  await act(async () => { await vi.dynamicImportSettled(); });
  const toasts = () => collectElements(container, (el) => el.className.startsWith('toast-host__item'));
  return {
    root, container,
    texts: () => toasts().map((el) => el.textContent),
    press: (index: number, label: string) => act(async () => {
      const button = collectElements(toasts()[index], (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
      (propsOf(button).onClick as () => void)();
    }),
  };
}

test.each([false, true])('each archive toast keeps its source project (switched: %s)', async (switched) => {
  assistantStore.setCurrentWorkspace({ ...inboxWorkspace, workspace_key: 'wk-a' });
  const posts: string[] = [];
  const workspaces: (string | null)[] = [];
  let broken = false;
  const { root, texts, press } = await openToastApp('#/blueprint', (path) => {
    if (path === '/api/runs/latest') return Response.json({ run: null, tasks: [], milestones: [], events: [], quotas: [] });
    const url = new URL(path, 'http://localhost');
    if (!url.pathname.endsWith('archive')) return undefined;
    posts.push(url.pathname);
    workspaces.push(url.searchParams.get('expected_workspace'));
    if (broken && switched) return Response.json({ code: 'WORKSPACE_CHANGED', error: 'expired' }, { status: 409 });
    return broken ? Response.json({ error: 'disk full' }, { status: 500 }) : Response.json({ ok: true });
  });
  try {
    const { onArchive } = (vi.mocked(HeaderBar).mock.lastCall![0].inbox as ReactElement<{ onArchive(item: { run_id: string }): Promise<void> }>).props;
    for (const run_id of ['run-20261225-aaa111', 'run-20261225-bbb222']) await act(async () => onArchive({ run_id }));
    expect(texts()).toEqual(['Archivedaaa111Undo', 'Archivedbbb222Undo']);
    await press(0, 'Undo');
    expect(posts.at(-1)).toBe('/api/runs/run-20261225-aaa111/unarchive');
    expect(texts()).toEqual(['Archivedbbb222Undo', 'Unarchivedaaa111']);
    broken = true;
    if (switched) await act(async () => { assistantStore.setCurrentWorkspace({ path: '/project-b', generation: 2 }); });
    await press(0, 'Undo');
    if (switched) {
      expect(texts()).toEqual(['Unarchivedaaa111', MESSAGES.en.guided.inbox.projectChanged + 'bbb222']);
      expect(workspaces).toEqual(Array(4).fill(JSON.stringify(inboxWorkspace)));
      return;
    }
    expect(texts()).toEqual(['Unarchivedaaa111', 'disk fullbbb222Retry']);
    broken = false;
    await press(1, 'Retry');
    expect(posts.at(-1)).toBe('/api/runs/run-20261225-bbb222/unarchive');
    expect(texts()).toEqual(['Unarchivedaaa111', 'Unarchivedbbb222']);
    expect(workspaces).toEqual(Array(5).fill(JSON.stringify(inboxWorkspace)));
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('a project default that could not be saved is saved again from its toast', async () => {
  const saves: unknown[] = [];
  let broken = true;
  const { root, container, texts, press } = await openToastApp('#/settings/workflow', (path, init) => {
    if (path !== '/api/config/budget') return undefined;
    saves.push(JSON.parse(String(init?.body)).budget_profile);
    return broken ? Response.json({ error: 'disk full' }, { status: 500 })
      : Response.json({ budget_profile: 'eco', model_catalog: [] });
  });
  const choose = (profile: 'eco' | 'max_quality') => act(async () => {
    const { label } = MESSAGES.en.budgetProfile.options[profile];
    const radio = collectElements(container, (el) => el.attributes.role === 'radio' && el.textContent.endsWith(label))[0];
    (propsOf(radio).onClick as () => void)();
  });
  try {
    await choose('eco');
    const failed = `disk full${SETTINGS_COPY.en.workflow.budget}Retry`;
    expect(texts()).toEqual([failed]);
    broken = false;
    await press(0, 'Retry');
    expect(saves).toEqual(['eco', 'eco']);
    const saved = MESSAGES.en.settings.layout.saved + SETTINGS_COPY.en.workflow.budget;
    expect(texts()).toEqual([saved]);
    // Once the setting is saved another way, the old Retry must not be there to undo that.
    broken = true;
    await choose('eco');
    expect(texts()).toEqual([saved, failed]);
    broken = false;
    await choose('max_quality');
    expect(texts()).toEqual([saved]);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test.each([false, true])('animations go by what the server says about Windows, at once or after a sign-in (signed in: %s)', async (first) => {
  let signedIn = first;
  const browser = Object.assign(new EventTarget(), { matches: false });
  const { root } = await openToastApp('#/blueprint', (path) => path !== '/api/health' ? undefined
    : signedIn ? Response.json({ status: 'ok', system_animates: true }) : Response.json({ auth_required: true }, { status: 401 }), browser);
  try {
    expect(document.documentElement.dataset.motion).toBe(first ? 'full' : 'system');
    signedIn = true;
    if (!first) await act(async () => { await vi.mocked(RemoteLoginView).mock.lastCall![0].onAuthenticated(); });
    expect(document.documentElement.dataset.motion).toBe('full');
  } finally {
    // What the server said is kept for the life of the page, until the browser notices a change.
    browser.dispatchEvent(new Event('change'));
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('App.tsx no longer uses DOM scraper MutationObserver or node CSS selectors', () => {
  expect(appSource).not.toContain('MutationObserver');
  expect(appSource).not.toContain('.guided-relay__node--selected');
  expect(appSource).not.toContain('.node-detail-drawer__task-id');
});
