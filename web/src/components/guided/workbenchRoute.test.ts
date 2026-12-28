import { act, createElement } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { BatonApiClient, GuidedSession, GuidedSessionPatch } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import type { Route } from '../../lib/hashRoute';
import type { LiveRunSnapshot, RunListItem } from '../../types/graph';
import { collectElements, mount, TestElement, TestNode, unmountAll } from '../../testSupport/reactDom';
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

function findNode(node: TestNode, predicate: (el: TestElement) => boolean) {
  return collectElements(node, predicate)[0];
}

const currentBuild = Object.freeze({ view: 'run', runId: 'run-cur-111111', stage: 'build' } as const);
const olderSignoff = Object.freeze({ view: 'run', runId: 'run-old-222222', stage: 'signoff' } as const);

function buildSession(activeRunId: string | null): GuidedSession {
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

function recentRun(id: string, status: 'RUNNING' | 'COMPLETED', timestamp: number, elapsed: number): RunListItem {
  const done = status === 'COMPLETED';
  return {
    id, status, mode: 'overnight',
    created_at: timestamp,
    updated_at: timestamp,
    finished_at: done ? timestamp : null,
    elapsed_sec: elapsed,
    passed_tasks: done ? 1 : 0,
    total_tasks: 1,
    passed_milestones: done ? 1 : 0,
    total_milestones: 1,
  };
}

function runFixture(runId: string = currentBuild.runId) {
  const session = buildSession(runId);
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
    getLineageRun: vi.fn(async () => snap(runId, 'RUNNING')),
    getRunReport: vi.fn(async () => '# Run report'),
    getPricing: vi.fn(),
    syncPricing: vi.fn(),
    saveCustomPricing: vi.fn(),
  } as unknown as BatonApiClient;
  return { client, saveGuidedSession, liveSnapshot: snap(runId, 'RUNNING') };
}

