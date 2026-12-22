import { act, createElement, lazy, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, expect, onTestFinished, test, vi } from 'vitest';
import App from '../App';
import { BatonApiClient, type GuidedSession } from '../api/client';
import type { CanvasWorkspaceProps } from '../components/CanvasWorkspace';
import { BottomDock, LANDING_IDS as DOCK_LANDING_IDS } from '../components/guided/BottomDock';
import SettingsContent, { SettingsCentre } from '../components/settings/SettingsCentre';
import { SettingsCentreOverlay } from '../components/settings/SettingsCentre.overlay';
import { I18nProvider } from '../i18n';
import { collectElements, TestDocument, TestElement, TestNode } from '../testSupport/reactDom';
import { ThemeProvider } from '../theme';
import type { LiveRunSnapshot } from '../types/graph';
import { parseHash } from './hashRoute';
import * as landings from './locationLanding';

// The component harness renders the workbench and dock. React Flow's viewport needs a browser.
vi.mock('../components/CanvasWorkspace', async (load) => ({
  ...await load<typeof import('../components/CanvasWorkspace')>(),
  CanvasWorkspace: ({ nodes, edges, onNodeClick, onEdgeClick }: CanvasWorkspaceProps) => [
    ...nodes.map(({ id }) => createElement('div', { key: id, className: 'react-flow__node', 'data-id': id, onClick: () => onNodeClick?.(id) })),
    ...edges.map(({ id }) => createElement('div', { key: id, className: 'react-flow__edge', 'data-id': id, onClick: () => onEdgeClick?.(id) })),
  ],
}));

// The canvas chunk loads at once unless a test sets what it waits for.
const canvasChunk = vi.hoisted((): { arrived?: Promise<void> } => ({}));
vi.mock('../components/guided/GuidedLiveCanvas', async (load) => {
  await canvasChunk.arrived;
  return load<typeof import('../components/guided/GuidedLiveCanvas')>();
});

// The sign-off chunk arrives only when a test lets it.
const signOffChunk = vi.hoisted(() => {
  let release!: () => void;
  const arrived = new Promise<void>((resolve) => { release = resolve; });
  return { arrived, release };
});
vi.mock('../components/guided/GuidedSignOffPanel', async (load) => {
  await signOffChunk.arrived;
  return load<typeof import('../components/guided/GuidedSignOffPanel')>();
});

const snapshot: LiveRunSnapshot = {
  run: { id: 'r1', status: 'RUNNING' },
  milestones: [{ id: 'M1', status: 'RUNNING' }],
  tasks: [{ id: 'T1', milestone_id: 'M1', status: 'PASSED' }],
  events: [],
  quotas: [],
};

