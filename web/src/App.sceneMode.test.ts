import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import App from './App';
import {
  BatonApiClient,
  emptySceneTable,
  type BriefingResponse,
  type SceneModeResponse,
  type SceneTable,
} from './api/client';
import { assistantStore } from './components/assistant/assistantStore';
import * as guidedBarrel from './components/guided';
import { closeAllOverlays, openExclusiveOverlay } from './lib/overlay';
import { dispatchWorkspaceChanged } from './lib/workspaceEvents';
import { collectElements, TestDocument, TestNode, type TestElement } from './testSupport/reactDom';

vi.mock('./components/guided', async importOriginal => ({
  ...await importOriginal<typeof guidedBarrel>(),
  GuidedWorkbench: (props: Parameters<typeof guidedBarrel.GuidedWorkbench>[0]) =>
    createElement('section', { 'data-launch': 'true' }, props.sceneOffer),
}));
vi.mock('./components/lab/LabHost', () => ({ LabHost: () => null }));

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
  const api = BatonApiClient.prototype;
  vi.spyOn(api, 'init').mockResolvedValue(mode);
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
  const workspace = { path: '/repo', generation: 1 };
  async function mountOffer(mode: 'local' | 'demo' = 'local', hash = '#/blueprint', confirm = false) {
    const env = setupDomEnv(hash);
    if (confirm) {
      const node = env.doc.createElement('div');
      node.setAttribute('data-confirm-open', 'true');
      env.doc.body.appendChild(node);
    }
    const api = stubBaseApis(mode);
    assistantStore.noteLoadedWorkspace(workspace);
    const read = vi.spyOn(api, 'getSceneMode').mockResolvedValue(makeSceneResponse());
    const save = vi.spyOn(api, 'updateSceneMode');
    await act(async () => root!.render(createElement(App)));
    const offer = () => findOffer(env.container);
    const click = (action: string) => act(async () => {
      const [button] = collectElements(offer()!, el => el.getAttribute('data-action') === 'scene-' + action);
      button.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    });
    const go = (hash: string) => act(async () => {
      env.location.hash = hash;
      env.win.dispatchEvent(new Event('hashchange'));
    });
    return { read, save, offer, click, go };
  }

  test('demo skips scene discovery', async () => {
    const { read, offer } = await mountOffer('demo');
    expect(read).not.toHaveBeenCalled();
    expect(offer()).toBeUndefined();
  });

  test.each(['on', 'off'] as const)('inline %s retries after failure with workspace identity', async state => {
    const { read, save, offer, click } = await mountOffer();
    expect(read).toHaveBeenCalledTimes(1);
    expect((offer()?.parentNode as TestElement)?.getAttribute('data-launch')).toBe('true');
    save.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(makeSceneResponse({ state }));
    await click(state);
    expect(collectElements(offer()!, el => el.hasAttribute('data-scene-offer-error'))).toHaveLength(1);
    await click(state);
    expect(save).toHaveBeenLastCalledWith({ state, expected_workspace: workspace });
    expect(offer()).toBeUndefined();
  });

  test('leaving hides the card, eligibility refreshes and dismissal survives a same-project refresh', async () => {
    const { read, offer, click, go, save } = await mountOffer();
    await go('#/lab');
    expect(offer()).toBeUndefined();
    await go('#/blueprint');
    expect(offer()).toBeDefined();
    const refresh = async () => { await go('#/settings/preferences'); await go('#/blueprint'); };
    for (const response of [makeSceneResponse({ eligible: false }), makeSceneResponse({ state: 'on' }), makeSceneResponse({ state: 'off' })]) {
      read.mockResolvedValueOnce(response);
      await refresh();
      expect(offer()).toBeUndefined();
    }
    await refresh();
    await click('hide');
    await refresh();
    expect(offer()).toBeUndefined();
    expect(save).not.toHaveBeenCalled();
  });

  test('a late write cannot replace another workspace recommendation', async () => {
    const { offer, save, click } = await mountOffer();
    let finish!: (value: SceneModeResponse) => void;
    save.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await click('on');
    await act(async () => dispatchWorkspaceChanged({ path: '/other', generation: 2 }));
    await act(async () => finish(makeSceneResponse({ state: 'on' })));
    expect(offer()).toBeDefined();
  });

  test('discovery leaves another exclusive overlay open', async () => {
    const closeOther = vi.fn();
    openExclusiveOverlay('existing-overlay', closeOther);
    const { offer } = await mountOffer();
    expect(offer()).toBeUndefined();
    expect(closeOther).not.toHaveBeenCalled();
  });

  test('discovery respects an open confirmation', async () => {
    const { offer } = await mountOffer('local', '#/blueprint', true);
    expect(offer()).toBeUndefined();
  });

  test('settings suppresses the card until returning to the blueprint', async () => {
    const { offer, read, go } = await mountOffer('local', '#/settings/preferences');
    expect(offer()).toBeUndefined();
    await go('#/blueprint');
    expect(read).toHaveBeenCalledTimes(2);
    expect(offer()).toBeDefined();
  });

  test('a workspace switch clears old eligibility even when discovery fails', async () => {
    const { offer, read } = await mountOffer();
    expect(offer()).toBeDefined();
    read.mockRejectedValueOnce(new Error('offline'));
    await act(async () => dispatchWorkspaceChanged({ path: '/other', generation: 2 }));
    expect(offer()).toBeUndefined();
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
      env.location.hash = '#/settings/preferences';
      env.win.dispatchEvent(new Event('hashchange'));
    });
    await flush();
    await act(async () => env.win.history.back());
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
