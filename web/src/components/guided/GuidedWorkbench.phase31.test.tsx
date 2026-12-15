import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  BatonApiClient, emptySceneTable, type CliDriver, type GuidedSession, type GuidedSessionPatch,
  type LineupProfilesResponse, type UpgradeReply,
} from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument } from '../../testSupport/reactDom';
import type { LaunchPayload } from './GuidedBrainstormStep';
import { GuidedWorkbench } from './GuidedWorkbench';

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
      price_from: price, price_to: { ...price, output_per_1m: 3 },
      slots: [
        { kind: 'fallback', id: 'bulk_worker:1', from_spec: 'gpt-6.2-sol@high', to_spec: 'gpt-6.3-sol@medium' },
        { kind: 'panelist', id: 'ux_copy', from_spec: 'gpt-6.2-sol@low', to_spec: 'gpt-6.3-sol@low' },
        { kind: 'role', id: 'bulk_worker', from_spec: 'codex_sub:gpt-6.2-sol@max+fast', to_spec: 'codex_sub:gpt-6.3-sol@medium' },
        { kind: 'scene', id: 'backend_core:review:0', from_spec: 'codex_sub:gpt-6.2-sol@high', to_spec: 'codex_sub:gpt-6.3-sol@medium' },
      ],
    },
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-astra->gpt-6.3-astra',
      provider: 'codex_sub', from_model: 'gpt-6.2-astra', to_model: 'gpt-6.3-astra',
      from_label: 'GPT-6.2 Astra', to_label: 'GPT-6.3 Astra', availability: 'feed',
      price_from: price, price_to: null,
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

function server(options: { replay?: boolean; fail?: 'project' | 'scene' } = {}) {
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
  let saved: GuidedSession = {
    schema_version: 1, active_stage: options.replay ? 'blueprint' : 'setup', workspace_path: '/repo',
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: options.replay ? replay.rfc_markdown : '',
      selected_l0_model: null, has_online_draft: false },
    workflow: { mode: options.replay ? 'panel' : 'overnight', lineup, preset: null, panel_enabled: !!options.replay,
      launch_request_id: options.replay ? replay.launch_request_id : null,
      ...(options.replay && { guided_pending_launch: JSON.stringify(replay) }) },
    active_run_id: null, open_human_gate: null, open_drawer: null,
  };
  const workspace = { path: '/repo', generation: 3 };
  const fetch = vi.fn<typeof globalThis.fetch>(async (url) => { throw new Error('Unexpected request ' + url); });
  const client = new BatonApiClient('', fetch);
  client.mode = 'local';
  const api = {
    getGuidedSession: vi.fn(async () => structuredClone({ ...saved, workspace })),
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
    })),
    getCliRegistry: vi.fn(async () => ({ schema_version: 1, drivers: [driver], tags: [] })),
    scanCliRegistry: vi.fn<BatonApiClient['scanCliRegistry']>(async () => ({
      scan: { drivers: [{ id: 'codex', status: 'ready', binary_path: null, version: null, prereq_missing: [],
        reason_en: '', reason_zh: '' }], http_api_keys_present: [], scanned_at: 1 },
      lineup: { ...lineup, ready: true, source: 'cli', notes_en: 'Ready', notes_zh: '就绪' },
    })),
    getLineupProfiles: vi.fn(async () => structuredClone(profiles)),
    saveLastUsedLineup: vi.fn<BatonApiClient['saveLastUsedLineup']>(async () => structuredClone(profiles)),
    getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
    getRolesConfig: vi.fn<BatonApiClient['getRolesConfig']>(async () => ({
      budget_profile: 'balanced', model_catalog: [], config_path: '/repo/baton.toml', providers: {}, roles: {},
    })),
    getModelCatalog: vi.fn(async () => ({ models: [], efforts: [], tier_recommendations: {}, role_tiers: {},
      cache: { path: '', fetched_at: 1, age_sec: 0, stale: false, refreshing: false, refresh_interval_hours: 24 } })),
    queryModelUpgrades: vi.fn<BatonApiClient['queryModelUpgrades']>(async () => upgrades()),
    refreshModelCatalogInBackground: vi.fn(async () => ({ ok: true as const, started: false })),
    dismissModelUpgrades: vi.fn<BatonApiClient['dismissModelUpgrades']>(async () => ({ ok: true })),
    applyRoleModelUpgrades: vi.fn<BatonApiClient['applyRoleModelUpgrades']>(async ({ fingerprints }) => {
      if (options.fail === 'project') throw new Error('project write failed');
      return { changed: fingerprints };
    }),
    updateSceneMode: vi.fn<BatonApiClient['updateSceneMode']>(async ({ state, table }) => {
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
    vi.unstubAllGlobals();
  });

  async function mount(client: BatonApiClient, locale: 'en' | 'zh') {
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', { ...document.defaultView, matchMedia: () => ({ matches: true }),
      addEventListener() {}, removeEventListener() {},
      localStorage: { getItem: () => null, setItem() {}, removeItem() {} } });
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => root!.render(<GuidedWorkbench locale={locale} apiMode="local" client={client}
      liveSnapshot={null} onFollowRun={vi.fn()} />));
    return container;
  }

  test.each(['en', 'zh'] as const)('a configured user reaches Blueprint automatically (%s)', async (locale) => {
    const { api, client, profiles, fetch } = server();
    const read = deferred<LineupProfilesResponse>();
    api.getLineupProfiles.mockReturnValueOnce(read.promise);
    const container = await mount(client, locale);
    expect(api.getLineupProfiles).toHaveBeenCalled();
    await act(async () => read.resolve(profiles));
    const body = collectElements(container, el => propsOf(el).className === 'guided-workbench__body')[0];
    expect(propsOf(body)['data-step']).toBe('brainstorm');
    expect((await api.getGuidedSession()).active_stage).toBe('blueprint');
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([]);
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
