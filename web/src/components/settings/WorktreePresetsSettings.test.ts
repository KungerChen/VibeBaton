import { act, createElement } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type UpdateWorktreePresetsInput, type WorktreePresetsResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, deferred, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { BUILTIN_MODEL_CATALOG, GuidedSetupStep, type GuidedSetupApi } from '../guided/GuidedSetupStep';
import { SettingsCentre, type SettingsCentreProps } from './SettingsCentre';
import { clearProjectCache } from './projectCache';
import { parsePresetPathList, WorktreePresetsSettings, type WorktreePresetsSettingsProps } from './WorktreePresetsSettings';

const CONFIG_PATH = '/project/.baton/baton.toml';

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function makePresetsPayload(overrides: Partial<WorktreePresetsResponse> = {}): WorktreePresetsResponse {
  return {
    workspace: { path: '/project', generation: 2 },
    config_path: CONFIG_PATH,
    explicit: false,
    shared_dirs: [],
    copy_files: [],
    effective_shared_dirs: ['web/node_modules'],
    candidates: { shared_dirs: ['.venv', 'web/node_modules'], copy_files: ['.env.test'] },
    missing_shared_dirs: [],
    missing_copy_files: [],
    editable_venv_warnings: [{ venv_dir: '.venv', source: 'demo.pth', target: '/project' }],
    ...overrides,
  };
}

function savedPresets({ shared_dirs, copy_files }: UpdateWorktreePresetsInput) {
  return makePresetsPayload({ explicit: true, shared_dirs, copy_files, effective_shared_dirs: [...shared_dirs] });
}

function presetClient(initial = makePresetsPayload(), result?: Promise<WorktreePresetsResponse>) {
  const updateWorktreePresets = vi.fn<BatonApiClient['updateWorktreePresets']>(async input => result ?? savedPresets(input));
  return {
    getWorkspaceInfo: vi.fn(async () => ({
      path: initial.workspace.path,
      is_git_repo: true,
      has_commits: true,
      branch: 'main',
      has_rfc: true,
    })),
    selectWorkspace: vi.fn(),
    initGitWorkspace: vi.fn(),
    getCliRegistry: vi.fn(async () => ({ schema_version: 1, drivers: [], tags: [] })),
    scanCliRegistry: vi.fn(async () => ({
      scan: { drivers: [], http_api_keys_present: [], scanned_at: 1 },
      lineup: { ready: false, source: 'cli' as const, roles: {}, notes_en: '', notes_zh: '' },
    })),
    installCli: vi.fn(),
    loginCli: vi.fn(),
    getWorktreePresets: vi.fn(async () => initial),
    updateWorktreePresets,
  } satisfies GuidedSetupApi;
}

const form = (client: WorktreePresetsSettingsProps['client'], onToast = vi.fn()) => createElement(
  I18nProvider, null, createElement(WorktreePresetsSettings, { locale: 'en', client, onToast }),
);
const byAttr = (view: TestElement, name: string) => view.find('*', el => el.getAttribute(name) === 'true');
function required(element?: TestElement) {
  assert(element, 'Missing worktree preset control');
  return element;
}
const click = (target?: TestElement) => act(async () => { required(target).dispatchEvent(new Event('click', { bubbles: true })); });
const editPaths = (view: TestElement, shared: string, files?: string) => act(async () => {
  const change = (name: string, value: string) =>
    (propsOf(required(byAttr(view, name))).onChange as (event: unknown) => void)({ currentTarget: { value } });
  change('data-worktree-shared-dirs', shared);
  if (files !== undefined) change('data-worktree-copy-files', files);
});
const openSettings = (client: WorktreePresetsSettingsProps['client']) => mount(form(client), { locale: 'en' });

async function mountSettings(locale: Locale = 'en') {
  let current = makePresetsPayload();
  const writes: unknown[] = [];
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    if (url !== '/api/workspace/worktree-presets') return Response.json({ error: 'not stubbed' }, { status: 404 });
    if (init?.method === 'PUT') {
      const body = JSON.parse(String(init.body)) as UpdateWorktreePresetsInput;
      writes.push(body);
      current = savedPresets(body);
    }
    return Response.json(current);
  });
  const client = new BatonApiClient('', fetchImpl as unknown as typeof fetch);
  client.mode = 'local';
  vi.spyOn(client, 'getRolesConfig').mockResolvedValue({
    config_path: CONFIG_PATH, budget_profile: 'balanced', model_catalog: [], providers: {}, roles: {},
  });
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {} } as never);
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'getPricing').mockResolvedValue({
    models: [], custom_path: '',
    cache: { path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24, auto_sync: false, source_url: '' },
  });
  vi.spyOn(client, 'getDiagnosisConfig').mockResolvedValue({
    auto_on_failure: true, auto_apply: false, config_path: CONFIG_PATH,
  });

  const onToast = vi.fn();
  const props: SettingsCentreProps = {
    section: 'workflow', client, mode: 'local', permission: 'default', lineup: null, pricingWrite: { current: null },
    onToast, onNavigate: vi.fn(), onClose: vi.fn(), requestPermission: vi.fn(),
  };
  const { container } = await mount(
    createElement(I18nProvider, null, createElement(SettingsCentre, props)),
    { locale },
  );
  const panel = required(byAttr(container, 'data-worktree-presets'));
  return { container, panel, onToast, writes };
}