const session: GuidedSession = {
  schema_version: 1, active_stage: 'build', workspace_path: '/repo', active_run_id: 'r1',
  brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
  workflow: { mode: null, lineup: { roles: {}, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
  open_human_gate: null, open_drawer: null,
};

let root: Root | undefined;

function setup(hash: string) {
  const document = new TestDocument();
  const container = document.createElement('div');
  document.body.appendChild(container);
  const glossary = () => collectElements(container, (el) => el.open && el.closest('dialog.glossary-drawer') === el)[0];
  Object.assign(document, {
    getElementById: (id: string) => collectElements(container, (el) => el.getAttribute('id') === id)[0] ?? null,
    querySelector: (selector: string) => selector === 'dialog.glossary-drawer[open]' ? glossary() ?? null : null,
  });
  const location = { hash };
  const state = { settingsBase: '#/blueprint' };
  const replaceState = vi.fn((_state: unknown, _title: string, next: string) => { location.hash = next; });
  const localStorage = { getItem: () => 'en', setItem: () => {} };
  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('localStorage', localStorage);
  vi.stubGlobal('window', Object.assign(new EventTarget(), {
    document, location, localStorage, setTimeout, clearTimeout, setInterval, clearInterval, HTMLIFrameElement: class HTMLIFrameElement {},
    history: { state, replaceState },
  }));
  vi.stubGlobal('EventSource', class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });
  vi.stubGlobal('fetch', async () => new Response(null, { status: 404 }));
  const register = vi.spyOn(landings, 'registerLanding');
  const mountedRoot = createRoot(container as unknown as HTMLElement);
  root = mountedRoot;
  return {
    container, glossary, location, register, replaceState, state,
    render: (node: ReactNode) => act(async () => { mountedRoot.render(node); }),
  };
}

afterEach(async () => {
  if (root) await act(async () => { root?.unmount(); });
  root = undefined;
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test('settings registers its appearance group on mount', async () => {
  const { container, register, render } = setup('#/settings/preferences?group=appearance');
  await render(createElement(ThemeProvider, null, createElement(I18nProvider, null, createElement(SettingsCentre, {
    section: 'preferences', client: new BatonApiClient(), mode: 'demo', permission: 'unsupported',
    onNavigate: vi.fn(), onClose: vi.fn(), requestPermission: async () => {}, onToast: vi.fn(),
    lineup: null, pricingWrite: { current: null },
  }))));

  expect(collectElements(container, (el) => el.getAttribute('id') === 'settings-appearance')).toHaveLength(1);
  expect(register).toHaveBeenCalledWith('settings.preferences.appearance', expect.any(Function));
});

function coldProject() {
  // Simulate child-list delivery after the DOM commit, including child-only state updates.
  const observers = new Set<() => void>();
  vi.stubGlobal('MutationObserver', class {
    constructor(private notify: () => void) {}
    observe() { observers.add(this.notify); }
    disconnect() { observers.delete(this.notify); }
  });
  for (const method of ['appendChild', 'insertBefore'] as const) {
    const original = TestNode.prototype[method];
    vi.spyOn(TestNode.prototype, method).mockImplementation(function (this: TestNode, node, before?: TestNode) {
      const added = original.call(this, node, before!);
      if (observers.size) queueMicrotask(() => observers.forEach((notify) => notify()));
      return added;
    });
  }
  const { container, render } = setup('#/settings/project');
  const scroll = vi.fn();
  const create = document.createElement.bind(document);
  vi.spyOn(document, 'createElement').mockImplementation((tag) => {
    const el = create(tag);
    el.scrollIntoView = () => scroll(el.getAttribute('id'));
    return el;
  });
  let release!: () => void;
  const wait = new Promise<void>((resolve) => { release = resolve; });
  const content = lazy(async () => { await wait; return { default: SettingsContent }; });
  const client = new BatonApiClient();
  const show = (section: 'project' | 'preferences', api = client) => render(createElement(ThemeProvider, null,
    createElement(I18nProvider, null, createElement(SettingsCentreOverlay, {
      content, section, client: api, mode: 'local', permission: 'unsupported', onNavigate: vi.fn(),
      onClose: vi.fn(), requestPermission: async () => {}, onToast: vi.fn(), lineup: null, pricingWrite: { current: null },
    }))));
  return { container, client, show, render, scroll, release, observers };
}

test.each(['stay', 'section', 'project', 'close'])('cold diagnosis navigation: %s', async (action) => {
  const { container, show, render, scroll, release } = coldProject();
  await show('project');
  const diagnosis = collectElements(container, (el) => el.getAttribute('class') === 'settings-subnav__item')[2];
  act(() => { diagnosis.dispatchEvent(new Event('click', { bubbles: true })); });
  expect(scroll).not.toHaveBeenCalled();
  if (action === 'section') { await show('preferences'); await show('project'); }
  if (action === 'project') await show('project', new BatonApiClient());
  if (action === 'close') { await render(null); await show('project'); }
  await act(async () => { release(); });
  expect(scroll.mock.calls).toEqual(action === 'stay' ? [['settings-diagnosis']] : []);
});

test.each(['content first', 'roles first', 'section', 'project', 'close', 'newer click'])(
  'pending role navigation: %s', async (action) => {
    const { container, client, show, render, scroll, release, observers } = coldProject();
    let ready!: () => void;
    const roles = new Promise<void>((resolve) => { ready = resolve; });
    vi.spyOn(client, 'getRolesConfig').mockImplementation(async () => {
      await roles;
      return {
        config_path: '/test/baton.toml', budget_profile: 'balanced', model_catalog: [], roles: {}, providers: {},
        limits: { max_invocations: 10, max_model_minutes: 0, max_reported_cost_usd: 0 },
        policies: { approval_policy: { gates: ['final_merge'], preset: 'custom' } },
      };
    });
    await show('project');
    const initialObservers = observers.size;
    const buttons = collectElements(container, (el) => el.getAttribute('class') === 'settings-subnav__item');
    act(() => { buttons[1].dispatchEvent(new Event('click', { bubbles: true })); });
    expect(scroll).not.toHaveBeenCalled();
    if (action === 'newer click') act(() => { buttons[2].dispatchEvent(new Event('click', { bubbles: true })); });
    if (action === 'section') { await show('preferences'); await show('project'); }
    if (action === 'project') await show('project', new BatonApiClient());
    if (action === 'close') { await render(null); await show('project'); }
    if (action !== 'roles first') await act(async () => { release(); });
    await act(async () => { ready(); });
    const expected = action === 'newer click' ? [['settings-diagnosis']]
      : action.endsWith('first') ? [['settings-roles']] : [];
    expect(scroll.mock.calls).toEqual(expected);
    if (action === 'roles first') await act(async () => { release(); });
    await show('project');
    expect(scroll.mock.calls).toEqual(expected);
    expect(observers.size).toBe(initialObservers);
  },
);

test('a cold settings deep link highlights its group and consumes the address once', async () => {
  const { container, render, replaceState, state } = setup('#/settings/preferences?group=appearance');
  await render(createElement(App));
  await act(async () => { await vi.dynamicImportSettled(); });
  const [group] = collectElements(container, (el) => el.getAttribute('id') === 'settings-appearance');
  expect(group?.getAttribute('data-location-highlight')).toBe('true');
  expect(replaceState.mock.calls).toEqual([[state, '', '#/settings/preferences']]);
});

/** Serves a paused run and gives the shared test DOM the one selector method it lacks. */
function pausedRun() {
  const prototype = TestElement.prototype as { querySelector?(selector: string): TestElement | null };
  prototype.querySelector = function (this: TestElement, selector: string) { return this.querySelectorAll(selector)[0] ?? null; };
  onTestFinished(() => { delete prototype.querySelector; });
  const requests = vi.fn();
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    requests(`${init?.method ?? 'GET'} ${path}`);
    if (path === '/api/health') return Response.json({ status: 'ok' });
    if (path === '/api/guided/session') return Response.json({ session });
    if (path === '/api/runs/r1') return Response.json({ ...snapshot, run: { id: 'r1', status: 'PAUSED' } });
    if (path === '/api/runs/r1/handoffs') return Response.json({ handoffs: [], receipts: [] });
    return new Response(null, { status: 404 });
  });
  return requests;
}

test('the drawer, dock and main action work while the canvas loads; then the landing reaches its node', async () => {
  let release!: () => void;
  canvasChunk.arrived = new Promise<void>((resolve) => { release = resolve; });
  onTestFinished(() => { canvasChunk.arrived = undefined; });
  const { container, location, render } = setup('#/run/r1/build?task=T1&dock=gates');
  const requests = pausedRun();
  const all = (selector: string) => container.querySelectorAll(selector);
  const click = (el: TestElement | undefined) => {
    assert(el);
    return act(async () => { el.dispatchEvent(new Event('click', { bubbles: true })); });
  };
  const panel = () => all('.context-drawer__panel').filter((el) => !el.hasAttribute('hidden')).map((el) => el.getAttribute('data-panel'));
  await render(createElement(App));
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });

  const [loading] = all('[data-canvas-loading]');
  expect(loading?.parentNode).toBe(all('.guided-workbench__canvas')[0]);
  expect(loading.textContent).toBe('Loading run r1...');
  expect(all('.react-flow__node')).toHaveLength(0);
  expect(panel()).toEqual(['task']);
  expect(location.hash).toBe('#/run/r1/build?task=T1&dock=gates');
  // The dock's own landing in the same address does not wait for the canvas.
  expect(all('[data-tab="gates"]')[0]?.getAttribute('data-location-highlight')).toBe('true');
  await click(all('.bottom-dock__toggle')[0]);
  expect(all('[data-tab="gates"]')).toHaveLength(0);
  await click(all('[data-primary="true"]')[0]);
  expect(requests).toHaveBeenCalledWith('POST /api/runs/r1/control');

  release();
  await act(async () => { await vi.dynamicImportSettled(); });
  expect(all('[data-canvas-loading]')).toHaveLength(0);
  const byId = (id: string) => all('.react-flow__node,.react-flow__edge').find((el) => el.getAttribute('data-id') === id);
  expect(byId('live-task-T1')?.getAttribute('data-location-highlight')).toBe('true');
  expect(location.hash).toBe('#/run/r1/build');
  await click(byId('live-ms-M1'));
  expect(panel()).toEqual(['node']);
  await click(byId('live-edge-live-planner-to-live-task-T1'));
  expect(panel()).toEqual(['handoff']);
});

