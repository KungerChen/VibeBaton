import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, vi } from 'vitest';
import {
  BatonApiClient, emptySceneTable, type CliDriver, type GuidedSession, type GuidedSessionPatch, type UnattendedClient,
  type L0ModelsResult, type LineupProfilesResponse, type SceneModeResponse, type UpgradeReply,
} from '../../api/client';
import { phasePreview } from '../../testSupport/phasePreview';
import App from '../../App';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, deferred, propsOf, stubTestDom, TestDocument, TestNode, type TestElement } from '../../testSupport/reactDom';
import type { ProviderQuotaEntry } from '../../types/graph';
import type { LaunchPayload } from './GuidedBrainstormStep';
import { GuidedWorkbench, type GuidedWorkbenchProps } from './GuidedWorkbench';

export function upgrades(): UpgradeReply {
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

export function server(options: { legacy?: boolean; draft?: boolean; restored?: boolean; replan?: boolean; replay?: boolean; customized?: boolean; fail?: 'project' | 'scene'; quotas?: ProviderQuotaEntry[] } = {}) {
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
    })), getGuidedSession: vi.fn(async () => structuredClone(options.legacy ? saved : { ...saved, workspace })),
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

export function savedLineupServer(options: Parameters<typeof server>[0]) {
  const fixture = server({ draft: true, ...options });
  const { profiles, replay } = fixture;
  if (options?.replay) profiles.last_used = null;
  profiles.profiles.push({ ...structuredClone(replay.lineup), id: 'saved', name: 'Stable', updated_at: 1 });
  return fixture;
}

export function button(container: TestElement, label: string) {
  const found = collectElements(container, el => el.tagName === 'BUTTON' && el.textContent === label);
  expect(found, label).toHaveLength(1);
  return found[0];
}

export async function click(container: TestElement, label: string) {
  const target = button(container, label);
  expect(propsOf(target).disabled, label).toBeFalsy();
  await act(async () => { target.dispatchEvent(new Event('click', { bubbles: true })); });
}

export function sheet(container: TestElement) {
  return collectElements(container, el => el.tagName === 'DIALOG' && el.className.split(/\s+/).includes('sheet'))[0];
}

export function singlePrimary(container: TestElement, label: string) {
  const primary = collectElements(container, el => propsOf(el)['data-primary'] === 'true');
  expect(primary).toHaveLength(1);
  expect(primary[0].textContent).toBe(label);
}

export const firstL0 = { provider: 'codex_sub', model: 'gpt-6.2-astra', effort: 'high', spec: 'codex_sub:gpt-6.2-astra@high', label: 'Astra via Codex' };
export const secondL0 = { ...firstL0, provider: 'openai_http', spec: 'openai_http:gpt-6.2-astra@high', label: 'Astra via API' };
export const modelList = { models: [firstL0, secondL0], auto_selected: firstL0.spec };
export const picker = (container: TestElement) => collectElements(container, el => el.className.includes('l0-model-switcher__select'))[0];

export async function chooseModel(container: TestElement, spec: string | null) {
  await act(async () => { (propsOf(picker(container)).onClick as () => void)(); });
  const option = collectElements(container.ownerDocument.body, el => spec === null
    ? el.getAttribute('data-model-picker-row') === 'auto' : el.getAttribute('data-model-picker-option') === spec)[0];
  await act(async () => { (propsOf(option).onClick as () => void)(); });
}

export function createPhase31Harness() {
  let root: Root | undefined;
  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  async function renderWorkbench(client: BatonApiClient, locale: 'en' | 'zh', sceneTable?: LaunchPayload['scenes'],
    onSceneModeUpdated?: (sceneMode: SceneModeResponse) => void, workbenchProps: Partial<GuidedWorkbenchProps> = {}) {
    await act(async () => root!.render(<I18nProvider><GuidedWorkbench sceneTable={sceneTable}
      onSceneModeUpdated={onSceneModeUpdated} locale={locale} apiMode="local" client={client}
      liveSnapshot={null} onFollowRun={vi.fn()} {...workbenchProps} /></I18nProvider>));
  }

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

  async function open(options: Parameters<typeof server>[0] = {}, locale: 'en' | 'zh' = 'en') {
    const fixture = savedLineupServer(options);
    const { client, replay } = fixture;
    const container = await mount(client, locale, replay.scenes);
    const copy = MESSAGES[locale].guided.m3.launch;
    await click(container, copy.action);
    singlePrimary(container, copy.confirm);
    return { ...fixture, container, copy, labels: copy.upgrades };
  }

  return {
    mount,
    renderWorkbench,
    mountApp,
    open,
    getRoot: () => root,
  };
}
