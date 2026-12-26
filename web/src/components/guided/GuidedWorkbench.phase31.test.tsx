import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  ApiError, BatonApiClient, emptySceneTable, type CliDriver, type GuidedSession, type GuidedSessionPatch, type UnattendedClient,
  type L0ModelsResult, type LineupProfilesResponse, type SceneModeResponse, type UpgradeReply,
} from '../../api/client';
import { checkRfcReadiness } from '../../api/offlineRfc';
import { phasePreview } from '../../testSupport/phasePreview';
import { LAUNCH_NOW_SEC } from '../../testSupport/launch';
import App from '../../App';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { dispatchWorkspaceChanged, subscribeWorkspaceChanged } from '../../lib/workspaceEvents';
import { collectElements, propsOf, stubTestDom, TestDocument, TestNode, type TestElement } from '../../testSupport/reactDom';
import type { ProviderQuotaEntry } from '../../types/graph';
import type { LaunchPayload } from './GuidedBrainstormStep';
import { GuidedWorkbench, type GuidedWorkbenchProps } from './GuidedWorkbench';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function upgrades(): UpgradeReply {
  const price = { input_per_1m: 1, output_per_1m: 2, cached_input_per_1m: 0.5 };
  return { refreshing: false, upgrades: [
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol',
      provider: 'codex_sub', from_model: 'gpt-6.2-sol', to_model: 'gpt-6.3-sol',
      from_label: 'GPT-6.2 Sol', to_label: 'GPT-6.3 Sol', availability: 'provider_list',
      price_from: price, price_to: { ...price, output_per_1m: 3 }, slots: [
        { kind: 'fallback', id: 'bulk_worker:1', from_spec: 'gpt-6.2-sol@high', to_spec: 'gpt-6.3-sol@medium' },
        { kind: 'panelist', id: 'ux_copy', from_spec: 'gpt-6.2-sol@low', to_spec: 'gpt-6.3-sol@low' },
        { kind: 'role', id: 'bulk_worker', from_spec: 'codex_sub:gpt-6.2-sol@max+fast', to_spec: 'codex_sub:gpt-6.3-sol@medium' },
        { kind: 'scene', id: 'backend_core:review:0', from_spec: 'codex_sub:gpt-6.2-sol@high', to_spec: 'codex_sub:gpt-6.3-sol@medium' },
      ],
    },
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-astra->gpt-6.3-astra',
      provider: 'codex_sub', from_model: 'gpt-6.2-astra', to_model: 'gpt-6.3-astra',
      from_label: 'GPT-6.2 Astra', to_label: 'GPT-6.3 Astra', availability: 'feed', price_from: price, price_to: null,
      slots: [{ kind: 'role', id: 'critical_executor', from_spec: 'codex_sub:gpt-6.2-astra', to_spec: 'codex_sub:gpt-6.3-astra' }],
    },
    {
      fingerprint: 'model-upgrade:claude_sub:opus-4.6->opus-4.7',
      provider: 'claude_sub', from_model: 'opus-4.6', to_model: 'opus-4.7',
      from_label: 'Opus 4.6', to_label: 'Opus 4.7', availability: 'provider_list',
      price_from: price, price_to: { ...price },
      slots: [{ kind: 'panelist', id: 'security', from_spec: 'opus-4.6', to_spec: 'opus-4.7' }],
    },
  ] };
}

function server(options: { draft?: boolean; restored?: boolean; replan?: boolean; replay?: boolean; customized?: boolean; fail?: 'project' | 'scene'; quotas?: ProviderQuotaEntry[] } = {}) {
  const driver: CliDriver = {
    id: 'codex', name: 'Codex', tier: 'official', binary: 'codex', summary_en: '', summary_zh: '', prereq: [],
    install_cmd: [], login_cmd: [], official_url: '', command_template: [], version_cmd: [], provider_ids: ['codex_sub'], env_keys: [],
  };
  const lineup = {
    roles: { brainstorm_and_final_gate: 'codex_sub', critical_executor: 'codex_sub', bulk_worker: 'codex_sub' },
    model_overrides: { bulk_worker: 'codex_sub:gpt-6.2-sol@max+fast', critical_executor: 'codex_sub:gpt-6.2-astra' },
  };
  const profiles: LineupProfilesResponse = { profiles: [], last_used: {
    ...lineup, profile_id: null, profile_name: null, updated_at: 1,
  } };
  const scenes = emptySceneTable();
  scenes.backend_core.review.push('codex_sub:gpt-6.2-sol@high');
  const replay: LaunchPayload = {
    launch_request_id: 'retry-31', rfc_markdown: '# Blueprint', mode: 'panel', preset: null, lineup, scenes,
    panelists: [
      { id: 'ux_copy', perspective: 'UX', provider: 'codex_sub', model: 'gpt-6.2-sol@low' },
      { id: 'security', perspective: 'Security', provider: 'claude_sub', model: 'opus-4.6' },
    ],
  };
  const turn = {
    reply: 'Ready', rfc_markdown: replay.rfc_markdown, offline: false,
    guide: { question: '', options: [], checklist: [] },
    blueprint: { title: 'Blueprint', summary: 'Ready', deliverables: [], touched_areas: [],
      verification_plan: [], readiness_score: 100, ready_to_launch: true },
    recommendation: {
      mode: 'panel', preset: null, size: 'medium', lineup, reason_code: 'medium_relay',
      explanation_codes: ['medium_relay'], substitutions: [], panelists: replay.panelists, panel_blocked: null,
      panel_synthesizer: { provider: 'codex_sub', model: 'gpt-6.2-astra' },
    },
  };
  const draft = options.draft || options.replay;
  let saved: GuidedSession = {
    schema_version: 1, active_stage: options.replay || options.restored || options.replan ? 'blueprint' : 'setup', workspace_path: '/repo',
    brainstorm: { messages: [],
      ...(options.replan && { guided_draft_parent_run_id: 'parent', replan_contexts: { parent: JSON.stringify({
        ok: true, status: 'SUPERSEDED', run_id: 'parent', failed_tasks: [], last_errors: {}, current_sha: 'abc', run_summary: '',
      }) } }), checklist: [], latest_rfc_draft: draft ? replay.rfc_markdown : '',
      ...(draft && { guided_turn_snapshot: JSON.stringify(turn) }), selected_l0_model: null, has_online_draft: false },
    workflow: { mode: draft ? 'panel' : 'overnight', lineup: { ...lineup, customized: false }, preset: null, panel_enabled: !!draft,
      launch_request_id: options.replay ? replay.launch_request_id : null,
      ...(options.replay && { guided_pending_launch: JSON.stringify(replay) }) },
    active_run_id: options.replan ? 'parent' : null, open_human_gate: null, open_drawer: null,
  };
  const workspace = { path: '/repo', generation: 3 };
  const fetch = vi.fn<typeof globalThis.fetch>(async (url) => { throw new Error('Unexpected request ' + url); });
  const client = new BatonApiClient('', fetch);
  client.mode = 'local';
  const api = {
    withRunWorkspace: vi.fn(() => client),
    cachedQuotas: vi.fn<BatonApiClient['cachedQuotas']>(() => options.quotas ?? []),
    refreshQuotas: vi.fn<BatonApiClient['refreshQuotas']>(async () => options.quotas ?? []),
    previewUnattended: vi.fn<UnattendedClient['previewUnattended']>(async () => phasePreview(workspace, false, 'legacy')),
    requestChanges: vi.fn<BatonApiClient['requestChanges']>(async () => ({
      ok: true, action: 'revise', run_id: 'parent', status: 'SUPERSEDED', revision_run_id: 'child',
      backup_tag: null, base_branch: 'main', base_head: 'abc', revisions_path: 'revisions',
      revision_status: 'STARTED', daemon_pid: 42,
    })),
    startRun: vi.fn<BatonApiClient['startRun']>(async () => ({ run_id: 'run31', status: 'STARTED', daemon_pid: 42 })),
    proposeBindings: vi.fn<BatonApiClient['proposeBindings']>(async () => ({
      criteria: [], commands: [], bindings: [], status: 'no_criteria', model: null, error: null,
    })), getSceneMode: vi.fn<BatonApiClient['getSceneMode']>(async () => ({
      state: 'on', customized: options.customized ?? true, table: scenes, eligible: true, usable_models: 4,
      families: 2, min_models: 4, min_families: 2, recommended: { table: scenes, sources: {}, ranking_as_of: null },
      adjustments: [], options: [],
    })), getGuidedSession: vi.fn(async () => structuredClone({ ...saved, workspace })),
    saveGuidedSession: vi.fn(async (patch: GuidedSessionPatch) => {
      saved = structuredClone({ ...saved, ...patch, brainstorm: { ...saved.brainstorm, ...patch.brainstorm },
        workflow: { ...saved.workflow, ...patch.workflow, lineup: { ...saved.workflow.lineup, ...patch.workflow?.lineup } },
      }) as GuidedSession;
      return structuredClone(saved);
    }),
    getWorkspaceInfo: vi.fn(async () => ({ path: '/repo', branch: 'main', is_git_repo: true, has_commits: true, has_rfc: false })),
    getWorktreePresets: vi.fn(async () => ({
      workspace, config_path: '/repo/baton.toml', explicit: false, shared_dirs: [], copy_files: [],
      effective_shared_dirs: [], candidates: { shared_dirs: [], copy_files: [] },
      missing_shared_dirs: [], missing_copy_files: [], editable_venv_warnings: [],
    })), getCliRegistry: vi.fn(async () => ({ schema_version: 1, drivers: [driver], tags: [] })),
    scanCliRegistry: vi.fn<BatonApiClient['scanCliRegistry']>(async () => ({
      scan: { drivers: [{ id: 'codex', status: 'ready', binary_path: null, version: null, prereq_missing: [],
        reason_en: '', reason_zh: '' }], http_api_keys_present: [], scanned_at: 1 },
      lineup: { ...lineup, ready: true, source: 'cli', notes_en: 'Ready', notes_zh: '就绪' },
    })), getLineupProfiles: vi.fn(async () => structuredClone(profiles)),
    saveLastUsedLineup: vi.fn<BatonApiClient['saveLastUsedLineup']>(async () => structuredClone(profiles)),
    getL0Models: vi.fn<BatonApiClient['getL0Models']>(async () => ({ models: [], auto_selected: null })),
    getRolesConfig: vi.fn<BatonApiClient['getRolesConfig']>(async () => ({
      budget_profile: 'balanced', model_catalog: [], config_path: '/repo/baton.toml', providers: {}, roles: {},
    })),
    getModelCatalog: vi.fn<BatonApiClient['getModelCatalog']>(async () => ({ models: [], efforts: [], tier_recommendations: {}, role_tiers: {},
      cache: { path: '', fetched_at: 1, age_sec: 0, stale: false, refreshing: false, refresh_interval_hours: 24 } })),
    // A reopened blueprint asks again, because Settings may have changed meanwhile.
    recommendBlueprint: vi.fn(async () => ({ recommendation: structuredClone(turn.recommendation) }) as never),
    queryModelUpgrades: vi.fn<BatonApiClient['queryModelUpgrades']>(async () => upgrades()),
    refreshModelCatalogInBackground: vi.fn(async () => ({ ok: true as const, started: false })),
    dismissModelUpgrades: vi.fn<BatonApiClient['dismissModelUpgrades']>(async () => ({ ok: true })),
    applyRoleModelUpgrades: vi.fn<BatonApiClient['applyRoleModelUpgrades']>(async body => {
      if (options.fail === 'project') throw new Error('project write failed');
      return { changed: 'fingerprints' in body ? body.fingerprints : body.selected_slot_ids };
    }), updateSceneMode: vi.fn<BatonApiClient['updateSceneMode']>(async ({ state, table }) => {
      if (options.fail === 'scene') throw new Error('scene write failed');
      return { state, customized: true, table: table ?? scenes, eligible: true, usable_models: 4, families: 2,
        min_models: 4, min_families: 2, recommended: { table: scenes, sources: {}, ranking_as_of: null }, adjustments: [], options: [] };
    }),
  } satisfies Partial<BatonApiClient>;
  Object.assign(client, api);
  return { client, api, profiles, replay, workspace, fetch };
}

