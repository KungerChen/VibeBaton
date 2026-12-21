import { act, createElement, useCallback, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { BatonApiClient, CliDriver, GuidedSession, GuidedSessionPatch, WorkspaceInfo } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import type { LiveRunSnapshot } from '../../types/graph';
import { TestDocument, TestElement, TestNode, propsOf } from '../../testSupport/reactDom';
import { GuidedWorkbench } from './GuidedWorkbench';

vi.mock('../CanvasWorkspace', () => ({ CanvasWorkspace: () => createElement('div', { 'data-testid': 'live-canvas' }) }));

// The real workbench with the real Workspace & tools wizard; only the server and the graph renderer are fakes.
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

const codex: CliDriver = {
  id: 'codex', name: 'Codex', tier: 'official', binary: 'codex', summary_en: '', summary_zh: '', prereq: [],
  install_cmd: ['npm', 'install', '-g', 'codex'], login_cmd: ['codex', 'login'], official_url: 'https://example.invalid',
  command_template: [], version_cmd: [], provider_ids: ['codex_sub'], env_keys: [],
};
const repo: WorkspaceInfo = { path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false };
const roles = { brainstorm_and_final_gate: 'codex_sub', critical_executor: 'codex_sub' };

function session(stage: GuidedSession['active_stage'], runId: string | null = null): GuidedSession {
  return { schema_version: 1, active_stage: stage, workspace_path: '/repo',
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: { mode: 'overnight', lineup: { roles: runId ? roles : {}, model_overrides: {} }, preset: null, panel_enabled: false,
      launch_request_id: null },
    active_run_id: runId, open_human_gate: null, open_drawer: null };
}

function fakeServer(initial: GuidedSession, options: { workspace?: WorkspaceInfo; toolReady?: boolean } = {}) {
  let saved = structuredClone(initial);
  const ready = options.toolReady ?? true;
  const client = {
    getGuidedSession: vi.fn(async () => structuredClone(saved)),
    saveGuidedSession: vi.fn(async (patch: GuidedSessionPatch) => {
      saved = merge(saved, patch as Record<string, unknown>) as unknown as GuidedSession;
      return structuredClone(saved);
    }),
    resetGuidedSession: vi.fn(),
    getWorkspaceInfo: vi.fn(async () => options.workspace ?? repo),
    getCliRegistry: vi.fn(async () => ({ schema_version: 1, drivers: [codex], tags: [] })),
    scanCliRegistry: vi.fn(async () => ({
      scan: { drivers: [{ id: 'codex', status: ready ? 'ready' : 'missing', binary_path: null, version: null, prereq_missing: [],
        reason_en: '', reason_zh: '' }], http_api_keys_present: [], scanned_at: 1 },
      lineup: ready ? { ready: true, roles, source: 'cli', notes_en: 'Ready.', notes_zh: '就绪。' }
        : { ready: false, roles: {}, source: 'cli', notes_en: 'Install a tool.', notes_zh: '请安装工具。' },
    })),
    getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used: null })),
    saveLastUsedLineup: vi.fn(async () => ({ profiles: [], last_used: null })),
    selectWorkspace: vi.fn(), initGitWorkspace: vi.fn(), installCli: vi.fn(), loginCli: vi.fn(),
    getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
    getModelCatalog: vi.fn(async () => { throw new Error('use built-in catalog'); }),
    saveLineupProfile: vi.fn(), deleteLineupProfile: vi.fn(),
    getRolesConfig: vi.fn(async () => ({ budget_profile: 'balanced' })),
    checkRfc: vi.fn(), recommendBlueprint: vi.fn(), brainstormChat: vi.fn(), startRun: vi.fn(),
    getRun: vi.fn(async (id: string): Promise<LiveRunSnapshot> => ({
      run: { id, status: 'RUNNING' }, milestones: [], tasks: [], events: [], quotas: [] })),
  };
  return { client: client as unknown as BatonApiClient, calls: client, saved: () => structuredClone(saved) };
}

