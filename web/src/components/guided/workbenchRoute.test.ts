import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { BatonApiClient, GuidedSession, GuidedSessionPatch } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import type { Route } from '../../lib/hashRoute';
import type { LiveRunSnapshot } from '../../types/graph';
import { collectElements, TestDocument, TestElement, TestNode } from '../../testSupport/reactDom';
import { GuidedWorkbench, type GuidedWorkbenchProps } from './GuidedWorkbench';

vi.mock('../CanvasWorkspace', () => ({
  CanvasWorkspace: () => createElement('div', { 'data-testid': 'live-canvas' }),
}));
vi.mock('./GuidedSetupStep', async (load) => {
  const actual = await load<typeof import('./GuidedSetupStep')>();
  return {
    ...actual,
    GuidedSetupStep: () => createElement('div', { 'data-testid': 'setup-step' }),
  };
});

function findNode(
  node: TestNode,
  predicate: (node: TestNode) => boolean,
): TestNode | undefined {
  if (predicate(node)) return node;
  for (const child of node.childNodes) {
    const found = findNode(child, predicate);
    if (found) return found;
  }
  return undefined;
}

function buildSession(activeRunId: string | null = 'run-cur-111111'): GuidedSession {
  const lineup = {
    ready: true,
    roles: { brainstorm_and_final_gate: 'codex' },
    model_overrides: {},
    source: 'cli' as const,
    notes_en: '',
    notes_zh: '',
  };
  return {
    schema_version: 1,
    active_stage: activeRunId ? 'build' : 'blueprint',
    workspace_path: '/repo',
    brainstorm: {
      messages: [],
      checklist: [],
      latest_rfc_draft: '# Blueprint',
      selected_l0_model: null,
      has_online_draft: true,
    },
    workflow: {
      mode: 'overnight',
      lineup: { roles: lineup.roles, model_overrides: {} },
      preset: null,
      panel_enabled: false,
      launch_request_id: null,
      guided_selected_lineup: JSON.stringify(lineup),
      guided_selected_run_id: activeRunId,
    },
    active_run_id: activeRunId,
    open_human_gate: null,
    open_drawer: null,
  };
}

function snap(id: string, status: string): LiveRunSnapshot {
  return {
    run: { id, status },
    milestones: [],
    tasks: [],
    events: [],
    quotas: [],
  };
}

function stubClient(session: GuidedSession) {
  const saveGuidedSession = vi.fn(async (patch: GuidedSessionPatch) => ({
    ...structuredClone(session),
    ...patch,
  }));
  const client = {
    getGuidedSession: vi.fn(async () => structuredClone(session)),
    saveGuidedSession,
    resetGuidedSession: vi.fn(async () => structuredClone(session)),
    getWorkspaceInfo: vi.fn(async () => ({
      path: '/repo',
      is_git_repo: true,
      branch: 'main',
      has_commits: true,
      has_rfc: true,
    })),
    getRunHandoffs: vi.fn(async (runId: string) => ({ run_id: runId, handoffs: [], receipts: [] })),
    getRunEvidence: vi.fn<BatonApiClient['getRunEvidence']>(async (runId) => ({
      run_id: runId, rfc_available: true, criteria: [], run_level_receipts: [],
      summary: { criteria: 0, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 0 },
    })),
    listLineageRuns: vi.fn(async () => []),
    getLineageRun: vi.fn(async () => snap(session.active_run_id ?? 'run-cur-111111', 'RUNNING')),
    getRunReport: vi.fn(async () => '# Run report'),
    getPricing: vi.fn(),
    syncPricing: vi.fn(),
    saveCustomPricing: vi.fn(),
  } as unknown as BatonApiClient;
  return { client, saveGuidedSession };
}

