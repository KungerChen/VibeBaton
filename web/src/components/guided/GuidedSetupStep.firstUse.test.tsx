import { act } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  type CliDriver, type CliRegistryScanResponse, type LineupProfilesResponse, type RecommendedLineup,
} from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import {
  BUILTIN_MODEL_CATALOG, effortDisplayName, GuidedSetupStep, type GuidedSetupApi, type GuidedSetupStepProps,
} from './GuidedSetupStep';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
const setupCss = readFileSync(new URL('./GuidedSetupStep.css', import.meta.url), 'utf8');

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

const repo = { path: '/repo', branch: 'main', is_git_repo: true, has_commits: true, has_rfc: false };

const claudeDriver: CliDriver = {
  id: 'claude', name: 'Claude Code', tier: 'official', binary: 'claude', summary_en: '', summary_zh: '', prereq: [],
  install_cmd: [], login_cmd: [], official_url: '', command_template: [], version_cmd: [],
  provider_ids: ['claude_sub'], env_keys: [],
};

const sixRoles: Record<string, string> = {
  brainstorm_and_final_gate: 'claude_sub', tactical_planner: 'claude_sub', milestone_reviewer: 'claude_sub',
  critical_executor: 'claude_sub', micro_orchestrator: 'claude_sub', bulk_worker: 'claude_sub',
};

function scanResponse(options: { customized?: boolean } = {}): CliRegistryScanResponse {
  return {
    scan: {
      drivers: [{
        id: 'claude', status: 'ready', binary_path: null, version: null, prereq_missing: [],
        reason_en: '', reason_zh: '',
      }], http_api_keys_present: [], scanned_at: 1,
    }, lineup: {
      ready: true, roles: { ...sixRoles }, ...(options.customized ? { customized: true } : {}), source: 'cli',
      notes_en: 'Ready', notes_zh: '就绪',
    },
  };
}

function setupApi() {
  return {
    getWorkspaceInfo: vi.fn(async () => repo), selectWorkspace: vi.fn(async (path: string) => ({ ...repo, path })),
    initGitWorkspace: vi.fn(async () => ({ ...repo, created: true })),
    getCliRegistry: vi.fn(async () => ({ schema_version: 1, drivers: [claudeDriver], tags: [] })),
    scanCliRegistry: vi.fn(async () => scanResponse()), installCli: vi.fn(async () => ({
      id: 'claude', ok: true, command: claudeDriver.install_cmd, returncode: 0, output: '',
    })), loginCli: vi.fn(async () => ({
      id: 'claude', launched: true, command: ['claude'], message_en: 'Sign in', message_zh: '登录',
    })),
  };
}

type SetupApi = ReturnType<typeof setupApi>;
type MountProps = Omit<Partial<GuidedSetupStepProps>, 'api' | 'locale'>;

afterEach(() => { unmountAll(); vi.unstubAllGlobals(); });