describe('the workbench with its real Workspace & tools wizard', () => {
  let root: Root | undefined;
  let container: TestElement;

  async function mount(server: ReturnType<typeof fakeServer>) {
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', { document, HTMLIFrameElement: class {}, matchMedia: () => ({ matches: true }),
      addEventListener() {}, removeEventListener() {},
      localStorage: { getItem: () => null, setItem() {}, removeItem() {} } });
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    function Host() {
      const [snapshot, setSnapshot] = useState<LiveRunSnapshot | null>(null);
      const follow = useCallback((id: string) => { void server.client.getRun(id).then(setSnapshot); }, []);
      return createElement(GuidedWorkbench, { locale: 'en', apiMode: 'local', client: server.client, liveSnapshot: snapshot, onFollowRun: follow });
    }
    await act(async () => { root!.render(createElement(Host)); });
    for (let turn = 0; turn < 5; turn += 1) await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
  function byClass(name: string) {
    const node = findNode(container, (_node, props) => typeof props.className === 'string' && props.className.split(' ').includes(name));
    assert(node, `Expected .${name}; got ${container.textContent}`);
    return node;
  }
  const step = () => propsOf(byClass('guided-workbench__body'))['data-step'];
  const capsuleState = () => propsOf(byClass('readiness-capsule'))['data-state'];
  const wizardHidden = () => propsOf(byClass('guided-workbench__setup')).hidden;

  afterEach(async () => {
    if (root) await act(async () => { root!.unmount(); });
    root = undefined;
    vi.unstubAllGlobals();
  });

  test('a ready first session saves the team once on acceptance and then opens Blueprint', async () => {
    const server = fakeServer(session('setup'));
    await mount(server);
    expect(step()).toBe('setup');
    expect(server.saved().active_stage).toBe('setup');
    expect(server.calls.saveLastUsedLineup).not.toHaveBeenCalled();
    const accept = findNode(container, (_node, props) => props['data-primary'] === 'true');
    assert(accept);
    expect(accept.textContent).toBe(MESSAGES.en.guided.m3.lineup.firstUse.accept);
    await act(async () => { (propsOf(accept).onClick as () => void)(); });
    expect(step()).toBe('brainstorm');
    expect(server.saved().active_stage).toBe('blueprint');
    expect(capsuleState()).toBe('ready');
    expect(wizardHidden()).toBe(true);
    expect(propsOf(byClass('guided-setup__button--primary'))['data-primary']).toBeUndefined();
    expect(propsOf(byClass('guided-brainstorm__send'))['data-primary']).toBe('true');
    expect(server.calls.saveLastUsedLineup).toHaveBeenCalledOnce();
    expect(container.textContent).toContain('/repo');

    await act(async () => { (propsOf(byClass('readiness-capsule__pill')).onClick as () => void)(); });
    expect(wizardHidden()).toBe(false);
    expect(propsOf(byClass('guided-brainstorm__send'))['data-primary']).toBeUndefined();
    const primary = findNode(container, (_node, props) => props['data-primary'] === 'true');
    expect(primary?.textContent).toBe(MESSAGES.en.guided.m3.readiness.done);
  });

  test('a workspace without Git stays on the wizard with the reason on the capsule', async () => {
    const server = fakeServer(session('setup'), { workspace: { ...repo, is_git_repo: false, branch: null, has_commits: false } });
    await mount(server);
    expect(step()).toBe('setup');
    expect(server.saved().active_stage).toBe('setup');
    expect(capsuleState()).toBe('blocked');
    expect(wizardHidden()).toBe(false);
    const primary = findNode(container, (_node, props) => props['data-primary'] === 'true');
    expect(primary?.textContent).toBe(MESSAGES.en.guided.setup.initGit);
    expect(propsOf(byClass('readiness-capsule__pill'))['aria-expanded']).toBe(true);
    expect(byClass('readiness-capsule__reason').textContent).toContain('Version history is off for this folder');
    expect(server.calls.saveLastUsedLineup).not.toHaveBeenCalled();
  });

  test('a restored Build session keeps its run and stage when no tool is ready, and does not open the wizard', async () => {
    const server = fakeServer(session('build', 'run-1'), { toolReady: false });
    await mount(server);
    expect(step()).toBe('live');
    expect(capsuleState()).toBe('blocked');
    expect(wizardHidden()).toBe(true);
    expect(server.saved().active_stage).toBe('build');
    expect(server.saved().active_run_id).toBe('run-1');
    expect(server.calls.saveGuidedSession).not.toHaveBeenCalledWith(expect.objectContaining({ active_stage: expect.anything() }));

    await act(async () => { (propsOf(byClass('readiness-capsule__pill')).onClick as () => void)(); });
    const primary = findNode(container, (_node, props) => props['data-primary'] === 'true');
    expect(primary?.textContent).toBe(MESSAGES.en.guided.setup.install);
  });
});
