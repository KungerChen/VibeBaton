import { act, createElement, Fragment, StrictMode, type ReactElement } from 'react';
import { afterEach, beforeEach, assert, expect, test, vi } from 'vitest';
import App, { REMOTE_AUTH_LOCK_STORAGE_KEY } from './App';
import { assistantStore } from './components/assistant/assistantStore';
import { isTermLensOn, setTermLensOn } from './components/term/termStore';
import { NavigateLink } from './components/assistant/NavigateLink';
import { GuidedWorkbench } from './components/guided';
import { SETTINGS_COPY } from './components/settings/copy';
// Loaded up front so that transforming the lazy settings page is not timed as part of the first test.
import './components/settings/SettingsCentre';
import type { GuidedWorkbenchProps } from './components/guided/GuidedWorkbench';
import { GlossaryDrawer, type GlossaryDrawerProps } from './components/guided/GlossaryDrawer';
import { RemoteLoginView, type RemoteLoginViewProps } from './components/guided/RemoteLoginView';
import appSource from './App.tsx?raw';
import { HeaderBar } from './components/HeaderBar';
import type { HeaderBarProps } from './components/types';
import * as hashRoute from './lib/hashRoute';
import { LANDING_TIMEOUT_MS } from './lib/locationLanding';
import { dispatchWorkspaceChanged } from './lib/workspaceEvents';
import { MESSAGES } from './i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type MountOptions, type TestElement } from './testSupport/reactDom';

vi.mock('./components/guided', () => ({
  DecisionInbox: () => null,
  GuidedWorkbench: vi.fn((_props: GuidedWorkbenchProps) => null),
}));
vi.mock('./components/guided/GlossaryDrawer', () => ({ GlossaryDrawer: vi.fn((_props: GlossaryDrawerProps) => null) }));
vi.mock('./components/assistant/PersonaAvatar', () => ({ PersonaAvatar: () => null }));
vi.mock('./components/guided/RemoteLoginView', () => ({ RemoteLoginView: vi.fn((_props: RemoteLoginViewProps) => null) }));
vi.mock('./components/HeaderBar', () => ({ HeaderBar: vi.fn((_props: HeaderBarProps) => null) }));

const inboxWorkspace = { path: '/project-a', generation: 1 };
const inboxBriefing = (items: unknown[] = []) => Response.json({
  workspace: inboxWorkspace, workspace_key: 'wk-a', inbox: { window: 20, items },
  briefing: { window: 20, cursor: null, has_attention: false, runs: [] },
});
const signedOut = () => Response.json({ auth_required: true }, { status: 401 });
const sessionHealth = (signedIn: boolean, extra = {}) => signedIn ? Response.json({ status: 'ok', ...extra }) : signedOut();
async function fetchLandingApp(path: string) {
  switch (path) {
    case '/api/config/roles': return Response.json({ roles: {}, providers: {}, model_catalog: [], budget_profile: 'balanced' });
    case '/api/health': return Response.json({ status: 'ok' });
    case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
    case '/api/runs': return Response.json({ runs: [] });
    case '/api/inbox-briefing': return inboxBriefing();
    default: throw new Error(`Unexpected request ${path}`);
  }
}

beforeEach(() => {
  vi.stubGlobal('fetch', fetchLandingApp);
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
});