async function mountSetup(
  api: SetupApi = setupApi(),
  options: { locale?: Locale; props?: MountProps } = {},
) {
  const { locale = 'en', props = {} } = options;
  const onReady = props.onReady ?? vi.fn();
  const elementFor = (override: Partial<GuidedSetupStepProps> = {}) => (
    <GuidedSetupStep locale={locale} api={api} {...props} {...override} onReady={onReady} />
  );
  const { container, render } = await mount(elementFor(), {
    setup: ({ win }) => {
      Object.assign(win, {
        matchMedia: () => ({ matches: true }), addEventListener() {}, removeEventListener() {},
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
      });
    },
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const button = (label: string): TestElement | undefined =>
    collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
  async function click(node: TestElement | undefined) {
    if (!node) throw new Error('Missing button');
    expect(propsOf(node).disabled).not.toBe(true);
    await act(async () => {
      (propsOf(node).onClick as (event: object) => void)({ currentTarget: node });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
  return {
    container, api, onReady, button, click, async clickLabel(label: string) { await click(button(label)); },
    async rerender(override: Partial<GuidedSetupStepProps>) {
      await render(elementFor(override));
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    },
  };
}

describe('GuidedSetupStep first-use recommended lineup', () => {
  test.each(['en', 'zh'] as const)(
    'shows the recommended lineup with tool, model and effort per role and blocks autoContinue (%s)',
    async (locale) => {
      const api = setupApi();
      const onReady = vi.fn();
      const screen = await mountSetup(api, { locale, props: { firstUse: 'first', autoContinue: true, onReady }, });
      const copy = MESSAGES[locale].guided.m3.lineup;
      expect(onReady).not.toHaveBeenCalled();
      expect(screen.container.textContent).toContain(copy.firstUse.title);
      expect(screen.button(copy.firstUse.accept)).toBeDefined();
      expect(screen.button(copy.firstUse.manual)).toBeDefined();
      expect(screen.button(MESSAGES[locale].guided.setup.useLineup)).toBeUndefined();

      const roleWrap = collectElements(screen.container, (el) => el.className === 'guided-setup__role-grid-wrap')[0];
      const roleTable = collectElements(
        screen.container, (el) => el.tagName === 'TABLE' && el.className === 'guided-setup__role-grid',
      )[0];
      expect(roleWrap).toBeDefined();
      expect(roleTable).toBeDefined();
      expect(roleWrap!.contains(roleTable!)).toBe(true);
      expect(collectElements(roleTable!, (el) => el.tagName === 'TH' && el.attributes.scope === 'col').map((el) => el.textContent))
        .toEqual([
          MESSAGES[locale].guided.m3.lineup.role,
          MESSAGES[locale].guided.m3.lineup.provider,
          MESSAGES[locale].guided.m3.lineup.model,
          MESSAGES[locale].guided.m3.lineup.effort,
        ]);
      expect(collectElements(roleTable!, (el) => el.tagName === 'TR' && el.attributes['data-role'] !== undefined)).toHaveLength(6);

      const rows = collectElements(screen.container, (el) => el.tagName === 'TR');
      const planner = rows.find((row) => row.textContent.includes(translateRole('tactical_planner', locale)));
      expect(planner).toBeDefined();
      expect(planner!.textContent).toContain('Claude Code');
      expect(planner!.textContent).toContain('Claude Opus 5.5');
      expect(planner!.textContent).toContain(effortDisplayName('medium', 'Medium', locale));

      const critical = rows.find((row) => row.textContent.includes(translateRole('critical_executor', locale)));
      expect(critical).toBeDefined();
      expect(critical!.textContent).toContain('Claude Code');
      expect(critical!.textContent).toContain('Claude Sonnet 5.5');
      expect(critical!.textContent).toContain(effortDisplayName('high', 'High', locale));
    },
  );

  test('keeps a long model name inside the role table without pushing the primary actions out of the first-use card', async () => {
    const longModelLabel = 'Claude-Opus-5.5-With-An-Extremely-Long-Unbroken-Model-Identifier';
    const api = {
      ...setupApi(), getModelCatalog: vi.fn(async () => ({
        ...BUILTIN_MODEL_CATALOG,
        cache: { path: 'catalog.json', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24, last_error: null },
        models: BUILTIN_MODEL_CATALOG.models.map((entry) =>
          entry.id === 'claude-opus-5-5' ? { ...entry, label: longModelLabel } : entry),
      })),
    };
    const screen = await mountSetup(api, { props: { firstUse: 'first' } });
    const firstUse = collectElements(screen.container, (el) => el.className === 'guided-setup__first-use')[0]!;
    const wrap = collectElements(screen.container, (el) => el.className === 'guided-setup__role-grid-wrap')[0]!;
    const table = collectElements(
      screen.container, (el) => el.tagName === 'TABLE' && el.className === 'guided-setup__role-grid',
    )[0]!;
    const planner = collectElements(
      table, (el) => el.tagName === 'TR' && el.attributes['data-role'] === 'tactical_planner',
    )[0]!;
    const accept = screen.button(MESSAGES.en.guided.m3.lineup.firstUse.accept)!;
    expect(table.parentNode).toBe(wrap);
    expect(wrap.parentNode).toBe(firstUse);
    expect(wrap.contains(accept)).toBe(false);
    expect(firstUse.contains(accept)).toBe(true);
    expect(collectElements(planner, (el) => el.tagName === 'TD')[1]?.textContent).toBe(longModelLabel);
  });

  test('styles the role grid for narrow containers with fixed wrapping columns and grid spacing', () => {
    const block = (pattern: RegExp) => pattern.exec(setupCss)?.[1] ?? '';
    const firstUse = block(/\.guided-setup__first-use\s*\{([^}]*)\}/);
    const wrap = block(/\.guided-setup__role-grid-wrap\s*\{([^}]*)\}/);
    const grid = block(/\.guided-setup__role-grid\s*\{([^}]*)\}/);
    const cells = block(/\.guided-setup__role-grid th,\s*\.guided-setup__role-grid td\s*\{([^}]*)\}/);
    const headers = block(/\.guided-setup__role-grid thead th\s*\{([^}]*)\}/);
    const narrow = block(/@container \(max-width: 24rem\)\s*\{([\s\S]*?)\n\}/);
    expect(firstUse).toContain('min-width: 0');
    expect(firstUse).toContain('gap: 0.5rem');
    expect(firstUse).toContain('container-type: inline-size');
    expect(wrap).toContain('max-width: 100%');
    expect(wrap).toContain('overflow-x: auto');
    expect(grid).toContain('width: 100%');
    expect(grid).toContain('table-layout: fixed');
    expect(grid).toContain('border-collapse: collapse');
    expect(cells).toContain('padding: 0.5rem');
    expect(cells).toContain('overflow-wrap: anywhere');
    expect(headers).toContain('font-size: var(--fs-meta)');
    expect(headers).toContain('font-weight: var(--fw-strong)');
    expect(narrow).toContain('padding: 0.25rem');
    expect(setupCss).not.toMatch(/guided-setup__api-(?:list|row)/);
  });

  test('does not auto-continue before the first-use state is known', async () => {
    const api = setupApi();
    const onReady = vi.fn();
    const screen = await mountSetup(api, { props: { firstUse: 'loading', autoContinue: true, onReady }, });
    expect(onReady).not.toHaveBeenCalled();
    expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.title);

    await screen.rerender({ firstUse: 'configured' });
    expect(onReady).toHaveBeenCalledOnce();
    expect(onReady.mock.calls[0][0]).toMatchObject({ roles: sixRoles, customized: false });
  });

  test('accepting waits for the save, prevents duplicate submits and advances after success', async () => {
    const api = setupApi();
    const saved = deferred<void>();
    const onAcceptRecommendation = vi.fn((_lineup: RecommendedLineup) => saved.promise);
    const onConfigureManually = vi.fn();
    const onReady = vi.fn();
    const screen = await mountSetup(api, {
      props: { firstUse: 'first', autoContinue: true, onReady, onAcceptRecommendation, onConfigureManually },
    });
    const copy = MESSAGES.en.guided.m3.lineup.firstUse;
    await screen.click(screen.button(copy.accept));
    expect(onAcceptRecommendation).toHaveBeenCalledOnce();
    expect(onAcceptRecommendation.mock.calls[0][0]).toMatchObject({ roles: sixRoles, customized: false });
    expect(onReady).not.toHaveBeenCalled();

    const saving = screen.button(copy.saving);
    expect(saving).toBeDefined();
    expect(propsOf(saving!).disabled).toBe(true);
    await act(async () => { (propsOf(saving!).onClick as (event: object) => void)({}); });
    expect(onAcceptRecommendation).toHaveBeenCalledOnce();

    await act(async () => { saved.resolve(undefined); await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(onReady).toHaveBeenCalledOnce();
    expect(onAcceptRecommendation).toHaveBeenCalledOnce();
    expect(onConfigureManually).not.toHaveBeenCalled();
  });

  test('a failed save stays on the card with a retryable message', async () => {
    const api = setupApi();
    let attempts = 0;
    const onAcceptRecommendation = vi.fn(async (_lineup: RecommendedLineup) => {
      attempts += 1;
      if (attempts === 1) throw new Error('save failed');
    });
    const onReady = vi.fn();
    const screen = await mountSetup(api, { props: { firstUse: 'first', onReady, onAcceptRecommendation }, });
    const copy = MESSAGES.en.guided.m3.lineup.firstUse;
    await screen.click(screen.button(copy.accept));
    expect(onReady).not.toHaveBeenCalled();
    expect(screen.container.textContent).toContain(copy.failed);

    const retry = screen.button(copy.accept);
    expect(retry).toBeDefined();
    expect(propsOf(retry!).disabled).not.toBe(true);
    await screen.click(retry);
    expect(onAcceptRecommendation).toHaveBeenCalledTimes(2);
    expect(onReady).toHaveBeenCalledOnce();
    expect(screen.container.textContent).not.toContain(copy.failed);
  });

  test('without a callback it waits for saveLastUsedLineup before advancing', async () => {
    const api = setupApi();
    const saved = deferred<LineupProfilesResponse>();
    const saveLastUsedLineup = vi.fn(
      (_payload: Parameters<NonNullable<GuidedSetupApi['saveLastUsedLineup']>>[0]) => saved.promise,
    );
    Object.assign(api, { saveLastUsedLineup });
    const onReady = vi.fn();
    const screen = await mountSetup(api, { props: { firstUse: 'first', onReady }, });
    await screen.click(screen.button(MESSAGES.en.guided.m3.lineup.firstUse.accept));
    expect(saveLastUsedLineup).toHaveBeenCalledOnce();
    expect(saveLastUsedLineup.mock.calls[0][0]).toMatchObject({ roles: sixRoles, profile_id: null, profile_name: null, });
    expect(onReady).not.toHaveBeenCalled();

    await act(async () => {
      saved.resolve({ profiles: [], last_used: null });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(onReady).toHaveBeenCalledOnce();
  });

  test('configuring manually advances without saving last_used and requests the lineup editor', async () => {
    const api = setupApi();
    const saveLastUsedLineup = vi.fn();
    Object.assign(api, { saveLastUsedLineup });
    const events: string[] = [];
    const onAcceptRecommendation = vi.fn(async () => {});
    const onConfigureManually = vi.fn((_lineup: RecommendedLineup) => { events.push('editor'); });
    const onReady = vi.fn(() => { events.push('ready'); });
    const screen = await mountSetup(api, {
      props: { firstUse: 'first', autoContinue: true, onReady, onAcceptRecommendation, onConfigureManually },
    });
    await screen.click(screen.button(MESSAGES.en.guided.m3.lineup.firstUse.manual));
    expect(onConfigureManually).toHaveBeenCalledOnce();
    expect(onConfigureManually.mock.calls[0][0]).toMatchObject({ roles: sixRoles, customized: false });
    expect(onReady).toHaveBeenCalledOnce();
    expect(events).toEqual(['editor', 'ready']);
    expect(onAcceptRecommendation).not.toHaveBeenCalled();
    expect(saveLastUsedLineup).not.toHaveBeenCalled();
  });

  test.each(['configured', 'failed', 'accepted'] as const)(
    'keeps the existing flow for first-use state %s',
    async (firstUse) => {
      const api = setupApi();
      const onReady = vi.fn();
      const screen = await mountSetup(api, { props: { firstUse, autoContinue: true, onReady }, });
      expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.title);
      expect(screen.button(MESSAGES.en.guided.setup.useLineup)).toBeDefined();
      expect(collectElements(
        screen.container,
        (el) => el.tagName === 'TABLE' || el.className === 'guided-setup__role-grid-wrap'
          || el.className === 'guided-setup__role-grid',
      )).toEqual([]);
      expect(onReady).toHaveBeenCalledOnce();
    },
  );

  test.each<{ name: string; last: Record<string, string>; customized: boolean }>([
    { name: 'alone', last: {}, customized: false },
    { name: 'next to a role Settings left alone', last: { bulk_worker: 'claude_sub:claude-opus-5-5@low' }, customized: true },
  ])('a role changed in Settings comes before the team used last time ($name)', async ({ last, customized }) => {
    const api = setupApi();
    const scan = scanResponse();
    scan.lineup.model_overrides = { critical_executor: 'claude_sub:claude-opus-5-5@xhigh' };
    api.scanCliRegistry.mockResolvedValue(scan);
    const onReady = vi.fn();
    await mountSetup(api, { props: {
      firstUse: 'configured', autoContinue: true, onReady,
      initialModelOverrides: { critical_executor: 'claude_sub:claude-haiku-5-5', ...last },
    } });
    expect(onReady).toHaveBeenCalledOnce();
    expect(onReady.mock.calls[0][0]).toMatchObject({
      customized, model_overrides: { critical_executor: 'claude_sub:claude-opus-5-5@xhigh', ...last },
    });
  });

  test('keeps the existing flow when the lineup is already customized', async () => {
    const api = setupApi();
    const onReady = vi.fn();
    const screen = await mountSetup(api, {
      props: {
        firstUse: 'first', autoContinue: true, onReady,
        initialModelOverrides: { bulk_worker: 'claude_sub:claude-opus-5-5@medium' },
      },
    });
    expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.title);
    expect(screen.button(MESSAGES.en.guided.setup.useLineup)).toBeDefined();
    expect(onReady).toHaveBeenCalledOnce();
    expect(onReady.mock.calls[0][0].customized).toBe(true);
  });

  test('does not show the recommended card when the scan lineup is marked customized', async () => {
    const api = setupApi();
    api.scanCliRegistry.mockResolvedValue(scanResponse({ customized: true }));
    const onReady = vi.fn();
    const screen = await mountSetup(api, { props: { firstUse: 'first', onReady }, });
    expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.title);
    expect(screen.button(MESSAGES.en.guided.setup.useLineup)).toBeDefined();
  });
});
