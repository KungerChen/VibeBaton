import { act, createElement, useCallback, useEffect, useState, type ReactNode } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { ApiError, BatonApiClient, type BrainstormTurnResult, type GuidedSession, type GuidedSessionPatch,
  type RepairPreviewRequest, type RepairPreviewResponse } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import type { LiveRunSnapshot } from '../../types/graph';
import { dispatchWorkspaceChanged, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import { createAssistantStore } from '../assistant/assistantStore';
import type { CardView, ConfirmCardResult } from '../assistant/types';
import { GuidedBrainstormStep } from './GuidedBrainstormStep';
import { GuidedSetupStep } from './GuidedSetupStep';
import type { GuidedSessionState } from './useGuidedSession';
import {
  clickNode, deferred, elements, findButton, mount as mountDom, propsOf, unmountAll, type TestElement, type TestNode,
} from '../../testSupport/reactDom';
import { GuidedWorkbench, startReplannedRevision, useGuidedWorkbenchView, type GuidedWorkbenchProps } from './GuidedWorkbench';

vi.mock('../CanvasWorkspace', () => ({ CanvasWorkspace: () => createElement('div', { 'data-testid': 'live-canvas' }) }));
vi.mock('./GuidedSetupStep', async (load) => {
  const actual = await load<typeof import('./GuidedSetupStep')>();
  return { ...actual, GuidedSetupStep: ({ onFirstUseRead, onReady, onReadiness }: import('./GuidedSetupStep').GuidedSetupStepProps) => {
    useEffect(() => { onFirstUseRead?.('configured'); }, [onFirstUseRead]);
    useEffect(() => {
      const input = {
        workspace: { path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false },
        drivers: [],
        scan: { drivers: [], http_api_keys_present: [], scanned_at: 0 },
        recommended: { ...lineup, ready: true },
      };
      onReadiness?.({ input, checking: false, recheck: async () => input });
    }, [onReadiness]);
    return createElement('button', { onClick: () => onReady(lineup) }, 'Use team');
  } };
});

const lineup = { ready: true, roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {},
  source: 'cli' as const, notes_en: '', notes_zh: '' };

function session(stage: GuidedSession['active_stage']): GuidedSession {
  return { schema_version: 1, active_stage: stage, workspace_path: '/repo',
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '# Blueprint', selected_l0_model: null, has_online_draft: true },
    workflow: { mode: 'overnight', lineup: { roles: lineup.roles, model_overrides: {} }, preset: null,
      panel_enabled: false, launch_request_id: null, guided_selected_lineup: JSON.stringify(lineup),
      guided_selected_run_id: stage === 'signoff' ? 'run-a' : null },
    active_run_id: stage === 'signoff' ? 'run-a' : null, open_human_gate: null, open_drawer: null };
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('Guided loop integration', () => {
  let view: ReactNode;

  async function mount(saved: GuidedSession, snapshot: LiveRunSnapshot | null = null) {
    const client = {
      withRunWorkspace: vi.fn((workspace: WorkspaceIdentity) => ({ workspace })),
      getGuidedSession: vi.fn(async () => structuredClone(saved)),
      saveGuidedSession: vi.fn(async () => structuredClone(saved)),
      resetGuidedSession: vi.fn(), getWorkspaceInfo: vi.fn(async () => ({ path: '/repo' })),
    } as unknown as BatonApiClient;
    const onFollowRun = vi.fn();
    const onWorkspaceLoaded = vi.fn();
    function Probe() {
      view = useGuidedWorkbenchView({ locale: 'en', client, apiMode: 'local', liveSnapshot: snapshot, onFollowRun, onWorkspaceLoaded });
      return null;
    }
    await mountDom(createElement(Probe));
    return { client, onFollowRun, onWorkspaceLoaded };
  }

  test('restored blueprint shares the workspace client and the session owner', async () => {
    const { client } = await mount(session('blueprint'));
    const brainstorm = elements(view).find((node) => node.type === GuidedBrainstormStep);
    assert(brainstorm);
    expect(brainstorm.props.services).toBe(client);
    expect(brainstorm.props.guidedSession).toMatchObject({ session: expect.objectContaining({ workspace_path: '/repo' }) });
  });

  test('reports the workspace identity loaded with the session, even when the saved folder field is stale', async () => {
    const saved = { ...session('blueprint'), workspace_path: '/previous', workspace: { path: '/repo', generation: 3 } };
    const { onWorkspaceLoaded } = await mount(saved);

    expect(onWorkspaceLoaded).toHaveBeenCalledExactlyOnceWith(saved.workspace);
    const props = elements(view).find((node) => node.type === GuidedBrainstormStep)?.props;
    expect(props?.projectPath).toBe('/repo');
    expect(props?.services).toMatchObject({ workspace: saved.workspace });
  });

  test('restored sign-off receives revision and rollback routes from the host', async () => {
    await mount(session('signoff'), { run: { id: 'run-a', status: 'READY_FOR_FINAL_GATE' }, milestones: [], tasks: [], events: [], quotas: [] });
    const panel = elements(view).find((node) => 'lineageLoader' in node.props && 'finalizer' in node.props);
    assert(panel);
    expect(panel.props.priorRfc).toBe('# Blueprint');
    expect(panel.props.onRequestRevision).toEqual(expect.any(Function));
    expect(panel.props.rollbacker).toEqual(expect.any(Function));
  });

  test('switching workspaces restores the newly selected workspace session', async () => {
    const saved = session('setup');
    const { client } = await mount(saved);
    const setup = elements(view).find((node) => node.type === GuidedSetupStep);
    assert(setup);
    const owner = setup.props.guidedSession as GuidedSessionState;
    const selected = blueprintSession(); selected.workspace_path = '/other';
    Object.assign(saved, selected);
    vi.mocked(client.getWorkspaceInfo).mockResolvedValue({ path: '/other', is_git_repo: true, has_commits: true,
      branch: 'main', has_rfc: true });
    await act(async () => {
      owner.save({ workspace_path: '/other' });
      await owner.flush();
    });
    await act(async () => {
      (setup.props.onWorkspaceChanged as (info: { path: string }) => void)({ path: '/other' });
    });
    const restored = elements(view).find((node) => node.type === GuidedBrainstormStep);
    assert(restored);
    expect(restored.props.projectPath).toBe('/other');
  });
});

// A small React host lets these tests mount the real workbench and its steps in
// Vitest's Node environment. Only the graph renderer and host scan are stubbed.
function findNode(node: TestNode, predicate: (node: TestNode, props: Record<string, unknown>) => boolean): TestNode | undefined {
  if (predicate(node, propsOf(node))) return node;
  for (const child of node.childNodes) { const found = findNode(child, predicate); if (found) return found; }
  return undefined;
}
function merge(base: Record<string, unknown>, patch: Record<string, unknown>): Record<string, unknown> {
  const output = { ...base };
  for (const [key, value] of Object.entries(patch)) {
    const previous = output[key];
    output[key] = value && typeof value === 'object' && !Array.isArray(value)
      && previous && typeof previous === 'object' && !Array.isArray(previous)
      ? merge(previous as Record<string, unknown>, value as Record<string, unknown>) : value;
  }
  return output;
}
const shaA = 'a'.repeat(40), shaB = 'b'.repeat(40), shaC = 'c'.repeat(40);
const recommendation = { mode: 'overnight' as const, preset: null, size: 'medium' as const,
  lineup: { roles: lineup.roles, model_overrides: {}, size: 'medium' as const },
  reason_code: 'medium_relay', explanation_key: 'workflow.medium_relay', fallback: false,
  size_changed: null, explanation_codes: ['medium_relay'], substitutions: [] };
const pastedReadiness = { score: 100, safe_for_overnight: true, missing_sections: [], warnings: [], detected_commands: ['npm test'] };
function turn(draft: string): BrainstormTurnResult {
  return { reply: 'Blueprint ready', rfc_markdown: draft, provider_used: 'codex', offline: false, error: null,
    blueprint: { title: 'Project', summary: 'Summary', deliverables: [], touched_areas: [], verification_plan: [],
      readiness_score: 100, ready_to_launch: true },
    guide: { question: '', options: [], checklist: [] }, recommendation };
}
function blueprintSession(): GuidedSession {
  const saved = session('blueprint');
  saved.brainstorm.messages = [{ role: 'user', content: 'Build it' }, { role: 'assistant', content: 'Blueprint ready' }];
  saved.brainstorm.guided_turn_snapshot = JSON.stringify(turn(saved.brainstorm.latest_rfc_draft));
  saved.workflow.lineup = recommendation.lineup;
  return saved;
}
function snap(run: Record<string, unknown> | null, tasks: Record<string, unknown>[] = []): LiveRunSnapshot {
  return { run, tasks, milestones: [], events: [], quotas: [] };
}

function repairPreview(workspace: WorkspaceIdentity, request: RepairPreviewRequest): RepairPreviewResponse {
  return { repair_snapshot: {
    version: 1, workspace, allow_repair_effort_step_up: request.allow_repair_effort_step_up ?? false,
    lineup_digest: 'lineup', scenes_digest: 'scenes', plans: {},
  } };
}

function fakeServer(initial: GuidedSession) {
  let saved = structuredClone(initial);
  const runs = new Map<string, LiveRunSnapshot>();
  const launchedKeys = new Map<string, string>();
  let childNumber = 1;
  let releaseStart: (() => void) | null = null;
  const previewFor = (workspace: WorkspaceIdentity) =>
    vi.fn(async (body: RepairPreviewRequest) => repairPreview(workspace, body));
  const client = {
    previewRepair: previewFor({ path: initial.workspace_path ?? '/repo', generation: 1 }),
    withRunWorkspace: vi.fn((workspace: WorkspaceIdentity): BatonApiClient =>
      ({ ...client, previewRepair: previewFor(workspace) }) as unknown as BatonApiClient),
    getGuidedSession: vi.fn(async () => structuredClone(saved)),
    saveGuidedSession: vi.fn(async (patch: GuidedSessionPatch, _workspace?: WorkspaceIdentity, _revision?: number) => {
      saved = merge(saved, patch as Record<string, unknown>) as unknown as GuidedSession;
      return structuredClone(saved);
    }),
    resetGuidedSession: vi.fn(async () => {
      saved = session('setup'); saved.brainstorm.latest_rfc_draft = ''; saved.brainstorm.messages = [];
      saved.workflow.lineup = { roles: {}, model_overrides: {} }; saved.workflow.guided_selected_lineup = null;
      return structuredClone(saved);
    }),
    getWorkspaceInfo: vi.fn(async () => ({ path: '/repo', is_git_repo: true, has_commits: true })),
    getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
    getModelCatalog: vi.fn(async () => { throw new Error('use built-in catalog'); }),
    getLaunchBase: vi.fn(async () => ({ branch: 'main', sha: '1a2b3c4d5e6f', current_branch: 'main', uncommitted: 0 })),
    getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used: {
      roles: lineup.roles, model_overrides: {}, profile_id: null, profile_name: null, updated_at: 1,
    } })),
    saveLastUsedLineup: vi.fn(async () => ({ profiles: [], last_used: null })),
    saveLineupProfile: vi.fn(), deleteLineupProfile: vi.fn(),
    getRolesConfig: vi.fn(async () => ({ budget_profile: 'balanced' })),
    checkRfc: vi.fn(async () => pastedReadiness),
    recommendBlueprint: vi.fn(async () => ({ recommendation: { ...recommendation, flow: 'full', flow_reason: 'size_not_small' },
      readiness: pastedReadiness })),
    brainstormChat: vi.fn(async (payload: { messages: { role: string; content: string }[] }) => {
      const result = turn('# Revised blueprint');
      saved.brainstorm = { ...saved.brainstorm, messages: [...payload.messages, { role: 'assistant', content: result.reply }] as GuidedSession['brainstorm']['messages'],
        checklist: result.guide.checklist, latest_rfc_draft: result.rfc_markdown, has_online_draft: true };
      return result;
    }),
    startRun: vi.fn(async (payload: { launch_request_id: string }) => {
      let id = launchedKeys.get(payload.launch_request_id);
      if (!id) {
        id = 'run-1'; launchedKeys.set(payload.launch_request_id, id);
        runs.set(id, snap({ id, status: 'RUNNING', parent_run_id: null, base_ref: 'main', start_sha: shaA, result_sha: shaB }));
        saved = { ...saved, active_stage: 'build', active_run_id: id };
      }
      await new Promise<void>((resolve) => { releaseStart = resolve; });
      return { run_id: id, daemon_pid: 1, status: 'STARTED' };
    }),
    getRun: vi.fn(async (id: string) => structuredClone(runs.get(id) ?? snap(null))),
    getLineageRun: vi.fn(async (id: string) => structuredClone(runs.get(id) ?? snap(null))),
    listLineageRuns: vi.fn(async () => [...runs.values()].map(({ run }) => run)),
    getLatestRun: vi.fn(async () => structuredClone([...runs.values()].at(-1) ?? snap(null))),
    stopAndReplan: vi.fn(async (id: string) => {
      const current = runs.get(id)!;
      current.run!.status = 'SUPERSEDED';
      saved = { ...saved, active_stage: 'blueprint', active_run_id: id };
      const request = saved.brainstorm.guided_revision as string | undefined;
      if (request) saved.brainstorm.guided_input = JSON.parse(request).requested_changes;
      return { ok: true as const, status: 'SUPERSEDED' as const, run_id: id, failed_tasks: [],
        last_errors: { T1: 'failed check' }, current_sha: String(current.run!.result_sha), run_summary: 'Failed' };
    }),
    requestChanges: vi.fn(async (id: string, _note: string) => {
      const parent = runs.get(id)!; const child = `run-${++childNumber}`;
      runs.set(child, snap({ id: child, status: 'RUNNING', parent_run_id: id, base_ref: 'main',
        start_sha: parent.run!.result_sha, result_sha: shaC }));
      saved = { ...saved, active_stage: 'build', active_run_id: child };
      return { ok: true, run_id: id, status: 'SUPERSEDED', revision_run_id: child };
    }),
    rollbackRun: vi.fn(async (id: string, mode: 'revert_revision' | 'abandon_all' | 'undo') => {
      const target = mode === 'revert_revision' ? shaB : shaA;
      const current = runs.get(id)!; current.run!.status = 'PAUSED'; current.run!.result_sha = target;
      saved = { ...saved, active_stage: 'signoff', active_run_id: id };
      return { ok: true as const, run_id: id, status: 'PAUSED' as const, mode, restored_to: target, base_branch: 'main', base_head: shaA };
    }),
    finalizeRun: vi.fn(async (id: string) => {
      const current = runs.get(id)!; current.run!.status = 'COMPLETED';
      current.events.push({ kind: 'final_gate_approved', payload: { merged_commit: shaC, pre_merge_head: shaA } });
      saved = { ...saved, active_stage: 'signoff', active_run_id: id };
      return { ok: true as const, run_id: id, action: 'approve' as const, status: 'COMPLETED', backup_tag: null,
        base_branch: 'main', base_head: shaC, merged_commit: shaC, changed_files: [] };
    }),
    resolveRunTask: vi.fn(async (id: string) => { runs.get(id)!.run!.status = 'RUNNING'; return {}; }),
  };
  return { client: client as unknown as BatonApiClient, calls: client, runs,
    saved: () => structuredClone(saved), setSaved: (next: GuidedSession) => { saved = structuredClone(next); },
    release: () => { assert(releaseStart); releaseStart(); } };
}