afterEach(() => {
  unmountAll();
  vi.mocked(GuidedWorkbench).mockClear();
  vi.mocked(GlossaryDrawer).mockReset();
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function mountApp(
  browser: { location: { hash: string }; history?: object; matchMedia?: () => EventTarget; innerWidth?: number },
  options: MountOptions = {}, element: ReactElement = createElement(App),
) {
  return mount(element, { ...options, setup(dom) {
    Object.assign(dom.win, { setInterval, clearInterval, HTMLIFrameElement: class {} }, browser);
    Object.assign(dom.doc, { visibilityState: 'visible', getElementById: () => ({}) });
    options.setup?.(dom);
  } });
}

/** An address whose history calls only move the hash. */
function hashBrowser(hash: string, state: object | null = null) {
  const location = { hash };
  const go = (_state: unknown, _title: string, next: string) => { location.hash = next; };
  return { location, history: { state, replaceState: vi.fn(go), pushState: vi.fn(go) } };
}

/** Mounts the app with a document that finds elements by id. */
async function mountWithIds(browser: Parameters<typeof mountApp>[0]) {
  let getElementById!: (key: string) => TestElement | null;
  const mounted = await mountApp(browser, { locale: 'zh', setup({ doc }) {
    getElementById = (key) => doc.body.find('*', (el) => el.getAttribute('id') === key) ?? null;
    Object.assign(doc, { getElementById });
  } });
  return { ...mounted, getElementById };
}

const signIn = () => act(async () => { await vi.mocked(RemoteLoginView).mock.lastCall![0].onAuthenticated(); });
const strictApp = () => createElement(StrictMode, null, createElement(App));

test.each([
  ['local', 'onOpenPricing', '?dialog=pricing', 'settings-pricing'],
  ['local', 'onOpenSceneSettings', '?group=lineups', 'settings-lineups'],
  ['local', 'onOpenExpressionStyle', '?group=expression', 'settings-expression'],
  ['local', 'onOpenProviders', '?group=tools', 'settings-tools'],
  ['local', 'onOpenBudget', '?group=roles', 'settings-roles'],
  ['demo', 'onOpenPricing', '', null],
] as const)('%s %s opens the settings target and preserves Back', async (mode, action, query, id) => {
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
  vi.stubGlobal('fetch', (path: string) => mode === 'demo' && path === '/api/health'
    ? Promise.resolve(Response.json({ status: 'offline' })) : fetchLandingApp(path));
  const { container, getElementById } = await mountWithIds({ location, history });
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
  const historyState = { settingsBase: '#/lab' };
  const browser = hashBrowser(address, historyState);
  const { location, history: { replaceState } } = browser;
  vi.useFakeTimers();
  const { container } = await mountApp(browser, { locale: 'zh' }, strictApp());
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
});

test('opening a glossary address strips React route state and replaces the current history entry', async () => {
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
  const hook = vi.spyOn(hashRoute, 'useHashRoute');
  const actual = await vi.importActual<typeof import('./components/guided/GlossaryDrawer')>('./components/guided/GlossaryDrawer');
  vi.mocked(GlossaryDrawer).mockImplementation(actual.GlossaryDrawer);

  vi.useFakeTimers();
  let glossary!: () => TestElement | undefined;
  await mountApp({ location, history }, {
    locale: 'en', setup({ doc }) {
      glossary = () => doc.body.find('dialog', el => el.open && el.closest('dialog.glossary-drawer') === el);
      Object.assign(doc, { querySelector: (selector: string) => selector === 'dialog.glossary-drawer[open]' ? glossary() ?? null : null });
    },
  }, strictApp());
  await act(async () => { await vi.dynamicImportSettled(); });
  expect(glossary()?.getAttribute('data-glossary-term')).toBe('rfc');
  expect(glossary()?.getAttribute('data-location-highlight')).toBe('true');
  expect(history.replaceState).toHaveBeenCalledExactlyOnceWith(state, '', '#/blueprint');
  expect(history.pushState).not.toHaveBeenCalled();
  expect(history.length).toBe(2);
  expect(entries).toEqual(['#/lab', '#/blueprint']);
  expect(window.location.hash).toBe('#/blueprint');
  expect(hook.mock.results.at(-1)?.value.route).toEqual(hashRoute.parseHash(window.location.hash));
});

test('the inbox and briefing are not polled while the tab is hidden and are read again once it shows', async () => {
  const fetchImpl = vi.fn<typeof fetch>(async (path) => path === '/api/briefing/seen'
    ? Response.json({ cursor: null, run_id: null }) : fetchLandingApp(String(path)));
  const reads = (path: string) => fetchImpl.mock.calls.filter(([url]) => url === path).length;

  vi.useFakeTimers();
  vi.stubGlobal('fetch', fetchImpl);
  const { doc } = await mountApp({ location: { hash: '#/blueprint' } });
  function visibility(state: DocumentVisibilityState) {
    Object.assign(doc, { visibilityState: state });
    doc.dispatchEvent(new Event('visibilitychange'));
  }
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
    visibility('hidden');
  });
  expect(fetchImpl).toHaveBeenCalledWith('/api/briefing/seen', expect.objectContaining({
    body: JSON.stringify({ expected_workspace: source }),
  }));
  expect(reads('/api/briefing/seen')).toBe(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
  expect(reads('/api/inbox-briefing')).toBe(initial + 1);

  await act(async () => visibility('visible'));
  const afterShow = reads('/api/inbox-briefing');
  expect(afterShow).toBe(initial + 2);
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(reads('/api/inbox-briefing')).toBe(afterShow + 1);
  expect(reads('/api/briefing/seen')).toBe(1);
});

test('the briefing is read once at first, then only for real changes in the run list', async () => {
  vi.useFakeTimers();
  assistantStore.setCurrentWorkspace(inboxWorkspace);
  const run = { id: 'r1', status: 'RUNNING', updated_at: 10, archived_at: null, elapsed_sec: 5, passed_tasks: 0, passed_milestones: 0 };
  const other = { ...run, id: 'r2' };
  let runs: object[] = [];
  let reads = 0;
  vi.stubGlobal('fetch', async (input: string) => {
    const path = new URL(input, 'http://studio.test').pathname;
    if (path === '/api/inbox-briefing') reads += 1;
    if (path === '/api/runs/r1') return Response.json({ run: { id: 'r1', status: 'RUNNING' }, tasks: [], milestones: [], events: [], quotas: [] });
    return path === '/api/runs' ? Response.json({ runs }) : fetchLandingApp(path);
  });
  await mountApp({ location: { hash: '#/blueprint' } });
  const workbench = () => vi.mocked(GuidedWorkbench).mock.lastCall![0];
  await act(async () => { workbench().onWorkspaceLoaded!(inboxWorkspace); });
  expect(reads).toBe(1);
  async function readsFor(...next: object[]) {
    const before = reads;
    runs = next;
    await act(async () => { workbench().onSelectRun!('r1'); });
    expect(workbench().recentRuns).toEqual(next);
    return reads - before;
  }
  await readsFor(run, other);
  expect(await readsFor(run, other)).toBe(0);
  expect(await readsFor({ ...run, elapsed_sec: 9 }, other)).toBe(0);
  for (const change of [{ status: 'PAUSED' }, { updated_at: 11 }, { archived_at: 12 }, { passed_tasks: 1 }, { passed_milestones: 1 }, { id: 'r3' }]) {
    expect(await readsFor({ ...run, ...change }, other), JSON.stringify(change)).toBe(1);
  }
  await readsFor(run, other);
  expect(await readsFor(other, run)).toBe(1);
  expect(await readsFor(other)).toBe(1);

  const before = reads;
  await act(async () => { dispatchWorkspaceChanged({ path: '/project-b', generation: 2 }); });
  expect(reads).toBe(before + 1);
});

test('assistant run links follow the latest workspace check and never use the unbound store while waiting', async () => {
  const source = { path: '/project-a', generation: 1 };
  const target = { path: '/project-b', generation: 2 };
  const { location, history } = hashBrowser('#/blueprint');
  const workspaceReads: ((response: Response) => void)[] = [];
  let workspace = source;
  const fetchImpl = vi.fn<typeof fetch>(async (input) => {
    const url = new URL(String(input), 'http://studio.test');
    const expected = url.searchParams.get('expected_workspace');
    switch (url.pathname) {
      case '/api/workspace/info':
        if (!url.search) return Response.json(workspace);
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
      default: return fetchLandingApp(url.pathname);
    }
  });
  const readRun = (id: string) => fetchImpl.mock.calls.map(([input]) => new URL(String(input), 'http://studio.test'))
    .filter(url => url.pathname === `/api/runs/${id}`).map(url => Object.fromEntries(url.searchParams));

  let stream: EventTarget;
  function publish(id: string) {
    const data = JSON.stringify({ run: { id }, tasks: [], milestones: [], events: [], quotas: [] });
    stream.dispatchEvent(new MessageEvent('snapshot', { data }));
  }
  vi.stubGlobal('fetch', fetchImpl);
  vi.stubGlobal('EventSource', class extends EventTarget {
    constructor() { super(); stream = this; }
    close() {}
  });

  assistantStore.setCurrentWorkspace(source);
  const { container, win: browser } = await mountApp({ location, history }, {}, createElement(Fragment, null, createElement(App),
    ...['first', 'second'].map((id) => createElement(NavigateLink, {
      key: id, locale: 'en', label: id, route: { view: 'run', runId: id, stage: 'signoff' },
      sourceWorkspace: source, verifiedWorkspace: { ...source, workspace_key: 'alpha' },
    }))));
  async function clickLink(label: string) {
    const link = collectElements(container, (el) => el.tagName === 'A' && el.textContent.trim() === label)[0];
    assert(link);
    await act(async () => {
      assert(link.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })));
      // The test DOM has no default anchor navigation.
      location.hash = link.attributes.href;
      browser.dispatchEvent(new Event('popstate'));
    });
    await act(async () => {
      browser.dispatchEvent(Object.defineProperty(new Event('hashchange'), 'isTrusted', { value: true }));
    });
  }

  try {
    const workbench = () => vi.mocked(GuidedWorkbench).mock.calls.at(-1)![0];
    expect(workbench().onChangeRun).toBeUndefined();
    await act(async () => {
      workbench().onWorkspaceLoaded!(source);
      workbench().onFollowRun('current');
    });
    expect(readRun('current')).toMatchObject([{ expected_workspace: JSON.stringify(source) }]);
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
    expect(readRun('first')).toMatchObject([{ events: 'recent', expected_workspace: JSON.stringify(source) }]);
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
    expect(readRun('second')).toHaveLength(1);
    expect(location.hash).toBe('#/run/second/signoff?ws=beta');
    const run = workbench().route;
    assert(run?.view === 'run');
    await act(async () => { workbench().onRouteChange!({ ...run, stage: 'build' }, { replace: true }); });
    const canonical = location.hash;
    expect(canonical).toBe('#/run/second/build?ws=beta');
    const visit = (hash: string, type = 'popstate') => act(async () => {
      location.hash = hash;
      browser.dispatchEvent(new Event(type));
    });
    await visit('#/settings/preferences');
    expect(workbench().route).toMatchObject({ runId: 'second', stage: 'build' });
    expect(workspaceReads).toHaveLength(5);
    await visit(canonical);
    expect(workspaceReads).toHaveLength(6);
    await visit(canonical, 'hashchange');
    expect(workspaceReads).toHaveLength(7);
    await visit(canonical);
    expect(workspaceReads).toHaveLength(8);
    await visit(canonical + '&unknown=1', 'hashchange');
    expect(workspaceReads).toHaveLength(9);
    expect(location.hash).toBe(canonical);
    await act(async () => { workspaceReads[8](Response.json({ ...target, workspace_key: 'beta' })); });
    await act(async () => { workspaceReads[5](Response.json(source)); });
    expect(location.hash).toBe(canonical);
    expect(readRun('second')).toMatchObject(Array(2).fill({ events: 'recent', expected_workspace: JSON.stringify(target) }));
  } finally {
    await act(async () => { assistantStore.setOpen(false); });
  }
});