describe('Phase 31 workbench', () => {
  let root: Root | undefined;
  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  async function mount(client: BatonApiClient, locale: 'en' | 'zh', sceneTable?: LaunchPayload['scenes'],
    onSceneModeUpdated?: (sceneMode: SceneModeResponse) => void, workbenchProps: Partial<GuidedWorkbenchProps> = {}) {
    const { container, win, root: mounted } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
    Object.assign(win, {
      matchMedia: () => ({ matches: true }),
      localStorage: { getItem: (key: string) => key === 'vibebaton.locale' ? locale : null, setItem() {}, removeItem() {} },
    });
    root = mounted as unknown as Root;
    await renderWorkbench(client, locale, sceneTable, onSceneModeUpdated, workbenchProps);
    return container;
  }

  async function renderWorkbench(client: BatonApiClient, locale: 'en' | 'zh', sceneTable?: LaunchPayload['scenes'],
    onSceneModeUpdated?: (sceneMode: SceneModeResponse) => void, workbenchProps: Partial<GuidedWorkbenchProps> = {}) {
    await act(async () => root!.render(<I18nProvider><GuidedWorkbench sceneTable={sceneTable}
      onSceneModeUpdated={onSceneModeUpdated} locale={locale} apiMode="local" client={client}
      liveSnapshot={null} onFollowRun={vi.fn()} {...workbenchProps} /></I18nProvider>));
  }

  function button(container: TestElement, label: string) {
    const found = collectElements(container, el => el.tagName === 'BUTTON' && el.textContent === label);
    expect(found, label).toHaveLength(1);
    return found[0];
  }

  async function click(container: TestElement, label: string) {
    const target = button(container, label);
    expect(propsOf(target).disabled, label).toBeFalsy();
    await act(async () => { target.dispatchEvent(new Event('click', { bubbles: true })); });
  }

  function sheet(container: TestElement) {
    return collectElements(container, el => el.tagName === 'DIALOG' && el.className.split(/\s+/).includes('sheet'))[0];
  }

  function singlePrimary(container: TestElement, label: string) {
    const primary = collectElements(container, el => propsOf(el)['data-primary'] === 'true');
    expect(primary).toHaveLength(1);
    expect(primary[0].textContent).toBe(label);
  }

  async function mountApp(models?: L0ModelsResult) {
    const { api } = server({ draft: true });
    if (models) api.getL0Models.mockResolvedValue(models);
    const document = new TestDocument();
    const storage = { getItem: () => null, setItem() {}, removeItem() {} };
    const win = Object.assign(new TestNode(0, 'window'), {
      innerWidth: 1280, HTMLIFrameElement: document.defaultView.HTMLIFrameElement, localStorage: storage, setInterval, clearInterval,
      location: { hash: '#/blueprint', search: '' }, history: { state: null, replaceState() {}, pushState() {} },
      matchMedia: () => ({ matches: true }),
    });
    win.appendChild(document);
    vi.stubGlobal('window', win);
    vi.stubGlobal('localStorage', storage);
    vi.stubGlobal('document', Object.assign(document, {
      visibilityState: 'visible', getElementById: () => null,
      querySelectorAll: (selector: string) => document.body.querySelectorAll(selector),
    }));
    vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
    vi.stubGlobal('MutationObserver', class { observe() {} disconnect() {} });
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const prototype = BatonApiClient.prototype;
    vi.spyOn(prototype, 'init').mockImplementation(async function (this: BatonApiClient) {
      Object.assign(this, api);
      this.mode = 'local';
      return this.mode;
    });
    vi.spyOn(prototype, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(prototype, 'getInbox').mockResolvedValue({ items: [], window: 20 });
    vi.spyOn(prototype, 'getBriefing').mockResolvedValue({ window: 20, cursor: null, has_attention: false, runs: [] });
    vi.spyOn(prototype, 'listRuns').mockResolvedValue([]);
    const container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => root!.render(<App />));
    await act(async () => root!.render(<App />));
    async function resize(width: number) {
      await act(async () => { win.innerWidth = width; win.dispatchEvent(new Event('resize')); });
    }
    // Pause only the pending editor debounce, never the lazy mobile import.
    async function toMobile(editBeforeResize?: () => Promise<void>) {
      if (editBeforeResize) vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      try {
        if (editBeforeResize) await editBeforeResize();
        await resize(390);
      } finally { if (editBeforeResize) vi.useRealTimers(); }
      await act(async () => { await vi.dynamicImportSettled(); });
    }
    const control = (name = 'guided-brainstorm__input') => propsOf(collectElements(container, el => el.className.split(' ').includes(name))[0]);
    const edit = (value: string, name?: string) => act(async () => {
      (control(name).onChange as (event: unknown) => void)({ target: { value }, currentTarget: { value } });
    });
    function deferNextSave() {
      const pending = deferred<void>();
      const save = api.saveGuidedSession.getMockImplementation()!;
      api.saveGuidedSession.mockImplementationOnce(async patch => { await pending.promise; return save(patch); });
      return pending;
    }
    return { api, container, toMobile, toDesktop: () => resize(1280), control, edit, deferNextSave };
  }

  test.each(['none', 'create', 'save'])('new project honors a competing switch during %s', async during => {
    const { api, client, profiles, workspace } = server();
    profiles.last_used = null;
    const repo = await api.getWorkspaceInfo();
    api.getWorkspaceInfo.mockImplementation(async () => ({ ...repo, ...workspace }));
    const next = { path: '/new', generation: 4 };
    const pending = deferred<typeof repo & typeof next>();
    const create = vi.fn(() => pending.promise);
    client.createWorkspace = create;
    const saving = deferred<GuidedSession>();
    if (during === 'save') api.saveGuidedSession.mockReturnValueOnce(saving.promise);
    const container = await mount(client, 'zh');
    const changed = vi.fn();
    const unsubscribe = subscribeWorkspaceChanged(changed);
    const input = () => collectElements(container, el => propsOf(el)['aria-label'] === MESSAGES.zh.guided.setup.currentFolder)[0];
    const change = propsOf(input()).onChange as (event: { target: { value: string } }) => void;
    await act(async () => change({ target: { value: ' /new ' } }));
    await click(container, MESSAGES.zh.unattended.create);
    expect(create).toHaveBeenCalledExactlyOnceWith('/new', { path: '/repo', generation: 3 });
    expect(propsOf(button(container, MESSAGES.zh.guided.setup.pickFolder)).disabled).toBe(true);
    const active = during === 'none' ? next : { path: '/repo', generation: 5 };
    if (during === 'save') await act(async () => pending.resolve({ ...repo, ...next }));
    Object.assign(workspace, active);
    if (during !== 'none') await act(async () => dispatchWorkspaceChanged(active));
    await act(async () => {
      if (during === 'save') saving.reject(new Error('Superseded save'));
      else pending.resolve({ ...repo, ...next });
    });
    expect(changed).toHaveBeenCalledExactlyOnceWith(active);
    expect(api.getGuidedSession).toHaveBeenCalledTimes(2);
    expect(propsOf(input()).value).toBe(active.path);
    if (during === 'create') expect(api.saveGuidedSession).not.toHaveBeenCalled();
    else expect(api.saveGuidedSession).toHaveBeenCalledExactlyOnceWith({ workspace_path: next.path }, next);
    unsubscribe();
  });

  test.each(['queued', 'failed'])('offers a %s draft for manual recovery after a mobile resize', async (state) => {
    const { api, container, toMobile, toDesktop, control, edit } = await mountApp();
    const restore = MESSAGES.en.guided.m3.session.restoreDraft;
    const value = 'Unsent blueprint details';
    await toMobile(async () => {
      await edit(value);
      if (state === 'failed') {
        api.saveGuidedSession.mockRejectedValueOnce(new Error('offline'));
        await act(async () => { await vi.advanceTimersByTimeAsync(500); });
      }
    });
    await toDesktop();
    expect(control().value).toBe('');
    expect((await api.getGuidedSession()).brainstorm.guided_input).toBeUndefined();
    await click(container, restore);
    expect(control().value).toBe(value);
    expect((await api.getGuidedSession()).brainstorm.guided_input).toBe(value);
    expect(container.textContent).not.toContain(restore);
  });

  test.each(['pending', 'queued', 'return first', 'failed'])('a mobile resize honors the session reset result (%s)', async mode => {
    const { api, container, toMobile, toDesktop, control, edit } = await mountApp();
    const copy = MESSAGES.en.guided.m3.session;
    const pending = deferred<void>();
    const reset = vi.spyOn(BatonApiClient.prototype, 'resetGuidedSession').mockImplementation(async () => {
      await pending.promise;
      if (mode === 'failed') throw new Error('offline');
      return api.saveGuidedSession.getMockImplementation()!({ active_stage: 'setup',
        brainstorm: { latest_rfc_draft: '', guided_turn_snapshot: null, guided_input: '' } });
    });
    const type = async () => { await edit('Unsent notes'); };
    if (mode === 'queued') await type();
    else {
      await toMobile(type);
      await toDesktop();
      expect(container.textContent).toContain(copy.restoreDraft);
    }
    await click(container, copy.reset);
    if (mode === 'queued') {
      await act(async () => {
        button(container, copy.confirmReset).dispatchEvent(new Event('click', { bubbles: true }));
        await toMobile();
      });
    } else {
      await click(container, copy.confirmReset);
      await toMobile();
    }
    expect(collectElements(container, el => el.className === 'guided-app').map(el => propsOf(el).hidden)).toEqual([true]);
    expect(control().disabled).toBe(true);
    if (mode === 'return first') await toDesktop();
    await act(async () => pending.resolve());
    if (mode !== 'return first') await toDesktop();
    expect(reset).toHaveBeenCalledExactlyOnceWith({ path: '/repo', generation: 3 });
    expect(container.textContent.includes(copy.restoreDraft)).toBe(mode === 'failed');
    if (mode === 'failed') {
      await click(container, copy.restoreDraft);
      expect(control().value).toBe('Unsent notes');
    }
  });

  const firstL0 = { provider: 'codex_sub', model: 'gpt-6.2-astra', effort: 'high', spec: 'codex_sub:gpt-6.2-astra@high', label: 'Astra via Codex' };
  const secondL0 = { ...firstL0, provider: 'openai_http', spec: 'openai_http:gpt-6.2-astra@high', label: 'Astra via API' };
  const modelList = { models: [firstL0, secondL0], auto_selected: firstL0.spec };
  const picker = (container: TestElement) => collectElements(container, el => el.className.includes('l0-model-switcher__select'))[0];
  async function chooseModel(container: TestElement, spec: string | null) {
    await act(async () => { (propsOf(picker(container)).onClick as () => void)(); });
    const option = collectElements(container.ownerDocument.body, el => spec === null
      ? el.getAttribute('data-model-picker-row') === 'auto' : el.getAttribute('data-model-picker-option') === spec)[0];
    await act(async () => { (propsOf(option).onClick as () => void)(); });
  }

  test.each(['early return', 'other provider', 'automatic'])('finishes the last model choice during a resize (%s)', async mode => {
    const { api, container, toMobile, toDesktop, deferNextSave } = await mountApp(modelList);
    const first = deferNextSave();
    await chooseModel(container, firstL0.spec);
    const expected = mode === 'automatic' ? null : mode === 'early return' ? firstL0 : secondL0;
    if (mode !== 'early return') await chooseModel(container, expected?.spec ?? null);
    await toMobile();
    if (mode === 'early return') await toDesktop();
    await act(async () => first.resolve());
    if (mode !== 'early return') await toDesktop();
    expect((await api.getGuidedSession()).brainstorm.selected_l0_model).toBe(expected?.spec ?? null);
    if (expected) expect(picker(container).textContent).toContain(expected.label);
    else expect(propsOf(picker(container))['data-empty']).toBe('true');
    expect(container.textContent).not.toContain(MESSAGES.en.guided.m3.session.restoreDraft);
  });

  test.each(['model', 'automatic', 'unavailable', 'both', 'new model', 'new text'])(
    'manual recovery names the unsaved Blueprint fields and restores only those fields (%s)', async mode => {
      const { api, container, toMobile, toDesktop, control, edit } = await mountApp(modelList);
      if (mode === 'automatic') await chooseModel(container, firstL0.spec);
      const original = await api.getGuidedSession();
      const hasText = ['both', 'new model', 'new text'].includes(mode);
      const choice = mode === 'automatic' ? null : secondL0.spec;
      await toMobile(async () => {
        api.saveGuidedSession.mockRejectedValueOnce(new Error('offline'));
        if (hasText) await edit('Unsent notes');
        await chooseModel(container, choice);
      });
      if (mode === 'unavailable') api.getL0Models.mockResolvedValue({ ...modelList, models: [firstL0] });
      await toDesktop();
      expect((await api.getGuidedSession()).brainstorm).toEqual(original.brainstorm);
      if (mode === 'new model') await chooseModel(container, firstL0.spec);
      if (mode === 'new text') await edit('Updated notes');
      const label = mode === 'new model' ? 'Restore blueprint draft'
        : mode === 'both' ? 'Restore blueprint draft and model selection' : 'Restore model selection';
      api.saveGuidedSession.mockClear();
      await click(container, label);
      const { brainstorm } = await api.getGuidedSession();
      expect(brainstorm.selected_l0_model).toBe(mode === 'new model' ? firstL0.spec : choice);
      expect(control().value).toBe(mode === 'new text' ? 'Updated notes' : hasText ? 'Unsent notes' : '');
      if (mode === 'new model') expect(api.saveGuidedSession.mock.calls[0][0].brainstorm).not.toHaveProperty('selected_l0_model');
      if (mode === 'unavailable') expect(picker(container).textContent).toContain(secondL0.spec);
      if (mode === 'automatic') expect(propsOf(picker(container))['data-empty']).toBe('true');
      expect(container.textContent).not.toContain(label);
    });

  test.each(['before chat', 'return first', 'reply first', 'next edit'])('keeps a pending chat across mobile layout changes (%s)', async order => {
    const { api, container, toMobile, toDesktop, control, edit, deferNextSave } = await mountApp();
    const firstSave = order === 'before chat' ? deferNextSave() : undefined;
    const reply = deferred<void>();
    const chat = vi.spyOn(BatonApiClient.prototype, 'brainstormChat').mockImplementation(async request => {
      await reply.promise;
      const { brainstorm } = await api.getGuidedSession();
      const turn = JSON.parse(String(brainstorm.guided_turn_snapshot));
      turn.rfc_markdown = '# Updated blueprint';
      delete turn.recommendation.panelists; // An older reply needs a recommendation refresh when visible.
      await api.saveGuidedSession({ brainstorm: { latest_rfc_draft: turn.rfc_markdown,
        messages: [...request.messages, { role: 'assistant', content: turn.reply }] } });
      return turn;
    });
    await edit('Already sent');
    await act(async () => {
      (control('guided-brainstorm__composer').onSubmit as (event: unknown) => void)({ preventDefault() {} });
    });
    expect(chat).toHaveBeenCalledTimes(order === 'before chat' ? 0 : 1);
    const next = order === 'next edit' ? 'Next question' : '';
    if (next) await edit(next);
    await toMobile();
    expect(collectElements(container, el => propsOf(el)['data-mobile-workbench'] === 'true')).toHaveLength(1);
    const desktop = collectElements(container, el => el.className === 'guided-app')[0];
    expect(propsOf(desktop).hidden).toBe(true);
    expect(collectElements(desktop, el => propsOf(el)['data-primary'] === 'true')).toHaveLength(0);
    api.getL0Models.mockClear();
    api.recommendBlueprint.mockClear();
    if (order === 'reply first') await click(container, '中文');
    await act(async () => firstSave?.resolve());
    expect(chat).toHaveBeenCalledTimes(1);
    if (order === 'return first') {
      await toDesktop();
      expect(control('guided-brainstorm__send').disabled).toBe(true);
    }
    await act(async () => reply.resolve());
    if (order !== 'return first') {
      expect(api.getL0Models).not.toHaveBeenCalled();
      expect(api.recommendBlueprint).not.toHaveBeenCalled();
      expect(collectElements(container, el => el.className === 'guided-app')).toHaveLength(0);
      await toDesktop();
      expect(api.getL0Models).toHaveBeenCalledOnce();
      expect(api.recommendBlueprint).toHaveBeenCalled();
    }
    expect(control().value).toBe(next);
    expect((await api.getGuidedSession()).brainstorm.guided_input).toBe(next);
    expect(chat).toHaveBeenCalledTimes(1);
  });

  test.each(['pending', 'preview', 'adopted', 'confirming', 'failed reset'])('preserves RFC formatting across a mobile resize (%s)', async order => {
    const { api, container, toMobile, toDesktop, control, edit } = await mountApp(modelList);
    let copy = MESSAGES.en.guided.pasteRfc;
    const answer = deferred<void>();
    const check = vi.spyOn(BatonApiClient.prototype, 'checkRfc').mockImplementation(async text => checkRfcReadiness(text));
    const format = vi.spyOn(BatonApiClient.prototype, 'formatRfc').mockImplementation(async ({ model_spec }) => {
      await answer.promise;
      return { rfc_markdown: '# Formatted', responding_model: model_spec, readiness: checkRfcReadiness('# Formatted') };
    });
    const editor = 'rfc-step__markdown';
    async function waitForCheck(action: () => Promise<void>) {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      try {
        await action();
        await act(async () => { await vi.advanceTimersByTimeAsync(400); });
      } finally { vi.useRealTimers(); }
    }
    await waitForCheck(() => edit('# Original', editor));
    await click(container, copy.draftActions.formatWithModel);
    if (order !== 'pending') {
      await click(container, copy.format.start);
      await act(async () => answer.resolve());
    }
    const adopted = order !== 'pending' && order !== 'preview';
    if (adopted) await click(container, copy.format.adopt);
    const openDialogs = () => collectElements(container, el => el.tagName === 'DIALOG' && el.open);
    if (order === 'confirming') {
      await edit('# Manual', editor);
      await click(container, copy.format.restoreOriginal);
      expect(openDialogs()).toHaveLength(1);
    }
    const reset = deferred<GuidedSession>();
    if (order === 'failed reset') {
      vi.spyOn(BatonApiClient.prototype, 'resetGuidedSession').mockReturnValue(reset.promise);
      await click(container, MESSAGES.en.guided.m3.session.reset);
      await click(container, MESSAGES.en.guided.m3.session.confirmReset);
    }
    api.getL0Models.mockClear();
    check.mockClear();
    if (order === 'pending') {
      await act(async () => {
        button(container, copy.format.start).dispatchEvent(new Event('click', { bubbles: true }));
        await toMobile();
      });
      await click(container, '中文');
      copy = MESSAGES.zh.guided.pasteRfc;
      await act(async () => answer.resolve());
    } else await toMobile();
    if (order === 'failed reset') await act(async () => reset.reject(Error('offline')));
    expect(openDialogs()).toHaveLength(0);
    expect(collectElements(container, el => el.className === 'guided-app').map(el => propsOf(el).hidden)).toEqual([true]);
    expect(api.getL0Models).not.toHaveBeenCalled();
    expect(check).not.toHaveBeenCalled();
    await waitForCheck(toDesktop);
    if (order === 'pending') expect(api.getL0Models).toHaveBeenCalledOnce();
    if (adopted) expect(check).toHaveBeenCalledExactlyOnceWith(order === 'confirming' ? '# Manual' : '# Formatted');
    expect(openDialogs()).toHaveLength(0);
    expect(control(editor).value).toBe(order === 'confirming' ? '# Manual' : adopted ? '# Formatted' : '# Original');
    if (order === 'adopted') {
      api.recommendBlueprint.mockClear().mockRejectedValueOnce(new Error('offline'));
      await click(container, copy.reviewDraftLaunch);
      await toMobile();
      await toDesktop();
      expect(api.recommendBlueprint).toHaveBeenCalledOnce();
      await click(container, copy.retry);
      expect(api.recommendBlueprint).toHaveBeenCalledTimes(2);
    }
    if (!adopted) await click(container, copy.format.adopt);
    await click(container, copy.format.restoreOriginal);
    if (order === 'confirming') await click(openDialogs()[0], copy.format.restoreOriginal);
    expect(control(editor).value).toBe('# Original');
    expect(format).toHaveBeenCalledTimes(1);
    expect(format.mock.calls[0][1]?.aborted).toBe(false);
  });

  test('recovering a pasted RFC respects a newer manual clear in the chat box', async () => {
    const { api, container, toMobile, toDesktop, edit } = await mountApp();
    await api.saveGuidedSession({ brainstorm: { guided_input: 'Saved text' } });
    await edit('Unsent text');
    await edit('# Unsent RFC', 'rfc-step__markdown');
    await toMobile();
    await toDesktop();
    await edit('');
    await click(container, MESSAGES.en.guided.m3.session.restoreDraft);
    expect((await api.getGuidedSession()).brainstorm).toMatchObject({ guided_input: '', guided_pasted_rfc: '# Unsent RFC' });
  });

  test('a custom scene PUT completed in mobile view reaches the next desktop launch', async () => {
    const { api, container, toMobile, toDesktop } = await mountApp();
    const copy = MESSAGES.en.guided.m3.launch;
    const put = deferred<SceneModeResponse>();
    api.updateSceneMode.mockReturnValueOnce(put.promise);
    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    expect(api.updateSceneMode).toHaveBeenCalledOnce();
    const table = api.updateSceneMode.mock.calls[0][0].table!;
    expect(table.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);
    await toMobile();
    expect(collectElements(container, el => propsOf(el)['data-mobile-workbench'] === 'true')).toHaveLength(1);
    const saved = { ...await api.getSceneMode(), table };
    await act(async () => put.resolve(saved));
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [], refreshing: false });
    await toDesktop();
    await click(container, copy.action);
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0].scenes?.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);
  });

  test('App requests one background refresh after local initialization, independent of opening the card', async () => {
    const { api, container } = await mountApp();
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledOnce();
    expect(api.queryModelUpgrades).not.toHaveBeenCalled();
    await click(container, MESSAGES.en.guided.m3.launch.action);
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledTimes(2);
    expect(api.queryModelUpgrades).toHaveBeenCalledOnce();
  });

  test.each(['en', 'zh'] as const)('first use waits for a successful retry (%s)', async locale => {
    const { api, client, profiles } = server({ draft: true });
    profiles.last_used = null;
    const copy = MESSAGES[locale].guided.m3;
    const first = copy.lineup.firstUse;
    const save = deferred<LineupProfilesResponse>();
    api.saveLastUsedLineup.mockReturnValueOnce(save.promise);
    const container = await mount(client, locale);
    singlePrimary(container, first.accept);
    const dialog = sheet(container);
    expect(dialog.open).toBe(true);
    expect(dialog.hasAttribute('hidden')).toBe(false);
    expect(dialog.hasAttribute('inert')).toBe(false);
    expect(collectElements(dialog, el => el.tagName === 'H2')[0].textContent)
      .toBe(MESSAGES[locale].guided.m3.readiness.panelTitle);
    await click(container, first.accept);
    expect((await api.getGuidedSession()).active_stage).toBe('setup');
    await act(async () => save.reject(new Error('write failed')));
    expect(container.textContent).toContain(first.failed);
    await click(container, first.accept);
    expect(api.saveLastUsedLineup).toHaveBeenCalledTimes(2);
    expect(api.saveLastUsedLineup.mock.calls[1][0]).toEqual(api.saveLastUsedLineup.mock.calls[0][0]);
    expect((await api.getGuidedSession()).active_stage).toBe('blueprint');
    expect(sheet(container).open).toBe(false);
    expect(sheet(container).hasAttribute('hidden')).toBe(true);
    expect(sheet(container).hasAttribute('inert')).toBe(true);
    expect(propsOf(button(container, copy.launch.action)).disabled).toBe(false);
    await click(container, copy.launch.action);
    await click(container, copy.launch.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
  });

  test.each([true, false])('manual setup releases the gate and reflects last_used persistence (%s)', async saved => {
    const { api, client, profiles } = server({ draft: true });
    profiles.last_used = null;
    const save = deferred<LineupProfilesResponse>();
    api.saveLastUsedLineup.mockReturnValueOnce(save.promise);
    const copy = MESSAGES.en.guided.m3;
    const container = await mount(client, 'en');
    await click(container, copy.lineup.firstUse.manual);
    const drawer = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__drawer')[0];
    expect(drawer.open).toBe(true);
    expect(button(container, copy.launch.action).getAttribute('aria-disabled')).toBe('true');
    expect(container.textContent).toContain(copy.lineup.firstUse.blocked);
    const picker = collectElements(drawer, el => el.tagName === 'BUTTON'
      && el.getAttribute('aria-haspopup') === 'listbox' && el.textContent?.includes('gpt-6.2-astra'))[0];
    expect(picker).toBeDefined();
    await act(async () => { picker.dispatchEvent(new Event('click', { bubbles: true })); });
    const auto = collectElements(container.ownerDocument.body as unknown as TestNode, el =>
      el.getAttribute('data-model-picker-row') === 'auto')[0];
    expect(auto).toBeDefined();
    await act(async () => { auto.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(propsOf(button(container, copy.launch.action)).disabled).toBe(false);
    const readiness = collectElements(container, el => propsOf(el).className === 'readiness-capsule__pill')[0];
    await act(async () => { readiness.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(propsOf(readiness)['aria-expanded']).toBe(true);
    expect(sheet(container).open).toBe(true);
    expect(sheet(container).hasAttribute('hidden')).toBe(false);
    // The lineup edit stays local until launch, so the session is also still untouched here.
    expect((await api.getGuidedSession()).workflow.lineup.customized).not.toBe(true);
    await act(async () => { readiness.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(sheet(container).open).toBe(false);
    expect(sheet(container).hasAttribute('hidden')).toBe(true);
    expect(sheet(container).hasAttribute('inert')).toBe(true);
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
    await click(container, copy.launch.action);
    await click(container, copy.launch.confirm);
    expect(api.startRun.mock.calls[0][0].lineup?.customized).toBe(true);
    expect(api.saveLastUsedLineup).toHaveBeenCalledOnce();
    expect(api.startRun.mock.invocationCallOrder[0]).toBeLessThan(api.saveLastUsedLineup.mock.invocationCallOrder[0]);
    const manual = api.saveLastUsedLineup.mock.calls[0][0];
    await act(async () => {
      if (saved) {
        profiles.last_used = { profile_id: null, profile_name: null, model_overrides: {}, ...manual, updated_at: 1 };
        save.resolve(profiles);
      } else save.reject(new Error('offline'));
    });
    const pill = collectElements(container, el => propsOf(el).className === 'readiness-capsule__pill')[0];
    await act(async () => { pill.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(propsOf(pill)['aria-expanded']).toBe(true);
    expect(sheet(container).open).toBe(true);
    expect(container.textContent.includes(copy.lineup.firstUse.title)).toBe(!saved);
    expect(api.startRun.mock.calls[0][0].lineup?.model_overrides).toEqual(manual.model_overrides);
    expect(manual.model_overrides).not.toHaveProperty('critical_executor');
    expect((await api.getGuidedSession()).workflow.lineup.model_overrides)
      .toEqual({ ...manual.model_overrides, critical_executor: null });
    expect(api.saveLastUsedLineup).toHaveBeenCalledOnce();
  });

  test('the capsule and the dock keep the same readiness state and pending count through cooldown expiry, refresh, partial readiness and a failed check', async () => {
    const cooldown: ProviderQuotaEntry[] = [{
      provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 60, consecutive_429s: 1, reset_at: null,
      quota_kind: 'unknown', rate_limit_summary: '',
    }];
    const { api, client } = server({ draft: true, quotas: cooldown });
    const container = await mount(client, 'en', undefined, undefined, { liveNowSec: LAUNCH_NOW_SEC });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    const both = (state: string, count: number) => {
      const capsule = collectElements(container, el => el.className.split(/\s+/).includes('readiness-capsule'))[0];
      const dock = collectElements(container, el => el.className.split(/\s+/).includes('guided-launch-bar'))[0];
      expect(capsule.getAttribute('data-state')).toBe(state);
      expect(dock.getAttribute('data-state')).toBe(state);
      expect(capsule.getAttribute('data-pending-count')).toBe(String(count));
      expect(dock.getAttribute('data-pending-count')).toBe(String(count));
      // What both ends actually show, in the user's language.
      const shown = MESSAGES.en.guided.m3.readiness;
      const label = shown[state as 'ready' | 'partial' | 'blocked' | 'cooldown' | 'checking'];
      const pending = shown.pendingCount.replace('{count}', String(count));
      const within = (parent: TestElement, name: string) => collectElements(parent, el => el.className.split(/\s+/).includes(name));
      expect(within(capsule, 'readiness-capsule__label').map(el => el.textContent)).toEqual([count ? MESSAGES.en.guided.workbench.issueCount.replace('{count}', String(count)) : label]);
      expect(within(dock, 'action-dock__summary').map(el => el.textContent)).toEqual([count ? `${label} · ${pending}` : label]);
      return capsule;
    };
    const quotaPills = () => collectElements(container, el => el.className.split(/\s+/).includes('readiness-capsule__quota-pill'));
    const refresh = () => collectElements(container, el => el.className.split(/\s+/).includes('readiness-capsule__refresh'))[0];

    expect(both('cooldown', 1)).toBeDefined();
    expect(quotaPills()).toHaveLength(1);
    await renderWorkbench(client, 'en', undefined, undefined, { liveNowSec: LAUNCH_NOW_SEC + 60 });
    both('ready', 0);
    expect(quotaPills()).toHaveLength(0);

    let finishWorkspace!: (workspace: Awaited<ReturnType<typeof api.getWorkspaceInfo>>) => void;
    api.getWorkspaceInfo.mockReturnValueOnce(new Promise((resolve) => { finishWorkspace = resolve; }));
    const scan = await api.scanCliRegistry.mock.results[0].value;
    api.scanCliRegistry.mockResolvedValueOnce({
      ...scan, lineup: { ...scan.lineup, roles: { critical_executor: 'other' }, providers_ready: ['other'] },
    });
    await act(async () => { refresh().dispatchEvent(new Event('click', { bubbles: true })); });
    both('checking', 0);
    await act(async () => finishWorkspace({ path: '/other', branch: 'main', is_git_repo: true, has_commits: true, has_rfc: false }));
    both('partial', 1);
    expect(collectElements(container, el => el.className.split(/\s+/).includes('readiness-capsule__folder'))[0].textContent)
      .toBe('other');

    api.scanCliRegistry.mockRejectedValueOnce(new Error('scan failed'));
    await act(async () => { refresh().dispatchEvent(new Event('click', { bubbles: true })); });
    const failed = both('blocked', 1);
    expect(failed.getAttribute('data-failed')).toBe('true');

    api.scanCliRegistry.mockResolvedValueOnce(structuredClone(scan));
    await act(async () => { refresh().dispatchEvent(new Event('click', { bubbles: true })); });
    both('ready', 0);
    expect(quotaPills()).toHaveLength(0);
  });

  test.each(['en', 'zh'] as const)('a configured user reaches Blueprint automatically (%s)', async (locale) => {
    const { api, client, profiles, fetch } = server();
    const read = deferred<LineupProfilesResponse>();
    api.getLineupProfiles.mockReturnValueOnce(read.promise);
    const container = await mount(client, locale);
    expect(api.getLineupProfiles).toHaveBeenCalled();
    expect((await api.getGuidedSession()).active_stage).toBe('setup');
    await act(async () => read.resolve(profiles));
    const body = collectElements(container, el => propsOf(el).className === 'guided-workbench__body')[0];
    expect(propsOf(body)['data-step']).toBe('brainstorm');
    expect((await api.getGuidedSession()).active_stage).toBe('blueprint');
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(MESSAGES[locale].guided.m3.lineup.firstUse.title);
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([]);
  });

  test('a failed profile read does not prompt or overwrite the last team', async () => {
    const { client, api } = server();
    api.getLineupProfiles.mockRejectedValue(new Error('read failed'));
    const container = await mount(client, 'en');
    expect((await api.getGuidedSession()).active_stage).toBe('blueprint');
    expect(container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.title);
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
  });

  function savedLineupServer(options: Parameters<typeof server>[0]) {
    const fixture = server({ draft: true, ...options });
    const { profiles, replay } = fixture;
    if (options?.replay) profiles.last_used = null;
    profiles.profiles.push({ ...structuredClone(replay.lineup), id: 'saved', name: 'Stable', updated_at: 1 });
    return fixture;
  }

  async function open(options: Parameters<typeof server>[0] = {}, locale: 'en' | 'zh' = 'en') {
    const fixture = savedLineupServer(options);
    const { client, replay } = fixture;
    const container = await mount(client, locale, replay.scenes);
    const copy = MESSAGES[locale].guided.m3.launch;
    await click(container, copy.action);
    singlePrimary(container, copy.confirm);
    return { ...fixture, container, copy, labels: copy.upgrades };
  }

  test('restored blueprint waits for first-use lookup before launching', async () => {
    const { client, api, profiles } = server({ draft: true, restored: true });
    const read = deferred<LineupProfilesResponse>();
    api.getLineupProfiles.mockReturnValue(read.promise);
    const container = await mount(client, 'en');
    const action = button(container, MESSAGES.en.guided.m3.launch.action);
    expect(propsOf(action).disabled).toBe(true);
    await act(async () => read.resolve({ ...profiles, last_used: null }));
    expect(action.getAttribute('aria-disabled')).toBe('true');
    expect(api.startRun).not.toHaveBeenCalled();
  });

  test('a failed lookup releases the restored blueprint', async () => {
    const { client, api } = server({ draft: true, restored: true });
    const read = deferred<LineupProfilesResponse>();
    api.getLineupProfiles.mockReturnValue(read.promise);
    const container = await mount(client, 'en');
    const copy = MESSAGES.en.guided.m3.launch;
    expect(propsOf(button(container, copy.action)).disabled).toBe(true);
    await act(async () => read.reject(new Error('offline')));
    await click(container, copy.action);
    await click(container, copy.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
  });

  test('a failed preview blocks launch until the project confirms it uses legacy limits', async () => {
    const { client, api, workspace } = server({ draft: true });
    const { guided, unattended } = MESSAGES.en;
    api.previewUnattended.mockRejectedValueOnce(new Error('offline'));
    const container = await mount(client, 'en');
    await click(container, guided.m3.launch.action);
    expect(propsOf(button(container, guided.m3.launch.confirm)).disabled).toBe(true);
    expect(api.startRun).not.toHaveBeenCalled();
    await click(container, `${unattended.limits} · ${guided.relay.retry}`);
    expect(api.previewUnattended.mock.calls[1][0].expected_workspace).toEqual(workspace);
    await click(container, guided.m3.launch.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
    expect(api.startRun.mock.calls[0][0]).not.toHaveProperty('unattended');
  });

  test.each([false, true])('a changed phase preview requires a fresh confirmation (revision %s)', async replan => {
    const { client, api, workspace } = server({ draft: true, replan });
    let confirmation = 'first';
    const preview = api.previewUnattended.mockImplementation(async () => phasePreview(workspace, true, confirmation));
    const send = replan ? api.requestChanges : api.startRun;
    send.mockRejectedValueOnce(new ApiError(409, 'changed', { code: 'UNATTENDED_PREVIEW_CHANGED' }));
    const container = await mount(client, 'en');
    const copy = MESSAGES.en.guided.m3.launch;
    await click(container, copy.action);
    expect(preview.mock.calls[0][0]).toMatchObject({ expected_workspace: workspace, parent_run_id: replan ? 'parent' : undefined });
    await click(container, copy.confirm);
    const sent = (i: number) => replan ? api.requestChanges.mock.calls[i][4] : api.startRun.mock.calls[i][0].unattended;
    expect(sent(0)).toEqual({ confirmation });
    const workflow = (await api.getGuidedSession()).workflow;
    expect(workflow.guided_pending_launch).toBeNull();
    expect(workflow.launch_request_id).toBeNull();
    expect(container.textContent).toContain(MESSAGES.en.unattended.UNATTENDED_PREVIEW_CHANGED);
    confirmation = 'second';
    await click(container, copy.action);
    expect(container.textContent).toContain(MESSAGES.en.unattended.UNATTENDED_PREVIEW_CHANGED);
    expect(send).toHaveBeenCalledOnce();
    await click(container, copy.confirm);
    expect(sent(1)).toEqual({ confirmation });
    expect(preview).toHaveBeenCalledTimes(2);
    if (!replan) expect(api.startRun.mock.calls[1][0].launch_request_id).not.toBe(api.startRun.mock.calls[0][0].launch_request_id);
  });

  test('replan keeps the inherited team and requests a child without upgrade writes', async () => {
    const { api, container, copy, labels, replay } = await open({ replan: true });
    expect(container.textContent).not.toContain(labels.all);
    expect(api.queryModelUpgrades).not.toHaveBeenCalled();
    await click(container, copy.confirm);
    expect(api.requestChanges.mock.calls[0]?.[0]).toBe('parent');
    expect(api.startRun).not.toHaveBeenCalled();
    expect((await api.getGuidedSession()).workflow.lineup).toMatchObject(replay.lineup);
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
  });

  test('custom scene upgrades preserve filtered providers and original efforts', async () => {
    const { api, container, labels, replay } = await open();
    const current = structuredClone(await api.getSceneMode());
    const raw = structuredClone(replay.scenes!);
    raw.backend_core.review.unshift('offline:old');
    raw.backend_core.execute.push('codex_sub:other@max');
    current.table.backend_core.execute.push('codex_sub:other@high');
    api.getSceneMode.mockResolvedValue({ ...current, saved_table: raw, adjustments: [
      { scene: 'backend_core', slot: 'review', before: 'offline:old', after: '', reason: 'provider_not_ready' },
      { scene: 'backend_core', slot: 'execute', before: 'codex_sub:other@max', after: 'codex_sub:other@high', reason: 'effort' },
    ] });
    await click(container, labels.all);
    expect(api.updateSceneMode.mock.calls[0][0].table?.backend_core).toEqual({
      review: ['offline:old', 'codex_sub:gpt-6.3-sol@medium'], execute: ['codex_sub:other@max'],
    });
  });

  test('a stale custom slot stops before saving or applying the selection', async () => {
    const { api, container, labels, replay } = await open();
    const current = structuredClone(await api.getSceneMode());
    current.table.backend_core.review[0] = 'codex_sub:manual';
    api.getSceneMode.mockResolvedValue(current);
    await click(container, labels.all);
    expect(container.textContent).toContain(labels.sceneFailed);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect((await api.getGuidedSession()).workflow.lineup).toMatchObject(replay.lineup);
  });

  test('pending replay bypasses first use and sends the frozen payload without a refresh', async () => {
    const { api, container, copy, replay } = await open({ replay: true });
    expect(api.queryModelUpgrades).not.toHaveBeenCalled();
    expect(api.refreshModelCatalogInBackground).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(copy.upgrades.title);
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0]).toEqual(replay);
  });

  test.each(['en', 'zh'] as const)('all upgrades reach the confirmed request (%s)', async locale => {
    const { api, container, copy, labels, profiles, workspace } = await open({}, locale);
    const before = structuredClone(profiles.profiles);
    const saved = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__saved')[0];
    const profile = () => propsOf(collectElements(saved, el => el.tagName === 'SELECT')[0]).value;
    expect(profile()).toBe('saved');
    for (const label of [labels.title, labels.unverified, labels.rates, labels.samePrice, labels.noPrice]) {
      expect(container.textContent).toContain(label);
    }
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledOnce();
    await click(container, labels.all);
    expect(profile()).toBe('');
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledOnce();
    expect(container.textContent).toContain('gpt-6.3-sol');
    expect(container.textContent).toContain('opus-4.7');
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledWith({
      expected_workspace: workspace, fingerprints: [upgrades().upgrades[0].fingerprint],
    });
    expect(api.applyRoleModelUpgrades.mock.invocationCallOrder[0]).toBeLessThan(api.updateSceneMode.mock.invocationCallOrder[0]);
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
    const changed = 'codex_sub:gpt-6.3-sol@medium';
    expect(api.updateSceneMode.mock.calls[0][0]).toMatchObject({ state: 'on', table: { backend_core: { review: [changed] } } });
    singlePrimary(container, copy.confirm);
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0]).toMatchObject({
      lineup: { customized: false, model_overrides: { bulk_worker: changed, critical_executor: 'codex_sub:gpt-6.3-astra' } },
      panelists: [{ model: 'gpt-6.3-sol@low' }, { model: 'opus-4.7' }],
      scenes: { backend_core: { review: [changed] } },
    });
    expect(api.saveLastUsedLineup.mock.calls[0][0]).toMatchObject({ profile_id: null, profile_name: null });
    expect(profiles.profiles).toEqual(before);
  });

  test('binding suggestions arriving during scene PUT preserve the upgrade and launch lock', async () => {
    const { api, client, replay } = server({ draft: true });
    const proposal = deferred<Awaited<ReturnType<BatonApiClient['proposeBindings']>>>();
    const put = deferred<SceneModeResponse>();
    api.proposeBindings.mockReturnValue(proposal.promise);
    api.updateSceneMode.mockReturnValueOnce(put.promise);
    const updated = vi.fn();
    const container = await mount(client, 'en', replay.scenes, updated);
    const copy = MESSAGES.en.guided.m3.launch;
    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    expect(api.updateSceneMode).toHaveBeenCalledOnce();
    const row = { criterion_index: 0, criterion_text: 'build', gate_commands: ['npm run build'] };
    await act(async () => proposal.resolve({
      criteria: [{ index: 0, text: 'build' }], commands: row.gate_commands,
      bindings: [{ ...row, source: 'model_proposed' }], status: 'proposed', model: null, error: null,
    }));
    expect(propsOf(button(container, copy.confirm)).disabled).toBe(true);
    expect(propsOf(button(container, copy.back)).disabled).toBe(true);
    const roles = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__role');
    expect(roles.length).toBeGreaterThan(0);
    expect(roles.every(role => propsOf(role).disabled)).toBe(true);
    expect(api.queryModelUpgrades).toHaveBeenCalledOnce();
    const mode = { ...await api.getSceneMode(), table: api.updateSceneMode.mock.calls[0][0].table! };
    await act(async () => put.resolve(mode));
    expect(updated).toHaveBeenCalledExactlyOnceWith(mode);
    await click(container, copy.back);
    await click(container, copy.action);
    await click(container, copy.confirm);
    const changed = 'codex_sub:gpt-6.3-sol@medium';
    expect(api.startRun.mock.calls[0][0]).toMatchObject({
      criterion_bindings: [{ ...row, source: 'human_confirmed' }],
      lineup: { model_overrides: { bulk_worker: changed } },
      panelists: [{ model: 'gpt-6.3-sol@low' }, { model: 'opus-4.7' }],
      scenes: { backend_core: { review: [changed] } },
    });
  });

  test.each(['project', 'scene'] as const)('a failed %s write stops before session changes', async fail => {
    const { api, container, copy, labels, replay } = await open({ fail });
    await click(container, labels.all);
    expect(container.textContent).toContain(fail === 'project' ? labels.projectFailed : labels.sceneFailed);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();
    expect(api.updateSceneMode).toHaveBeenCalledTimes(fail === 'scene' ? 1 : 0);
    expect((await api.getGuidedSession()).workflow.lineup.model_overrides).toEqual(replay.lineup.model_overrides);
    await click(container, copy.back);
    // After a partial success the next server query no longer lists the project fallback.
    if (fail === 'scene') {
      const remaining = upgrades();
      const sol = remaining.upgrades[0];
      sol.slots = sol.slots.filter(slot => slot.kind !== 'fallback');
      api.queryModelUpgrades.mockResolvedValueOnce(remaining);
      api.updateSceneMode.mockResolvedValueOnce(await api.getSceneMode());
    }
    await click(container, copy.action);
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(2);
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledTimes(2);
    if (fail === 'scene') {
      await click(container, labels.all);
      expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();
      expect(api.updateSceneMode).toHaveBeenCalledTimes(2);
      expect((await api.getGuidedSession()).workflow.lineup.model_overrides.bulk_worker).toBe(replay.lineup.model_overrides.bulk_worker);
      await click(container, copy.confirm);
      expect((await api.getGuidedSession()).workflow.lineup.model_overrides.bulk_worker).toBe('codex_sub:gpt-6.3-sol@medium');
    }
  });

  test.each([true, false])('dismiss settles after reopening with stale results (success: %s)', async success => {
    const { container, api, copy, labels } = await open();
    const save = deferred<Awaited<ReturnType<BatonApiClient['dismissModelUpgrades']>>>();
    api.dismissModelUpgrades.mockReturnValueOnce(save.promise);
    await click(container, labels.dismiss);
    await click(container, copy.back);
    const stale = upgrades();
    stale.upgrades.push({ ...stale.upgrades[0], fingerprint: 'higher', to_model: 'gpt-6.4-sol', to_label: 'GPT-6.4 Sol' });
    api.queryModelUpgrades.mockResolvedValueOnce(stale);
    await click(container, copy.action);
    expect(container.textContent).toContain('GPT-6.3 Sol');
    await act(async () => { if (success) save.resolve({ ok: true }); else save.reject(new Error('offline')); });
    expect(container.textContent.includes('GPT-6.3 Sol')).toBe(!success);
    expect(container.textContent.includes(labels.dismissFailed)).toBe(!success);
    expect(container.textContent).toContain('GPT-6.4 Sol');
  });

  test('skip is scoped to exact fingerprints across reopen, dismiss is persisted', async () => {
    const { container, api, copy, labels } = await open();
    await click(container, labels.skip);
    expect(api.dismissModelUpgrades).not.toHaveBeenCalled();
    await click(container, copy.back);
    const next = upgrades();
    const higher = { ...next.upgrades[0], fingerprint: 'model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.4-sol',
      to_label: 'GPT-6.4 Sol', to_model: 'gpt-6.4-sol' };
    next.upgrades.push(higher);
    api.queryModelUpgrades.mockResolvedValueOnce(next);
    await click(container, copy.action);
    expect(container.textContent).not.toContain('GPT-6.3 Sol');
    expect(container.textContent).toContain('GPT-6.4 Sol');
    await click(container, labels.dismiss);
    expect(api.dismissModelUpgrades).toHaveBeenCalledWith({ fingerprints: [higher.fingerprint] });
    expect(container.textContent).not.toContain(labels.title);
  });

  test.each([true, false])('expert edits reset consent and profile association (saved seats: %s)', async savedSeats => {
    const { client, api, replay, profiles } = server({ draft: true });
    profiles.profiles.push({ ...replay.lineup, panelists: savedSeats ? replay.panelists : undefined, id: 'saved', name: 'Stable', updated_at: 1 });
    const before = structuredClone(profiles.profiles);
    const container = await mount(client, 'en', replay.scenes);
    const saved = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__saved')[0];
    const profile = () => propsOf(collectElements(saved, el => el.tagName === 'SELECT')[0]).value;
    expect(profile()).toBe('saved');
    const { crossReview, m3: { launch } } = MESSAGES.en.guided;
    const group = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__cross-review')[0];
    const toggle = collectElements(group, el => propsOf(el).role === 'switch')[0];
    await act(async () => { toggle.dispatchEvent(new Event('click', { bubbles: true })); });
    await click(container, crossReview.confirmEnable);
    expect(propsOf(toggle)['aria-checked']).toBe(true);
    await click(container, launch.action);
    await click(container, launch.upgrades.choose);
    const id = upgrades().upgrades[2].fingerprint;
    const input = collectElements(container, el => propsOf(el).value === id)[0];
    const choose = propsOf(input).onChange as (event: { currentTarget: { checked: boolean } }) => void;
    await act(async () => { choose({ currentTarget: { checked: true } }); });
    await click(container, launch.upgrades.apply);
    expect(profile()).toBe('');
    expect(propsOf(toggle)['aria-checked']).toBe(false);
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    await click(container, launch.confirm);
    const payload = api.startRun.mock.calls[0][0];
    expect(api.saveLastUsedLineup.mock.calls[0][0]).toMatchObject({ profile_id: null, profile_name: null });
    expect(profiles.profiles).toEqual(before);
    expect(payload).not.toHaveProperty('cross_review_snapshot');
    expect(payload.panelists).toMatchObject([{ model: 'gpt-6.2-sol@low' }, { model: 'opus-4.7' }]);
    expect(payload.lineup?.model_overrides).toEqual(replay.lineup.model_overrides);
  });

  test('a role upgrade leaves automatic specialist selection to the server', async () => {
    const { api, container, copy, labels } = await open();
    await click(container, labels.choose);
    const id = upgrades().upgrades[1].fingerprint;
    const input = collectElements(container, el => propsOf(el).value === id)[0];
    const choose = propsOf(input).onChange as (event: { currentTarget: { checked: boolean } }) => void;
    await act(async () => { choose({ currentTarget: { checked: true } }); });
    await click(container, labels.apply);
    await click(container, copy.confirm);
    const payload = api.startRun.mock.calls[0][0];
    expect(payload.lineup?.model_overrides.critical_executor).toBe('codex_sub:gpt-6.3-astra');
    expect(payload).not.toHaveProperty('panelists');
  });

  test('automatic scenes change only for this launch', async () => {
    const { api, client, replay, container, copy, labels } = await open({ customized: false });
    await click(container, labels.all);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    await renderWorkbench(client, 'en', structuredClone(replay.scenes));
    const refreshed = structuredClone(replay.scenes!);
    refreshed.backend_core.execute.push('codex_sub:new');
    await renderWorkbench(client, 'en', refreshed);
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0].scenes?.backend_core.execute).toEqual(['codex_sub:new']);
    expect(api.startRun.mock.calls[0][0].scenes?.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);
  });

  test('editing an upgraded slot clears the launch replacement even if the original model returns', async () => {
    const { api, client, replay, container, copy, labels } = await open({ customized: false });
    await click(container, labels.all);
    const edited = structuredClone(replay.scenes!);
    edited.backend_core.review[0] = 'codex_sub:manual';
    await renderWorkbench(client, 'en', edited);
    await renderWorkbench(client, 'en', structuredClone(replay.scenes));
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0].scenes).toEqual(replay.scenes);
  });

  test('a normal launch does not wait for the query or background refresh', async () => {
    const { client, api } = server({ draft: true });
    const read = deferred<UpgradeReply>();
    const refresh = deferred<{ ok: true; started: boolean }>();
    api.queryModelUpgrades.mockReturnValueOnce(read.promise);
    api.refreshModelCatalogInBackground.mockReturnValueOnce(refresh.promise);
    const container = await mount(client, 'en');
    const { launch } = MESSAGES.en.guided.m3;
    await click(container, launch.action);
    expect(api.queryModelUpgrades).toHaveBeenCalledOnce();
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledOnce();
    await click(container, launch.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
    await act(async () => { refresh.resolve({ ok: true, started: false }); read.resolve(upgrades()); });
    expect(container.textContent).not.toContain(launch.upgrades.title);
  });

  test('the replay fixture and each failure are isolated to one server', async () => {
    const { api, replay, workspace } = server({ replay: true, fail: 'project' });
    expect((await api.getGuidedSession()).workflow.guided_pending_launch).toBe(JSON.stringify(replay));
    const { upgrades } = await api.queryModelUpgrades(replay);
    const selection = { expected_workspace: workspace, fingerprints: [upgrades[0].fingerprint] };
    await expect(api.applyRoleModelUpgrades(selection)).rejects.toThrow('project write failed');

    const next = server({ fail: 'scene' }).api;
    expect((await next.getGuidedSession()).workflow.guided_pending_launch).toBeUndefined();
    expect(await next.applyRoleModelUpgrades(selection)).toEqual({ changed: selection.fingerprints });
    await expect(next.updateSceneMode({ state: 'on', table: replay.scenes })).rejects.toThrow('scene write failed');
  });

  test('custom scene upgrades replace all raw specs that merged into one normalized slot', async () => {
    const { api, container, labels, replay } = await open();
    const current = structuredClone(await api.getSceneMode());
    const raw = structuredClone(replay.scenes!);
    raw.backend_core.review = ['offline:old', 'codex_sub:gpt-6.2-sol@high', 'codex_sub:gpt-6.2-sol@xhigh'];
    raw.backend_core.execute.push('codex_sub:other@max');
    current.table.backend_core.execute.push('codex_sub:other@high');
    api.getSceneMode.mockResolvedValue({ ...current, saved_table: raw, adjustments: [
      { scene: 'backend_core', slot: 'review', before: 'offline:old', after: '', reason: 'provider_not_ready' },
      { scene: 'backend_core', slot: 'review', before: 'codex_sub:gpt-6.2-sol@xhigh', after: 'codex_sub:gpt-6.2-sol@high', reason: 'effort' },
      { scene: 'backend_core', slot: 'execute', before: 'codex_sub:other@max', after: 'codex_sub:other@high', reason: 'effort' },
    ] });
    await click(container, labels.all);
    const saved = api.updateSceneMode.mock.calls[0][0].table;
    expect(saved?.backend_core).toEqual({
      review: ['offline:old', 'codex_sub:gpt-6.3-sol@medium'], execute: ['codex_sub:other@max'],
    });
    expect(saved?.backend_core.review.some(spec => spec.includes('gpt-6.2-sol'))).toBe(false);
  });

  test('custom scene upgrades persist through host sceneTable across blueprint remount while automatic scenes do not', async () => {
    let currentSceneTable: LaunchPayload['scenes'];
    const onSceneModeUpdated = vi.fn<(sceneMode: SceneModeResponse) => void>((next) => {
      currentSceneTable = next.state === 'on' ? next.table : undefined;
    });
    const custom = savedLineupServer({ customized: true });
    currentSceneTable = custom.replay.scenes;
    const returned = {
      state: 'on' as const, customized: true, eligible: true, usable_models: 4, families: 2,
      min_models: 4, min_families: 2, adjustments: [], options: [],
      table: { ...structuredClone(custom.replay.scenes!), backend_core: { review: ['codex_sub:gpt-6.3-sol@medium'], execute: [] } },
      recommended: { table: custom.replay.scenes!, sources: {}, ranking_as_of: null },
    };
    custom.api.updateSceneMode.mockResolvedValueOnce(returned);
    const customContainer = await mount(custom.client, 'en', currentSceneTable, onSceneModeUpdated);
    const copy = MESSAGES.en.guided.m3.launch;
    await click(customContainer, copy.action);
    await click(customContainer, copy.upgrades.all);
    expect(onSceneModeUpdated).toHaveBeenCalledWith(returned);

    // Unmount and remount GuidedWorkbench with host's updated sceneTable (simulating reset / next workflow in same Studio page)
    await act(async () => root!.render(<div />));
    custom.api.queryModelUpgrades.mockClear().mockResolvedValueOnce({ upgrades: [], refreshing: false });
    await renderWorkbench(custom.client, 'en', currentSceneTable, onSceneModeUpdated);
    await click(customContainer, copy.action);
    expect(custom.api.queryModelUpgrades.mock.calls[0]?.[0].scenes?.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);
    await click(customContainer, copy.confirm);
    expect(custom.api.startRun.mock.calls[0]?.[0].scenes?.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);

    const auto = savedLineupServer({ customized: false });
    const autoUpdater = vi.fn();
    const autoContainer = await mount(auto.client, 'en', auto.replay.scenes, autoUpdater);
    await click(autoContainer, copy.action);
    await click(autoContainer, copy.upgrades.all);
    expect(auto.api.updateSceneMode).not.toHaveBeenCalled();
    expect(autoUpdater).not.toHaveBeenCalled();
  });

  test('fallback-only upgrade preserves scenes refreshed while project write is pending', async () => {
    const { api, client, replay } = savedLineupServer({ customized: true });
    const fallbackOnly = upgrades();
    fallbackOnly.upgrades = [{ ...fallbackOnly.upgrades[0], slots: fallbackOnly.upgrades[0].slots.filter(slot => slot.kind === 'fallback') }];
    const project = deferred<Awaited<ReturnType<BatonApiClient['applyRoleModelUpgrades']>>>();
    api.queryModelUpgrades.mockResolvedValue(fallbackOnly);
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    const container = await mount(client, 'en', structuredClone(replay.scenes));
    const copy = MESSAGES.en.guided.m3.launch;
    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();

    const refreshed = structuredClone(replay.scenes!);
    refreshed.backend_core.review = ['codex_sub:gpt-6.3-sol@high'];
    await renderWorkbench(client, 'en', refreshed);
    expect(api.queryModelUpgrades.mock.calls.at(-1)?.[0].scenes).toEqual(refreshed);

    await act(async () => project.resolve({ changed: [fallbackOnly.upgrades[0].fingerprint] }));
    await click(container, copy.confirm);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(api.startRun).toHaveBeenCalledOnce();
    expect(api.startRun.mock.calls[0][0].scenes).toEqual(refreshed);
  });

  function solCatalog(efforts: string[], fetchedAt: number) {
    const sol = { ...BUILTIN_MODEL_CATALOG.models[0], id: 'gpt-6.3-sol', label: 'GPT-6.3 Sol',
      providers: ['codex_sub'], efforts, provider_efforts: { codex_sub: [...efforts] } };
    return { ...BUILTIN_MODEL_CATALOG, models: [...BUILTIN_MODEL_CATALOG.models, sol],
      cache: { path: '', fetched_at: fetchedAt, age_sec: 0, stale: false, refreshing: false, refresh_interval_hours: 24 } };
  }

  function upgradedPickers(container: TestElement) {
    return collectElements(container, el => el.tagName === 'FIELDSET')
      .filter(row => collectElements(row, el => el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox'
        && (el.textContent?.includes('GPT-6.3 Sol') || el.textContent?.includes('gpt-6.3-sol'))).length > 0)
      .map(row => collectElements(row, el => el.tagName === 'SELECT')[1]);
  }

  async function verifyUpgradedEfforts(container: TestElement, api: ReturnType<typeof server>['api']) {
    const copy = MESSAGES.en.guided.m3.launch;
    const pickers = upgradedPickers(container);
    expect(pickers).toHaveLength(2);
    for (const picker of pickers) {
      expect(propsOf(picker).disabled).toBeFalsy();
      expect(collectElements(picker, el => el.tagName === 'OPTION').map(el => propsOf(el).value).filter(Boolean))
        .toEqual(['low', 'medium', 'high']);
    }
    const editor = collectElements(container, el => Boolean(propsOf(el).className?.toString().includes('guided-launch-bar__panel-editor')))[0];
    const firstSeat = collectElements(editor, el => el.tagName === 'FIELDSET')[0];
    const effortSelect = collectElements(firstSeat, el => el.tagName === 'SELECT')[1];
    const onEffortChange = propsOf(effortSelect).onChange as (event: { currentTarget: { value: string } }) => void;
    await act(async () => { onEffortChange({ currentTarget: { value: 'medium' } }); });

    await click(container, copy.action);
    await click(container, copy.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
    expect(api.startRun.mock.calls[0][0].panelists?.[0]).toEqual({
      id: 'ux_copy', perspective: 'UX', provider: 'codex_sub', model: 'gpt-6.3-sol@medium',
    });
  }

  test.each([true, false])('successor effort follows the provider catalog (refresh still running: %s)', async refreshing => {
    const { api, client, replay } = savedLineupServer({ customized: false });
    api.getModelCatalog.mockResolvedValueOnce({
      ...BUILTIN_MODEL_CATALOG,
      cache: { path: '', fetched_at: 1, age_sec: 0, stale: false, refreshing: true, refresh_interval_hours: 24 },
    });
    api.refreshModelCatalogInBackground.mockResolvedValueOnce({ ok: true, started: refreshing });
    if (refreshing) api.queryModelUpgrades.mockResolvedValueOnce({ upgrades: [], refreshing: true });
    const container = await mount(client, 'en', replay.scenes);

    const refreshedCatalog = solCatalog(['low', 'medium', 'high'], 2);
    api.getModelCatalog.mockResolvedValue(refreshedCatalog);
    const late = deferred<typeof refreshedCatalog>();
    if (!refreshing) api.getModelCatalog.mockReturnValueOnce(late.promise);
    api.queryModelUpgrades.mockResolvedValueOnce({ upgrades: [upgrades().upgrades[0]], refreshing: false });

    const copy = MESSAGES.en.guided.m3.launch;
    vi.useFakeTimers();
    try {
      await click(container, copy.action);
      await act(async () => { await vi.advanceTimersByTimeAsync(1100); });
    } finally { vi.useRealTimers(); }
    await click(container, copy.upgrades.all);
    await click(container, copy.back);

    if (!refreshing) {
      const pending = upgradedPickers(container);
      expect(pending).toHaveLength(2);
      for (const picker of pending) expect(propsOf(picker).disabled).toBe(true);
      await act(async () => late.resolve(refreshedCatalog));
    }
    await verifyUpgradedEfforts(container, api);
  });

  test('syncs refreshed catalog when an existing successor narrows efforts before the card opens', async () => {
    const { api, client, replay } = savedLineupServer({ customized: false });
    api.getModelCatalog.mockResolvedValueOnce(solCatalog(['low', 'medium', 'high', 'max'], 1));
    api.refreshModelCatalogInBackground.mockResolvedValueOnce({ ok: true, started: false });
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [upgrades().upgrades[0]], refreshing: false });
    const container = await mount(client, 'en', replay.scenes);

    api.getModelCatalog.mockResolvedValue(solCatalog(['low', 'medium', 'high'], 2));

    const copy = MESSAGES.en.guided.m3.launch;
    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    await click(container, copy.back);

    await verifyUpgradedEfforts(container, api);
  });

  test('turning off scene mode while project upgrade write is pending does not save or re-inject scenes', async () => {
    const { api, client, replay } = savedLineupServer({ customized: true });
    const solUpgrade = upgrades().upgrades[0];
    const project = deferred<Awaited<ReturnType<BatonApiClient['applyRoleModelUpgrades']>>>();
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [solUpgrade], refreshing: false });
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    const onSceneModeUpdated = vi.fn();
    const container = await mount(client, 'en', structuredClone(replay.scenes), onSceneModeUpdated);
    const copy = MESSAGES.en.guided.m3.launch;

    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();

    const currentMode = await api.getSceneMode();
    api.getSceneMode.mockResolvedValue({ ...currentMode, state: 'off', customized: true });
    await renderWorkbench(client, 'en', undefined, onSceneModeUpdated);

    await act(async () => project.resolve({ changed: [solUpgrade.fingerprint] }));
    expect(api.updateSceneMode).not.toHaveBeenCalled();

    await click(container, copy.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
    expect(api.startRun.mock.calls[0][0]).not.toHaveProperty('scenes');
  });

  test('all new labels have both translations', () => {
    const { en, zh } = MESSAGES;
    for (const group of [en.guided.m3.lineup.firstUse, en.guided.m3.launch.upgrades]) {
      for (const label of Object.values(group)) expect(label).toMatch(/^[ -~]+$/);
    }
    for (const group of [zh.guided.m3.lineup.firstUse, zh.guided.m3.launch.upgrades]) {
      for (const label of Object.values(group)) expect(label).toMatch(/\p{Script=Han}/u);
    }
  });
});