describe('WorktreePresetsSettings', () => {
  test('parsePresetPathList splits newlines and commas and deduplicates entries', () => {
    expect(parsePresetPathList(' .venv \nweb/node_modules, .venv\r\n .env.test , ')).toEqual([
      '.venv',
      'web/node_modules',
      '.env.test',
    ]);
  });

  test.each(['en', 'zh'] as const)(
    'renders detected candidates, editable .venv warning, security note, and zero primary buttons in %s',
    async (locale) => {
      const { panel } = await mountSettings(locale);
      const copy = MESSAGES[locale].projectDefaults.worktreePresets;
      expect(panel.textContent).toContain(copy.title);
      expect(panel.textContent).toContain('.venv');
      expect(panel.textContent).toContain('.env.test');
      expect(panel.textContent).toContain(copy.copyFilesSecurityNote);
      expect(panel.textContent).toContain(copy.editableVenvWarning('.venv'));
      expect(collectElements(panel, (el) => el.getAttribute('data-primary') === 'true')).toHaveLength(0);
    },
  );

  test('applies recommended candidates in one click and saves manual edits with workspace check', async () => {
    const { container, panel, writes, onToast } = await mountSettings();
    await click(byAttr(panel, 'data-worktree-apply-detected'));
    expect(writes).toEqual([
      {
        shared_dirs: ['.venv', 'web/node_modules'],
        copy_files: ['.env.test'],
        expected_workspace: { path: '/project', generation: 2 },
      },
    ]);
    expect(onToast).toHaveBeenCalledWith(MESSAGES.en.projectDefaults.worktreePresets.applySuccess, 'ok');
    expect(byAttr(panel, 'data-worktree-apply-detected')).toBeUndefined();

    await editPaths(panel, 'node_modules\n.venv', '.env.test, config/local.test.json');
    await click(byAttr(container, 'data-settings-save') ?? byAttr(container, 'data-worktree-save'));
    expect(writes[1]).toEqual({
      shared_dirs: ['node_modules', '.venv'],
      copy_files: ['.env.test', 'config/local.test.json'],
      expected_workspace: { path: '/project', generation: 2 },
    });
    expect(onToast).toHaveBeenLastCalledWith(MESSAGES.en.projectDefaults.worktreePresets.saved, 'ok');
  });

  test.each(['clear true', 'clear false', 'preflight'])('switching client resets seeded drafts to Workspace B and ignores stale in-flight save from Workspace A (%s)', async phase => {
    const saveA = deferred<WorktreePresetsResponse>();
    const project = (name: string, generation: number) => ({
      ...savedPresets({ shared_dirs: [`.venv-${name}`], copy_files: [`.env.${name}`] }),
      workspace: { path: `/ws-${name}`, generation },
    });
    const payloadA = project('a', 1);
    const payloadB = project('b', 2);
    const clientA = presetClient(payloadA, saveA.promise);
    const saveB = deferred<WorktreePresetsResponse>();
    const clientB = presetClient(payloadB, saveB.promise);
    const onToast = vi.fn();
    const { container, render } = await mount(form(clientA, onToast), { locale: 'en' });
    await act(async () => { await Promise.resolve(); });

    const sharedBox = () => byAttr(container, 'data-worktree-shared-dirs')!;
    const copyBox = () => byAttr(container, 'data-worktree-copy-files')!;
    expect(propsOf(sharedBox()).value).toBe('.venv-a');
    expect(propsOf(copyBox()).value).toBe('.env.a');

    // Edit Workspace A drafts and start an in-flight save.
    await editPaths(container, '.venv-a-dirty', '.env.a-dirty');
    const preflight = phase === 'preflight';
    if (preflight) clientA.getWorktreePresets.mockReturnValueOnce(saveA.promise);
    await click(byAttr(container, preflight ? 'data-worktree-apply-detected' : 'data-worktree-save'));
    expect(clientA.getWorktreePresets).toHaveBeenCalledTimes(preflight ? 2 : 1);

    // Switch to Workspace B before Workspace A's save resolves.
    if (phase === 'clear true') clearProjectCache(clientA);
    await render(form(clientB, onToast));
    await act(async () => { await Promise.resolve(); });

    expect(propsOf(sharedBox()).value).toBe('.venv-b');
    expect(propsOf(copyBox()).value).toBe('.env.b');
    await click(byAttr(container, 'data-worktree-save'));

    // Resolving Workspace A's stale save must not overwrite Workspace B.
    await act(async () => {
      saveA.resolve({ ...payloadA, shared_dirs: ['.venv-a-dirty'], copy_files: ['.env.a-dirty'] });
      await Promise.resolve();
    });
    expect(propsOf(sharedBox()).value).toBe('.venv-b');
    expect(propsOf(copyBox()).value).toBe('.env.b');
    if (preflight) expect(clientA.updateWorktreePresets).not.toHaveBeenCalled();
    expect(propsOf(sharedBox()).disabled).toBe(true);
    await act(async () => saveB.resolve(payloadB));
    expect(propsOf(sharedBox()).disabled).toBe(false);
  });
});

