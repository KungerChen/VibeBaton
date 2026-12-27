import { act, createElement, useState } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type WorktreePresetsResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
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

async function mountSettings({
  locale = 'en',
  initial = makePresetsPayload(),
}: {
  locale?: Locale;
  initial?: WorktreePresetsResponse;
} = {}) {
  let current = structuredClone(initial);
  const writes: unknown[] = [];
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    if (url !== '/api/workspace/worktree-presets') return Response.json({ error: 'not stubbed' }, { status: 404 });
    if (init?.method === 'PUT') {
      const body = JSON.parse(String(init.body)) as {
        shared_dirs: string[];
        copy_files: string[];
        expected_workspace?: { path: string; generation: number };
      };
      writes.push(body);
      current = makePresetsPayload({
        ...current,
        explicit: true,
        shared_dirs: [...body.shared_dirs],
        copy_files: [...body.copy_files],
        effective_shared_dirs: [...body.shared_dirs],
      });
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
  const find = (predicate: (el: TestElement) => boolean, label: string) => {
    const [element] = collectElements(container, predicate);
    assert(element, `Missing ${label}`);
    return element;
  };
  const panel = find((el) => el.getAttribute('data-worktree-presets') === 'true', 'worktree presets panel');
  return { container, panel, onToast, writes, find };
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
      const { panel } = await mountSettings({ locale });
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
    const { panel, find, writes, onToast } = await mountSettings();
    const applyBtn = find((el) => el.getAttribute('data-worktree-apply-detected') === 'true', 'apply detected');
    await act(async () => { applyBtn.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(writes).toEqual([
      {
        shared_dirs: ['.venv', 'web/node_modules'],
        copy_files: ['.env.test'],
        expected_workspace: { path: '/project', generation: 2 },
      },
    ]);
    expect(onToast).toHaveBeenCalledWith(MESSAGES.en.projectDefaults.worktreePresets.applySuccess, 'ok');
    expect(collectElements(panel, (el) => el.getAttribute('data-worktree-apply-detected') === 'true')).toHaveLength(0);

    const sharedBox = find((el) => el.getAttribute('data-worktree-shared-dirs') === 'true', 'shared dirs textarea');
    const copyBox = find((el) => el.getAttribute('data-worktree-copy-files') === 'true', 'copy files textarea');
    await act(async () => {
      (propsOf(sharedBox).onChange as (e: unknown) => void)({ currentTarget: { value: 'node_modules\n.venv' } });
      (propsOf(copyBox).onChange as (e: unknown) => void)({ currentTarget: { value: '.env.test, config/local.test.json' } });
    });
    const saveBtn = find((el) => el.hasAttribute('data-settings-save') || el.hasAttribute('data-worktree-save'), 'save button');
    await act(async () => { saveBtn.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(writes[1]).toEqual({
      shared_dirs: ['node_modules', '.venv'],
      copy_files: ['.env.test', 'config/local.test.json'],
      expected_workspace: { path: '/project', generation: 2 },
    });
    expect(onToast).toHaveBeenLastCalledWith(MESSAGES.en.projectDefaults.worktreePresets.saved, 'ok');
  });

  test('switching client resets seeded drafts to Workspace B and ignores stale in-flight save from Workspace A', async () => {
    let resolveSaveA!: (res: WorktreePresetsResponse) => void;
    const payloadA = makePresetsPayload({
      workspace: { path: '/ws-a', generation: 1 },
      explicit: true,
      shared_dirs: ['.venv-a'],
      copy_files: ['.env.a'],
      effective_shared_dirs: ['.venv-a'],
    });
    const payloadB = makePresetsPayload({
      workspace: { path: '/ws-b', generation: 2 },
      explicit: true,
      shared_dirs: ['.venv-b'],
      copy_files: ['.env.b'],
      effective_shared_dirs: ['.venv-b'],
    });
    const clientA: WorktreePresetsSettingsProps['client'] = {
      getWorktreePresets: vi.fn(async () => payloadA),
      updateWorktreePresets: vi.fn(() => new Promise<WorktreePresetsResponse>((resolve) => { resolveSaveA = resolve; })),
    };
    const clientB: WorktreePresetsSettingsProps['client'] = {
      getWorktreePresets: vi.fn(async () => payloadB),
      updateWorktreePresets: vi.fn(async () => payloadB),
    };
    let setClient!: (next: WorktreePresetsSettingsProps['client']) => void;
    const onToast = vi.fn();
    function Harness() {
      const [client, updateClient] = useState<WorktreePresetsSettingsProps['client']>(clientA);
      setClient = updateClient;
      return createElement(WorktreePresetsSettings, { locale: 'en', client, onToast });
    }
    const { container } = await mount(createElement(I18nProvider, null, createElement(Harness)), { locale: 'en' });
    await act(async () => { await Promise.resolve(); });

    const sharedBox = () => collectElements(container, (el) => el.getAttribute('data-worktree-shared-dirs') === 'true')[0];
    const copyBox = () => collectElements(container, (el) => el.getAttribute('data-worktree-copy-files') === 'true')[0];
    expect(propsOf(sharedBox()).value).toBe('.venv-a');
    expect(propsOf(copyBox()).value).toBe('.env.a');

    // Edit Workspace A drafts and start an in-flight save.
    await act(async () => {
      (propsOf(sharedBox()).onChange as (e: unknown) => void)({ currentTarget: { value: '.venv-a-dirty' } });
      (propsOf(copyBox()).onChange as (e: unknown) => void)({ currentTarget: { value: '.env.a-dirty' } });
    });
    const saveBtn = collectElements(container, (el) => el.hasAttribute('data-worktree-save'))[0];
    assert(saveBtn, 'Missing standalone save button');
    await act(async () => { saveBtn.dispatchEvent(new Event('click', { bubbles: true })); });

    // Switch to Workspace B before Workspace A's save resolves.
    clearProjectCache(clientA);
    await act(async () => { setClient(clientB); });
    await act(async () => { await Promise.resolve(); });

    expect(propsOf(sharedBox()).value).toBe('.venv-b');
    expect(propsOf(copyBox()).value).toBe('.env.b');

    // Resolving Workspace A's stale save must not overwrite Workspace B.
    await act(async () => {
      resolveSaveA({ ...payloadA, shared_dirs: ['.venv-a-dirty'], copy_files: ['.env.a-dirty'] });
      await Promise.resolve();
    });
    expect(propsOf(sharedBox()).value).toBe('.venv-b');
    expect(propsOf(copyBox()).value).toBe('.env.b');
  });
});

describe('GuidedSetupStep worktree preset readiness card', () => {
  test('shows detected workspace presets and applies them in one click without changing primary button flow', async () => {
    const updateWorktreePresets = vi.fn(async (input) => makePresetsPayload({
      explicit: true,
      shared_dirs: input.shared_dirs,
      copy_files: input.copy_files,
      effective_shared_dirs: input.shared_dirs,
    }));
    const api: GuidedSetupApi = {
      getWorkspaceInfo: vi.fn(async () => ({
        path: '/project',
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
      getWorktreePresets: vi.fn(async () => makePresetsPayload()),
      updateWorktreePresets,
    };

    const { container } = await mount(
      createElement(GuidedSetupStep, { locale: 'en', api, onReady: vi.fn() }),
      { locale: 'en' },
    );
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

    const [card] = collectElements(container, (el) => el.getAttribute('data-guided-worktree-presets') === 'true');
    assert(card, 'Missing guided worktree presets card');
    expect(card.textContent).toContain('.venv');
    expect(card.textContent).toContain('.env.test');
    expect(card.textContent).toContain(MESSAGES.en.projectDefaults.worktreePresets.copyFilesSecurityNote);

    const [applyBtn] = collectElements(
      card,
      (el) => el.getAttribute('data-guided-apply-worktree-presets') === 'true',
    );
    assert(applyBtn, 'Missing guided apply worktree presets button');
    expect(applyBtn.hasAttribute('data-primary')).toBe(false);

    await act(async () => { applyBtn.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(updateWorktreePresets).toHaveBeenCalledWith(
      { shared_dirs: ['.venv', 'web/node_modules'], copy_files: ['.env.test'] },
      { path: '/project', generation: 2 },
    );
    expect(container.textContent).toContain(MESSAGES.en.projectDefaults.worktreePresets.applySuccess);
  });
});