test('Build registers task landings and the App dispatches a corrected address once the run is shown', async () => {
  const source = '#/run/r1/signoff?section=evidence&criterion=2&dock=gates';
  const canonical = '#/run/r1/build?dock=gates';
  const { container, location, register, render, replaceState, state } = setup(source);
  let resolveRun!: (run: LiveRunSnapshot) => void;
  const run = new Promise<LiveRunSnapshot>((resolve) => { resolveRun = resolve; });
  vi.stubGlobal('fetch', async (path: string) => {
    switch (path) {
      case '/api/health': return Response.json({ status: 'ok' });
      case '/api/guided/session': return Response.json({ session });
      case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
      case '/api/runs': return Response.json({ runs: [] });
      case '/api/runs/r1': return Response.json(await run);
      case '/api/runs/r1/handoffs': return Response.json({ handoffs: [], receipts: [] });
      case '/api/inbox': return Response.json({ window: 20, items: [] });
      case '/api/briefing': return Response.json({ window: 20, cursor: null, has_attention: false, runs: [] });
      default: return new Response(null, { status: 404 });
    }
  });
  const dispatch = vi.spyOn(landings, 'dispatchLanding');
  await render(createElement(App));
  expect(location.hash).toBe(source);
  expect(dispatch).not.toHaveBeenCalled();

  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  await act(async () => { resolveRun(snapshot); });
  expect(collectElements(container, (el) => el.getAttribute('data-step') === 'live')).toHaveLength(1);
  expect(register).toHaveBeenCalledWith('run.build.task', expect.any(Function));
  expect(dispatch).toHaveBeenCalledExactlyOnceWith(parseHash(canonical), { local: true, onLab: false }, 9000);
  expect(replaceState.mock.calls).toEqual([[state, '', canonical], [state, '', '#/run/r1/build']]);
  const [tab] = collectElements(container, (el) => el.getAttribute('data-tab') === 'gates');
  assert(tab);
  expect(tab.getAttribute('aria-selected')).toBe('true');
  expect(tab.getAttribute('data-location-highlight')).toBe('true');
});

