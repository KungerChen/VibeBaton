import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import App from './App';
import {
  BatonApiClient,
  emptySceneTable,
  type BriefingResponse,
  type GuidedSession,
  type SceneModeResponse,
  type SceneTable,
} from './api/client';
import * as guidedBarrel from './components/guided';
import { closeAllOverlays, openExclusiveOverlay } from './lib/overlay';
import { dispatchWorkspaceChanged } from './lib/workspaceEvents';
import { collectElements, TestDocument, TestNode, type TestElement } from './testSupport/reactDom';

vi.mock('./components/CanvasWorkspace', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./components/CanvasWorkspace')>()),
  CanvasWorkspace: () => null,
}));
vi.mock('./components/lab/LabHost', () => ({
  LabHost: () => null,
}));

function makeSceneResponse(overrides: Partial<SceneModeResponse> = {}): SceneModeResponse {
  const table: SceneTable = emptySceneTable();
  table.frontend_core = {
    review: ['claude_sub:claude-fable-5-2@high'],
    execute: ['claude_sub:claude-opus-5-5@high'],
  };
  return {
    state: 'unset',
    customized: false,
    eligible: true,
    usable_models: 6,
    families: 3,
    min_models: 4,
    min_families: 2,
    recommended: { table, sources: {}, ranking_as_of: null },
    table,
    adjustments: [],
    options: [],
    ...overrides,
  };
}

const EMPTY_BRIEFING: BriefingResponse = {
  window: 20,
  cursor: null,
  has_attention: false,
  runs: [],
};

let root: Root | undefined;

afterEach(async () => {
  await act(async () => {
    closeAllOverlays();
    root?.unmount();
  });
  root = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function setupDomEnv(hash = '#/blueprint') {
  const doc = new TestDocument();
  const augmentedDoc = Object.assign(doc, {
    visibilityState: 'visible' as DocumentVisibilityState,
    querySelectorAll: (sel: string) => doc.body.querySelectorAll(sel),
    getElementById: (id: string) => collectElements(doc, (el) => el.getAttribute('id') === id)[0] ?? null,
  });
  const stored = new Map<string, string>([
    ['vibebaton.locale', 'en'],
    ['vibebaton.motion', 'system'],
  ]);
  const localStorage = {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => stored.set(key, value),
    removeItem: (key: string) => stored.delete(key),
  };
  const location = { hash, search: '' };
  const win = Object.assign(new TestNode(0, 'window'), {
    localStorage,
    HTMLIFrameElement: class {},
    location,
    setInterval,
    clearInterval,
    matchMedia: () => ({ matches: true }),
    history: {
      state: null as unknown,
      pushState(state: unknown, _: string, next: string) {
        this.state = state;
        location.hash = next;
        win.dispatchEvent(new Event('hashchange'));
      },
      replaceState(state: unknown, _: string, next: string) {
        this.state = state;
        location.hash = next;
        win.dispatchEvent(new Event('hashchange'));
      },
      back() {
        location.hash = '#/blueprint';
        win.dispatchEvent(new Event('hashchange'));
      },
    },
  });
  win.appendChild(doc);
  vi.stubGlobal('window', win);
  vi.stubGlobal('localStorage', localStorage);
  vi.stubGlobal('document', augmentedDoc);
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

  const container = doc.createElement('div');
  doc.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  return { doc: augmentedDoc, win, container, location };
}

function stubBaseApis(mode: 'local' | 'demo' = 'local') {
  const session: GuidedSession = {
    schema_version: 1,
    active_stage: 'blueprint',
    active_run_id: null,
    workspace_path: '/repo',
    open_human_gate: null,
    open_drawer: null,
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: {
      mode: 'overnight',
      lineup: { roles: { brainstorm_and_final_gate: 'codex_sub' }, model_overrides: {} },
      preset: null,
      panel_enabled: false,
      launch_request_id: null,
    },
  };
  const api = BatonApiClient.prototype;
  vi.spyOn(api, 'init').mockResolvedValue(mode);
  vi.spyOn(api, 'getGuidedSession').mockResolvedValue(session);
  vi.spyOn(api, 'saveGuidedSession').mockResolvedValue(session);
  vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
  vi.spyOn(api, 'getInbox').mockResolvedValue({ items: [], window: 20 });
  vi.spyOn(api, 'getBriefing').mockResolvedValue(EMPTY_BRIEFING);
  vi.spyOn(api, 'recordBriefingLeave').mockImplementation(() => {});
  vi.spyOn(api, 'listRuns').mockResolvedValue([]);
  vi.spyOn(api, 'getWorkspaceInfo').mockResolvedValue({
    path: '/repo',
    is_git_repo: true,
    branch: 'main',
    has_commits: true,
    has_rfc: true,
    generation: 1,
  });
  vi.spyOn(api, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [], tags: [] });
  vi.spyOn(api, 'scanCliRegistry').mockResolvedValue({
    scan: { drivers: [], http_api_keys_present: [], scanned_at: 1 },
    lineup: { ready: false, source: 'cli', roles: {}, notes_en: '', notes_zh: '' },
  });
  vi.spyOn(api, 'getL0Models').mockResolvedValue({ models: [], auto_selected: null });
  vi.spyOn(api, 'getRolesConfig').mockResolvedValue({
    roles: {},
    providers: {},
    budget_profile: 'balanced',
  } as unknown as Awaited<ReturnType<BatonApiClient['getRolesConfig']>>);
  vi.spyOn(api, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: null });
  return api;
}

