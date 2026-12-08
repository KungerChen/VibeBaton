import { act, createElement, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, expect, test, vi } from 'vitest';
import App from '../App';
import { BatonApiClient, type GuidedSession } from '../api/client';
import { BottomDock, LANDING_IDS as DOCK_LANDING_IDS } from '../components/guided/BottomDock';
import { SettingsCentre } from '../components/settings/SettingsCentre';
import { I18nProvider } from '../i18n';
import { collectElements, TestDocument } from '../testSupport/reactDom';
import { ThemeProvider } from '../theme';
import type { LiveRunSnapshot } from '../types/graph';
import { parseHash } from './hashRoute';
import * as landings from './locationLanding';

// The component harness renders the workbench and dock. React Flow's viewport needs a browser.
vi.mock('../components/CanvasWorkspace', async (load) => ({
  ...await load<typeof import('../components/CanvasWorkspace')>(),
  CanvasWorkspace: () => null,
}));

const snapshot: LiveRunSnapshot = {
  run: { id: 'r1', status: 'RUNNING' },
  milestones: [{ id: 'M1', status: 'RUNNING' }],
  tasks: [{ id: 'T1', milestone_id: 'M1', status: 'PASSED' }],
  events: [],
  quotas: [],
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
    document, location, localStorage, setInterval, clearInterval, HTMLIFrameElement: class HTMLIFrameElement {},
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

test('Build registers task landings and the App dispatches a corrected address once the run is shown', async () => {
  const source = '#/run/r1/signoff?section=evidence&criterion=2&dock=gates';
  const canonical = '#/run/r1/build?dock=gates';
  const { container, location, register, render, replaceState, state } = setup(source);
  const session: GuidedSession = {
    schema_version: 1, active_stage: 'build', workspace_path: '/repo', active_run_id: 'r1',
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: { mode: null, lineup: { roles: {}, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
    open_human_gate: null, open_drawer: null,
  };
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

  expect(register).toHaveBeenCalledWith('overlay.glossary', expect.any(Function));
  expect(register).toHaveBeenCalledWith('overlay.glossary.term', expect.any(Function));
  expect(glossary()?.getAttribute('data-glossary-term')).toBe('rfc');
  expect(glossary()?.getAttribute('data-location-highlight')).toBe('true');
});