test('the mounted dock registers the tabs for both run stages', async () => {
  const { register, render } = setup('#/run/r1/build');
  await render(createElement(BottomDock, {
    runId: 'r1', snapshot, receipts: [], locale: 'en', loadArtifact: vi.fn(),
  }));

  expect(register.mock.calls.map(([id]) => id)).toEqual([...DOCK_LANDING_IDS]);
});

test('the App registers the glossary overlay and highlights its requested term', async () => {
  const { glossary, register, render } = setup('#/blueprint?overlay=glossary&term=rfc');
  await render(createElement(App));
  await act(async () => { await vi.dynamicImportSettled(); });

  expect(register).toHaveBeenCalledWith('overlay.glossary', expect.any(Function));
  expect(register).toHaveBeenCalledWith('overlay.glossary.term', expect.any(Function));
  expect(glossary()?.getAttribute('data-glossary-term')).toBe('rfc');
  expect(glossary()?.getAttribute('data-location-highlight')).toBe('true');
});

test('an export-case address waits for the lazy dialog, highlights it and is consumed once', async () => {
  const { container, location, render, replaceState } = setup('#/run/r1/build?dialog=export-case');
  // The shared test DOM only has querySelectorAll.
  const prototype = TestElement.prototype as { querySelector?(selector: string): TestElement | null };
  prototype.querySelector = function (this: TestElement, selector: string) { return this.querySelectorAll(selector)[0] ?? null; };
  onTestFinished(() => { delete prototype.querySelector; });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/health') return Response.json({ status: 'ok' });
    if (path === '/api/guided/session') return Response.json({ session });
    if (path === '/api/runs/r1') return Response.json(snapshot);
    return new Response(null, { status: 404 });
  });
  await render(createElement(App));
  await act(async () => { await vi.dynamicImportSettled(); });
  const [body] = collectElements(container, (el) => el.className.includes('transfer-export-case-body'));
  expect(body?.getAttribute('data-location-highlight')).toBe('true');
  expect(location.hash).toBe('#/run/r1/build');
  expect(replaceState).toHaveBeenCalledOnce();
});