describe('mounted four-stage loop', () => {
  let container: TestElement;
  let server: ReturnType<typeof fakeServer>;

  async function mount(lockGuidedSessionRef?: GuidedWorkbenchProps['lockGuidedSessionRef'], runClient?: BatonApiClient) {
    vi.stubGlobal('crypto', { randomUUID: () => 'launch-key' });
    function Host() {
      const [snapshot, setSnapshot] = useState<LiveRunSnapshot | null>(null);
      const follow = useCallback((id: string) => { void server.client.getRun(id).then(setSnapshot); }, []);
      return createElement(GuidedWorkbench, { locale: 'en', apiMode: 'local', client: server.client, runClient,
        liveSnapshot: snapshot, onFollowRun: follow, lockGuidedSessionRef });
    }
    ({ container } = await mountDom(createElement(Host), {
      setup: ({ win }) => { Object.assign(win, { matchMedia: () => ({ matches: true }) }); },
    }));
    // Sign-Off loads its page on demand; no test here depends on which one loaded it first.
    await act(async () => { await vi.dynamicImportSettled(); });
  }
  /** Reloads the page: only what the server saved comes back. */
  async function refresh() { unmountAll(); await mount(); }
  async function mountAtSignOff() {
    server = fakeServer({ ...blueprintSession(), active_stage: 'signoff', active_run_id: 'run-1' });
    server.runs.set('run-1', snap({ id: 'run-1', status: 'READY_FOR_FINAL_GATE', parent_run_id: null,
      base_ref: 'main', start_sha: shaA, result_sha: shaB }));
    await mount();
  }
  /** The first start stays unanswered until the returned function runs; the second one starts run-1. */
  function leaveFirstStartUnanswered() {
    const answer = { run_id: 'run-1', daemon_pid: 1, status: 'STARTED' };
    const first = deferred<typeof answer>();
    server.calls.startRun.mockReturnValueOnce(first.promise);
    server.calls.startRun.mockImplementationOnce(async () => {
      server.runs.set('run-1', snap({ id: 'run-1', status: 'RUNNING', parent_run_id: null,
        base_ref: 'main', start_sha: shaA, result_sha: shaB }));
      server.setSaved({ ...server.saved(), active_stage: 'build', active_run_id: 'run-1' });
      return answer;
    });
    return () => act(async () => { first.resolve(answer); });
  }
  function byClass(name: string) {
    const node = findNode(container, (_node, props) => typeof props.className === 'string' && props.className.split(' ').includes(name));
    assert(node, `Expected .${name}`); return node;
  }
  function button(text: string) {
    const node = findButton(container, text);
    assert(node, `Expected button ${text}; got ${container.textContent}`); return node;
  }
  async function click(node: TestNode) {
    expect(propsOf(node).disabled).not.toBe(true);
    await clickNode(node);
  }
  /** Starting a build is two clicks: the start button, then the confirmation. */
  async function launchAndConfirm() {
    await click(byClass('action-dock__primary'));
    expect(findNode(container, (node) => node.nodeName === 'DIALOG' && (node as TestElement).open === true)).toBeDefined();
    await click(byClass('guided-launch-bar__confirm-start'));
  }
  async function editBlueprint(value: string, name = 'guided-brainstorm__input') {
    const change = propsOf(byClass(name)).onChange as (event: unknown) => void;
    await act(async () => { change({ target: { value }, currentTarget: { value } }); });
  }
  async function submitBlueprintMessage(text: string) {
    await editBlueprint(text);
    await act(async () => { (propsOf(byClass('guided-brainstorm__composer')).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
  }
  async function stopAndReplan() {
    await click(button('Stop & replan'));
    const group = findNode(container, (_node, props) => props.role === 'group' && props['aria-label'] === 'Stop & replan');
    assert(group);
    const confirm = findNode(group, (node) => node.nodeName === 'BUTTON' && node.textContent === 'Stop & replan');
    assert(confirm);
    await click(confirm);
  }

  test('restores each stage and the active human-gate drawer from the session', async () => {
    for (const stage of ['setup', 'blueprint', 'build', 'signoff'] as const) {
      const saved = stage === 'setup' ? session('setup') : blueprintSession();
      saved.active_stage = stage;
      if (stage === 'blueprint') { saved.workflow.mode = 'panel'; saved.brainstorm.guided_input = 'Saved question'; }
      if (stage === 'build' || stage === 'signoff') saved.active_run_id = 'run-1';
      if (stage === 'build') saved.open_human_gate = { run_id: 'run-1', task_id: 'T1' };
      server = fakeServer(saved);
      server.runs.set('run-1', snap({ id: 'run-1', status: stage === 'signoff' ? 'READY_FOR_FINAL_GATE' : 'WAITING_HUMAN',
        human_prompt: 'Approve?', parent_run_id: null, base_ref: 'main', start_sha: shaA, result_sha: shaB },
      stage === 'build' ? [{ id: 'T1', status: 'WAITING_HUMAN' }] : []));
      await mount();
      const expected = stage === 'blueprint' ? 'brainstorm' : stage === 'build' ? 'live' : stage;
      expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe(expected);
      if (stage === 'blueprint') {
        expect(container.textContent).toContain('Blueprint ready');
        expect(propsOf(byClass('guided-brainstorm__input')).value).toBe('Saved question');
        const panel = findNode(byClass('guided-launch-bar__panel'), (node) => node.nodeName === 'INPUT');
        assert(panel); expect(propsOf(panel).checked).toBe(true);
        await click(byClass('guided-brainstorm__rfc-toggle'));
        expect(container.textContent).toContain('Blueprint');
      }
      if (stage === 'build') { expect(byClass('guided-decision-drawer')).toBeTruthy(); expect(container.textContent).toContain('Approve?'); }
      if (stage === 'signoff') expect(byClass('guided-sign-off')).toBeTruthy();
      unmountAll();
    }
  });

  test('a workspace switch reloads the target session and leaves the source run behind', async () => {
    const source = session('build');
    source.active_run_id = 'run-alpha';
    source.open_human_gate = { run_id: 'run-alpha', task_id: 'T1' };
    server = fakeServer(source);
    server.runs.set('run-alpha', snap({ id: 'run-alpha', status: 'WAITING_HUMAN', human_prompt: 'Approve Alpha?' },
      [{ id: 'T1', status: 'WAITING_HUMAN' }]));
    await mount();
    expect(container.textContent).toContain('Approve Alpha?');

    const target = blueprintSession();
    target.workspace_path = '/beta';
    target.brainstorm.guided_input = 'Beta draft';
    server.setSaved(target);
    server.calls.getWorkspaceInfo.mockResolvedValue({ path: '/beta', is_git_repo: true, has_commits: true });
    server.calls.getGuidedSession.mockClear();
    server.calls.getRun.mockClear();
    await act(async () => { dispatchWorkspaceChanged({ path: '/beta', generation: 2 }); });

    expect(server.calls.getGuidedSession).toHaveBeenCalledTimes(1);
    expect(server.calls.getRun).not.toHaveBeenCalledWith('run-alpha');
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('brainstorm');
    expect(propsOf(byClass('guided-brainstorm__input')).value).toBe('Beta draft');
    expect(container.textContent).not.toContain('Approve Alpha?');
  });

  function blueprintProjects(source: GuidedSession, target: GuidedSession) {
    vi.useFakeTimers();
    const alpha = { path: '/repo', generation: 1 };
    const beta = { path: '/beta', generation: 2 };
    const returned = { ...alpha, generation: 3 };
    const projects = new Map([[alpha.path, source], [beta.path, target]]);
    let workspace = alpha;
    server = fakeServer(source);
    server.calls.getGuidedSession.mockImplementation(async () => ({ ...structuredClone(projects.get(workspace.path)!), workspace }));
    server.calls.getWorkspaceInfo.mockImplementation(async () => ({ ...workspace, is_git_repo: true, has_commits: true }));
    function persist(patch: GuidedSessionPatch, expected?: WorkspaceIdentity) {
      if (expected && (expected.path !== workspace.path || expected.generation !== workspace.generation)) {
        throw new ApiError(409, 'The workspace changed', { code: 'WORKSPACE_CHANGED' });
      }
      const saved = merge(projects.get(workspace.path)!, patch) as unknown as GuidedSession;
      projects.set(workspace.path, saved);
      return structuredClone(saved);
    }
    server.calls.saveGuidedSession.mockImplementation(async (patch, expected) => persist(patch, expected));
    return { alpha, beta, returned, projects, persist, select(next: WorkspaceIdentity) { workspace = next; } };
  }

  test.each(['queued', 'rejected'] as const)('recovers a %s blueprint edit only in its original workspace', async (saveState) => {
    const source = blueprintSession(), target = { ...blueprintSession(), workspace_path: '/beta' };
    source.brainstorm.guided_input = 'Saved Alpha';
    target.brainstorm.guided_input = 'Saved Beta';
    const { alpha, beta, returned, projects, select } = blueprintProjects(source, target);
    await mount();
    const editor = () => propsOf(byClass('guided-brainstorm__input'));
    const edit = 'Alpha draft typed before switching';
    await editBlueprint(edit);
    expect(editor().value).toBe(edit);
    expect(server.calls.saveGuidedSession).not.toHaveBeenCalled();

    select(beta);
    if (saveState === 'rejected') {
      await act(async () => { vi.advanceTimersByTime(400); });
      expect(server.calls.saveGuidedSession).toHaveBeenCalledExactlyOnceWith({ brainstorm: { guided_input: edit } }, alpha);
    }
    await act(async () => { dispatchWorkspaceChanged(beta); });
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(editor().value).toBe('Saved Beta');
    expect(container.textContent).not.toContain('Restore blueprint draft');
    expect(server.calls.saveGuidedSession).toHaveBeenCalledTimes(saveState === 'queued' ? 0 : 1);

    select(returned);
    await act(async () => { dispatchWorkspaceChanged(returned); });
    expect(editor().value).toBe('Saved Alpha');
    await click(button('Restore blueprint draft'));
    expect(editor().value).toBe(edit);
    expect(server.calls.saveGuidedSession).toHaveBeenLastCalledWith({ brainstorm: { guided_input: edit } }, returned);
    expect(projects.get(alpha.path)?.brainstorm.guided_input).toBe(edit);
    expect(projects.get(beta.path)?.brainstorm.guided_input).toBe('Saved Beta');
    expect(container.textContent).not.toContain('Restore blueprint draft');
  });

  test.each([
    ['guided_input', 'guided-brainstorm__input', 'original'],
    ['guided_pasted_rfc', 'rfc-step__markdown', ''],
  ] as const)('recovers the final %s value after an intermediate save with a delayed receipt', async (field, editorClass, original) => {
    const source = blueprintSession(), target = { ...blueprintSession(), workspace_path: '/beta' };
    source.brainstorm[field] = original;
    if (field === 'guided_pasted_rfc') source.brainstorm.guided_entry = 'paste';
    const { alpha, beta, returned, projects, select, persist } = blueprintProjects(source, target);
    let deliverReceipt!: () => void;
    server.calls.saveGuidedSession.mockImplementationOnce(async (patch, expected) => {
      const saved = persist(patch, expected);
      return new Promise((resolve) => { deliverReceipt = () => resolve(saved); });
    });
    await mount();
    const editor = () => propsOf(byClass(editorClass));
    expect(editor().value).toBe(original);
    await editBlueprint('intermediate', editorClass);
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(projects.get(alpha.path)?.brainstorm[field]).toBe('intermediate');
    await editBlueprint(original, editorClass);

    select(beta);
    await act(async () => { dispatchWorkspaceChanged(beta); });
    await act(async () => { deliverReceipt(); });
    expect(container.textContent).not.toContain('Restore blueprint draft');

    select(returned);
    await act(async () => { dispatchWorkspaceChanged(returned); });
    expect(editor().value).toBe('intermediate');
    await click(button('Restore blueprint draft'));
    expect(editor().value).toBe(original);
    expect(projects.get(alpha.path)?.brainstorm[field]).toBe(original);
    expect(projects.get(beta.path)).toEqual(target);
    expect(server.calls.saveGuidedSession).toHaveBeenLastCalledWith(expect.objectContaining({
      brainstorm: expect.objectContaining({ [field]: original }),
    }), returned);
  });

  test.each([true, false])('locks Guided edits until the assistant switch settles (success: %s)', async (executed) => {
    const source = { path: '/repo', generation: 1 };
    const target = { path: '/beta', generation: 2 };
    server = fakeServer(blueprintSession());
    server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace: source }));
    const switchCard: CardView = {
      cardId: 'switch', action: 'switch_workspace', scope: 'device', rows: [], notes: [],
      workspacePath: source.path, workspaceGeneration: source.generation,
      afterRepoRead: false, relaxing: false, status: 'pending',
    };
    const receipt = deferred<ConfirmCardResult>();
    const confirmCard = vi.fn(() => receipt.promise);
    const finish = receipt.resolve;
    const store = createAssistantStore({
      confirmCard,
      startChat: (_request, emit) => ({
        finished: Promise.resolve().then(() => {
          emit({ type: 'card', session_id: 'session', card: switchCard });
          emit({ type: 'done', session_id: 'session', text: 'Switch to beta', workspace: source,
            stopped: false, tier: 'page_only', references: [], usage: null, reported_cost_usd: null });
        }),
        stop: async () => null,
      }),
    });
    const lockRef: NonNullable<GuidedWorkbenchProps['lockGuidedSessionRef']> = { current: null };
    await mount(lockRef);
    await store.send('Switch to beta');

    const editor = () => propsOf(byClass('guided-brainstorm__input'));
    await editBlueprint('Source edit before confirming');
    let confirming!: Promise<ConfirmCardResult | null>;
    await act(async () => { confirming = store.confirmCard(switchCard.cardId, () => lockRef.current?.()); });
    expect(server.calls.saveGuidedSession).toHaveBeenCalledExactlyOnceWith(
      { brainstorm: { guided_input: 'Source edit before confirming' } }, source,
    );
    expect(confirmCard).toHaveBeenCalledOnce();
    expect(propsOf(byClass('guided-workbench')).inert).toBe(true);
    expect(editor().disabled).toBe(true);
    await editBlueprint('Edit attempted during confirmation');
    expect(editor().value).toBe('Source edit before confirming');
    expect(server.saved().brainstorm.guided_input).toBe('Source edit before confirming');

    if (executed) {
      const beta = { ...blueprintSession(), workspace_path: target.path };
      beta.brainstorm.guided_input = 'Beta draft';
      server.setSaved(beta);
      server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace: target }));
      server.calls.getWorkspaceInfo.mockResolvedValue({ path: target.path, is_git_repo: true, has_commits: true });
      await act(async () => { finish({ ok: true, data: { status: 'executed', receipt: target } }); await confirming; });
      expect(editor().value).toBe('Beta draft');
      expect(server.calls.saveGuidedSession).toHaveBeenCalledTimes(1);
    } else {
      await act(async () => {
        finish({ ok: false, status: 409, code: 'CARD_FAILED', reason: 'Switch failed' });
        await confirming;
      });
      expect(editor().value).toBe('Source edit before confirming');
      await editBlueprint('Source edit after the failed switch');
      expect(editor().value).toBe('Source edit after the failed switch');
    }
    expect(propsOf(byClass('guided-workbench')).inert).toBe(false);
    expect(editor().disabled).toBe(false);
  });

  test('duplicate launch and a refresh during its response restore the one active run', async () => {
    server = fakeServer(blueprintSession());
    await mount();
    const launch = byClass('action-dock__primary');
    expect(propsOf(launch).disabled).toBe(false);
    await click(launch);
    expect(findNode(container, (node) => node.nodeName === 'DIALOG' && (node as TestElement).open === true)).toBeDefined();
    expect(server.calls.startRun).not.toHaveBeenCalled();
    await act(async () => {
      const onClick = propsOf(byClass('guided-launch-bar__confirm-start')).onClick as () => void; onClick(); onClick();
    });
    expect(server.calls.startRun).toHaveBeenCalledOnce();
    expect(server.saved().active_run_id).toBe('run-1');
    await refresh();
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('live');
    expect(findNode(container, (_node, props) => props['data-testid'] === 'live-canvas')).toBeTruthy();
    await act(async () => { server.release(); });
    expect(server.calls.startRun).toHaveBeenCalledOnce();
  });

  function switchAfterSave(trigger: (patch: GuidedSessionPatch) => boolean) {
    const source = { path: '/repo', generation: 1 };
    const target = { path: '/other', generation: 2 };
    const project = { source, target, workspace: source };
    server = fakeServer(blueprintSession());
    server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace: source }));
    const save = server.calls.saveGuidedSession.getMockImplementation()!;
    server.calls.saveGuidedSession.mockImplementation(async (patch, expected) => {
      const saved = await save(patch, expected);
      if (trigger(patch)) project.workspace = target;
      return saved;
    });
    return project;
  }

  test('starting a blueprint still submits its loaded workspace after the intent has been saved', async () => {
    const project = switchAfterSave(patch => Boolean(patch.workflow?.guided_pending_launch));
    const started: string[] = [];
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = new URL(String(input), 'http://studio.test');
      if (init?.method !== 'POST' || !['/api/runs/repair-preview', '/api/runs/start'].includes(url.pathname)) {
        throw new Error('Unexpected launch request');
      }
      if (url.searchParams.get('expected_workspace') !== JSON.stringify(project.workspace)) {
        return Response.json({ code: 'WORKSPACE_CHANGED', error: 'Workspace changed' }, { status: 409 });
      }
      if (url.pathname === '/api/runs/repair-preview') {
        return Response.json(repairPreview(project.workspace, JSON.parse(String(init.body))));
      }
      started.push(project.workspace.path);
      return Response.json({ run_id: 'wrong-project-run', daemon_pid: 1, status: 'STARTED' }, { status: 201 });
    });
    const api = new BatonApiClient('', fetchImpl);
    api.mode = 'local';
    server.client.startRun = api.startRun.bind(api);
    const recommendBlueprint = vi.fn(server.calls.recommendBlueprint);
    server.calls.withRunWorkspace.mockImplementation((expected) => {
      const bound = api.withRunWorkspace(expected);
      return { ...server.client, recommendBlueprint, startRun: bound.startRun.bind(bound),
        previewRepair: bound.previewRepair.bind(bound) } as unknown as BatonApiClient;
    });

    await mount();
    expect(recommendBlueprint).toHaveBeenCalled();
    await launchAndConfirm();

    expect(project.workspace).toBe(project.target);
    const query = new URLSearchParams({ expected_workspace: JSON.stringify(project.source) });
    const post = expect.objectContaining({ method: 'POST' });
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(fetchImpl).toHaveBeenNthCalledWith(1, `/api/runs/repair-preview?${query}`, post);
    expect(fetchImpl).toHaveBeenNthCalledWith(2, `/api/runs/start?${query}`, post);
    expect(started).toEqual([]);
    expect(container.textContent).toContain('Workspace changed');
  });

  async function mountWithDraft(draftRecovery: GuidedWorkbenchProps['draftRecovery']) {
    ({ container } = await mountDom(createElement(GuidedWorkbench, {
      locale: 'en', client: server.client, apiMode: 'local', draftRecovery, liveSnapshot: null, onFollowRun: vi.fn(),
    })));
    const restore = MESSAGES.en.guided.m3.session.restoreDraft;
    expect(container.textContent).toContain(restore);
    return restore;
  }

  test.each([
    ['option', 'Saved input', null], ['option', '', null], ['retry', 'Saved input', null],
    ['option', 'Saved input', 'New question'], ['retry', 'Saved input', ''],
  ] as const)('%s preserves a recoverable draft unless the user edits the box (%j to %j)', async (action, input, edit) => {
    const saved = blueprintSession();
    const prompt = turn(saved.brainstorm.latest_rfc_draft);
    prompt.guide = { ...prompt.guide, question: 'Continue?', options: ['Yes'] };
    Object.assign(saved.brainstorm, { guided_turn_snapshot: JSON.stringify(prompt), guided_input: input,
      guided_retry_error: action === 'retry' ? 'Try again' : null });
    server = fakeServer(saved);
    const workspace = { path: '/repo', generation: 1 };
    server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace }));
    const draftRecovery = new Map([[workspace.path, { guided_input: 'Unsent notes' }]]);
    const restore = await mountWithDraft(draftRecovery);
    await click(byClass('guided-brainstorm__' + action));
    expect(server.calls.brainstormChat).toHaveBeenCalledOnce();
    expect(server.saved().brainstorm.messages.at(-2)?.content).toBe(action === 'option' ? 'Yes' : 'Build it');
    expect(server.saved().brainstorm.guided_input).toBe(input);
    expect(container.textContent).toContain(restore);
    if (edit === null) await click(button(restore));
    else await editBlueprint(edit);
    expect(container.textContent).not.toContain(restore);
    expect(propsOf(byClass('guided-brainstorm__input')).value).toBe(edit ?? 'Unsent notes');
  });

  test.each(['reply', 'parent', 'restored clear', 'manual clear', 'new edit'])(
    'an automatic replan RFC respects unsaved paste edits (%s)', async mode => {
      const saved = mode === 'reply' ? blueprintSession() : session('blueprint');
      const workspace = { path: '/repo', generation: 1 };
      saved.active_run_id = 'run-1';
      saved.brainstorm.replan_contexts = { 'run-1': JSON.stringify({ ok: true, status: 'SUPERSEDED',
        run_id: 'run-1', failed_tasks: [], last_errors: {}, current_sha: shaB, run_summary: '' }) };
      if (mode !== 'reply') Object.assign(saved.brainstorm, { latest_rfc_draft: '', has_online_draft: false,
        guided_entry: 'paste', ...(mode === 'restored clear' && { guided_pasted_rfc: '# Previous' }) });
      const unsaved = mode === 'restored clear' ? '' : '# Unsent notes';
      server = fakeServer(saved);
      server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace }));
      const rfcGate = deferred();
      server.client.getRunRfc = vi.fn<BatonApiClient['getRunRfc']>(async run_id => {
        await rfcGate.promise;
        return { run_id, rfc: { text: '# Parent', bytes: 8, truncated: false } };
      });
      const finish = rfcGate.resolve;
      const restore = await mountWithDraft(new Map([[workspace.path, { guided_pasted_rfc: unsaved }]]));
      const markdown = () => propsOf(byClass('rfc-step__markdown')).value;
      if (mode === 'new edit' || mode === 'manual clear') {
        const value = mode === 'new edit' ? '# New' : '';
        await editBlueprint('# Initial', 'rfc-step__markdown');
        await editBlueprint(value, 'rfc-step__markdown');
        await act(async () => finish());
        expect(server.client.getRunRfc).toHaveBeenCalledOnce();
        expect(container.textContent).not.toContain(restore);
        expect(markdown()).toBe(value);
        return;
      }
      if (mode === 'reply') await submitBlueprintMessage('Improve it');
      if (mode === 'parent') await act(async () => finish());
      if (mode !== 'restored clear') expect(server.saved().brainstorm.guided_pasted_rfc)
        .toBe(mode === 'reply' ? '# Revised blueprint' : '# Parent');
      await click(button(restore));
      if (mode === 'restored clear') expect(server.client.getRunRfc).not.toHaveBeenCalled();
      if (mode === 'reply') await click(byClass('guided-brainstorm__entry-switch'));
      expect(markdown()).toBe(unsaved);
      if (mode === 'reply') {
        await editBlueprint('', 'rfc-step__markdown');
        await click(byClass('guided-brainstorm__entry-switch'));
        await click(byClass('guided-brainstorm__entry-switch'));
        expect(markdown()).toBe('');
      }
    });

  test.each(['restore', 'unmount', 'clear', 'new session'])(
    'opening a chat reply for direct editing keeps recovery separate from the seed (%s)', async mode => {
      vi.useFakeTimers();
      const saved = session('blueprint');
      Object.assign(saved.brainstorm, { latest_rfc_draft: '', has_online_draft: false,
        ...(mode === 'restore' && { guided_entry: 'chat', guided_pasted_rfc: '' }) });
      const workspace = { path: '/repo', generation: 1 };
      server = fakeServer(saved);
      server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace }));
      const pending = { guided_pasted_rfc: '# Unsent' };
      const recovery = new Map([[workspace.path, { ...pending }]]);
      const restore = await mountWithDraft(recovery);
      await submitBlueprintMessage('Draft a plan');
      await click(byClass('guided-brainstorm__entry-switch'));
      const markdown = () => propsOf(byClass('rfc-step__markdown')).value;
      expect(markdown()).toBe('# Revised blueprint');
      if (mode === 'unmount') {
        unmountAll();
        expect(recovery.get(workspace.path)).toEqual({ ...pending, guided_entry: 'paste' });
        return;
      }
      await act(async () => { vi.advanceTimersByTime(400); });
      expect(server.saved().brainstorm).toMatchObject({ guided_entry: 'paste', guided_pasted_rfc: '# Revised blueprint' });
      expect(container.textContent).toContain(restore);
      if (mode === 'new session') {
        await click(button('Start a new session'));
        await click(button('Discard and reset'));
        expect(recovery.size).toBe(0);
      } else {
        if (mode === 'clear') await editBlueprint('', 'rfc-step__markdown');
        else await click(button(restore));
        expect(markdown()).toBe(mode === 'clear' ? '' : pending.guided_pasted_rfc);
      }
      expect(container.textContent).not.toContain(restore);
    });

  test.each(['clear', 'unsaved', 'newer', 'blank'])('restoring an interrupted revision editor switch respects the current RFC (%s)', async mode => {
    vi.useFakeTimers();
    const saved = blueprintSession(), workspace = { path: '/repo', generation: 1 };
    saved.active_run_id = 'run-1';
    Object.assign(saved.brainstorm, { guided_entry: 'paste', guided_pasted_rfc: mode === 'unsaved' ? '' : '# Previous',
      guided_draft_parent_run_id: 'run-1', replan_contexts: { 'run-1': '{}' } });
    server = fakeServer(saved);
    server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace }));
    const recovery = new Map([[workspace.path, { guided_pasted_rfc: '# Unsent' }]]);
    const restore = await mountWithDraft(recovery);
    const edit = mode === 'blank' ? '# Saved edit' : '';
    if (mode !== 'unsaved') await editBlueprint(edit, 'rfc-step__markdown');
    await click(byClass('guided-brainstorm__entry-switch'));
    await act(async () => { vi.advanceTimersByTime(400); });
    await click(byClass('guided-brainstorm__entry-switch'));
    expect(propsOf(byClass('rfc-step__markdown')).value).toBe(edit);
    unmountAll();
    if (mode === 'newer' || mode === 'blank') {
      const newer = server.saved();
      newer.brainstorm.guided_pasted_rfc = mode === 'newer' ? '# Newer' : '';
      server.setSaved(newer);
    }
    await mountWithDraft(recovery);
    await click(button(restore));
    const expected = mode === 'newer' ? '# Newer' : mode === 'unsaved' ? '# Unsent' : '';
    expect(propsOf(byClass('rfc-step__markdown')).value).toBe(expected);
    expect(server.saved().brainstorm).toMatchObject({ guided_entry: 'paste', guided_pasted_rfc: expected });
    expect(server.saved().brainstorm.latest_rfc_draft).toBe(edit || saved.brainstorm.latest_rfc_draft);
  });

  test.each([false, true])('restoring the editor after a reset respects a manual clear (%s)', async cleared => {
    const saved = blueprintSession(), workspace = { path: '/repo', generation: 1 };
    Object.assign(saved.brainstorm, { guided_entry: 'chat', guided_pasted_rfc: '' });
    server = fakeServer(saved);
    server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace }));
    const pending = { guided_entry: 'paste' as const, ...(cleared && { guided_pasted_rfc: '' }) };
    const restore = await mountWithDraft(new Map([[workspace.path, pending]]));
    await click(button(restore));
    expect(propsOf(byClass('rfc-step__markdown')).value).toBe(cleared ? '' : saved.brainstorm.latest_rfc_draft);
  });

  test.each(['before', 'after'])('returning from history %s a reply keeps the next blueprint draft', async (when) => {
    const saved = blueprintSession();
    saved.brainstorm.selected_l0_model = 'codex:preferred@high';
    server = fakeServer(saved);
    const answer = server.calls.brainstormChat.getMockImplementation()!;
    const chatGate = deferred();
    server.calls.brainstormChat.mockImplementationOnce(async (payload) => {
      await chatGate.promise;
      return answer(payload);
    });
    const finish = chatGate.resolve;
    const history = snap({ id: 'earlier', status: 'RUNNING' });
    const host = (other: boolean, version = 1) => createElement(GuidedWorkbench, {
      locale: 'en', apiMode: 'local', client: server.client, liveSnapshot: other ? history : null, onFollowRun: vi.fn(),
      defaultsVersion: version, providersVersion: version,
      route: other ? { view: 'run', runId: 'earlier', stage: 'build' } : { view: 'blueprint' },
    });
    const dom = await mountDom(host(false));
    container = dom.container;
    await submitBlueprintMessage('First message');
    await editBlueprint('Next message');
    await dom.render(host(true));
    const reads = server.calls.getL0Models.mock.calls.length;
    const recommendations = server.calls.recommendBlueprint.mock.calls.length;
    await dom.render(host(true, 2));
    expect(server.calls.getL0Models).toHaveBeenCalledTimes(reads);
    expect(server.calls.recommendBlueprint).toHaveBeenCalledTimes(recommendations);
    if (when === 'before') {
      await dom.render(host(false, 2));
      expect(propsOf(byClass('guided-brainstorm__send')).disabled).toBe(true);
      expect(propsOf(byClass('guided-brainstorm__model-controls')).disabled).toBe(true);
      await editBlueprint('Edited after returning');
    }
    await act(async () => finish());
    expect(server.calls.brainstormChat).toHaveBeenCalledOnce();
    const expected = when === 'before' ? 'Edited after returning' : 'Next message';
    expect(server.saved().brainstorm).toMatchObject({ guided_input: expected, selected_l0_model: 'codex:preferred@high' });
    if (when === 'after') await dom.render(host(false, 2));
    expect(server.calls.getL0Models).toHaveBeenCalledTimes(reads + 1);
    expect(propsOf(byClass('guided-brainstorm__input')).value).toBe(expected);
    expect(propsOf(byClass('guided-brainstorm__send')).disabled).toBe(false);
  });

  test('sending a blueprint keeps the saved workspace identity across an intervening switch', async () => {
    const message = 'Add a regression check';
    const project = switchAfterSave(patch => patch.brainstorm?.guided_input === message);
    const fetchImpl = vi.fn<typeof fetch>(async (_input, init) => {
      const request = JSON.parse(String(init?.body));
      if (request.expected_workspace && request.expected_workspace.path !== project.workspace.path) {
        return Response.json({ code: 'WORKSPACE_CHANGED', error: 'Workspace changed' }, { status: 409 });
      }
      return Response.json(turn('# Wrong project draft'));
    });
    const api = new BatonApiClient('', fetchImpl);
    api.mode = 'local';
    server.client.brainstormChat = api.brainstormChat.bind(api);

    await mount();
    await submitBlueprintMessage(message);

    expect(project.workspace).toBe(project.target);
    expect(server.calls.saveGuidedSession).toHaveBeenCalledWith({ brainstorm: { guided_input: message } }, project.source);
    expect(fetchImpl).toHaveBeenCalledExactlyOnceWith('/api/brainstorm/chat', expect.objectContaining({
      method: 'POST', body: expect.any(String),
    }));
    expect(JSON.parse(String(fetchImpl.mock.calls[0][1]?.body))).toMatchObject({
      expected_workspace: project.source, messages: expect.arrayContaining([{ role: 'user', content: message }]),
    });
    expect(container.textContent).toContain(MESSAGES.en.guided.m3.brainstorm.workspaceChanged);
    expect(propsOf(byClass('guided-brainstorm__input')).value).toBe(message);
  });

  test('sign-off buttons and the full report link retain the assistant link workspace', async () => {
    const source = { path: '/repo', generation: 1 };
    const target = { path: '/other', generation: 2 };
    const runId = 'run-1';
    const runRoute = `/api/runs/${runId}`;
    const stashSha = 'a'.repeat(40);
    let workspace = source;
    const saved = blueprintSession();
    saved.active_stage = 'signoff';
    saved.active_run_id = runId;
    server = fakeServer(saved);
    const snapshot = snap({ id: runId, status: 'READY_FOR_FINAL_GATE', parent_run_id: null,
      base_ref: 'main', start_sha: shaA, result_sha: shaB });
    server.runs.set(runId, snapshot);
    const criterion = { index: 1, text: 'The check passes.', state: 'not_linked', result: null,
      proposal: { gate_commands: ['npm test'], source: 'model_proposed' }, receipts: [], files: [] };
    const writes = new Map<string, number>();
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = new URL(String(input), 'http://studio.test');
      const expected = url.searchParams.get('expected_workspace');
      if (expected && expected !== JSON.stringify(workspace)) {
        if (init?.method === 'POST') writes.set(url.pathname, 409);
        return Response.json({ code: 'WORKSPACE_CHANGED', error: 'Workspace changed' }, { status: 409 });
      }
      switch (url.pathname) {
        case runRoute: return Response.json(snapshot);
        case `${runRoute}/handoffs`: return Response.json({ handoffs: [], receipts: [] });
        case `${runRoute}/evidence`:
          return Response.json({ run_id: runId, rfc_available: true, criteria: [criterion], run_level_receipts: [],
            summary: { criteria: 1, passed: 0, failed: 0, files_only: 0, not_linked: 1, receipts: 0 } });
        case `${runRoute}/report`: return Response.json({ battle_report_markdown: '' });
        case `${runRoute}/rfc`: return Response.json({ rfc: null });
        case `${runRoute}/translations`: return Response.json({ translations: {} });
        case `${runRoute}/finalize`:
          return Response.json({ ok: true, run_id: runId, action: 'approve', status: 'COMPLETED',
            merged_commit: shaB, changed_files: [], stashed: { stash_sha: stashSha, files: ['notes.md'], message: 'saved' } });
        case `${runRoute}/criterion-bindings/confirm`:
        case '/api/workspace/open':
        case '/api/workspace/stash/restore':
          writes.set(url.pathname, 200);
          return Response.json({ ok: true });
        default: throw new Error(`Unexpected request ${input}`);
      }
    });
    const api = new BatonApiClient('', fetchImpl);
    api.mode = 'local';
    server.client.confirmCriterionBinding = api.confirmCriterionBinding.bind(api);
    server.client.openWorkspacePath = api.openWorkspacePath.bind(api);
    server.client.restoreWorkspaceStash = api.restoreWorkspaceStash.bind(api);
    await mount(undefined, api.withRunWorkspace(source));

    const copy = MESSAGES.en.guided;
    await click(button(copy.signOff.approveInto('main')));
    workspace = target;
    await click(button(copy.evidence.confirmBinding));
    await click(button(copy.signOff.openFolder));
    await click(button(copy.m3.signOff.dirtyWorktree.restoreStash));

    expect([...writes]).toEqual([
      [`${runRoute}/criterion-bindings/confirm`, 409],
      ['/api/workspace/open', 409],
      ['/api/workspace/stash/restore', 409],
    ]);
    expect(container.textContent).toContain(copy.evidence.confirmFailed);
    const report = new URL(String(propsOf(byClass('guided-sign-off__report')).href), 'http://studio.test');
    expect(report.searchParams.get('expected_workspace')).toBe(JSON.stringify(source));
  });

  test('refresh before launch completes replays the saved key and converges on one run', async () => {
    server = fakeServer(blueprintSession());
    const answerFirstStart = leaveFirstStartUnanswered();
    await mount(); await launchAndConfirm();
    expect(server.saved().active_run_id).toBeNull();
    expect(server.saved().workflow.guided_pending_launch).toBeTruthy();
    await refresh();
    await launchAndConfirm();
    const keys = server.calls.startRun.mock.calls.map(([payload]) => payload.launch_request_id);
    expect(keys).toEqual(['launch-key', 'launch-key']);
    expect(server.runs.size).toBe(1);
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('live');
    await answerFirstStart();
  });

  test('a pasted RFC survives an unanswered start and a refresh, and the retry sends the saved request once more', async () => {
    const pasted = '# Health endpoint\n\n## Goals\n- Add a health endpoint.\n';
    const wait = () => act(async () => { await vi.advanceTimersByTimeAsync(450); });
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      server = fakeServer(session('blueprint'));
      const answerFirstStart = leaveFirstStartUnanswered();
      await mount();
      await editBlueprint(pasted, 'rfc-step__markdown');
      await wait();
      expect(server.calls.recommendBlueprint).toHaveBeenCalledWith(pasted, null, false);
      await launchAndConfirm();
      expect(server.saved().workflow.guided_pending_launch).toBeTruthy();
      expect(server.saved().active_run_id).toBeNull();

      await refresh();
      await wait();
      expect(propsOf(byClass('rfc-step__markdown')).value).toBe(pasted);
      expect(propsOf(byClass('rfc-step__markdown')).readOnly).toBe(true);
      await click(byClass('action-dock__primary'));
      expect(container.textContent).toContain('Health endpoint');
      await click(byClass('guided-launch-bar__confirm-start'));
      const payloads = server.calls.startRun.mock.calls.map(([payload]) => payload);
      expect(payloads.map((payload) => payload.launch_request_id)).toEqual(['launch-key', 'launch-key']);
      expect(payloads[1]).toEqual(payloads[0]);
      expect(payloads[0]).toMatchObject({ rfc_markdown: pasted, mode: 'overnight' });
      expect(server.runs.size).toBe(1);
      expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('live');
      await answerFirstStart();
    } finally {
      vi.useRealTimers();
    }
  });

  test('FAILED returns to Blueprint and starts a child using the revised draft', async () => {
    const saved = blueprintSession(); saved.active_stage = 'build'; saved.active_run_id = 'run-1';
    saved.workflow.guided_pending_launch = JSON.stringify({ launch_request_id: 'old-key', rfc_markdown: '# Blueprint',
      mode: 'overnight', lineup: recommendation.lineup, preset: null });
    saved.workflow.launch_request_id = 'old-key';
    server = fakeServer(saved);
    server.runs.set('run-1', snap({ id: 'run-1', status: 'FAILED', parent_run_id: null,
      base_ref: 'main', start_sha: shaA, result_sha: shaB }));
    await mount();
    await stopAndReplan();
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('brainstorm');
    expect(container.textContent).toContain('failed check');
    expect(server.saved().workflow.guided_pending_launch).toBeNull();
    await submitBlueprintMessage('Fix tests');
    expect(server.calls.brainstormChat).toHaveBeenCalledWith(expect.objectContaining({
      revision_context: { prior_rfc: '# Blueprint', requested_changes: 'Fix tests' },
      failure_context: expect.stringContaining('failed check'),
    }));
    const launch = byClass('action-dock__primary'); expect(propsOf(launch).disabled).toBe(false);
    await launchAndConfirm();
    expect(server.calls.requestChanges.mock.lastCall!.slice(0, 2)).toEqual(['run-1', expect.stringContaining('# Revised blueprint')]);
    expect(server.calls.startRun).not.toHaveBeenCalled();
    expect(server.saved().active_run_id).toBe('run-2');
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('live');
  });

  test.each([
    ['Undo latest revision', 'revert_revision', shaB],
    ['Abandon all revisions', 'abandon_all', shaA],
  ])('request changes moves A→B→C through Blueprint and %s targets the selected SHA', async (label, mode, target) => {
    await mountAtSignOff();
    await click(button('Request changes'));
    const note = byClass('guided-sign-off__note');
    await act(async () => { (propsOf(note).onChange as (event: unknown) => void)({ currentTarget: { value: 'Add coverage' } }); });
    await click(button('Send back to blueprint'));
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('brainstorm');
    expect(server.calls.stopAndReplan).toHaveBeenCalledOnce();
    await refresh();
    expect(propsOf(byClass('guided-brainstorm__input')).value).toBe('Add coverage');
    await submitBlueprintMessage('Add coverage');
    expect(server.calls.brainstormChat.mock.calls.at(-1)?.[0]).not.toHaveProperty('failure_context');
    await launchAndConfirm();
    expect(server.calls.requestChanges.mock.lastCall!.slice(0, 2)).toEqual(['run-1', expect.stringContaining('Add coverage')]);
    const child = server.runs.get('run-2')!;
    expect(child.run).toMatchObject({ parent_run_id: 'run-1', start_sha: shaB, result_sha: shaC });
    child.run!.status = 'READY_FOR_FINAL_GATE';
    await refresh();
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('signoff');
    const targetBtn = findNode(container, (node, props) => node.nodeName === 'BUTTON' && props['data-mode'] === mode);
    assert(targetBtn, `Expected time machine target for ${mode}`);
    expect(targetBtn.textContent).toContain(mode === 'revert_revision' ? 'Previous revision result' : 'Original base before all revisions');
    await click(targetBtn);
    expect(container.textContent).toContain(target.slice(0, 7));
    expect(findNode(container, (_node, props) => props.title === target)).toBeDefined();
    await click(button('Confirm rollback'));
    expect(server.calls.rollbackRun).toHaveBeenCalledWith('run-2', mode);
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('signoff');
    await refresh();
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('signoff');
    await stopAndReplan();
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('brainstorm');
  });

  test('merge completion stays on Sign-Off and exposes guarded undo', async () => {
    await mountAtSignOff();
    await click(button('Approve & merge into main'));
    expect(server.calls.finalizeRun).toHaveBeenCalledOnce();
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('signoff');
    await refresh();
    const undoTarget = findNode(container, (node, props) => node.nodeName === 'BUTTON' && props['data-mode'] === 'undo');
    assert(undoTarget, 'Expected time machine undo target');
    await click(undoTarget);
    await click(button('Confirm rollback'));
    expect(server.calls.rollbackRun).toHaveBeenCalledWith('run-1', 'undo');
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('signoff');
  });

  test.each(['success', 'cancel', 'rejected', 'new edit', 'replacement', 'reopened', 'switch at receipt']
    .flatMap(outcome => [['conversation', outcome], ['session', outcome]]))(
    'clearing the %s discards only its confirmed recovery fields (%s)', async (scope, outcome) => {
      const saved = blueprintSession();
      let workspace = { path: '/repo', generation: 1 };
      const pending = { guided_input: 'Unsent', guided_pasted_rfc: '# Unsaved RFC', guided_entry: 'chat' as const };
      const draftRecovery = new Map([[workspace.path, { ...pending }]]);
      server = fakeServer(saved);
      server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace }));
      const resetGate = deferred();
      server.calls.resetGuidedSession.mockImplementation(async () => {
        await resetGate.promise;
        if (outcome === 'rejected') throw new ApiError(409, 'Changed', { code: 'BRAINSTORM_SESSION_CHANGED' });
        if (scope === 'session') return session('setup');
        return { ...saved, brainstorm: { ...saved.brainstorm, messages: [], latest_rfc_draft: '',
          guided_turn_snapshot: null, guided_input: '', guided_pasted_rfc: '', guided_entry: 'chat' } };
      });
      const finish = resetGate.resolve;
      const restore = await mountWithDraft(draftRecovery);
      if (scope === 'session') {
        await click(button('Start a new session'));
        await click(button(outcome === 'cancel' ? 'Cancel' : 'Discard and reset'));
      } else {
        await click(byClass('guided-brainstorm__restart'));
        await click(byClass('guided-brainstorm__restart-' + (outcome === 'cancel' ? 'cancel' : 'confirm')));
      }
      expect(server.calls.resetGuidedSession).toHaveBeenCalledTimes(outcome === 'cancel' ? 0 : 1);
      if (outcome === 'new edit') draftRecovery.get(workspace.path)!.guided_input = 'New input';
      if (outcome === 'replacement') draftRecovery.set(workspace.path, { ...pending });
      const reopen = () => {
        workspace = { ...workspace, generation: 2 };
        dispatchWorkspaceChanged(workspace);
      };
      if (outcome === 'reopened') await act(async () => reopen());
      if (outcome !== 'cancel') await act(async () => {
        if (outcome === 'switch at receipt') reopen();
        finish();
      });
      expect(container.textContent.includes(restore)).toBe(outcome !== 'success');
      expect(draftRecovery.get(workspace.path)).toEqual(outcome === 'success' ? undefined
        : outcome === 'new edit' ? { guided_input: 'New input' } : pending);
    });

  test('Start over resets the saved draft and returns to Workspace', async () => {
    server = fakeServer(blueprintSession()); await mount();
    await click(button('Start a new session'));
    await click(button('Discard and reset'));
    expect(server.calls.resetGuidedSession).toHaveBeenCalledOnce();
    expect(server.saved().brainstorm.latest_rfc_draft).toBe('');
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('setup');
    await click(button('Use team'));
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('brainstorm');
  });

  test('Workspace & tools opens from the readiness capsule without leaving Blueprint, also after a refresh', async () => {
    server = fakeServer(blueprintSession()); await mount();
    expect(propsOf(byClass('guided-workbench__setup')).hidden).toBe(true);
    await click(byClass('readiness-capsule__pill'));
    expect(propsOf(byClass('guided-workbench__setup')).hidden).toBe(false);
    expect(server.saved().active_stage).toBe('blueprint');
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('brainstorm');
    await refresh();
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('brainstorm');
  });

  test('does not leave Workspace before its Blueprint transition is saved', async () => {
    server = fakeServer(session('setup'));
    const write = server.calls.saveGuidedSession.getMockImplementation()!;
    const saveGate = deferred();
    server.calls.saveGuidedSession.mockImplementationOnce(async (patch) => {
      await saveGate.promise;
      return write(patch);
    });
    await mount(); await click(button('Use team'));
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('setup');
    await act(async () => { saveGate.resolve(); });
    expect(propsOf(byClass('guided-workbench__body'))['data-step']).toBe('brainstorm');
    expect(server.saved().active_stage).toBe('blueprint');
  });
});