describe('GuidedWorkbench hash route integration', () => {
  let container: TestElement;

  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
  });

  async function mountWorkbench(
    props: Partial<GuidedWorkbenchProps> & { client: BatonApiClient },
    options: { forbidLocation?: boolean } = {},
  ) {
    const renderProps: GuidedWorkbenchProps = {
      locale: 'en',
      apiMode: 'local',
      liveSnapshot: null,
      onFollowRun: vi.fn(),
      ...props,
    };

    const mounted = await mount(createElement(GuidedWorkbench, renderProps), {
      setup: ({ win }) => {
        Object.assign(win, { matchMedia: () => ({ matches: true }) });
        if (options.forbidLocation) {
          Object.defineProperty(win, 'location', {
            configurable: true,
            get() {
              throw new Error('GuidedWorkbench must not read window.location directly');
            },
          });
        }
      },
    });
    container = mounted.container;
    return {
      rerender: async (next: Partial<GuidedWorkbenchProps> = {}) => {
        await mounted.render(createElement(GuidedWorkbench, { ...renderProps, ...next }));
      },
    };
  }

  async function checkNormalization(route: GuidedWorkbenchProps['route']) {
    const { client, liveSnapshot } = runFixture();
    const onRouteChange = vi.fn();
    await mountWorkbench({ client, liveSnapshot, route, onRouteChange });
    expect(onRouteChange).toHaveBeenCalledWith(currentBuild, { replace: true });
  }

  test('normalizes active build session to #/run/<active_run_id>/build via replace navigation', () =>
    checkNormalization({ view: 'none' }));

  const runWorkspace = { path: '/repo', generation: 1, workspace_key: 'repo' };
  const target = { view: 'run', runId: 'run-b', stage: 'build', workspaceKey: 'repo' } as const;
  async function startOnA() {
    const { client, liveSnapshot } = runFixture('run-a');
    const onSelectRun = vi.fn();
    const onFollowRun = vi.fn();
    const { rerender } = await mountWorkbench({
      client, onSelectRun, onFollowRun, syncStatus: 'synced', liveSnapshot,
      route: { view: 'run', runId: 'run-a', stage: 'build' },
    });
    onSelectRun.mockClear();
    return { rerender, onSelectRun, onFollowRun };
  }

  test('pins the active session run when another run arrives in the live snapshot', async () => {
    const { rerender, onSelectRun } = await startOnA();
    await rerender({ liveSnapshot: snap('run-b', 'RUNNING') });
    expect(onSelectRun).toHaveBeenCalledExactlyOnceWith('run-a');
  });

  test('a verified link and its snapshot select only B, then follow A on legacy return', async () => {
    const { rerender, onSelectRun, onFollowRun } = await startOnA();
    await rerender({ runWorkspace, route: target, liveSnapshot: snap('run-b', 'RUNNING') });
    expect(onSelectRun.mock.calls).toEqual([['run-b']]);
    const route = { view: 'run', runId: 'run-a', stage: 'build', workspacePath: '/repo' } as const;
    await rerender({ runWorkspace, route });
    expect(onFollowRun).toHaveBeenCalledExactlyOnceWith('run-a');
    expect(onSelectRun.mock.calls).toEqual([['run-b']]);
  });

  test('a pending verified link selects B once and pins it against unrelated live updates', async () => {
    const { rerender, onSelectRun } = await startOnA();
    await rerender({ runWorkspace, route: target });
    expect(onSelectRun.mock.calls).toEqual([['run-b']]);
    const other = { runWorkspace, route: target, liveSnapshot: snap('run-c', 'RUNNING') };
    await rerender(other);
    expect(onSelectRun.mock.calls).toEqual([['run-b'], ['run-b']]);
    await rerender({ ...other, route: { ...target } });
    expect(onSelectRun.mock.calls).toEqual([['run-b'], ['run-b']]);
  });

  test('the Blueprint address shows the read-only blueprint of the active run, and a run address leaves it', async () => {
    const { client, liveSnapshot } = runFixture();
    const getRunRfc = vi.fn(async (runId: string) => ({ run_id: runId, rfc: { text: '# What was agreed', truncated: false, bytes: 17 } }));
    client.getRunRfc = getRunRfc;
    const onRouteChange = vi.fn();
    const onSelectRun = vi.fn();
    const onFollowRun = vi.fn();
    const viewingRun = () => findNode(
      container, (node) => 'data-viewing-run' in node.attributes,
    );

    const { rerender } = await mountWorkbench({
      client, liveSnapshot, route: { view: 'none' },
      onRouteChange, onSelectRun, onFollowRun,
    });
    expect(onRouteChange).toHaveBeenCalledWith(currentBuild, { replace: true });
    await rerender({ route: currentBuild });
    onRouteChange.mockClear();

    const lookBack = () => findNode(
      container, (node) => node.attributes['data-look-back'] === 'brainstorm',
    );
    await rerender({ route: { view: 'blueprint' } });
    expect(onRouteChange).not.toHaveBeenCalled();
    expect(lookBack()?.textContent).toContain(MESSAGES.en.guided.workbench.lookBack.building);
    expect(getRunRfc).toHaveBeenCalledWith(currentBuild.runId);
    expect(container.textContent).toContain('What was agreed');
    // The run's own stage stays mounted underneath, with whatever was typed there.
    await vi.waitFor(() => {
      expect(findNode(container, (node) => node.attributes['data-testid'] === 'live-canvas')).toBeTruthy();
    });
    await rerender({ route: currentBuild });
    expect(lookBack()).toBeUndefined();
    expect(onRouteChange).not.toHaveBeenCalled();

    await rerender({ route: olderSignoff, liveSnapshot: snap(olderSignoff.runId, 'COMPLETED') });
    expect(onSelectRun).toHaveBeenCalledWith(olderSignoff.runId);
    expect(viewingRun()).toMatchObject({ attributes: { 'data-viewing-run': olderSignoff.runId } });

    onFollowRun.mockClear();
    await rerender({ route: currentBuild });
    expect(onFollowRun).toHaveBeenCalledWith(currentBuild.runId);
    expect(viewingRun()).toBeUndefined();
  });

  test('deep-linking to another run calls onSelectRun, keeps active_run_id untouched, and renders data-viewing-run', async () => {
    const { client, liveSnapshot, saveGuidedSession } = runFixture();
    const onSelectRun = vi.fn();
    const onRouteChange = vi.fn();

    await mountWorkbench({
      client,
      liveSnapshot,
      recentRuns: [
        recentRun(currentBuild.runId, 'RUNNING', 2, 10),
        recentRun(olderSignoff.runId, 'COMPLETED', 1, 20),
      ],
      onSelectRun,
      route: olderSignoff,
      onRouteChange,
    });

    expect(onSelectRun).toHaveBeenCalledWith('run-old-222222');
    for (const [patch] of saveGuidedSession.mock.calls) {
      expect(patch.active_run_id).not.toBe('run-old-222222');
    }
    const viewing = findNode(
      container,
      (node) => node.attributes['data-viewing-run'] === 'run-old-222222',
    );
    assert(viewing, 'Expected element with data-viewing-run="run-old-222222"');
  });

  test('the rail opens reached stages only, and looking back at a finished build leaves the sign-off where it was', async () => {
    const { client, liveSnapshot } = runFixture();
    client.getRunRfc = vi.fn(async (runId: string) => ({ run_id: runId, rfc: null }));
    const signoff: Route = { ...currentBuild, stage: 'signoff' };
    const onRouteChange = vi.fn();
    const { rerender } = await mountWorkbench({
      client, liveSnapshot, route: currentBuild, onRouteChange, onSelectRun: vi.fn(),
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
    expect(onRouteChange).toHaveBeenLastCalledWith(currentBuild, { replace: false });

    await rerender({ route: signoff, liveSnapshot: snap(currentBuild.runId, 'READY_FOR_FINAL_GATE') });
    expect([0, 1, 2].map((index) => stage(index).hasAttribute('disabled'))).toEqual([false, false, false]);
    await press(stage(1));
    expect(lookingAt()).toBe('live');
    await rerender({ route: currentBuild, liveSnapshot: snap(currentBuild.runId, 'READY_FOR_FINAL_GATE') });
    expect(lookingAt()).toBe('live');
    // The dock leads back too: the run is already at Sign-Off, so saving that stage again would change nothing.
    const enter = collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.guided.dock.enterSignOff)[0];
    await press(enter);
    expect(lookingAt()).toBeUndefined();
    expect(onRouteChange).toHaveBeenLastCalledWith(signoff, expect.anything());
    await rerender({ route: signoff, liveSnapshot: snap(currentBuild.runId, 'READY_FOR_FINAL_GATE') });
    expect(lookingAt()).toBeUndefined();
  });

  test('normalizes mismatched stage when route says signoff while run is RUNNING', () =>
    checkNormalization({ ...currentBuild, stage: 'signoff' }));

  test('shows unknownRun message and a back button when route targets a missing run with syncStatus=error', async () => {
    const { client } = runFixture();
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
    const { client, liveSnapshot } = runFixture();
    const mounted = mountWorkbench({ client, liveSnapshot }, { forbidLocation: true });
    await expect(mounted).resolves.toBeDefined();
  });
});