async function flush() {
  for (let i = 0; i < 4; i++) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

function findOffer(container: TestElement): TestElement | undefined {
  return collectElements(container, (el) => el.attributes['data-scene-offer'] === 'true')[0];
}

describe('App scene mode integration', () => {
  test('fetches once in local mode and shows offer only for unset + eligible; hides for on, off, ineligible, failure, or demo mode', async () => {
    // 1. unset + eligible -> shows offer
    {
      const env = setupDomEnv('#/blueprint');
      const api = stubBaseApis('local');
      const getSpy = vi.spyOn(api, 'getSceneMode').mockResolvedValue(makeSceneResponse({ state: 'unset', eligible: true }));
      await act(async () => { root!.render(createElement(App)); });
      await flush();
      expect(getSpy).toHaveBeenCalledTimes(1);
      expect(findOffer(env.container)).toBeDefined();
      act(() => root?.unmount());
      root = undefined;
      vi.restoreAllMocks();
    }

    // 2. on, off, ineligible, failure -> no offer
    for (const variant of [
      () => Promise.resolve(makeSceneResponse({ state: 'on', eligible: true })),
      () => Promise.resolve(makeSceneResponse({ state: 'off', eligible: true })),
      () => Promise.resolve(makeSceneResponse({ state: 'unset', eligible: false })),
      () => Promise.reject(new Error('network error')),
    ]) {
      const env = setupDomEnv('#/blueprint');
      const api = stubBaseApis('local');
      vi.spyOn(api, 'getSceneMode').mockImplementation(variant);
      await act(async () => { root!.render(createElement(App)); });
      await flush();
      expect(findOffer(env.container)).toBeUndefined();
      act(() => root?.unmount());
      root = undefined;
      vi.restoreAllMocks();
    }

    // 3. demo mode -> does not call getSceneMode and does not show offer
    {
      const env = setupDomEnv('#/blueprint');
      const api = stubBaseApis('demo');
      const getSpy = vi.spyOn(api, 'getSceneMode');
      await act(async () => { root!.render(createElement(App)); });
      await flush();
      expect(getSpy).not.toHaveBeenCalled();
      expect(findOffer(env.container)).toBeUndefined();
    }
  });

  test('suppresses offer while settings or another overlay/confirm is open without closing that overlay, and shows offer after settings closes and refetches', async () => {
    // A. Another exclusive overlay is open when fetch completes -> neither shows offer nor closes that overlay
    {
      const env = setupDomEnv('#/blueprint');
      const api = stubBaseApis('local');
      vi.spyOn(api, 'getSceneMode').mockResolvedValue(makeSceneResponse({ state: 'unset', eligible: true }));
      const closeOther = vi.fn();
      openExclusiveOverlay('existing-overlay', closeOther);

      await act(async () => { root!.render(createElement(App)); });
      await flush();
      expect(findOffer(env.container)).toBeUndefined();
      expect(closeOther).not.toHaveBeenCalled();

      await act(async () => {
        closeAllOverlays();
        root?.unmount();
      });
      root = undefined;
      vi.restoreAllMocks();
    }

    // B. A confirm element (data-confirm-open="true") is open -> suppressed
    {
      const env = setupDomEnv('#/blueprint');
      const confirmNode = env.doc.createElement('div');
      confirmNode.setAttribute('data-confirm-open', 'true');
      env.doc.body.appendChild(confirmNode);
      const api = stubBaseApis('local');
      vi.spyOn(api, 'getSceneMode').mockResolvedValue(makeSceneResponse({ state: 'unset', eligible: true }));

      await act(async () => { root!.render(createElement(App)); });
      await flush();
      expect(findOffer(env.container)).toBeUndefined();

      env.doc.body.removeChild(confirmNode);
      act(() => root?.unmount());
      root = undefined;
      vi.restoreAllMocks();
    }

    // C. Settings is open when first fetch completes -> hidden; after closing settings, refetch completes and offer appears
    {
      const env = setupDomEnv('#/settings/preferences');
      const api = stubBaseApis('local');
      const getSpy = vi.spyOn(api, 'getSceneMode').mockResolvedValue(makeSceneResponse({ state: 'unset', eligible: true }));

      await act(async () => { root!.render(createElement(App)); });
      await flush();
      expect(findOffer(env.container)).toBeUndefined();

      await act(async () => {
        env.location.hash = '#/blueprint';
        env.win.dispatchEvent(new Event('hashchange'));
      });
      await flush();
      expect(getSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
      expect(findOffer(env.container)).toBeDefined();
    }
  });

  test('passes sceneTable to GuidedWorkbench when state is on, preserves it on a later failed refetch, and discards stale earlier responses', async () => {
    const env = setupDomEnv('#/blueprint');
    const api = stubBaseApis('local');
    const workbenchSpy = vi.spyOn(guidedBarrel, 'GuidedWorkbench');

    let resolveFirst!: (val: SceneModeResponse) => void;
    let resolveSecond!: (val: SceneModeResponse) => void;
    const firstPromise = new Promise<SceneModeResponse>((resolve) => { resolveFirst = resolve; });
    const secondPromise = new Promise<SceneModeResponse>((resolve) => { resolveSecond = resolve; });

    const onResponse = makeSceneResponse({ state: 'on' });
    const offResponse = makeSceneResponse({ state: 'off' });

    const getSpy = vi.spyOn(api, 'getSceneMode')
      .mockReturnValueOnce(firstPromise)
      .mockReturnValueOnce(secondPromise)
      .mockRejectedValueOnce(new Error('transient read failure'));

    await act(async () => { root!.render(createElement(App)); });
    await flush();

    // Trigger a second fetch before the first resolves
    await act(async () => {
      dispatchWorkspaceChanged({ path: '/repo', generation: 2 });
    });
    expect(getSpy).toHaveBeenCalledTimes(2);

    // Resolve second ('on') first -> GuidedWorkbench gets onResponse.table
    await act(async () => { resolveSecond(onResponse); });
    await flush();
    expect(workbenchSpy.mock.lastCall?.[0].sceneTable).toEqual(onResponse.table);

    // Now resolve stale first ('off') -> discarded, sceneTable stays onResponse.table
    await act(async () => { resolveFirst(offResponse); });
    await flush();
    expect(workbenchSpy.mock.lastCall?.[0].sceneTable).toEqual(onResponse.table);

    // Trigger third fetch which rejects -> sceneTable STILL stays onResponse.table
    await act(async () => {
      dispatchWorkspaceChanged({ path: '/repo', generation: 3 });
    });
    await flush();
    expect(getSpy).toHaveBeenCalledTimes(3);
    expect(workbenchSpy.mock.lastCall?.[0].sceneTable).toEqual(onResponse.table);

    assert(env.container);
  });

  test('updates persistent sceneTable immediately via onSceneModeUpdated and discards stale in-flight fetches', async () => {
    setupDomEnv('#/blueprint');
    const api = stubBaseApis('local');
    const workbenchSpy = vi.spyOn(guidedBarrel, 'GuidedWorkbench');

    const initial = makeSceneResponse({ state: 'on', customized: true });
    const upgradedTable = emptySceneTable();
    upgradedTable.frontend_core = {
      review: ['claude_sub:claude-fable-5-3@high'],
      execute: ['claude_sub:claude-opus-5-5@high'],
    };
    const upgraded = makeSceneResponse({ state: 'on', customized: true, table: upgradedTable });

    let resolveStale!: (val: SceneModeResponse) => void;
    const stalePromise = new Promise<SceneModeResponse>((resolve) => { resolveStale = resolve; });

    vi.spyOn(api, 'getSceneMode')
      .mockResolvedValueOnce(initial)
      .mockReturnValueOnce(stalePromise);

    await act(async () => { root!.render(createElement(App)); });
    await flush();
    expect(workbenchSpy.mock.lastCall?.[0].sceneTable).toEqual(initial.table);

    // Start an in-flight refetch carrying old table
    await act(async () => { dispatchWorkspaceChanged({ path: '/repo', generation: 2 }); });
    await flush();

    // GuidedWorkbench applies a custom scene upgrade and notifies App
    const onSceneModeUpdated = workbenchSpy.mock.lastCall?.[0].onSceneModeUpdated;
    expect(typeof onSceneModeUpdated).toBe('function');
    await act(async () => { onSceneModeUpdated?.(upgraded); });
    await flush();
    expect(workbenchSpy.mock.lastCall?.[0].sceneTable).toEqual(upgraded.table);

    // Resolving the earlier in-flight fetch must not revert App's upgraded sceneTable
    await act(async () => { resolveStale(initial); });
    await flush();
    expect(workbenchSpy.mock.lastCall?.[0].sceneTable).toEqual(upgraded.table);
  });

  test('preserves skipped upgrade fingerprints across mobile viewport switches until App unmounts', async () => {
    const env = setupDomEnv('#/blueprint');
    (env.win as { innerWidth?: number }).innerWidth = 1200;
    const api = stubBaseApis('local');
    vi.spyOn(api, 'getSceneMode').mockResolvedValue(makeSceneResponse({ state: 'off' }));
    const workbenchSpy = vi.spyOn(guidedBarrel, 'GuidedWorkbench');

    await act(async () => { root!.render(createElement(App)); });
    await flush();
    const initialSession = workbenchSpy.mock.lastCall?.[0].upgradeSession;
    expect(initialSession?.skipped.has('fp-sol-63')).toBe(false);

    await act(async () => { initialSession?.onSkip(['fp-sol-63']); });
    expect(workbenchSpy.mock.lastCall?.[0].upgradeSession?.skipped.has('fp-sol-63')).toBe(true);

    // Narrow viewport unmounts GuidedWorkbench and shows MobileWorkbench.
    (env.win as { innerWidth?: number }).innerWidth = 500;
    await act(async () => { env.win.dispatchEvent(new Event('resize')); });
    await flush();
    const callsWhileMobile = workbenchSpy.mock.calls.length;

    // Restoring desktop width remounts GuidedWorkbench with the same skipped set while higher versions remain unskipped.
    (env.win as { innerWidth?: number }).innerWidth = 1200;
    await act(async () => { env.win.dispatchEvent(new Event('resize')); });
    await flush();
    expect(workbenchSpy.mock.calls.length).toBeGreaterThan(callsWhileMobile);
    const restoredSession = workbenchSpy.mock.lastCall?.[0].upgradeSession;
    expect(restoredSession?.skipped.has('fp-sol-63')).toBe(true);
    expect(restoredSession?.skipped.has('fp-sol-64')).toBe(false);

    // Reopening Studio (fresh App mount) clears the in-memory skipped set.
    await act(async () => { root?.unmount(); });
    root = undefined;
    const reopenedEnv = setupDomEnv('#/blueprint');
    (reopenedEnv.win as { innerWidth?: number }).innerWidth = 1200;
    await act(async () => { root!.render(createElement(App)); });
    await flush();
    expect(workbenchSpy.mock.lastCall?.[0].upgradeSession?.skipped.has('fp-sol-63')).toBe(false);
  });
});