test('a sign-off address waits for the lazy page, highlights its section and is consumed once', async () => {
  const { container, location, render, replaceState } = setup('#/run/r1/signoff?section=evidence');
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/health') return Response.json({ status: 'ok' });
    if (path === '/api/guided/session') return Response.json({ session: { ...session, active_stage: 'signoff' } });
    if (path === '/api/runs/r1') return Response.json({ ...snapshot, run: { id: 'r1', status: 'READY_FOR_FINAL_GATE' } });
    return new Response(null, { status: 404 });
  });
  const section = () => collectElements(container, (el) => el.getAttribute('id') === 'signoff-evidence')[0];
  await render(createElement(App));
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(collectElements(container, (el) => el.getAttribute('data-step') === 'signoff')).toHaveLength(1);
  expect(section()).toBeUndefined();
  expect(location.hash).toBe('#/run/r1/signoff?section=evidence');

  signOffChunk.release();
  await act(async () => { await vi.dynamicImportSettled(); });
  expect(section()?.getAttribute('data-location-highlight')).toBe('true');
  expect(location.hash).toBe('#/run/r1/signoff');
  expect(replaceState).toHaveBeenCalledOnce();
});

test('a canvas that cannot load leaves the drawer and the dock in place', async () => {
  const { container, location, render } = setup('#/run/r1/build?task=T1');
  pausedRun();
  // A fresh workbench, because React keeps the outcome of the first load.
  vi.resetModules();
  vi.doMock('../components/guided/GuidedLiveCanvas', () => { throw new Error('chunk missing'); });
  onTestFinished(() => { vi.doUnmock('../components/guided/GuidedLiveCanvas'); });
  const { default: FreshApp } = await import('../App');
  await render(createElement(FreshApp));
  await act(async () => { await vi.dynamicImportSettled(); });
  const [canvas] = container.querySelectorAll('.guided-workbench__canvas');
  expect(canvas.textContent).toBe('Could not load the canvas. Reload the page to try again.');
  expect(canvas.getAttribute('data-location-highlight')).toBe('true');
  expect(container.querySelectorAll('.bottom-dock__toggle')).toHaveLength(1);
  expect(container.querySelectorAll('.context-drawer__panel')).not.toHaveLength(0);
  expect(location.hash).toBe('#/run/r1/build');
});
