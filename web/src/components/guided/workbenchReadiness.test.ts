import { act, createElement, useCallback, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { BatonApiClient, CliDriver, GuidedSession, GuidedSessionPatch, WorkspaceInfo } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { hasActiveOverlay } from '../../lib/overlay';
import type { LiveRunSnapshot } from '../../types/graph';
import { collectElements, findAncestor, resolveControlLabelText, TestElement, TestNode, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { GuidedWorkbench, type GuidedWorkbenchProps } from './GuidedWorkbench';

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

  async function mount(server: ReturnType<typeof fakeServer>, props: Partial<GuidedWorkbenchProps> = {}) {
    const { container: rootContainer, win, root: mounted } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
    Object.assign(win, {
      matchMedia: () => ({ matches: true }),
      localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    });
    container = rootContainer;
    root = mounted as unknown as Root;
    function Host({ changes }: { changes: Partial<GuidedWorkbenchProps> }) {
      const [snapshot, setSnapshot] = useState<LiveRunSnapshot | null>(null);
      const follow = useCallback((id: string) => { void server.client.getRun(id).then(setSnapshot); }, []);
      return createElement(GuidedWorkbench, { locale: 'en', apiMode: 'local', client: server.client, liveSnapshot: snapshot,
        onFollowRun: follow, ...changes });
    }
    const settle = async () => {
      for (let turn = 0; turn < 5; turn += 1) await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    };
    const show = async (changes: Partial<GuidedWorkbenchProps> = {}) => {
      await act(async () => { root!.render(createElement(Host, { changes })); });
      await settle();
    };
    await show(props);
    return show;
  }
  function byClass(name: string) {
    const node = findNode(container, (_node, props) => typeof props.className === 'string' && props.className.split(' ').includes(name));
    assert(node, `Expected .${name}; got ${container.textContent}`);
    return node as TestElement;
  }
  const step = () => propsOf(byClass('guided-workbench__body'))['data-step'];
  const capsuleState = () => propsOf(byClass('readiness-capsule'))['data-state'];
  const sheet = () => {
    const dialog = findNode(container, (node) => node instanceof TestElement
      && node.tagName === 'DIALOG' && node.className.split(/\s+/).includes('sheet'));
    assert(dialog, 'Expected the workspace Sheet');
    return dialog as TestElement;
  };
  function expectSheet(open: boolean) {
    const dialog = sheet();
    expect(dialog.open).toBe(open);
    expect(dialog.hasAttribute('hidden')).toBe(!open);
    expect(dialog.hasAttribute('inert')).toBe(!open);
    return dialog;
  }
  const setupMounted = () => Boolean(findNode(container, (_node, props) => props.className === 'guided-workbench__setup'));
  const visiblePrimaries = () => {
    const hidden = (el: TestElement) => el.hasAttribute('hidden') || el.hasAttribute('inert')
      || el.getAttribute('aria-hidden') === 'true' || (el.tagName === 'DIALOG' && !el.open);
    return collectElements(container, el => propsOf(el)['data-primary'] === 'true' && !hidden(el)
      && !findAncestor(el, hidden));
  };

  /** A native, enabled button in the Tab order with no hidden, inert or closed ancestor. */
  function expectKeyboardReachable(control: TestElement) {
    const outOfReach = (el: TestElement) => el.hasAttribute('hidden') || el.hasAttribute('inert')
      || el.getAttribute('aria-hidden') === 'true' || (el.tagName === 'DIALOG' && !el.open);
    expect(control.tagName).toBe('BUTTON');
    expect(control.getAttribute('type')).toBe('button');
    expect(control.disabled || control.hasAttribute('disabled')).toBe(false);
    expect(control.getAttribute('aria-disabled')).not.toBe('true');
    const tabIndex = control.getAttribute('tabindex');
    expect(tabIndex === null || Number(tabIndex) >= 0, `tabindex=${tabIndex}`).toBe(true);
    expect(outOfReach(control) || findAncestor(control, outOfReach) !== null).toBe(false);
  }
  /** Tab to the control and activate it; Enter or Space on a native button dispatches a click. */
  async function pressWithKeyboard(control: TestElement) {
    expectKeyboardReachable(control);
    await act(async () => {
      control.focus();
      control.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });
  }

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
    expectSheet(true);
    expect(server.calls.saveLastUsedLineup).not.toHaveBeenCalled();
    const accept = findNode(container, (_node, props) => props['data-primary'] === 'true');
    assert(accept);
    expect(accept.textContent).toBe(MESSAGES.en.guided.m3.lineup.firstUse.accept);
    await act(async () => { (propsOf(accept).onClick as () => void)(); });
    expect(step()).toBe('brainstorm');
    expect(server.saved().active_stage).toBe('blueprint');
    expect(capsuleState()).toBe('ready');
    expectSheet(false);
    expect(setupMounted()).toBe(true);
    expect(propsOf(byClass('guided-setup__button--primary'))['data-primary']).toBeUndefined();
    expect(propsOf(byClass('guided-brainstorm__send'))['data-primary']).toBe('true');
    expect(server.calls.saveLastUsedLineup).toHaveBeenCalledOnce();
    expect(propsOf(byClass('readiness-capsule__pill')).title).toContain('/repo');

    await act(async () => { (propsOf(byClass('readiness-capsule__pill')).onClick as () => void)(); });
    expectSheet(true);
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
    expectSheet(true);
    const primary = findNode(container, (_node, props) => props['data-primary'] === 'true');
    expect(primary?.textContent).toBe(MESSAGES.en.guided.setup.initGit);
    expect(propsOf(byClass('readiness-capsule__pill'))['aria-expanded']).toBe(true);
    expect(byClass('readiness-capsule__reason').textContent).toContain('Version history is off for this folder');
    expect(server.calls.saveLastUsedLineup).not.toHaveBeenCalled();
  });

  test('closing the wizard leaves a page that says what is missing and leads back to it', async () => {
    const server = fakeServer(session('setup'), { workspace: { ...repo, is_git_repo: false, branch: null, has_commits: false } });
    await mount(server);
    const close = collectElements(sheet(), (el) => el.className.split(/\s+/).includes('sheet__close'))[0];
    assert(close);
    await pressWithKeyboard(close);
    expectSheet(false);
    const copy = MESSAGES.en.guided.m3.readiness;
    const start = byClass('guided-workbench__start');
    expect(start.textContent).toContain(copy.noGit);
    expect(start.textContent).toContain(copy.teamNotAccepted);
    const [open] = visiblePrimaries();
    assert(open);
    expect(open.textContent).toBe(copy.openSetup);
    await pressWithKeyboard(open);
    expectSheet(true);
  });

  test('a restored Build session keeps its run and stage when no tool is ready, and does not open the wizard', async () => {
    const server = fakeServer(session('build', 'run-1'), { toolReady: false });
    await mount(server);
    expect(step()).toBe('live');
    expect(capsuleState()).toBe('blocked');
    expectSheet(false);
    expect(setupMounted()).toBe(true);
    expect(server.saved().active_stage).toBe('build');
    expect(server.saved().active_run_id).toBe('run-1');
    expect(server.calls.saveGuidedSession).not.toHaveBeenCalledWith(expect.objectContaining({ active_stage: expect.anything() }));

    await act(async () => { (propsOf(byClass('readiness-capsule__pill')).onClick as () => void)(); });
    expectSheet(true);
    const primary = findNode(container, (_node, props) => props['data-primary'] === 'true');
    expect(primary?.textContent).toBe(MESSAGES.en.guided.setup.install);
  });

  test('the configuration Sheet keeps its draft, closes by Escape and keyboard, restores focus and stays closed across page activity', async () => {
    const server = fakeServer(session('build', 'run-1'));
    const show = await mount(server);
    expect(step()).toBe('live');
    expectSheet(false);
    const scans = server.calls.scanCliRegistry.mock.calls.length;
    const pill = byClass('readiness-capsule__pill');
    await pressWithKeyboard(pill);
    const dialog = expectSheet(true);
    expect(hasActiveOverlay()).toBe(true);
    const title = collectElements(dialog, el => el.tagName === 'H2')[0];
    expect(title.textContent).toBe(MESSAGES.en.guided.m3.readiness.panelTitle);
    expect(dialog.getAttribute('aria-labelledby')).toBe(title.getAttribute('id'));
    const close = collectElements(dialog, el => el.className.split(/\s+/).includes('sheet__close'))[0];
    expect(resolveControlLabelText(close, dialog)).not.toBe('');
    const input = () => collectElements(dialog, el => el.className.split(/\s+/).includes('guided-setup__input'))[0];
    const change = propsOf(input()).onChange as (event: { target: { value: string } }) => void;
    await act(async () => change({ target: { value: '/draft' } }));
    expect(propsOf(input()).value).toBe('/draft');
    expect(visiblePrimaries().length).toBeLessThanOrEqual(1);
    expect(dialog.contains(visiblePrimaries()[0] ?? null)).toBe(true);

    expectKeyboardReachable(close);
    close.focus();
    const escape = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    await act(async () => { close.dispatchEvent(escape); await Promise.resolve(); });
    expect(escape.defaultPrevented).toBe(true);
    expect(hasActiveOverlay()).toBe(false);
    expectSheet(false);
    expect(container.ownerDocument.activeElement).toBe(pill);
    expect(propsOf(input()).value).toBe('/draft');
    expect(server.calls.scanCliRegistry).toHaveBeenCalledTimes(scans);

    await pressWithKeyboard(pill);
    expectSheet(true);
    expect(propsOf(input()).value).toBe('/draft');
    expect(visiblePrimaries().length).toBeLessThanOrEqual(1);
    await show({ active: false });
    expectSheet(false);
    expect(visiblePrimaries()).toHaveLength(0);
    await show({ active: true });
    expectSheet(false);
    expect(propsOf(input()).value).toBe('/draft');
    expect(server.calls.scanCliRegistry).toHaveBeenCalledTimes(scans);
    expect(visiblePrimaries().length).toBeLessThanOrEqual(1);

    const pillAfterReturn = byClass('readiness-capsule__pill');
    await pressWithKeyboard(pillAfterReturn);
    expectSheet(true);
    expect(propsOf(input()).value).toBe('/draft');
    const reopenedClose = collectElements(sheet(), el => el.className.split(/\s+/).includes('sheet__close'))[0];
    await pressWithKeyboard(reopenedClose);
    expectSheet(false);
    expect(container.ownerDocument.activeElement).toBe(pillAfterReturn);
    expect(server.calls.scanCliRegistry).toHaveBeenCalledTimes(scans);
  });
});