describe('revision response recovery', () => {
  test.each(['submit', 'recover'] as const)('keeps a revision in its source workspace during %s', async (phase) => {
    const source = { path: '/repo', generation: 1 };
    const target = { path: '/other', generation: 2 };
    const parentId = 'run-1';
    const payload = { launch_request_id: 'saved-revision', rfc_markdown: '# Revised in A', mode: 'overnight' as const,
      lineup: recommendation.lineup, preset: null };
    const saved = blueprintSession();
    saved.active_run_id = parentId;
    saved.workflow.guided_pending_launch = JSON.stringify(payload);
    saved.brainstorm.replan_contexts = { [parentId]: JSON.stringify({ ok: true, status: 'SUPERSEDED', run_id: parentId,
      failed_tasks: [], last_errors: {}, current_sha: shaB, run_summary: '' }) };
    const targetParent = { id: parentId, status: 'PAUSED', events: ['run_paused'] };
    const targetChildren: string[] = [];
    let workspace = source;
    let sessionReads = 0;
    const requests: { path: string; expected: string | null }[] = [];
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = new URL(String(input), 'http://studio.test');
      if (url.pathname === '/api/guided/session') {
        const response = Response.json({ session: saved, workspace });
        if (++sessionReads === (phase === 'submit' ? 1 : 2)) workspace = target;
        return response;
      }
      const expected = url.searchParams.get('expected_workspace');
      requests.push({ path: url.pathname, expected });
      if (expected && expected !== JSON.stringify(workspace)) {
        return Response.json({ code: 'WORKSPACE_CHANGED' }, { status: 409 });
      }
      if (url.pathname === `/api/runs/${parentId}/request-changes`) {
        if (workspace === source) return Response.json({ error: 'Response lost' }, { status: 502 });
        targetParent.status = 'SUPERSEDED';
        targetParent.events.push('revision_requested');
        targetChildren.push('new-child');
        return Response.json({ run_id: parentId, status: 'SUPERSEDED', revision_run_id: 'new-child' });
      }
      return Response.json({ runs: [targetParent] });
    });
    const client = new BatonApiClient('', fetchImpl);
    client.mode = 'local';

    await expect(startReplannedRevision(client, parentId, payload)).rejects.toMatchObject({
      status: 409, code: 'WORKSPACE_CHANGED',
    });
    expect(requests).toEqual([
      { path: `/api/runs/${parentId}/request-changes`, expected: JSON.stringify(source) },
      ...(phase === 'recover' ? [{ path: '/api/runs', expected: JSON.stringify(source) }] : []),
    ]);
    expect(targetParent).toEqual({ id: parentId, status: 'PAUSED', events: ['run_paused'] });
    expect(targetChildren).toEqual([]);
  });

  test.each(['matching request', 'different request', 'workspace switched', 'another run chosen'] as const)('recovers a revision with %s', async (scenario) => {
    const saved = { ...blueprintSession(), revision: 0 };
    saved.active_run_id = 'run-1';
    const context = { ok: true, status: 'SUPERSEDED', run_id: 'run-1', failed_tasks: [], last_errors: {},
      current_sha: shaB, run_summary: '' };
    saved.brainstorm.replan_contexts = { 'run-1': JSON.stringify(context) };
    saved.brainstorm.guided_revision = JSON.stringify({ run_id: 'run-1', requested_changes: 'Add coverage' });
    const payload = { launch_request_id: 'same-key', rfc_markdown: '# Revised', mode: 'overnight' as const,
      lineup: recommendation.lineup, preset: null };
    saved.workflow.guided_pending_launch = JSON.stringify(payload);
    const server = fakeServer(saved);
    const source = { path: '/repo', generation: 1 };
    const target = { path: '/beta', generation: 2 };
    const targetSession = { ...session('signoff'), workspace_path: target.path, active_run_id: 'beta-run',
      open_human_gate: { run_id: 'beta-run', task_id: 'decision' }, open_drawer: { run_id: 'beta-run', task_id: 'inspect' } };
    server.calls.getGuidedSession.mockImplementation(async () => ({ ...server.saved(), workspace: source }));
    const parent = snap({ id: 'run-1', status: 'SUPERSEDED', parent_run_id: null,
      base_ref: 'main', start_sha: shaA, result_sha: shaB });
    parent.events.push({ kind: 'revision_requested', message: scenario !== 'different request'
      ? 'Add coverage\n\nRevised blueprint:\n\n# Revised' : 'A different request',
    payload: { revision_run_id: 'run-2' } });
    server.runs.set('run-1', parent);
    server.runs.set('run-2', snap({ id: 'run-2', status: 'RUNNING', parent_run_id: 'run-1',
      base_ref: 'main', start_sha: shaB, result_sha: shaC }));
    server.calls.requestChanges.mockRejectedValue(new ApiError(409, 'already superseded', { code: 'RUN_SUPERSEDED' }));
    if (scenario === 'workspace switched' || scenario === 'another run chosen') {
      const newer = scenario === 'workspace switched' ? targetSession
        : { ...structuredClone(saved), revision: 1, active_stage: 'build' as const, active_run_id: 'chosen-run' };
      const code = scenario === 'workspace switched' ? 'WORKSPACE_CHANGED' : 'SESSION_CONFLICT';
      const write = server.calls.saveGuidedSession.getMockImplementation()!;
      server.calls.getLineageRun.mockImplementation(async (runId) => {
        if (runId === 'run-1') server.setSaved(newer);
        return structuredClone(server.runs.get(runId) ?? snap(null));
      });
      server.calls.saveGuidedSession.mockImplementation(async (patch, expected, revision) => {
        const current = scenario === 'workspace switched' ? target : source;
        if (expected && (expected.path !== current.path || expected.generation !== current.generation)) {
          throw new ApiError(409, 'The workspace changed', { code: 'WORKSPACE_CHANGED' });
        }
        if (revision !== undefined && revision !== server.saved().revision) {
          throw new ApiError(409, 'The session changed', { code: 'SESSION_CONFLICT' });
        }
        return write(patch);
      });
      await expect(startReplannedRevision(server.client, 'run-1', payload)).rejects.toMatchObject({ status: 409, code });
      expect(server.calls.saveGuidedSession).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ active_run_id: 'run-2' }), source, 0);
      expect(server.saved()).toEqual(newer);
    } else if (scenario === 'matching request') {
      await expect(startReplannedRevision(server.client, 'run-1', payload)).resolves.toBe('run-2');
      expect(server.saved().active_run_id).toBe('run-2');
      expect(server.calls.saveGuidedSession).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ active_run_id: 'run-2' }), source, 0);
    } else {
      await expect(startReplannedRevision(server.client, 'run-1', payload)).rejects.toThrow('already superseded');
      expect(server.saved().active_run_id).toBe('run-1');
    }
  });
});