test('inbox locator uses /api/inbox-briefing workspace_key without refreshWorkspaceInfo, and pagehide deduplicates leave', async () => {
  const item = {
    id: 'run-1|waiting_human|M1|T1', run_id: 'run-1', kind: 'waiting_human', severity: 'warning',
    title: 'Decision', message: 'Check', target: { stage: 'build', milestone_id: 'M1', task_id: 'T1' },
    created_at: 10, decision_id: 'dec-B', policy_version: 2,
  };
  const browser = hashBrowser('#/blueprint');
  const { location } = browser;
  const fetchImpl = vi.fn<typeof fetch>(async (path) => {
    switch (path) {
      case '/api/inbox-briefing': return Response.json({
        workspace: { path: '/repo', generation: 1 }, workspace_key: 'snapkey',
        inbox: { window: 20, items: [item] },
        briefing: { window: 20, cursor: { event_id: 1, at: 10 }, has_attention: true, runs: [] },
      });
      case '/api/briefing/seen': return Response.json({ cursor: { event_id: 1, at: 10 }, run_id: null });
      case '/api/workspace/info?identity=key': return Response.json({ path: '/repo', generation: 1, workspace_key: 'snapkey' });
      default:
        return String(path).startsWith('/api/runs/run-1')
          ? Response.json({ run: { id: 'run-1', status: 'WAITING_HUMAN' }, milestones: [], tasks: [], events: [] })
          : fetchLandingApp(new URL(String(path), 'http://studio.test').pathname);
    }
  });
  vi.stubGlobal('fetch', fetchImpl);
  assistantStore.setCurrentWorkspace({ path: '/repo', generation: 0 });
  const { doc, win } = await mountApp(browser);
  await act(async () => { await Promise.resolve(); });
  // Trigger visibilitychange(hidden) followed by pagehide -> only 1 leave request!
  await act(async () => {
    assistantStore.setCurrentWorkspace({ path: '/repo', generation: 1 });
    Object.assign(doc, { visibilityState: 'hidden' });
    doc.dispatchEvent(new Event('visibilitychange'));
    win.dispatchEvent(new Event('pagehide'));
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
});

test('the mobile page shows the run its address names, not the latest one, and the picker updates the address', async () => {
  const browser = hashBrowser('#/run/old/build');
  const { location } = browser;
  const workspace = { path: '/repo', generation: 1 };
  const runSources: (string | null)[] = [];
  let verify: (response: Response) => void;
  const snapshot = (id: string) => ({ run: { id, status: 'COMPLETED' }, tasks: [], milestones: [], events: [], quotas: [] });
  let source: { emit(type: string, data: unknown): void; onerror?: () => void } | undefined;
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
  const { container } = await mountApp(browser, { locale: 'zh', innerWidth: 375 });
  const shown = () => collectElements(container, (el) => el.hasAttribute('data-mobile-workbench'))[0]?.getAttribute('data-run-id');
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
});

async function openToastApp(
  hash: string,
  answer: (path: string, init?: RequestInit) => Response | undefined,
  page: { location?: { hash: string }; history?: object; matchMedia?: () => EventTarget; innerWidth?: number } = {},
) {
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => answer(path, init) ?? fetchLandingApp(path));
  const { container, unmount } = await mountApp({ location: { hash }, ...page }, { locale: 'en' });
  await act(async () => { await vi.dynamicImportSettled(); });
  const toasts = () => collectElements(container, (el) => el.className.startsWith('toast-host__item'));
  return {
    root: { unmount },
    container,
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
  const { texts, press } = await openToastApp('#/blueprint', (path) => {
    if (path === '/api/runs/latest') return Response.json({ run: null, tasks: [], milestones: [], events: [], quotas: [] });
    const url = new URL(path, 'http://localhost');
    if (!url.pathname.endsWith('archive')) return undefined;
    posts.push(url.pathname);
    workspaces.push(url.searchParams.get('expected_workspace'));
    if (broken && switched) return Response.json({ code: 'WORKSPACE_CHANGED', error: 'expired' }, { status: 409 });
    return broken ? Response.json({ error: 'disk full' }, { status: 500 }) : Response.json({ ok: true });
  });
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
});

test('a project default that could not be saved is saved again from its toast', async () => {
  const saves: unknown[] = [];
  let broken = true;
  const { container, texts, press } = await openToastApp('#/settings/workflow', (path, init) => {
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
});

test.each([false, true])('animations go by what the server says about Windows, at once or after a sign-in (signed in: %s)', async (first) => {
  let signedIn = first;
  const browser = Object.assign(new EventTarget(), { matches: false });
  await openToastApp('#/blueprint', (path) => path !== '/api/health' ? undefined
    : sessionHealth(signedIn, { system_animates: true }), { matchMedia: () => browser });
  try {
    expect(document.documentElement.dataset.motion).toBe(first ? 'full' : 'system');
    signedIn = true;
    if (!first) await signIn();
    expect(document.documentElement.dataset.motion).toBe('full');
  } finally {
    // What the server said is kept for the life of the page, until the browser notices a change.
    browser.dispatchEvent(new Event('change'));
  }
});

test.each([true, false])('a scanned code signs a phone in at most once, and never after Lock (signed in already: %s)', async (already) => {
  const actual = await vi.importActual<typeof import('./components/guided/RemoteLoginView')>('./components/guided/RemoteLoginView');
  vi.mocked(RemoteLoginView).mockImplementation(actual.RemoteLoginView);
  const [scanned, cleared] = ['&pair=WXYZ-6789-ABCD', ''].map((code) => `http://192.168.1.20/?motion=full${code}#/blueprint`);
  const location = new URL(scanned);
  const replaceState = (_state: unknown, _title: string, url: string) => { location.href = new URL(url, location).href; };
  const codes: string[] = [];
  let signedIn = already;
  const { root, container } = await openToastApp('', (path, init) => {
    if (path === '/api/health') return sessionHealth(signedIn, { remote_auth: { enabled: true, is_remote: true } });
    if (!path.startsWith('/api/remote-auth/')) return undefined;
    signedIn = path.endsWith('/login');
    if (signedIn) codes.push(JSON.parse(String(init?.body)).code);
    return Response.json({ authenticated: signedIn });
  }, { location, history: { state: null, replaceState }, innerWidth: 375 });
  const settle = () => act(async () => { await vi.dynamicImportSettled(); });
  const find = (attribute: string) => collectElements(container, (el) => el.hasAttribute(attribute))[0];
  // Something opened before the session was checked leaves the scanned address behind it in the history.
  const back = () => act(async () => { location.href = scanned; window.dispatchEvent(new Event('popstate')); });
  try {
    await settle();
    expect(codes.splice(0)).toEqual(already ? [] : ['WXYZ-6789-ABCD']);
    const signedInAt = location.href;
    await back();
    await act(async () => { (propsOf(find('data-mobile-signout')).onClick as () => void)(); });
    await settle();
    await back();
    expect(codes).toEqual([]);
    expect(find('data-remote-login') !== undefined).toBe(true);
    expect([signedInAt, location.href]).toEqual([cleared, cleared]);
  } finally {
    await act(async () => root.unmount());
    vi.mocked(RemoteLoginView).mockReset();
    vi.unstubAllGlobals();
  }
});

test('App.tsx no longer uses DOM scraper MutationObserver or node CSS selectors', () => {
  expect(appSource).not.toContain('MutationObserver');
  expect(appSource).not.toContain('.guided-relay__node--selected');
  expect(appSource).not.toContain('.node-detail-drawer__task-id');
});

test('unauthenticated run deep link preserves hash without error toast and opens after login', async () => {
  let signedIn = false;
  let workspaceInfoCalls = 0;
  let runFetchCalls = 0;
  const address = '#/run/run_1/build?ws=ws_a&decision=dec_1';
  const browser = hashBrowser(address);
  const { location } = browser;

  vi.stubGlobal('fetch', async (input: string) => {
    const url = new URL(input, 'http://studio.test');
    const path = url.pathname;
    if (path === '/api/health') return sessionHealth(signedIn);
    if (path === '/api/workspace/info') {
      workspaceInfoCalls += 1;
      return signedIn
        ? Response.json({ path: '/project-a', generation: 1, workspace_key: 'ws_a' })
        : signedOut();
    }
    if (path === '/api/runs/run_1') {
      runFetchCalls += 1;
      return signedIn
        ? Response.json({ run: { id: 'run_1', status: 'WAITING_USER' }, tasks: [], milestones: [], events: [], quotas: [] })
        : signedOut();
    }
    return fetchLandingApp(path);
  });

  const { container } = await mountApp(browser, { locale: 'zh' });
  await act(async () => { await Promise.resolve(); });

  expect(location.hash).toBe(address);
  expect(workspaceInfoCalls).toBe(0);
  expect(runFetchCalls).toBe(0);
  expect(collectElements(container, (el) => el.className.includes('toast-host__item--err'))).toEqual([]);

  signedIn = true;
  await signIn();

  expect(workspaceInfoCalls).toBeGreaterThanOrEqual(1);
  expect(runFetchCalls).toBe(1);
  expect(collectElements(container, (el) => el.className.includes('toast-host__item--err'))).toEqual([]);
  const lastWorkbenchProps = vi.mocked(GuidedWorkbench).mock.lastCall?.[0];
  expect(lastWorkbenchProps?.route).toMatchObject({ view: 'run', runId: 'run_1', stage: 'build', workspaceKey: 'ws_a' });
});

test('unauthenticated settings landing does not time out or strip query params and lands after login', async () => {
  vi.useFakeTimers();
  let signedIn = false;
  const address = '#/settings/workflow?dialog=pricing';
  const browser = hashBrowser(address);
  const { location } = browser;

  vi.stubGlobal('fetch', (path: string) => path === '/api/health' ? Promise.resolve(sessionHealth(signedIn)) : fetchLandingApp(path));

  const { container, getElementById } = await mountWithIds(browser);

  await act(async () => { await vi.advanceTimersByTimeAsync(LANDING_TIMEOUT_MS + 100); });
  expect(location.hash).toBe(address);
  expect(browser.history.replaceState).not.toHaveBeenCalled();
  expect(collectElements(container, (el) => el.className.includes('toast-host__item--err'))).toEqual([]);

  signedIn = true;
  await signIn();
  await act(async () => { await vi.dynamicImportSettled(); });
  await act(async () => { await vi.dynamicImportSettled(); });

  const target = getElementById('settings-pricing');
  assert(target);
  expect(target.getAttribute('data-location-highlight')).toBe('true');
  expect(location.hash).toBe('#/settings/workflow');
  expect(collectElements(container, (el) => el.className.includes('toast-host__item--err'))).toEqual([]);
});

test('remote login fetches server-dismissed attention fingerprints after authRequired becomes false', async () => {
  let signedIn = false;
  let dismissedFetches = 0;
  let briefingReads = 0;
  const location = { hash: '#/blueprint' };

  vi.stubGlobal('fetch', async (input: string) => {
    const path = new URL(input, 'http://studio.test').pathname;
    if (path === '/api/health') return sessionHealth(signedIn);
    if (path === '/api/attention/dismissed') {
      dismissedFetches += 1;
      return Response.json({ fingerprints: ['run_1:failed:1'] });
    }
    if (path === '/api/inbox-briefing') briefingReads += 1;
    return fetchLandingApp(path);
  });

  await mountApp({ location }, { locale: 'en' });
  await act(async () => { await Promise.resolve(); });
  expect([dismissedFetches, briefingReads]).toEqual([0, 0]);

  signedIn = true;
  await signIn();
  expect([dismissedFetches, briefingReads]).toEqual([1, 1]);
});

test('identical 5s inbox-briefing polls skip redundant AppContent re-renders while changed payloads update state', async () => {
  vi.useFakeTimers();
  assistantStore.setCurrentWorkspace({ ...inboxWorkspace, workspace_key: 'wk-a' });
  let pollCount = 0;
  let items: Array<Record<string, unknown>> = [];
  const location = { hash: '#/blueprint' };

  vi.stubGlobal('fetch', async (input: string) => {
    const path = new URL(input, 'http://studio.test').pathname;
    if (path === '/api/inbox-briefing') {
      pollCount += 1;
      return inboxBriefing(items);
    }
    return fetchLandingApp(path);
  });

  await mountApp({ location }, { locale: 'en' });
  await act(async () => { await Promise.resolve(); });

  const initialPolls = pollCount;
  expect(initialPolls).toBeGreaterThanOrEqual(1);
  const rendersAfterInitial = vi.mocked(GuidedWorkbench).mock.calls.length;

  // Identical poll response after 5s must not re-render AppContent / GuidedWorkbench.
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(pollCount).toBe(initialPolls + 1);
  expect(vi.mocked(GuidedWorkbench).mock.calls.length).toBe(rendersAfterInitial);

  // Changed poll response after another 5s must update state and re-render.
  items = [{
    run_id: 'run_changed',
    kind: 'waiting_human',
    status: 'WAITING_HUMAN',
    updated_at: 100,
    target: { stage: 'build' },
  }];
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  expect(pollCount).toBe(initialPolls + 2);
  expect(vi.mocked(GuidedWorkbench).mock.calls.length).toBeGreaterThan(rendersAfterInitial);
  const lastInbox = vi.mocked(HeaderBar).mock.lastCall?.[0]?.inbox as ReactElement<{ items: Array<{ run_id: string }> }> | undefined;
  expect(lastInbox?.props.items.map((item) => item.run_id)).toEqual(['run_changed']);
});

test('signOutRemote shows an error toast without unhandled rejection when logoutRemote fails', async () => {
  const unhandled: unknown[] = [];
  const onUnhandled = (reason: unknown) => { unhandled.push(reason); };
  const nodeProcess = (globalThis as {
    process?: {
      on(event: 'unhandledRejection', fn: (reason: unknown) => void): void;
      off(event: 'unhandledRejection', fn: (reason: unknown) => void): void;
    };
  }).process;
  nodeProcess?.on('unhandledRejection', onUnhandled);
  let healthCalls = 0;
  try {
    const { container, texts } = await openToastApp('#/blueprint', (path) => {
      if (path === '/api/health') {
        healthCalls += 1;
        return Response.json({ status: 'ok', remote_auth: { enabled: true, is_remote: true } });
      }
      if (path === '/api/remote-auth/logout') {
        return Response.json({ error: 'logout unavailable' }, { status: 500 });
      }
      return undefined;
    }, { innerWidth: 375 });
    const signOutBtn = collectElements(container, (el) => el.hasAttribute('data-mobile-signout'))[0];
    assert(signOutBtn);
    const healthBefore = healthCalls;
    await act(async () => {
      await (propsOf(signOutBtn).onClick as () => Promise<void>)();
    });
    expect(unhandled).toEqual([]);
    expect(texts()).toContain('logout unavailable');
    expect(healthCalls).toBeGreaterThan(healthBefore);
  } finally {
    nodeProcess?.off('unhandledRejection', onUnhandled);
  }
});

test('global shortcuts are disabled while locked (authRequired)', async () => {
  setTermLensOn(true);
  assistantStore.setOpen(false);
  vi.stubGlobal('fetch', (path: string) => path === '/api/health' ? Promise.resolve(signedOut()) : fetchLandingApp(path));

  const { container, win } = await mountApp({ location: { hash: '#/blueprint' } }, { locale: 'en' });
  await act(async () => { await Promise.resolve(); });

  const makeKeyEvent = (init: Record<string, unknown>) => Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), init);
  const ctrlK = makeKeyEvent({ key: 'k', code: 'KeyK', ctrlKey: true });
  const altT = makeKeyEvent({ key: 't', code: 'KeyT', altKey: true });
  const ctrlSlash = makeKeyEvent({ key: '/', code: 'Slash', ctrlKey: true });

  await act(async () => {
    win.dispatchEvent(ctrlK);
    win.dispatchEvent(altT);
    win.dispatchEvent(ctrlSlash);
  });

  expect(ctrlK.defaultPrevented).toBe(false);
  expect(altT.defaultPrevented).toBe(false);
  expect(ctrlSlash.defaultPrevented).toBe(false);
  expect(isTermLensOn()).toBe(true);
  expect(assistantStore.getSnapshot().open).toBe(false);
  expect(collectElements(container, (el) => el.className.includes('command-palette'))).toEqual([]);
});

test.each([
  [401, 'AUTH_REQUIRED'],
  [403, 'PLAINTEXT_LAN_DISABLED'],
] as const)('HTTP %i %s locks an unlocked session back to RemoteLoginView', async (status, code) => {
  vi.useFakeTimers();
  vi.mocked(RemoteLoginView).mockClear();
  let locked = false;
  vi.stubGlobal('fetch', async (input: string) => {
    const path = new URL(input, 'http://studio.test').pathname;
    if (path === '/api/health') {
      return locked
        ? Response.json({ status: 'auth_required', auth_required: true, transport_allowed: status !== 403 }, { status: 401 })
        : Response.json({ status: 'ok' });
    }
    if (path === '/api/inbox-briefing' && locked) {
      return Response.json({ code, error: 'locked' }, { status });
    }
    return fetchLandingApp(path);
  });

  await mountApp({ location: { hash: '#/blueprint' } }, { locale: 'en' });
  await act(async () => { await Promise.resolve(); });
  expect(vi.mocked(RemoteLoginView)).not.toHaveBeenCalled();

  locked = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  await act(async () => { await vi.dynamicImportSettled(); });

  expect(vi.mocked(RemoteLoginView)).toHaveBeenCalled();
  const loginProps = vi.mocked(RemoteLoginView).mock.lastCall![0];
  expect(loginProps.client.transportAllowed).toBe(status !== 403);
});

test('storage event from a sibling tab sign-out triggers session reload and locks the tab', async () => {
  vi.mocked(RemoteLoginView).mockClear();
  let locked = false;
  let healthCalls = 0;
  vi.stubGlobal('fetch', async (input: string) => {
    const path = new URL(input, 'http://studio.test').pathname;
    if (path === '/api/health') {
      healthCalls += 1;
      return locked
        ? Response.json({ status: 'auth_required', auth_required: true }, { status: 401 })
        : Response.json({ status: 'ok' });
    }
    return fetchLandingApp(path);
  });

  const { win, unmount } = await mountApp({ location: { hash: '#/blueprint' } }, { locale: 'en' });
  await act(async () => { await Promise.resolve(); });
  expect(vi.mocked(RemoteLoginView)).not.toHaveBeenCalled();

  locked = true;
  const before = healthCalls;
  await act(async () => {
    win.dispatchEvent(Object.assign(new Event('storage'), {
      key: REMOTE_AUTH_LOCK_STORAGE_KEY,
      newValue: String(Date.now()),
    }));
    await Promise.resolve();
  });
  await act(async () => { await vi.dynamicImportSettled(); });

  expect(healthCalls).toBe(before + 1);
  expect(vi.mocked(RemoteLoginView)).toHaveBeenCalled();

  // After unmount, storage events no longer trigger health checks.
  unmount();
  const afterUnmount = healthCalls;
  win.dispatchEvent(Object.assign(new Event('storage'), {
    key: REMOTE_AUTH_LOCK_STORAGE_KEY,
    newValue: String(Date.now() + 1),
  }));
  await Promise.resolve();
  expect(healthCalls).toBe(afterUnmount);
});