describe('GuidedWorkbench hash route integration', () => {
  let root: Root | undefined;
  let container: TestElement;

  afterEach(() => {
    act(() => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
  });

  async function mountWorkbench(
    props: Partial<GuidedWorkbenchProps> & { client: BatonApiClient },
    options: { forbidLocation?: boolean } = {},
  ) {
    const document = new TestDocument();
    const storage = new Map<string, string>();
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('document', document);

    const windowStub: Record<string, unknown> = {
      document,
      HTMLIFrameElement: class HTMLIFrameElement {},
      matchMedia: () => ({ matches: true }),
      localStorage: {
        getItem: (k: string) => storage.get(k) ?? null,
        setItem: (k: string, v: string) => { storage.set(k, v); },
        removeItem: (k: string) => { storage.delete(k); },
      },
    };
    if (options.forbidLocation) {
      Object.defineProperty(windowStub, 'location', {
        configurable: true,
        get() {
          throw new Error('GuidedWorkbench must not read window.location directly');
        },
      });
    }
    vi.stubGlobal('window', windowStub);

    container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);

    const renderProps: GuidedWorkbenchProps = {
      locale: 'en',
      apiMode: 'local',
      liveSnapshot: null,
      onFollowRun: vi.fn(),
      ...props,
    };

    await act(async () => {
      root!.render(createElement(GuidedWorkbench, renderProps));
    });
    return {
      rerender: async (next: Partial<GuidedWorkbenchProps> = {}) => {
        await act(async () => {
          root!.render(createElement(GuidedWorkbench, { ...renderProps, ...next }));
        });
      },
    };
  }

  test('normalizes active build session to #/run/<active_run_id>/build via replace navigation', async () => {
    const session = buildSession('run-cur-111111');
    const { client } = stubClient(session);
    const onRouteChange = vi.fn<(route: Route, options?: { replace?: boolean }) => void>();

    await mountWorkbench({
      client,
      liveSnapshot: snap('run-cur-111111', 'RUNNING'),
      route: { view: 'none' },
      onRouteChange,
    });

    expect(onRouteChange).toHaveBeenCalledWith(
      { view: 'run', runId: 'run-cur-111111', stage: 'build' },
      { replace: true },
    );
  });

  test('pins the active session run when another run arrives in the live snapshot', async () => {
    const { client } = stubClient(buildSession('run-a'));
    const onSelectRun = vi.fn();
    const { rerender } = await mountWorkbench({
      client, onSelectRun, syncStatus: 'synced', liveSnapshot: snap('run-a', 'RUNNING'),
      route: { view: 'run', runId: 'run-a', stage: 'build' },
    });
    onSelectRun.mockClear();

    await rerender({ liveSnapshot: snap('run-b', 'RUNNING') });
    expect(onSelectRun).toHaveBeenCalledExactlyOnceWith('run-a');
  });

  test('the Blueprint address shows the read-only blueprint of the active run, and a run address leaves it', async () => {
    const current: Route = { view: 'run', runId: 'run-cur-111111', stage: 'build' };
    const older: Route = { view: 'run', runId: 'run-old-222222', stage: 'signoff' };
    const { client } = stubClient(buildSession(current.runId));
    const getRunRfc = vi.fn(async (runId: string) => ({ run_id: runId, rfc: { text: '# What was agreed', truncated: false, bytes: 17 } }));
    client.getRunRfc = getRunRfc;
    const onRouteChange = vi.fn();
    const onSelectRun = vi.fn();
    const onFollowRun = vi.fn();
    const viewingRun = () => findNode(
      container, (node) => node instanceof TestElement && 'data-viewing-run' in node.attributes,
    );

    const { rerender } = await mountWorkbench({
      client, liveSnapshot: snap(current.runId, 'RUNNING'), route: { view: 'none' },
      onRouteChange, onSelectRun, onFollowRun,
    });
    expect(onRouteChange).toHaveBeenCalledWith(current, { replace: true });
    await rerender({ route: current });
    onRouteChange.mockClear();

    const lookBack = () => findNode(
      container, (node) => node instanceof TestElement && node.attributes['data-look-back'] === 'brainstorm',
    );
    await rerender({ route: { view: 'blueprint' } });
    expect(onRouteChange).not.toHaveBeenCalled();
    expect(lookBack()?.textContent).toContain(MESSAGES.en.guided.workbench.lookBack.building);
    expect(getRunRfc).toHaveBeenCalledWith(current.runId);
    expect(container.textContent).toContain('What was agreed');
    // The run's own stage stays mounted underneath, with whatever was typed there.
    expect(findNode(container, (node) => node instanceof TestElement && node.attributes['data-testid'] === 'live-canvas')).toBeTruthy();
    await rerender({ route: current });
    expect(lookBack()).toBeUndefined();
    expect(onRouteChange).not.toHaveBeenCalled();

    await rerender({ route: older, liveSnapshot: snap(older.runId, 'COMPLETED') });
    expect(onSelectRun).toHaveBeenCalledWith(older.runId);
    expect(viewingRun()).toMatchObject({ attributes: { 'data-viewing-run': older.runId } });

    onFollowRun.mockClear();
    await rerender({ route: current });
    expect(onFollowRun).toHaveBeenCalledWith(current.runId);
    expect(viewingRun()).toBeUndefined();
  });

  test('deep-linking to another run calls onSelectRun, keeps active_run_id untouched, and renders data-viewing-run', async () => {
    const session = buildSession('run-cur-111111');
    const { client, saveGuidedSession } = stubClient(session);
    const onSelectRun = vi.fn();
    const onRouteChange = vi.fn();

    await mountWorkbench({
      client,
      liveSnapshot: snap('run-cur-111111', 'RUNNING'),
      recentRuns: [
        {
          id: 'run-cur-111111',
          status: 'RUNNING',
          mode: 'overnight',
          created_at: 2,
          updated_at: 2,
          finished_at: null,
          elapsed_sec: 10,
          passed_tasks: 0,
          total_tasks: 1,
          passed_milestones: 0,
          total_milestones: 1,
        },
        {
          id: 'run-old-222222',
          status: 'COMPLETED',
          mode: 'overnight',
          created_at: 1,
          updated_at: 1,
          finished_at: 1,
          elapsed_sec: 20,
          passed_tasks: 1,
          total_tasks: 1,
          passed_milestones: 1,
          total_milestones: 1,
        },
      ],
      onSelectRun,
      route: { view: 'run', runId: 'run-old-222222', stage: 'signoff' },
      onRouteChange,
    });

    expect(onSelectRun).toHaveBeenCalledWith('run-old-222222');
    for (const [patch] of saveGuidedSession.mock.calls) {
      expect(patch.active_run_id).not.toBe('run-old-222222');
    }
    const viewing = findNode(
      container,
      (node) => node instanceof TestElement && node.attributes['data-viewing-run'] === 'run-old-222222',
    );
    assert(viewing, 'Expected element with data-viewing-run="run-old-222222"');
  });

  test('the rail opens reached stages only, and looking back at a finished build leaves the sign-off where it was', async () => {
    const { client } = stubClient(buildSession('run-cur-111111'));
    client.getRunRfc = vi.fn(async (runId: string) => ({ run_id: runId, rfc: null }));
    const signoff: Route = { view: 'run', runId: 'run-cur-111111', stage: 'signoff' };
    const build: Route = { ...signoff, stage: 'build' };
    const onRouteChange = vi.fn();
    const { rerender } = await mountWorkbench({
      client, liveSnapshot: snap('run-cur-111111', 'RUNNING'), route: build, onRouteChange, onSelectRun: vi.fn(),
    });
    const stage = (index: number) => {
      const button = collectElements(container, (el) => el.className === 'guided-workbench__step-button')[index];
      assert(button);
      return button;
    };
    const press = (button: TestElement) => act(async () => { button.dispatchEvent(new Event('click', { bubbles: true })); });
    const lookingAt = () => collectElements(container, (el) => el.attributes['data-look-back'] !== undefined)[0]?.attributes['data-look-back'];
    expect([0, 1, 2].map((index) => stage(index).hasAttribute('disabled'))).toEqual([false, false, true]);

    // Back in the browser returns from the blueprint, so it is its own history entry.
    await press(stage(0));
    expect(lookingAt()).toBe('brainstorm');
    expect(onRouteChange).toHaveBeenLastCalledWith({ view: 'blueprint' }, { replace: false });
    await rerender({ route: { view: 'blueprint' } });
    await press(stage(1));
    expect(lookingAt()).toBeUndefined();
    expect(onRouteChange).toHaveBeenLastCalledWith(build, { replace: false });

    await rerender({ route: signoff, liveSnapshot: snap('run-cur-111111', 'READY_FOR_FINAL_GATE') });
    expect([0, 1, 2].map((index) => stage(index).hasAttribute('disabled'))).toEqual([false, false, false]);
    await press(stage(1));
    expect(lookingAt()).toBe('live');
    await rerender({ route: build, liveSnapshot: snap('run-cur-111111', 'READY_FOR_FINAL_GATE') });
    expect(lookingAt()).toBe('live');
    await rerender({ route: signoff, liveSnapshot: snap('run-cur-111111', 'READY_FOR_FINAL_GATE') });
    expect(lookingAt()).toBeUndefined();
  });

  test('normalizes mismatched stage when route says signoff while run is RUNNING', async () => {
    const session = buildSession('run-cur-111111');
    const { client } = stubClient(session);
    const onRouteChange = vi.fn<(route: Route, options?: { replace?: boolean }) => void>();

    await mountWorkbench({
      client,
      liveSnapshot: snap('run-cur-111111', 'RUNNING'),
      route: { view: 'run', runId: 'run-cur-111111', stage: 'signoff' },
      onRouteChange,
    });

    expect(onRouteChange).toHaveBeenCalledWith(
      { view: 'run', runId: 'run-cur-111111', stage: 'build' },
      { replace: true },
    );
  });

  test('shows unknownRun message and a back button when route targets a missing run with syncStatus=error', async () => {
    const session = buildSession('run-cur-111111');
    const { client } = stubClient(session);
    const onSelectRun = vi.fn();

    await mountWorkbench({
      client,
      liveSnapshot: null,
      recentRuns: [],
      syncStatus: 'error',
      onSelectRun,
      route: { view: 'run', runId: 'run-missing-999999', stage: 'build' },
      onRouteChange: vi.fn(),
    });

    expect(container.textContent).toContain(MESSAGES.en.guided.route.unknownRun('999999'));
    const backButton = findNode(
      container,
      (node) =>
        node.nodeName === 'BUTTON'
        && (node.textContent.trim() === MESSAGES.en.guided.relay.backToCurrent
          || node.textContent.trim() === MESSAGES.en.guided.relay.backToBlueprint),
    );
    assert(backButton, 'Expected a back button for unknown run route');
  });

  test('works when route and onRouteChange props are omitted without reading window.location', async () => {
    const session = buildSession('run-cur-111111');
    const { client } = stubClient(session);

    await expect(
      mountWorkbench(
        {
          client,
          liveSnapshot: snap('run-cur-111111', 'RUNNING'),
        },
        { forbidLocation: true },
      ),
    ).resolves.toBeDefined();
  });
});