describe('GuidedSetupStep worktree preset readiness card', () => {
  const mountWizard = (api: GuidedSetupApi) => mount(
    createElement(GuidedSetupStep, { locale: 'en', api, onReady: vi.fn() }), { locale: 'en' },
  );
  const applyButton = (view: TestElement) => byAttr(view, 'data-guided-apply-worktree-presets');

  test('applies only shown recommendations to the latest directories and files', async () => {
    const api = presetClient();
    const initial = makePresetsPayload({ explicit: true, shared_dirs: ['deleted'], copy_files: ['old.json'] });
    const earlier = deferred<WorktreePresetsResponse>();
    const latest = deferred<WorktreePresetsResponse>();
    api.getWorktreePresets.mockResolvedValueOnce(initial).mockReturnValueOnce(earlier.promise).mockReturnValueOnce(latest.promise);
    const { container } = await mountWizard(api);
    await openSettings(api);
    await click(applyButton(container));
    await act(async () => earlier.resolve(initial));
    await act(async () => latest.resolve(makePresetsPayload({
      explicit: true, shared_dirs: ['manual'], copy_files: ['new.json'],
      candidates: { shared_dirs: ['.venv', 'later'], copy_files: ['.env.test'] },
    })));
    expect(api.updateWorktreePresets).toHaveBeenCalledWith({
      shared_dirs: ['manual', '.venv'], copy_files: ['new.json', '.env.test'],
    }, initial.workspace);
  });

  test.each([false, true])('settings can refresh, preserve edits and ignore old wizard results (refresh before click %s)', async refresh => {
    const api = presetClient();
    const slow = deferred<WorktreePresetsResponse>();
    const fresh = makePresetsPayload({ explicit: true, shared_dirs: ['a', 'b'], candidates: { shared_dirs: ['new'], copy_files: [] } });
    api.getWorktreePresets.mockReturnValueOnce(slow.promise).mockResolvedValue(fresh);
    const { container } = await mountWizard(api);
    const settings = await openSettings(api);
    expect(api.getWorktreePresets).toHaveBeenCalledTimes(2);
    const card = () => byAttr(container, 'data-guided-worktree-presets');
    expect(card()?.textContent).toContain('new');
    await act(async () => slow.resolve(makePresetsPayload()));
    expect(card()?.textContent).toContain('new');
    expect(api.updateWorktreePresets).not.toHaveBeenCalled();
    await editPaths(settings.container, 'b');
    api.getWorktreePresets.mockResolvedValue({ ...fresh, shared_dirs: ['a', 'b', 'c'] });
    if (refresh) await mountWizard(api);
    await click(byAttr(settings.container, 'data-worktree-apply-detected'));
    expect(api.updateWorktreePresets).toHaveBeenCalledWith({ shared_dirs: ['b', 'c', 'new'], copy_files: [] }, fresh.workspace);
  });

  test('a settings refresh during a pending wizard PUT cannot replace the saved result', async () => {
    const api = presetClient();
    const saved = deferred<WorktreePresetsResponse>();
    api.updateWorktreePresets.mockReturnValueOnce(saved.promise);
    const { container } = await mountWizard(api);
    await click(applyButton(container));
    expect(api.updateWorktreePresets).toHaveBeenCalledOnce();
    const settings = await openSettings(api);
    await act(async () => saved.resolve(savedPresets(makePresetsPayload().candidates)));
    expect(applyButton(container)).toBeUndefined();
    expect(propsOf(byAttr(settings.container, 'data-worktree-shared-dirs')!).value).toBe('.venv\nweb/node_modules');
  });

  test.each(['older read first', 'newer read first', 'newer read fails'])('closing settings keeps valid reads available: %s', async order => {
    const api = presetClient();
    const older = deferred<WorktreePresetsResponse>();
    const newer = deferred<WorktreePresetsResponse>();
    api.getWorktreePresets.mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise);
    const { container } = await mountWizard(api);
    (await openSettings(api)).unmount();
    const card = () => byAttr(container, 'data-guided-worktree-presets')?.textContent;
    const finishOlder = () => act(async () => older.resolve(makePresetsPayload({ candidates: { shared_dirs: ['older'], copy_files: [] } })));
    if (order === 'older read first') {
      await finishOlder();
      expect(card()).toContain('older');
    }
    await act(async () => (order === 'newer read fails' ? newer.reject(new Error('offline')) : newer.resolve(makePresetsPayload())));
    if (order !== 'older read first') await finishOlder();
    expect(card()).toContain(order === 'newer read fails' ? 'older' : 'web/node_modules');
    expect(card()).toContain(MESSAGES.en.projectDefaults.worktreePresets.editableVenvWarning('.venv'));
  });

  test('a failed wizard read does not discard the earlier settings read', async () => {
    const api = presetClient();
    const first = deferred<WorktreePresetsResponse>();
    api.getWorktreePresets.mockReturnValueOnce(first.promise).mockRejectedValueOnce(new Error('offline'));
    const { container } = await openSettings(api);
    await mountWizard(api);
    await act(async () => first.resolve(makePresetsPayload()));
    expect(byAttr(container, 'data-worktree-apply-detected')).toBeDefined();
  });

  test.each([
    ['saved', '.venv\nweb/node_modules'], ['rejected', 'read-during-save'], ['switched', 'current'],
  ])('a save outlives the settings page that sent it: %s', async (outcome, expected) => {
    const api = presetClient();
    const put = deferred<WorktreePresetsResponse>();
    api.updateWorktreePresets.mockReturnValueOnce(put.promise);
    const { container } = await mountWizard(api);
    const settings = await openSettings(api);
    await click(byAttr(settings.container, 'data-worktree-apply-detected'));
    expect(api.updateWorktreePresets).toHaveBeenCalledOnce();
    settings.unmount();
    const switched = outcome === 'switched';
    // A -> B -> A keeps the client and path but moves to a new generation.
    if (switched) clearProjectCache(api);
    api.getWorktreePresets.mockResolvedValue(makePresetsPayload({
      workspace: { path: '/project', generation: switched ? 4 : 2 }, shared_dirs: [switched ? 'current' : 'read-during-save'],
    }));
    const reopened = await openSettings(api);
    const directories = () => propsOf(byAttr(reopened.container, 'data-worktree-shared-dirs')!).value;
    expect(directories()).toBe(switched ? 'current' : '');
    await act(async () => (outcome === 'rejected' ? put.reject(new Error('offline')) : put.resolve(savedPresets(makePresetsPayload().candidates))));
    expect(directories()).toBe(expected);
    if (outcome === 'saved') expect(applyButton(container)).toBeUndefined();
  });

  test('shows detected workspace presets and applies them in one click without changing primary button flow', async () => {
    const api = presetClient();
    const { container } = await mountWizard(api);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

    const card = byAttr(container, 'data-guided-worktree-presets');
    assert(card, 'Missing guided worktree presets card');
    expect(card.textContent).toContain('.venv');
    expect(card.textContent).toContain('.env.test');
    expect(card.textContent).toContain(MESSAGES.en.projectDefaults.worktreePresets.copyFilesSecurityNote);

    const applyBtn = applyButton(card);
    assert(applyBtn, 'Missing guided apply worktree presets button');
    expect(applyBtn.hasAttribute('data-primary')).toBe(false);

    await click(applyBtn);
    expect(api.updateWorktreePresets).toHaveBeenCalledWith(
      { shared_dirs: ['.venv', 'web/node_modules'], copy_files: ['.env.test'] },
      { path: '/project', generation: 2 },
    );
    expect(container.textContent).toContain(MESSAGES.en.projectDefaults.worktreePresets.applySuccess);
  });
});
