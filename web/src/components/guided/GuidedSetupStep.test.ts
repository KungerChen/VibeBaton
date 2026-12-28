import { act, createElement, StrictMode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, BatonApiClient } from '../../api/client';
import type { CliDriver, CliInstallResult, CliLoginResult, CliRegistryScanResponse, CliScanEntry, GuidedSession, GuidedSessionPatch, ModelCatalogEntry, RecommendedLineup, WorkspaceInfo, WorktreePresetsResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { dispatchWorkspaceChanged, dispatchWorkspaceReadinessChanged } from '../../lib/workspaceEvents';
import { deferred, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { CredentialStatus } from '../../types/graph';
import * as Setup from './GuidedSetupStep';

const { getEventListeners } = await vi.importActual<{ getEventListeners(target: EventTarget, type: string): unknown[] }>('node:events');

const dsh: CliDriver = {
  id: 'dsh', name: 'DeepSeek Harness', tier: 'official', binary: 'dsh',
  summary_en: 'DeepSeek Harness runs headless sessions through a DeepSeek-hosted OpenCode Go profile.', summary_zh: 'DeepSeek Harness zh',
  prereq: ['node'], install_cmd: ['npm', 'install', '-g', '@deepseek-ai/dsh'], login_cmd: ['dsh'],
  official_url: 'https://www.npmjs.com/package/@deepseek-ai/dsh',
  command_template: ['dsh', '--patch', 'dsh-headless-opencode-go.patch.yml'], version_cmd: ['dsh', '--version'],
  provider_ids: ['dsh_opencode'], env_keys: ['OPENCODE_API_KEY'], auth_check_cmd: null,
};
const gemini: CliDriver = { ...dsh, id: 'gemini', name: 'Gemini CLI', binary: 'gemini', provider_ids: ['gemini_http'], env_keys: ['GEMINI_API_KEY'] };

function entry(status: CliScanEntry['status'], id = 'dsh', reason = 'Reason.'): CliScanEntry {
  return { id, status, binary_path: null, version: null, prereq_missing: [], reason_en: reason, reason_zh: reason };
}

const lineup = (ready: boolean): RecommendedLineup => ({
  ready, roles: ready ? { planner: 'dsh_opencode', coder: 'claude_sub' } : {}, source: 'cli',
  notes_en: 'Install Claude Code to continue.', notes_zh: '安装 Claude Code 以继续。',
});

/** A ready team with the given roles. */
const teamOf = (roles: Record<string, string>): RecommendedLineup => ({
  ready: true, roles, source: 'cli', notes_en: 'Ready.', notes_zh: '就绪。',
});
const byRole = (brainstorm_and_final_gate: string, tactical_planner: string, critical_executor: string) =>
  ({ brainstorm_and_final_gate, tactical_planner, critical_executor });
const everyRole = (roles: object, provider: string) => Object.fromEntries(Object.keys(roles).map((role) => [role, provider]));
const readyEntries = (...ids: string[]) => Object.fromEntries(ids.map((id) => [id, entry('ready', id)]));

const installResult = (overrides: Partial<CliInstallResult> = {}): CliInstallResult => ({
  id: 'dsh', ok: true, command: dsh.install_cmd, returncode: 0, output: '', ...overrides,
});
const loginResult = (overrides: Partial<CliLoginResult> = {}): CliLoginResult => ({
  id: 'dsh', launched: true, command: ['dsh'], message_en: 'Sign in', message_zh: '登录', ...overrides,
});

function renderRow(overrides: Partial<Setup.GuidedDriverRowProps>): string {
  return renderToStaticMarkup(createElement(Setup.GuidedDriverRow, {
    locale: 'en', driver: dsh, entry: entry('missing'), consent: false, busy: false, login: null,
    onConsentChange: () => {}, onInstall: () => {}, onLogin: () => {}, ...overrides,
  }));
}

test('driverDisplayName: shows DeepSeek Harness for dsh and the registry name otherwise', () => {
  expect(Setup.driverDisplayName({ id: 'dsh', name: 'DeepSeek Harness' })).toBe('DeepSeek Harness');
  expect(Setup.driverDisplayName({ id: 'dsh', name: 'dsh_opencode' })).toBe('DeepSeek Harness');
  expect(Setup.driverDisplayName({ id: 'claude', name: 'Claude Code' })).toBe('Claude Code');
  expect(Setup.driverDisplayName({ id: 'qwen', name: '  ' })).toBe('qwen');
});

describe('lineupSummary', () => {
  test('lists roles with display provider names and never leaks dsh_opencode', () => {
    const en = Setup.lineupSummary(lineup(true), 'en');
    expect(en).toContain('DeepSeek Harness · OpenCode Go');
    expect(en).toContain('Claude Code');
    expect(en).not.toContain('claude_sub');
    expect(en).not.toContain('dsh_opencode');
    expect(Setup.lineupSummary(lineup(true), 'zh')).toContain('，');
  });

  test('falls back to the localized next step when no roles are assigned', () => {
    expect(Setup.lineupSummary(lineup(false), 'en')).toBe('Install Claude Code to continue.');
    expect(Setup.lineupSummary(lineup(false), 'zh')).toBe('安装 Claude Code 以继续。');
  });
});

test.each([
  [entry('missing'), false], [entry('ready'), true], [entry('prereq_missing'), true], [undefined, true],
] as const)('install stays blocked for %o with consent %s', async (driver, consent) => {
  const api = { installCli: vi.fn() };
  expect(Setup.canInstall(driver, consent)).toBe(false);
  expect(await Setup.installWithConsent(api, driver, consent)).toBe(false);
  expect(api.installCli).not.toHaveBeenCalled();
});

test('only a missing tool with consent sends the exact install request and surfaces failure', async () => {
  const api = { installCli: vi.fn().mockResolvedValueOnce(installResult())
    .mockResolvedValueOnce(installResult({ ok: false, returncode: 1, output: 'EACCES permission denied' })) };
  const driver = entry('missing');
  expect(Setup.canInstall(driver, true)).toBe(true);
  expect(await Setup.installWithConsent(api, driver, true)).toBe(true);
  expect(api.installCli).toHaveBeenCalledExactlyOnceWith({ cliId: 'dsh', confirmed: true });
  await expect(Setup.installWithConsent(api, driver, true)).rejects.toThrow('EACCES permission denied');
});

const repo: WorkspaceInfo = { path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false };
const identity = { path: repo.path, generation: 1 };
const boundRepo = { ...repo, ...identity };
const noHistory = { ...repo, is_git_repo: false, branch: null, has_commits: false };

test.each([
  { shown: undefined, expected: undefined },
  { shown: { ...noHistory, generation: 4 }, expected: { path: '/repo', generation: 4 } },
])('initGitAndRefresh initializes Git then reloads the workspace with binding $expected', async ({ shown, expected }) => {
  const after = shown ?? { ...repo };
  const order: string[] = [];
  const api = {
    initGitWorkspace: vi.fn(async () => { order.push('init'); return { ...after, created: true }; }),
    getWorkspaceInfo: vi.fn(async () => { order.push('info'); return after; }),
  };
  const refreshed = shown ? Setup.initGitAndRefresh(api, shown) : Setup.initGitAndRefresh(api);
  await expect(refreshed).resolves.toEqual(after);
  expect(order).toEqual(['init', 'info']);
  expect(api.initGitWorkspace).toHaveBeenCalledWith(expected);
});

test.each([
  { workspace: { ...repo, has_commits: false }, state: 'no-commits', allowed: false },
  { workspace: { ...noHistory }, state: 'missing', allowed: false },
  { workspace: repo, state: 'ready', allowed: true },
  { workspace: null, state: 'unknown', allowed: true },
])('workspace history gate detects $state and sets build permission to $allowed', ({ workspace, state, allowed }) => {
  expect(Setup.workspaceHistoryState(workspace)).toBe(state);
  expect(Setup.historyAllowsBuild(workspace)).toBe(allowed);
});

test.each([lineup(true), lineup(false), null])('confirmLineup only hands off a ready team: %o', team => {
  const onReady = vi.fn();
  expect(Setup.confirmLineup(team, onReady)).toBe(!!team?.ready);
  expect(onReady.mock.calls).toEqual(team?.ready ? [[team]] : []);
});

describe('GuidedDriverRow', () => {
  test('never renders opencode for the dsh driver in any status', () => {
    const leaky = 'Uses the dsh_opencode provider via OpenCode Go.';
    const login = loginResult({ message_en: leaky, message_zh: leaky });
    for (const status of ['ready', 'installed_unauthenticated', 'missing', 'prereq_missing'] as const) {
      const html = renderRow({ entry: entry(status, 'dsh', leaky), login });
      expect(html).toContain('DeepSeek Harness');
      expect(html).not.toMatch(/opencode/i);
    }
  });

  test('offers installation without a checkbox and shows the exact command in its confirmation', () => {
    const closed = renderRow({ consent: false });
    expect(closed).toMatch(/<button[^>]*>Install<\/button>/);
    expect(closed).not.toContain('type="checkbox"');
    expect(closed).not.toContain('role="dialog"');
    const open = renderRow({ installOpen: true });
    expect(open).toContain('role="dialog"');
    expect(open).toContain('npm install -g @deepseek-ai/dsh');
  });

  const login = loginResult({ message_en: 'Started `dsh`. Finish signing in to DSH in the new window, then rescan.' });
  const signedIn = (official_url = dsh.official_url) =>
    renderRow({ driver: { ...dsh, official_url }, entry: entry('installed_unauthenticated'), login });

  test('after login shows the official URL and the terminal-window note', () => {
    const html = signedIn();
    expect(html).toContain('Sign in');
    expect(html).toContain('https://www.npmjs.com/package/@deepseek-ai/dsh');
    expect(html).toContain('in the new window');
  });

  test('renders driver.official_url as an anchor only for http/https protocols and renders unsafe schemes as plain text', () => {
    for (const unsafeUrl of ['javascript:alert(1)', 'data:text/html,<script>alert(1)</script>', 'vbscript:msgbox(1)', '//evil.example/login']) {
      const unsafeHtml = signedIn(unsafeUrl);
      expect(unsafeHtml).not.toContain('<a ');
      expect(unsafeHtml).not.toContain('href=');
      expect(unsafeHtml).toContain('<span');
    }

    expect(signedIn('http://localhost:8080/docs')).toContain('href="http://localhost:8080/docs"');
  });

  test('renders installing progress bar and localized feedback when activeAction matches', () => {
    const html = renderRow({ consent: true, busy: true, activeAction: 'install:dsh', feedback: null });
    expect(html).toContain('Installing...');
    expect(html).toContain('guided-setup__progress-bar');

    const doneHtml = renderRow({ consent: false, busy: false, feedback: 'Installed and rescanned.' });
    expect(doneHtml).toContain('Installed and rescanned.');
  });

  test('renders version badge and binary path for ready drivers without leaking opencode for dsh', () => {
    const readyEntry: CliScanEntry = {
      ...entry('ready', 'dsh', 'DSH is ready.'),
      version: '0.4.2',
      binary_path: 'C:\\tools\\dsh.cmd',
    };
    const html = renderRow({ entry: readyEntry });
    expect(html).toContain('0.4.2');
    expect(html).toContain('C:\\tools\\dsh.cmd');
    expect(html).not.toMatch(/opencode/i);
  });

  test('a missing prerequisite offers its download page in the interface language and an install only when possible', () => {
    const python = { id: 'python', name: 'Python', url_en: 'https://www.python.org/downloads/', url_zh: 'https://www.python.org/downloads/' };
    const prereqs = [
      { prereq: NODE_PREREQ, installCmd: ['winget', 'install', 'node'], canInstall: true, installedNotFound: false },
      { prereq: python, installCmd: null, canInstall: false, installedNotFound: false },
    ];
    const blocked = { ...entry('prereq_missing'), prereq_missing: ['node', 'python'] };
    const en = renderRow({ entry: blocked, prereqs });
    expect(en).toContain('Reason.');
    expect(en).toContain('<a href="https://nodejs.org/en/download" target="_blank" rel="noreferrer">Download Node.js</a>');
    expect(en).toContain('<a href="https://www.python.org/downloads/" target="_blank" rel="noreferrer">Download Python</a>');
    expect(en).toMatch(/<button[^>]*>Install Node\.js<\/button>/);
    expect(en).not.toContain('Install Python');
    expect(en).not.toContain('role="dialog"');

    const zh = renderRow({ locale: 'zh', entry: blocked, prereqs });
    expect(zh).toContain('<a href="https://nodejs.org/zh-cn/download" target="_blank" rel="noreferrer">下载 Node.js</a>');
    expect(zh).toMatch(/<button[^>]*>安装 Node\.js<\/button>/);
    expect(zh).not.toContain('nodejs.org/en/download');

    const open = renderRow({ entry: blocked, prereqs, prereqInstallOpen: 'node' });
    expect(open).toContain('role="dialog"');
    expect(open).toContain('>Install Node.js</h2>');
    expect(open).toContain(MESSAGES.en.guided.setup.prereqInstallNote);
    expect(open).toContain('<code>winget install node</code>');
    expect(open).not.toContain(MESSAGES.en.guided.m3.installConfirm.title);

    const notFound = renderRow({ entry: blocked, prereqs: [{ ...prereqs[0], installedNotFound: true }] });
    expect(notFound).toContain('Installed, restart Studio to use it');
    expect(notFound).toContain('Download Node.js');
  });

  test('prereqOffers lists only registered prerequisites, with the scan command for this host', () => {
    const node = { id: 'node', name: 'Node.js', url_en: 'https://a.example/en', url_zh: 'https://a.example/zh' };
    const blocked = { ...entry('prereq_missing'), prereq_missing: ['node', 'ruby'] };
    expect(Setup.prereqOffers(blocked, [node], [{ id: 'node', present: false, install_cmd: ['brew', 'install', 'node'], can_install: true }], []))
      .toEqual([{ prereq: node, installCmd: ['brew', 'install', 'node'], canInstall: true, installedNotFound: false }]);
    expect(Setup.prereqOffers(blocked, [node], [{ id: 'node', present: false, install_cmd: null, can_install: false }], ['node']))
      .toEqual([{ prereq: node, installCmd: null, canInstall: false, installedNotFound: true }]);
    // An older server without the fields, or a row that is not blocked, offers nothing beyond its reason text.
    expect(Setup.prereqOffers(blocked, [], [], [])).toEqual([]);
    expect(Setup.prereqOffers(entry('missing'), [node], [], [])).toEqual([]);
    const unlisted = renderRow({ entry: { ...blocked, prereq_missing: ['ruby'] }, prereqs: Setup.prereqOffers({ ...blocked, prereq_missing: ['ruby'] }, [node], [], []) });
    expect(unlisted).toContain('Reason.');
    expect(unlisted).not.toContain('<a ');
    expect(unlisted).not.toContain('Download');
  });

  test('a ready tool that still needs a key shows Key missing and the key names joined by or', () => {
    const needsKey: CliScanEntry = { ...entry('ready'), keys_needed: ['OPENCODE_API_KEY', 'DEEPSEEK_API_KEY'] };
    const en = renderRow({ entry: needsKey });
    expect(en).toContain('data-status="keys_missing">Key missing</span>');
    expect(en).toContain('OPENCODE_API_KEY or DEEPSEEK_API_KEY');
    expect(en).not.toContain('>Ready<');
    const zh = renderRow({ locale: 'zh', entry: needsKey });
    expect(zh).toContain('缺少密钥');
    expect(zh).toContain('OPENCODE_API_KEY 或 DEEPSEEK_API_KEY');
    expect(zh).not.toContain(MESSAGES.zh.guided.setup.ready);
    // No keys needed, or an older scan without the field: unchanged.
    for (const ready of [{ ...entry('ready'), keys_needed: [] }, entry('ready')]) {
      const html = renderRow({ entry: ready });
      expect(html).toContain('data-status="ready">Ready</span>');
      expect(html).not.toContain('Key missing');
      expect(html).not.toContain('data-keys-needed');
    }
  });

  test('renders read-only host environment guidance when needsApiKey is provided on a ready driver', () => {
    const html = renderRow({
      driver: gemini,
      entry: entry('ready', 'gemini'),
      needsApiKey: 'GEMINI_API_KEY',
    });
    expect(html).toContain('GEMINI_API_KEY');
    expect(html).toContain('Settings &gt; Providers');
    expect(html).not.toContain('type="password"');
  });
});

describe('CLI filtering and team lineup customization helpers', () => {
  const claude: CliDriver = { ...dsh, id: 'claude', name: 'Claude Code', binary: 'claude', provider_ids: ['claude_sub'] };
  const codex: CliDriver = { ...dsh, id: 'codex', name: 'Codex CLI', binary: 'codex', provider_ids: ['codex_sub'] };
  const opencode: CliDriver = { ...dsh, id: 'opencode', name: 'OpenCode', binary: 'opencode', provider_ids: ['dsh_opencode'] };
  const filterEntries = (dsh: CliScanEntry, claude: CliScanEntry): Record<string, CliScanEntry> =>
    ({ dsh, claude, codex: entry('missing', 'codex') });

  test('filterDrivers filters all, ready, and needs_setup entries', () => {
    const drivers = [dsh, claude, codex];
    const entries = filterEntries(entry('ready', 'dsh'), entry('installed_unauthenticated', 'claude'));
    expect(Setup.filterDrivers(drivers, entries, 'all').map((d) => d.id)).toEqual(['dsh', 'claude', 'codex']);
    expect(Setup.filterDrivers(drivers, entries, 'ready').map((d) => d.id)).toEqual(['dsh']);
    expect(Setup.filterDrivers(drivers, entries, 'needs_setup').map((d) => d.id)).toEqual(['claude', 'codex']);
  });

  test('availableLineupProviders gathers ready configured CLI providers and filters unsafe bindings', () => {
    const base = lineup(true);
    const entries = readyEntries('dsh', 'claude', 'codex', 'gemini', 'opencode');
    expect(
      Setup.availableLineupProviders(base, [dsh, claude, codex, gemini, opencode], entries, ['dsh_opencode', 'claude_sub', 'codex_sub', 'gemini_http']),
    ).toEqual(['dsh_opencode', 'claude_sub', 'codex_sub']);

    expect(
      Setup.availableLineupProviders(base, [dsh, claude, codex, gemini], entries, ['dsh_opencode', 'claude_sub', 'gemini_http'], ['GEMINI_API_KEY']),
    ).toEqual(['dsh_opencode', 'claude_sub', 'gemini_http']);

    expect(Setup.driversNeedingApiKey([dsh, claude, gemini], entries, [])).toEqual([{ driver: gemini, envKey: 'GEMINI_API_KEY' }]);
    expect(Setup.driversNeedingApiKey([dsh, claude, gemini], entries, ['GEMINI_API_KEY'])).toEqual([]);
  });

  test('a tool that needs a key is filtered with the tools that need setup', () => {
    const entries = filterEntries(
      { ...entry('ready', 'dsh'), keys_needed: ['OPENCODE_API_KEY'] },
      { ...entry('ready', 'claude'), keys_needed: [] },
    );
    expect(Setup.filterDrivers([dsh, claude, codex], entries, 'ready').map((d) => d.id)).toEqual(['claude']);
    expect(Setup.filterDrivers([dsh, claude, codex], entries, 'needs_setup').map((d) => d.id)).toEqual(['dsh', 'codex']);
  });

  test('availableLineupProviders follows the server providers_ready list when the scan has it', () => {
    const dshBoth: CliDriver = { ...dsh, provider_ids: ['dsh_opencode', 'dsh_deepseek'], env_keys: ['OPENCODE_API_KEY', 'DEEPSEEK_API_KEY'] };
    const entries = readyEntries('dsh', 'claude', 'opencode');
    const configured = ['dsh_opencode', 'dsh_deepseek', 'claude_sub'];
    const onlyDeepseek = { ...lineup(true), roles: { planner: 'dsh_deepseek' }, providers_ready: ['dsh_deepseek'] };
    expect(Setup.availableLineupProviders(onlyDeepseek, [dshBoth, claude, opencode], entries, configured))
      .toEqual(['dsh_deepseek']);
    // providers_ready decides even for a tool name the old rule special-cased.
    const withOpencode = { ...lineup(true), roles: {}, providers_ready: ['dsh_opencode', 'claude_sub'] };
    expect(Setup.availableLineupProviders(withOpencode, [claude, opencode], entries, configured)).toEqual(['claude_sub', 'dsh_opencode']);
    // Without the field the existing rule applies unchanged.
    expect(Setup.availableLineupProviders({ ...lineup(true), roles: {} }, [dshBoth, claude, opencode], entries, configured))
      .toEqual(['dsh_opencode', 'dsh_deepseek', 'claude_sub']);
  });

  test('a retired flagship falls back only to provider-confirmed synced models or builtins', () => {
    const provider = 'openai_http';
    const base = teamOf({ brainstorm_and_final_gate: provider });
    const astra = Setup.BUILTIN_MODEL_CATALOG.models.find(entry => entry.id === 'gpt-6.2-astra')!;
    const successor = { ...astra, id: 'gpt-6.5-astra', status: 'synced' as const, rank: 0 };
    function pick(provider_listed: string[]) {
      const models = [...Setup.BUILTIN_MODEL_CATALOG.models.filter(entry => entry !== astra), { ...successor, provider_listed }];
      expect(Setup.modelsForProvider(models, provider)).toContainEqual(expect.objectContaining({ id: successor.id }));
      return Setup.buildTieredLineup(base, [provider], { ...Setup.BUILTIN_MODEL_CATALOG, models }).model_overrides?.brainstorm_and_final_gate;
    }
    expect(pick([])).toBe('openai_http:gpt-6.2-sol@medium');
    expect(pick(['codex_sub'])).toBe('openai_http:gpt-6.2-sol@medium');
    expect(pick([provider])).toBe('openai_http:gpt-6.5-astra@medium');
  });

  test('assignAllRoles, assignRoleProvider, assignRoleModelSpec, and isLineupCustomized update roles and overrides immutably', () => {
    const base = teamOf({ ...byRole('gemini_sub', 'claude_sub', 'codex_sub'), bulk_worker: 'dsh_opencode' });
    const tiered = Setup.buildTieredLineup(base, ['gemini_sub', 'claude_sub', 'codex_sub', 'dsh_opencode'], Setup.BUILTIN_MODEL_CATALOG);
    // Gemini CLI does not offer the Gemini 4 line, so L0 goes to Claude; with no Codex list the offline
    // catalog only vouches for low/medium/high, so Sol's max becomes high.
    expect(tiered.model_overrides).toEqual({
      ...byRole('claude_sub:claude-fable-5-2@medium', 'claude_sub:claude-opus-5-5@medium', 'codex_sub:gpt-6.2-sol@high'),
      bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@max',
    });

    const summaryZh = Setup.lineupSummary(tiered, 'zh', Setup.BUILTIN_MODEL_CATALOG.models);
    for (const label of ['Claude Fable 5.2 · Medium', 'Claude Opus 5.5 · Medium', 'GPT-6.2 Sol · High',
      'DeepSeek V4.1 Flash · Max', 'DeepSeek Harness · OpenCode Go']) expect(summaryZh).toContain(label);
    expect(summaryZh).not.toContain('dsh_opencode');

    const offlineClaudeIds = Setup.modelsForProvider(Setup.BUILTIN_MODEL_CATALOG.models, 'claude_sub').map((m) => m.id);
    expect(offlineClaudeIds).toEqual(['claude-fable-5-2', 'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5']);

    const uniform = Setup.assignAllRoles(tiered, 'claude_sub', Setup.BUILTIN_MODEL_CATALOG);
    expect(uniform.roles).toEqual(everyRole(base.roles, 'claude_sub'));
    expect(uniform.model_overrides?.brainstorm_and_final_gate).toBe('claude_sub:claude-fable-5-2@medium');
    expect(Setup.isLineupCustomized(tiered, uniform)).toBe(true);

    const swappedModel = Setup.assignRoleModelSpec(tiered, 'tactical_planner', 'claude_sub', 'claude-opus-4-6', 'high');
    expect(swappedModel.model_overrides?.tactical_planner).toBe('claude_sub:claude-opus-4-6@high');
    expect(Setup.isLineupCustomized(tiered, swappedModel)).toBe(true);

    // The offline catalog has no Gemini CLI model, so the role falls back to the CLI's own default model.
    const singleProviderSwap = Setup.assignRoleProvider(tiered, 'critical_executor', 'gemini_sub', Setup.BUILTIN_MODEL_CATALOG);
    expect(singleProviderSwap.roles.critical_executor).toBe('gemini_sub');
    expect(singleProviderSwap.model_overrides?.critical_executor).toBeUndefined();
    const agySwap = Setup.assignRoleProvider(tiered, 'critical_executor', 'agy_sub', Setup.BUILTIN_MODEL_CATALOG);
    expect(agySwap.model_overrides?.critical_executor).toBe('agy_sub:gemini-4-hydrogen@high');
  });

  test('the offline fallback catalog only carries the recommended models; the server owns the full list', () => {
    const recommended = new Set(Object.values(Setup.BUILTIN_MODEL_CATALOG.tier_recommendations).flat().map((rec) => rec.model));
    // Plus the model the tier fallback picks for dsh_deepseek, which has both of DeepSeek's API models.
    expect(new Set(Setup.BUILTIN_MODEL_CATALOG.models.map((m) => m.id))).toEqual(new Set([...recommended, 'deepseek-v4-pro']));
  });

  test('the offline dsh_deepseek models match the server: v4 Pro first, then Flash, at low, high and max only', () => {
    const models = Setup.modelsForProvider(Setup.BUILTIN_MODEL_CATALOG.models, 'dsh_deepseek');
    expect(models.map((m) => m.id)).toEqual(['deepseek-v4-pro', 'deepseek-flash']);
    for (const entry of models) expect(entry.provider_efforts?.dsh_deepseek).toEqual(['low', 'high', 'max']);
    const ids = new Set(Setup.BUILTIN_MODEL_CATALOG.models.map((m) => m.id));
    for (const removed of ['deepseek-v4-flash', 'deepseek-reasoner', 'deepseek-chat']) expect(ids.has(removed)).toBe(false);
  });

  test('only dsh_deepseek: L0/L1 fall back to v4 Pro at high, L2 to v4 Pro at max, L3 is Flash at max', () => {
    const base = teamOf(everyRole(sixRoles, 'dsh_deepseek'));
    const models = Setup.modelsForProvider(Setup.BUILTIN_MODEL_CATALOG.models, 'dsh_deepseek');
    while (models.length < 3000) models.push(model(String(models.length), ['dsh_deepseek'], 'standard', 99));
    const sort = vi.spyOn(Array.prototype, 'sort');
    const team = Setup.buildTieredLineup(base, ['dsh_deepseek'], catalogOf(false, ...models));
    const sorts = sort.mock.calls.length;
    sort.mockRestore();
    expect(sorts).toBe(1);
    expect(Setup.buildTieredLineup(base, ['dsh_deepseek']).model_overrides).toEqual(team.model_overrides);
    expect(team.model_overrides).toEqual({
      brainstorm_and_final_gate: 'dsh_deepseek:deepseek-v4-pro@high',
      tactical_planner: 'dsh_deepseek:deepseek-v4-pro@high',
      milestone_reviewer: 'dsh_deepseek:deepseek-v4-pro@high',
      critical_executor: 'dsh_deepseek:deepseek-v4-pro@max',
      micro_orchestrator: 'dsh_deepseek:deepseek-v4-pro@max',
      bulk_worker: 'dsh_deepseek:deepseek-flash@max',
    });
    // Other providers keep medium for L0/L1 in the same fallback (dsh_opencode has no medium, so it normalizes to low).
    expect(Setup.recommendRoleSpec('brainstorm_and_final_gate', ['dsh_opencode'], Setup.BUILTIN_MODEL_CATALOG))
      .toEqual({ provider: 'dsh_opencode', model: 'deepseek-v4.1-flash', effort: 'low' });
  });
});

const catalogOf = (stale: boolean, ...models: ModelCatalogEntry[]) => ({
  ...Setup.BUILTIN_MODEL_CATALOG, models,
  cache: { path: 'c.json', fetched_at: null, age_sec: null, stale, refresh_interval_hours: 24, last_error: null },
});

describe('scheduleStaleCatalogRefetch', () => {
  test('re-reads a stale catalog once after the delay and can be cancelled', () => {
    vi.useFakeTimers();
    const refetch = vi.fn();
    const cancel = Setup.scheduleStaleCatalogRefetch(catalogOf(true), refetch);
    expect(cancel).toBeTypeOf('function');
    vi.advanceTimersByTime(Setup.STALE_CATALOG_REFETCH_MS - 1);
    expect(refetch).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(refetch).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(Setup.STALE_CATALOG_REFETCH_MS * 5);
    expect(refetch).toHaveBeenCalledTimes(1);

    const cancelledRefetch = vi.fn();
    Setup.scheduleStaleCatalogRefetch(catalogOf(true), cancelledRefetch)?.();
    vi.advanceTimersByTime(Setup.STALE_CATALOG_REFETCH_MS);
    expect(cancelledRefetch).not.toHaveBeenCalled();
  });

  test('does nothing for a fresh catalog or when the catalog is unavailable', () => {
    const refetch = vi.fn();
    expect(Setup.scheduleStaleCatalogRefetch(catalogOf(false), refetch)).toBeNull();
    expect(Setup.scheduleStaleCatalogRefetch(null, refetch)).toBeNull();
    expect(refetch).not.toHaveBeenCalled();
  });
});

test.each([
  { command: ['claude', '-p', '--model', '{model_name}', '--effort', '{effort}'], model: true, effort: true },
  { command: ['gemini', '--model', '{model_name}', '-p', '.'], model: true, effort: false },
  { command: ['dsh', '--profile', 'headless', '--json', '-'], model: false, effort: false },
  // {model} carries the whole model@effort spec.
  { command: ['tool', '--model={model}'], model: true, effort: true },
  // The bundled DSH patch reads model@effort from VIBEBATON_MODEL.
  { command: ['dsh', '--profile', 'headless', '--patch', '{package_root}/presets/dsh-headless-opencode-go.patch.yml', '--json', '-'],
    model: true, effort: true },
  { command: [], model: true, effort: true }, // HTTP providers
  { command: undefined, model: true, effort: true }, // Unknown providers
])('providerTemplateSupport detects supported pickers for $command', ({ command, model, effort }) => {
  expect(Setup.providerTemplateSupport(command)).toEqual({ model, effort });
});

function model(id: string, providers: string[], cost_tier: ModelCatalogEntry['cost_tier'], rank: number, extra: Partial<ModelCatalogEntry> = {}): ModelCatalogEntry {
  return {
    id, label: id, family: 'x', providers, status: 'latest', cost_tier, rank,
    efforts: ['low', 'medium', 'high', 'xhigh', 'max'], default_effort: 'high', ...extra,
  };
}

describe('recommendations stay inside what the provider offers', () => {
  const catalog = catalogOf(false,
    model('gemini-2.5-pro', ['gemini_sub', 'gemini_http'], 'flagship', 2),
    model('gemini-3.5-flash', ['gemini_sub'], 'eco', 3),
    model('gemini-4-carbon', ['gemini_http'], 'flagship', 1),
    model('deepseek-v4.1-flash', ['dsh_opencode'], 'eco', 1),
    model('deepseek-flash', ['dsh_deepseek'], 'eco', 2),
  );

  test('the served per-provider tier effort is the one used, the same value the server recommends', () => {
    const sonnet = model('claude-sonnet-5-5', ['claude_sub'], 'standard', 1, {
      provider_efforts: { claude_sub: ['low', 'medium', 'high'] }, effort_sources: { claude_sub: 'default' },
    });
    const served = catalogOf(false, sonnet);
    served.tier_recommendations = { ...served.tier_recommendations, L2: [
      { providers: sonnet.providers, model: sonnet.id, effort: 'max', note_en: '', note_zh: '',
        efforts_by_provider: { claude_sub: 'high' } },
    ] };
    expect(Setup.recommendRoleSpec('critical_executor', ['claude_sub'], served))
      .toEqual({ provider: 'claude_sub', model: 'claude-sonnet-5-5', effort: 'high' });
  });

  test('a recommended model the CLI does not list falls back to the same tier in that provider', () => {
    expect(Setup.recommendRoleSpec('brainstorm_and_final_gate', ['agy_sub', 'gemini_sub', 'claude_sub'], Setup.BUILTIN_MODEL_CATALOG))
      .toEqual({ provider: 'agy_sub', model: 'gemini-4-carbon', effort: 'medium' });
    for (const [provider, model] of [['gemini_sub', 'gemini-2.5-pro'], ['gemini_http', 'gemini-4-carbon']]) {
      expect(Setup.recommendRoleSpec('brainstorm_and_final_gate', [provider], catalog)).toEqual({ provider, model, effort: 'medium' });
    }
    for (const [provider, model, preferred] of [['dsh_deepseek', 'deepseek-flash', 'dsh_deepseek'], ['dsh_opencode', 'deepseek-v4.1-flash']]) {
      expect(Setup.recommendRoleSpec('bulk_worker', [provider], catalog, preferred)).toEqual({ provider, model, effort: 'max' });
    }
  });
});

describe('effort options', () => {
  const sol = model('gpt-6.2-sol', ['codex_sub', 'openai_http'], 'standard', 1, {
    provider_efforts: { codex_sub: ['low', 'medium', 'high', 'xhigh', 'max', 'ultra'] },
  });

  test('Codex models offer exactly the efforts Codex reports, including ultra', () => {
    const codex = Setup.effortOptionsFor(sol, 'codex_sub', Setup.BUILTIN_MODEL_CATALOG.efforts);
    expect(codex.map((e) => e.id)).toEqual(['low', 'medium', 'high', 'xhigh', 'max', 'ultra']);
    expect(codex.at(-1)).toEqual({ id: 'ultra', label: 'Ultra' });
    expect(Setup.effortOptionsFor(sol, 'openai_http', Setup.BUILTIN_MODEL_CATALOG.efforts).map((e) => e.id))
      .toEqual(['low', 'medium', 'high', 'xhigh', 'max']);
    expect(Setup.effortOptionsFor(undefined, 'claude_sub', Setup.BUILTIN_MODEL_CATALOG.efforts)).toEqual(Setup.BUILTIN_MODEL_CATALOG.efforts);
  });

  test('an effort the chosen model does not offer is replaced by one it does', () => {
    const options = [{ id: 'low', label: 'Low' }, { id: 'max', label: 'Max' }];
    // Same rule as the server: the nearest offered level; on a tie the lower (cheaper) one.
    expect(Setup.coerceEffort('max', options, 'low')).toBe('max');
    expect(Setup.coerceEffort('ultra', options, 'low')).toBe('max');
    expect(Setup.coerceEffort('medium', options, 'max')).toBe('low');  // low and max: low is nearer
    expect(Setup.coerceEffort('medium', [{ id: 'low' }, { id: 'high' }], 'max')).toBe('low');  // tie -> lower
    expect(Setup.coerceEffort('turbo', options, 'max')).toBe('max');  // unknown level -> legal default
    expect(Setup.coerceEffort('high', [], 'medium')).toBe('');
  });

  test('server effort lists are used exactly; an empty list means no effort and the source is visible', () => {
    const flash = model('deepseek-v4.1-flash', ['dsh_opencode'], 'eco', 1, {
      provider_efforts: { dsh_opencode: ['low', 'high', 'max'] },
      provider_defaults: { dsh_opencode: 'max' },
      effort_sources: { dsh_opencode: 'cli_models' },
    });
    const pro = model('gemini-2.5-pro', ['gemini_sub'], 'flagship', 1, {
      provider_efforts: { gemini_sub: [] }, effort_sources: { gemini_sub: 'cli_declared' },
    });
    expect(Setup.effortOptionsFor(flash, 'dsh_opencode', Setup.BUILTIN_MODEL_CATALOG.efforts).map((e) => e.id)).toEqual(['low', 'high', 'max']);
    expect(Setup.effortOptionsFor(pro, 'gemini_sub', Setup.BUILTIN_MODEL_CATALOG.efforts)).toEqual([]);
    expect(Setup.normalizeRoleEffort('dsh_opencode', 'deepseek-v4.1-flash', 'medium', [flash])).toBe('low');  // tie -> lower
    expect(Setup.closestEffort('max', ['low', 'medium', 'high', 'xhigh'])).toBe('xhigh');
    expect(Setup.normalizeRoleEffort('gemini_sub', 'gemini-2.5-pro', 'high', [pro])).toBe('');
    expect(Setup.normalizeRoleEffort('claude_sub', 'claude-zeta', 'turbo', [flash, pro])).toBe('turbo');  // unknown: untouched
    expect(Setup.effortSourceFor(flash, 'dsh_opencode')).toBe('cli_models');
    expect(Setup.legalDefaultEffort('high', ['medium'])).toBe('medium');
    expect(Setup.legalDefaultEffort('low', ['high', 'max'])).toBe('high');
    expect(Setup.describeCorrections([{ role: 'bulk_worker', before: 'dsh_opencode:deepseek-v4.1-flash@medium',
      after: 'dsh_opencode:deepseek-v4.1-flash@low', reason: 'effort_adjusted' }], 'en')).toContain('Medium → Low');
  });
});

describe('saved lineup profiles & last-used restoration', () => {
  const baseline: RecommendedLineup = {
    ...teamOf(byRole('agy_sub', 'claude_sub', 'codex_sub')),
    model_overrides: byRole('agy_sub:gemini-4-carbon@medium', 'claude_sub:claude-opus-5-5@medium', 'codex_sub:gpt-6.2-sol@max'),
  };

  test('applySavedLineup keeps valid saved choices and falls back when a provider is unavailable', () => {
    const saved = {
      roles: byRole('claude_sub', 'missing_cli', 'codex_sub'),
      model_overrides: byRole('claude_sub:claude-fable-5-2@medium', 'missing_cli:some-model@high', 'codex_sub:gpt-6.2-astra@xhigh'),
    };
    const restored = Setup.applySavedLineup(baseline, saved, ['agy_sub', 'claude_sub', 'codex_sub'], Setup.BUILTIN_MODEL_CATALOG);
    expect(restored.roles).toEqual(byRole('claude_sub', 'claude_sub', 'codex_sub'));
    expect(restored.model_overrides).toEqual(byRole(
      'claude_sub:claude-fable-5-2@medium', 'claude_sub:claude-opus-5-5@medium', 'codex_sub:gpt-6.2-astra@xhigh',
    ));

    const { roles, model_overrides = {} } = restored;
    const profile = { id: 'p-1', name: 'My Mix', updated_at: 1, roles, model_overrides };
    expect(Setup.matchSavedProfile([profile], restored)?.id).toBe('p-1');
    expect(Setup.matchSavedProfile([profile], baseline)).toBeNull();
  });
});

const claudeDriver: CliDriver = {
  ...dsh, id: 'claude', name: 'Claude Code', binary: 'claude', provider_ids: ['claude_sub'],
  install_cmd: ['npm', 'install', '-g', '@anthropic-ai/claude-code'],
};
const sixRoles = {
  brainstorm_and_final_gate: 'claude_sub', tactical_planner: 'claude_sub', milestone_reviewer: 'claude_sub',
  critical_executor: 'claude_sub', micro_orchestrator: 'claude_sub', bulk_worker: 'claude_sub',
};
function scanResponse(statuses: [CliScanEntry['status'], CliScanEntry['status']], extra: Partial<CliScanEntry> = {}): CliRegistryScanResponse {
  const ready = statuses.includes('ready');
  return {
    scan: { drivers: [{ ...entry(statuses[0], 'dsh'), ...extra }, entry(statuses[1], 'claude')], http_api_keys_present: [], scanned_at: 1 },
    lineup: { ...lineup(ready), roles: ready ? sixRoles : {} },
  };
}
function setupApi(statuses: Parameters<typeof scanResponse>[0], workspace: WorkspaceInfo = repo) {
  return {
    getWorkspaceInfo: vi.fn().mockResolvedValue(workspace),
    selectWorkspace: vi.fn(async (path: string) => ({ ...repo, path })),
    initGitWorkspace: vi.fn().mockResolvedValue({ ...repo, created: true }),
    getCliRegistry: vi.fn().mockResolvedValue({ schema_version: 1, drivers: [dsh, claudeDriver], tags: [] }),
    scanCliRegistry: vi.fn().mockResolvedValue(scanResponse(statuses)),
    installCli: vi.fn().mockResolvedValue(installResult()),
    loginCli: vi.fn().mockResolvedValue(loginResult()),
  };
}
type SetupClient = ReturnType<typeof setupApi>;

function expectLegacyRescan(api: SetupClient) {
  expect(api.scanCliRegistry.mock.calls).toEqual([
    [repo.path, false, expect.any(AbortSignal)],
    [repo.path, true],
  ]);
}

/** Lets the server keep these keys, so their rows can be edited; a save or clear updates their status. */
function withKeys(api = setupApi(['missing', 'ready']), stored: CredentialStatus[] = [unsetKey('DEEPSEEK_API_KEY')]) {
  return {
    ...api,
    listCredentials: vi.fn(async () => stored),
    saveCredentials: vi.fn(async (updates: Record<string, string>) => {
      stored = stored.map((status) => status.provider_key in updates ? {
        ...status, configured: !!updates[status.provider_key], source: updates[status.provider_key] ? 'local_file' : 'none',
        masked: updates[status.provider_key] ? 'sk-...0000' : '',
      } : status);
      return stored;
    }),
    verifyCredential: vi.fn(async (key: string) => ({ provider_key: key, status: 'valid' as const, http_status: 200, endpoint: '', reason: '' })),
  };
}
const unsetKey = (provider_key: string): CredentialStatus => ({ provider_key, configured: false, source: 'none', masked: '' });
const OPENAI_KEY: CredentialStatus = { provider_key: 'OPENAI_API_KEY', configured: true, source: 'local_file', masked: 'sk-...abcd' };
const byAttr = (screen: Screen, name: string, value: string) => screen.container.find('*', (node) => node.getAttribute(name) === value);

/** Types a key into its row and saves it. */
async function saveKey(screen: Screen, key: string, value: string) {
  await screen.click(byAttr(screen, 'data-credential-edit', key)!);
  const input = byAttr(screen, 'data-credential-input', key)!;
  expect(propsOf(input).type).toBe('password');
  await act(async () => { (propsOf(input).onChange as (event: object) => void)({ currentTarget: { value } }); });
  const form = screen.container.find('*', (node) => node.tagName === 'FORM')!;
  await act(async () => { (propsOf(form).onSubmit as (event: object) => void)({ preventDefault() {} }); });
}

/** Opens the DeepSeek Harness row's install confirmation. */
async function openInstall(screen: Screen, { label = 'Install', confirm = false }: { label?: string; confirm?: boolean } = {}) {
  const card = dshCard(screen);
  await screen.click(screen.button(label, card));
  const dialog = card.find('*', (node) => node.getAttribute('role') === 'dialog')!;
  if (confirm) await screen.click(screen.button('Install', dialog));
  return { card, dialog };
}

function deferNext<T>(request: { mockReturnValueOnce(value: Promise<T>): unknown }) {
  const pending = deferred<T>();
  request.mockReturnValueOnce(pending.promise);
  return pending;
}

async function mountReporting(api: SetupClient = setupApi(['missing', 'ready']), extra: Partial<Setup.GuidedSetupStepProps> = {}) {
  const reports: Setup.SetupReadinessReport[] = [];
  const screen = await mountSetup(api, vi.fn(), { ...extra, onReadiness: report => { reports.push(report); } });
  return { api, reports, screen, providers: () => reports.at(-1)!.input.configuredProviders };
}

async function mountSetup<T extends SetupClient>(api: T, onReady = vi.fn(), extra: Partial<Setup.GuidedSetupStepProps> = {}, strict = false) {
  const elementFor = (override: Partial<Setup.GuidedSetupStepProps> = {}) => {
    const step = createElement(Setup.GuidedSetupStep, { locale: 'en', api, ...extra, ...override, onReady });
    const content = createElement(I18nProvider, null, step);
    return strict ? createElement(StrictMode, null, content) : content;
  };
  const { container, render, unmount, win } = await mount(elementFor(), { setup: ({ doc }) => {
    // Without a body the install popover renders in place, so each card holds its own dialog.
    Object.assign(doc, { body: undefined });
  } });
  function button(label: string, within: TestElement = container): TestElement {
    const node = within.find('button', (item) => item.textContent === label);
    if (!node) throw new Error(`Missing button ${label}; rendered: ${within.textContent}`);
    return node;
  }
  async function click(node: TestElement) {
    const props = propsOf(node);
    expect(props.disabled).not.toBe(true);
    await act(async () => { (props.onClick as (event: object) => void)({ currentTarget: node }); });
  }
  return {
    api, container, button, click, onReady, unmount,
    rerender: (override: Partial<Setup.GuidedSetupStepProps>) => render(elementFor(override)),
    focus() { win.dispatchEvent(new Event('focus')); },
    focusListenerCount: () => getEventListeners(win, 'focus').length,
  };
}

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

type Screen = Omit<Awaited<ReturnType<typeof mountSetup>>, 'api'>;
const pathField = (screen: Screen) => screen.container.find('input', node => propsOf(node)['aria-label'] === MESSAGES.en.guided.setup.currentFolder)!;
const typePath = (screen: Screen, value: string) => act(async () => {
  (propsOf(pathField(screen)).onChange as (event: object) => void)({ target: { value } });
});

describe('GuidedSetupStep interactions', () => {
  test.each([false, true])('collapses cards only with a ready CLI (%s), never showing the role table', async ready => {
    const { screen } = await mountReporting(setupApi(['missing', ready ? 'ready' : 'installed_unauthenticated']));
    const visible = (name: string) => Boolean(screen.container.find('*', node => node.className === name));
    expect(visible('cli-summary-bar')).toBe(ready);
    expect(visible('guided-setup__drivers')).toBe(!ready);
    expect(screen.container.find('*', node => node.className === 'guided-setup__role-grid' || node.tagName === 'TABLE')).toBeUndefined();
    if (ready) {
      await screen.click(screen.button(MESSAGES.en.guided.m3.cliSummary.details));
      expect(visible('guided-setup__drivers')).toBe(true);
      await screen.click(screen.button(MESSAGES.en.glossary.close));
      expect(visible('guided-setup__drivers')).toBe(false);
    }
    expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.setup.customizeRoles);
  });

  test.each(['none', 'recheck', 'key', 'key pending', 'key error'])('an install still offers sign-in after a concurrent refresh (%s)', async refresh => {
    const api = setupApi(['missing', 'missing']);
    const install = deferNext<CliInstallResult>(api.installCli);
    const { screen, reports } = refresh.startsWith('key')
      ? await mountReporting(withKeys(api), { onToast: vi.fn() })
      : await mountReporting(api);
    let { card, dialog } = await openInstall(screen);
    expect(dialog.textContent).toContain('npm install -g @deepseek-ai/dsh');
    expect(api.installCli).not.toHaveBeenCalled();
    await screen.click(screen.button(MESSAGES.en.guided.m3.installConfirm.cancel, dialog));
    expect(api.installCli).not.toHaveBeenCalled();
    ({ card, dialog } = await openInstall(screen));
    const confirm = screen.button(MESSAGES.en.guided.m3.installConfirm.confirm, dialog);
    const onConfirm = propsOf(confirm).onClick as (event: object) => void;
    await act(async () => { onConfirm({}); onConfirm({}); });
    expect(api.installCli).toHaveBeenCalledExactlyOnceWith({ cliId: 'dsh', confirmed: true });
    expect(api.loginCli).not.toHaveBeenCalled();
    const pending = (refresh === 'key pending' || refresh === 'key error') && deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
    if (refresh === 'recheck') await act(reports.at(-1)!.recheck);
    if (refresh.startsWith('key')) await saveKey(screen, 'DEEPSEEK_API_KEY', 'sk-new');
    const scans = refresh === 'none' ? 1 : 2;
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(scans);
    expect(reports.at(-1)!.checking).toBe(true);
    if (refresh === 'key error') api.scanCliRegistry.mockResolvedValueOnce(scanResponse(['ready', 'missing']));
    await act(async () => install.resolve(installResult()));
    if (pending && refresh === 'key error') await act(async () => pending.reject(new Error('offline')));
    else if (pending) await act(async () => pending.resolve(scanResponse(['missing', 'missing'])));
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(scans + 1);
    const signIn = screen.button(MESSAGES.en.guided.setup.login, card);
    expect(signIn.className).toContain('guided-setup__button--sign-in');
    expect(card.find('*', (node) => node.getAttribute('role') === 'dialog')).toBeUndefined();
    expect(api.loginCli).not.toHaveBeenCalled();
    await screen.click(signIn);
    expect(api.loginCli).toHaveBeenCalledExactlyOnceWith('dsh');
  });

  test.each(['focus', 'manual rescan', 'StrictMode', 'starting'])('sign-in shares one scan and releases its focus listener: %s', async source => {
    const strict = source === 'StrictMode';
    const screen = await mountSetup(setupApi(['installed_unauthenticated', 'missing']), vi.fn(), {}, strict);
    const { scanCliRegistry } = screen.api;
    expect(screen.focusListenerCount()).toBe(1);
    if (source === 'focus' || source === 'manual rescan') await act(async () => screen.focus());
    expect(scanCliRegistry).toHaveBeenCalledTimes(1);
    const login = source === 'starting' ? deferNext<CliLoginResult>(screen.api.loginCli) : null;
    await screen.click(screen.button(MESSAGES.en.guided.setup.login));
    const scan = strict ? null : deferNext<CliRegistryScanResponse>(scanCliRegistry);
    if (source === 'manual rescan') await screen.click(screen.button(MESSAGES.en.guided.setup.rescan));
    await act(async () => {
      screen.focus();
      if (!strict) screen.focus();
    });
    if (login) {
      expect(scanCliRegistry).toHaveBeenCalledTimes(1);
      await act(async () => login.resolve(loginResult()));
    }
    expect(scanCliRegistry).toHaveBeenCalledTimes(2);
    if (scan) {
      await act(async () => {
        if (login) screen.focus();
        scan.resolve(scanResponse(['ready', 'missing']));
      });
      expect(scanCliRegistry).toHaveBeenCalledTimes(2);
      if (source === 'focus' || source === 'manual rescan') await act(async () => screen.focus());
      expect(scanCliRegistry).toHaveBeenCalledTimes(2);
      expect(screen.container.find('*', (node) => node.className === 'cli-summary-bar')).toBeDefined();
    }
    await screen.unmount();
    expect(screen.focusListenerCount()).toBe(0);
    screen.focus();
    expect(scanCliRegistry).toHaveBeenCalledTimes(2);
  });

  test.each(['expanded', 'installed', 'failed', 'refused', 'launched'])('focus rescans only while awaiting sign-in: %s', async mode => {
    const expanded = mode === 'expanded';
    const install = !['refused', 'launched'].includes(mode);
    const client = setupApi([install ? 'missing' : 'installed_unauthenticated', expanded ? 'ready' : 'missing']);
    if (mode === 'refused' || mode === 'installed') {
      client.loginCli.mockResolvedValue(loginResult({ launched: false, command: [], message_en: 'Unavailable' }));
    }
    if (mode === 'failed') client.installCli.mockResolvedValue(installResult({ ok: false, returncode: 1, output: 'Install failed' }));
    const { api, ...screen } = await mountSetup(client);
    if (expanded) await screen.click(screen.button(MESSAGES.en.guided.m3.cliSummary.details));
    const { card, dialog } = install ? await openInstall(screen, { confirm: true }) : {};
    if (mode === 'failed') {
      expect(dialog!.textContent).toContain('Install failed');
      expect(card!.find('*', node => node.tagName === 'BUTTON' && node.textContent === MESSAGES.en.guided.setup.login)).toBeUndefined();
      return expect(api.loginCli).not.toHaveBeenCalled();
    }
    const login = () => screen.button(MESSAGES.en.guided.setup.login, card);
    if (install) {
      expect(login().className).toContain('guided-setup__button--sign-in');
      expect(api.loginCli).not.toHaveBeenCalled();
    }
    if (expanded) return;
    await screen.click(login());
    if (install) expect(login().className).toContain('guided-setup__button--sign-in');
    await act(async () => screen.focus());
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(mode === 'refused' ? 1 : 2);
    if (mode !== 'launched') return;
    api.scanCliRegistry.mockResolvedValueOnce(scanResponse(['ready', 'missing']));
    for (let attempt = 0; attempt < 2; attempt++) {
      await act(async () => screen.focus());
      expect(api.scanCliRegistry).toHaveBeenCalledTimes(3);
    }
  });
});

function sessionFor(path: string, draft: string): GuidedSession {
  return {
    schema_version: 1, active_stage: 'setup', workspace_path: path,
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: draft, selected_l0_model: null, has_online_draft: Boolean(draft) },
    workflow: { mode: null, lineup: { roles: {}, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
    active_run_id: null, open_human_gate: null, open_drawer: null,
  };
}

const parentSession = (draft = '') => ({
  session: sessionFor('/repo', draft), loading: false, saving: false, error: null,
  save: vi.fn(), flush: vi.fn(), reset: vi.fn(async () => sessionFor('/repo', '')), ensureLaunchRequestId: vi.fn(async () => 'request-id'),
});
function sessionBackedApi(generation?: number) {
  let currentPath = '/repo';
  const sessions = new Map<string, GuidedSession>([
    ['/repo', sessionFor('/repo', '# Old draft')],
    ['/next', sessionFor('/next', '# Existing next draft')],
  ]);
  const calls: string[] = [];
  const client = Object.assign(setupApi(['missing', 'ready']), {
    getGuidedSession: vi.fn(async () => structuredClone(sessions.get(currentPath)!)),
    saveGuidedSession: vi.fn(async (patch: GuidedSessionPatch) => {
      calls.push(`save:${currentPath}:${patch.workspace_path}`);
      const saved = { ...sessions.get(currentPath)!, ...patch } as GuidedSession;
      sessions.set(currentPath, saved);
      return structuredClone(saved);
    }),
    resetGuidedSession: vi.fn(async () => structuredClone(sessions.get(currentPath)!)),
    browseWorkspace: vi.fn(async (): ReturnType<BatonApiClient['browseWorkspace']> => {
      calls.push('browse');
      currentPath = '/next';
      return { cancelled: false, path: currentPath, workspace: { ...repo, path: currentPath, generation } };
    }),
  });
  client.selectWorkspace.mockImplementation(async (path) => {
    calls.push(`select:${path}`);
    currentPath = path;
    return { ...repo, path };
  });
  return { client, sessions, calls, onWorkspaceChanged: vi.fn() };
}

function projectSession(saved: GuidedSession, info = boundRepo, workspace = identity) {
  const { client } = sessionBackedApi();
  client.getWorkspaceInfo.mockResolvedValue(info);
  client.getGuidedSession.mockResolvedValue({ ...saved, workspace });
  return client;
}

const NODE_PREREQ = { id: 'node', name: 'Node.js', url_en: 'https://nodejs.org/en/download', url_zh: 'https://nodejs.org/zh-cn/download' };
const NODE_INSTALL = ['winget', 'install', '--id', 'OpenJS.NodeJS.LTS'];

/** DSH blocked by registered prerequisites, each with its install command on this host (null when there is none). */
function prereqApi(prereqs = [NODE_PREREQ], commands: Record<string, string[] | null> = { node: NODE_INSTALL }) {
  const api = setupApi(['prereq_missing', 'missing']);
  const response = scanResponse(['prereq_missing', 'missing'], { prereq_missing: prereqs.map(({ id }) => id) });
  api.scanCliRegistry.mockResolvedValue({
    ...response,
    prereqs: prereqs.map(({ id }) => ({ id, present: false, install_cmd: commands[id], can_install: commands[id] !== null })),
  });
  api.getCliRegistry.mockResolvedValue({ schema_version: 1, drivers: [dsh, claudeDriver], tags: [], prereqs });
  api.installCli.mockResolvedValue({ id: 'node', ok: true, command: NODE_INSTALL, returncode: 0, output: '' });
  return api;
}

function dshCard(screen: Screen) {
  return screen.container.find('*', (node) => node.className === 'guided-setup__driver' && node.textContent.includes('DeepSeek Harness'))!;
}

describe('GuidedSetupStep installs, prerequisites and keys', () => {
  test.each(['missing', 'key', 'ready', 'failed'])('one post-install scan preserves the catalog and checks for keys: %s', async result => {
    const getModelCatalog = vi.fn(async () => ({ ...Setup.BUILTIN_MODEL_CATALOG, cache: {} }));
    const api = setupApi(['missing', 'missing'], result === 'missing' ? boundRepo : repo);
    const autoContinue = result === 'ready' || result === 'failed';
    const screen = await mountSetup(result === 'missing' ? { ...api, getModelCatalog } : api, vi.fn(), { autoContinue });
    const catalogReads = getModelCatalog.mock.calls.length;
    if (result === 'failed') api.scanCliRegistry.mockRejectedValueOnce(new Error('Scan unavailable'));
    if (result === 'ready') api.scanCliRegistry.mockResolvedValueOnce(scanResponse(['ready', 'ready']));
    if (result === 'key') api.scanCliRegistry.mockResolvedValueOnce(scanResponse(['ready', 'missing'], { keys_needed: ['OPENCODE_API_KEY', 'DEEPSEEK_API_KEY'] }));
    const { card, dialog } = await openInstall(screen);
    expect(dialog.textContent).toContain(MESSAGES.en.guided.m3.installConfirm.title);
    expect(dialog.textContent).toContain(MESSAGES.en.guided.m3.installConfirm.description);
    expect(dialog.textContent).toContain('npm install -g @deepseek-ai/dsh');
    await screen.click(screen.button(MESSAGES.en.guided.m3.installConfirm.confirm, dialog));
    expect(api.installCli).toHaveBeenCalledExactlyOnceWith({ cliId: 'dsh', confirmed: true });
    if (result === 'missing') {
      expect(api.scanCliRegistry.mock.calls).toEqual([['/repo', false, expect.any(AbortSignal), identity], ['/repo', true, undefined, identity]]);
      expect(getModelCatalog.mock.calls.length).toBe(catalogReads);
    } else expectLegacyRescan(api);
    if (result === 'key') {
      expect(card.textContent).toContain('Key missing');
      expect(card.textContent).toContain('OPENCODE_API_KEY or DEEPSEEK_API_KEY');
      expect(card.find('*', (node) => node.tagName === 'BUTTON' && node.textContent === MESSAGES.en.guided.setup.login)).toBeUndefined();
    } else {
      expect(card.textContent).toContain(MESSAGES.en.guided.setup.needsLogin);
      expect(screen.button(MESSAGES.en.guided.setup.login, card).className).toContain('guided-setup__button--sign-in');
    }
    // This probe cannot promote the earlier lineup, even if the tools are now ready.
    expect(screen.container.find('*', (node) => node.className === 'cli-summary-bar')).toBeUndefined();
    expect(screen.container.textContent).toContain(MESSAGES.en.guided.setup.scanSummary(0, 2));
    expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.setup.customizeRoles);
    expect(screen.container.textContent).not.toContain('Scan unavailable');
    expect(screen.onReady).not.toHaveBeenCalled();
  });

  test('a prerequisite installs only after confirmation, by its id, then rescans and notes a restart if still missing', async () => {
    const { api, ...screen } = await mountSetup(prereqApi());
    const card = dshCard(screen);
    const link = card.find('*', (node) => node.tagName === 'A')!;
    expect(link.getAttribute('href')).toBe('https://nodejs.org/en/download');
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toBe('noreferrer');
    expect(link.textContent).toBe('Download Node.js');
    const { dialog } = await openInstall(screen, { label: 'Install Node.js' });
    expect(dialog.find('*', (node) => node.tagName === 'H2')!.textContent).toBe('Install Node.js');
    expect(dialog.textContent).toContain(MESSAGES.en.guided.setup.prereqInstallNote);
    expect(dialog.textContent).toContain('winget install --id OpenJS.NodeJS.LTS');
    expect(api.installCli).not.toHaveBeenCalled();
    await screen.click(screen.button(MESSAGES.en.guided.m3.installConfirm.confirm, dialog));
    expect(api.installCli).toHaveBeenCalledExactlyOnceWith({ prereq: 'node', confirmed: true });
    expectLegacyRescan(api);
    expect(card.find('*', (node) => node.getAttribute('role') === 'dialog')).toBeUndefined();
    expect(card.textContent).toContain('Installed, restart Studio to use it');
    expect(card.textContent).toContain('Download Node.js');
  });

  test.each([true, false])('prerequisite failure preserves download and skips restart (install failed: %s)', async install => {
    const { api, ...screen } = await mountSetup(prereqApi());
    if (install) api.installCli.mockResolvedValue({ id: 'node', ok: false, command: NODE_INSTALL, returncode: 1, output: 'winget failed' });
    else api.scanCliRegistry.mockRejectedValueOnce(new Error('Scan unavailable'));
    const { card, dialog } = await openInstall(screen, { label: 'Install Node.js', confirm: true });
    if (install) {
      expect(dialog.textContent).toContain(MESSAGES.en.guided.m3.installConfirm.failed);
      expect(dialog.textContent).toContain('winget failed');
    } else expect(screen.container.textContent).toContain('Scan unavailable');
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(install ? 1 : 2);
    expect(card.textContent).toContain('Download Node.js');
    expect(card.textContent).not.toContain('Installed, restart Studio to use it');
  });

  test('a row missing several prerequisites offers each its own download and install', async () => {
    const git = { id: 'git', name: 'Git', url_en: 'https://git-scm.com/downloads', url_zh: 'https://git-scm.com/downloads' };
    const api = prereqApi([NODE_PREREQ, git], { node: NODE_INSTALL, git: ['winget', 'install', '--id', 'Git.Git'] });
    const screen = await mountSetup(api);
    const card = dshCard(screen);
    const section = (id: string) => card.find('*', (node) => node.getAttribute('data-prereq') === id)!;
    expect(section('node').find('*', (node) => node.tagName === 'A')!.getAttribute('href')).toBe('https://nodejs.org/en/download');
    expect(section('git').find('*', (node) => node.tagName === 'A')!.getAttribute('href')).toBe('https://git-scm.com/downloads');
    screen.button('Install Node.js', section('node'));
    const { dialog } = await openInstall(screen, { label: 'Install Git' });
    expect(section('git').contains(dialog)).toBe(true);
    expect(dialog.textContent).toContain('winget install --id Git.Git');
    await screen.click(screen.button(MESSAGES.en.guided.m3.installConfirm.confirm, dialog));
    expect(api.installCli).toHaveBeenCalledExactlyOnceWith({ prereq: 'git', confirmed: true });
  });

  test('a prerequisite with no install command on this host offers only its download link', async () => {
    const screen = await mountSetup(prereqApi([NODE_PREREQ], { node: null }));
    const card = dshCard(screen);
    expect(card.textContent).toContain('Download Node.js');
    expect(card.find('*', (node) => node.tagName === 'BUTTON' && node.textContent === 'Install Node.js')).toBeUndefined();
  });

  test('the key list edits the keys Studio keeps, leaves the rest read-only, and rescans after a save or clear', async () => {
    const onToast = vi.fn();
    const api = withKeys(setupApi(['missing', 'missing']), [unsetKey('DEEPSEEK_API_KEY'), OPENAI_KEY]);
    const screen = await mountSetup(api, vi.fn(), { onToast });
    const copy = MESSAGES.en.credentials;

    // Stored keys are editable; others in the list keep the read-only status pill.
    expect(byAttr(screen, 'data-credential-edit', 'DEEPSEEK_API_KEY')!.textContent).toBe(copy.set);
    expect(byAttr(screen, 'data-credential-edit', 'OPENAI_API_KEY')!.textContent).toBe(copy.replace);
    expect(byAttr(screen, 'data-credential-clear', 'OPENAI_API_KEY')).toBeDefined();
    expect(byAttr(screen, 'data-credential-edit', 'GEMINI_API_KEY')).toBeUndefined();
    expect(screen.container.textContent).toContain('GEMINI_API_KEY');
    expect(screen.container.find('*', (node) => node.getAttribute('id') === 'settings-credentials')).toBeUndefined();

    await screen.click(byAttr(screen, 'data-credential-check', 'OPENAI_API_KEY')!);
    expect(api.verifyCredential).toHaveBeenCalledExactlyOnceWith('OPENAI_API_KEY');
    expect(screen.container.textContent).toContain(copy.verify.valid);

    await saveKey(screen, 'DEEPSEEK_API_KEY', ' sk-new ');
    expect(api.saveCredentials).toHaveBeenLastCalledWith({ DEEPSEEK_API_KEY: 'sk-new' });
    expect(onToast).toHaveBeenLastCalledWith(copy.savedToast, 'ok');
    expectLegacyRescan(api);
    expect(screen.container.textContent).toContain(`${copy.savedAs} sk-...0000`);

    await screen.click(byAttr(screen, 'data-credential-clear', 'OPENAI_API_KEY')!);
    await screen.click(byAttr(screen, 'data-confirm-action', 'true')!);
    expect(api.saveCredentials).toHaveBeenLastCalledWith({ OPENAI_API_KEY: '' });
    expect(onToast).toHaveBeenLastCalledWith(copy.clearedToast, 'ok');
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(3);
  });

  test('without a toast callback the key list stays read-only, as before', async () => {
    const screen = await mountSetup(withKeys(setupApi(['missing', 'missing']), []));
    expect(screen.api.listCredentials).not.toHaveBeenCalled();
    expect(screen.container.find('*', (node) => node.getAttribute('data-credential-edit') !== null)).toBeUndefined();
    expect(screen.container.textContent).toContain('DEEPSEEK_API_KEY');
  });

  test('the editable key list keeps the read-only list rows and order, ignoring stored keys outside it', async () => {
    const keyNames = (screen: Screen) => {
      const isKey = (node: TestElement) => /^[A-Z][A-Z0-9_]*_(KEY|TOKEN)$/.test(node.textContent);
      return screen.container.findAll('code', isKey).map((node) => node.textContent);
    };
    const readOnly = await mountSetup(setupApi(['missing', 'missing']));
    const expected = keyNames(readOnly);
    await readOnly.unmount();
    expect(expected.slice(0, 6)).toEqual([
      'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'OPENCODE_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN',
    ]);

    // The server lists its keys in its own order and one the list never had.
    const stored = [unsetKey('VIBEBATON_ASSISTANT_API_KEY'), unsetKey('DEEPSEEK_API_KEY'), OPENAI_KEY];
    const screen = await mountSetup(withKeys(setupApi(['missing', 'missing']), stored), vi.fn(), { onToast: vi.fn() });
    expect(keyNames(screen)).toEqual(expected);
    expect(screen.container.textContent).not.toContain('VIBEBATON_ASSISTANT_API_KEY');
    const editable = (key: string) => byAttr(screen, 'data-credential-edit', key);
    expect(editable('OPENAI_API_KEY')).toBeDefined();
    expect(editable('DEEPSEEK_API_KEY')).toBeDefined();
    // A listed key the server did not report stays read-only.
    expect(editable('GEMINI_API_KEY')).toBeUndefined();
    expect(editable('ANTHROPIC_API_KEY')).toBeUndefined();
  });

  test('saving a key while an earlier scan is still out shows the scan started after the save', async () => {
    const api = withKeys(setupApi(['missing', 'missing']));
    const before = scanResponse(['ready', 'missing'], { keys_needed: ['DEEPSEEK_API_KEY'] });
    const earlier = deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
    api.scanCliRegistry.mockResolvedValueOnce(scanResponse(['ready', 'missing']));
    const screen = await mountSetup(api, vi.fn(), { onToast: vi.fn() });
    await saveKey(screen, 'DEEPSEEK_API_KEY', 'sk-new');
    expectLegacyRescan(api);
    // The scan from before the save answers last and is dropped.
    await act(async () => { earlier.resolve(before); });
    expect(screen.container.find('*', (node) => node.className === 'cli-summary-bar')).toBeDefined();
    expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.setup.keysMissing);
  });
});

async function applyFolder(screen: Screen, path = '/next') {
  await typePath(screen, path);
  await screen.click(screen.button(MESSAGES.en.guided.setup.applyPath));
}
const firstFolder = (folder: WorkspaceInfo) => ({
  ...setupApi(['missing', 'ready']), getWorkspaceInfo: vi.fn().mockResolvedValueOnce(folder).mockResolvedValue(repo),
});
describe('GuidedSetupStep workspace and scan coordination', () => {
  async function chooseRecent(screen: Screen) {
    const recent = '/shared/north/mobile/app';
    await screen.rerender({ recentPaths: [repo.path, recent, '/shared/south/mobile/app'] });
    const choice = screen.button('…/north/mobile/app');
    expect(propsOf(choice)['aria-label']).toBe(recent);
    expect(propsOf(choice).title).toBe(recent);
    await screen.click(choice);
    return recent;
  }
  const setup = MESSAGES.en.guided.setup;
  test.each(['git', 'select', 'create', 'switch'])('reports a late %s error only in the same folder after a full check', async action => {
    const git = action === 'git';
    const api = { ...setupApi(['missing', 'ready'], { ...(git ? noHistory : repo), generation: 1 }), createWorkspace: vi.fn() };
    const { screen, reports } = await mountReporting(api);
    const pending = deferNext<never>(git ? api.initGitWorkspace : action === 'create' ? api.createWorkspace : api.selectWorkspace);
    if (!git) await typePath(screen, '/next');
    await screen.click(screen.button(git ? setup.initGit : action === 'create' ? MESSAGES.en.unattended.create : setup.applyPath));
    await act(reports.at(-1)!.recheck);
    if (action === 'switch') dispatchWorkspaceChanged({ path: '/other', generation: 2 });
    await act(async () => pending.reject(new Error('Folder unavailable')));
    expect(screen.container.textContent.includes('Folder unavailable')).toBe(action !== 'switch');
    expect(reports.at(-1)!.checking).toBe(false);
  });

  test('Git initialization requires the current path and unlocks continuing after the first commit', async () => {
    const { api, ...screen } = await mountSetup(firstFolder({ ...noHistory }));
    expect(propsOf(screen.button(setup.useLineup)).disabled).toBe(true);
    await typePath(screen, '/next');
    expect(propsOf(screen.button(setup.initGit)).disabled).toBe(true);
    await screen.click(screen.button(setup.resetPath));
    await screen.click(screen.button(setup.initGit));
    expect(api.initGitWorkspace).toHaveBeenCalledOnce();
    expect(propsOf(screen.button(setup.useLineup)).disabled).toBe(false);
  });

  test('preserves the existing initial role and model overrides when continuing', async () => {
    const roles = { tactical_planner: 'dsh_opencode' };
    const overrides = { tactical_planner: 'dsh_opencode:deepseek-v4.1-flash@max' };
    const screen = await mountSetup(setupApi(['ready', 'ready']), vi.fn(), { initialRoles: roles, initialModelOverrides: overrides });
    await screen.click(screen.button(setup.useLineup));
    expect(screen.onReady).toHaveBeenCalledOnce();
    expect(screen.onReady.mock.calls[0][0]).toMatchObject({ roles, model_overrides: overrides });
  });

  test('creation requires a capable host and a versioned source workspace', async () => {
    const { api, ...screen } = await mountSetup(firstFolder(boundRepo));
    expect(screen.container.textContent).not.toContain(MESSAGES.en.unattended.create);
    await screen.unmount();
    const createWorkspace = vi.fn();
    const legacy = await mountSetup(Object.assign({}, api, { createWorkspace }));
    expect(legacy.container.textContent).not.toContain(MESSAGES.en.unattended.create);
    await legacy.click(legacy.button(setup.applyPath));
    expect(api.selectWorkspace).toHaveBeenCalledWith(repo.path);
    expect(createWorkspace).not.toHaveBeenCalled();
  });

  test('creation reports server failures, preserves the path and never falls back to opening or initializing', async () => {
    const createWorkspace = vi.fn().mockRejectedValue(new ApiError(409, 'Folder contains hidden files'));
    const api = { ...setupApi(['missing', 'ready'], boundRepo), createWorkspace };
    const onWorkspaceChanged = vi.fn();
    const screen = await mountSetup(api, vi.fn(), { onWorkspaceChanged });
    const { create, createHint } = MESSAGES.en.unattended;
    expect(screen.container.textContent).toContain(createHint);
    const input = pathField(screen);
    const recent = await chooseRecent(screen);
    expect(input.ownerDocument.activeElement).toBe(input);
    expect(propsOf(input).value).toBe(recent);
    expect(propsOf(screen.button(create)).disabled).toBe(true);
    expect(createWorkspace).not.toHaveBeenCalled();
    await typePath(screen, 'relative');
    expect(propsOf(screen.button(create)).disabled).toBe(true);
    await typePath(screen, 'D:\\Projects\\New Project');
    await screen.click(screen.button(create));
    expect(screen.container.find('*', (node) => node.getAttribute('role') === 'alert')?.textContent).toContain('Folder contains hidden files');
    expect(propsOf(input).value).toBe('D:\\Projects\\New Project');
    expect(propsOf(screen.button(create)).disabled).toBe(false);
    expect(api.selectWorkspace).not.toHaveBeenCalled();
    expect(api.initGitWorkspace).not.toHaveBeenCalled();
    expect(onWorkspaceChanged).not.toHaveBeenCalled();
  });

  test.each([undefined, 2, 'retry'] as const)('browsing preserves both drafts and waits for a successful save: %s', async action => {
    const generation = action === 'retry' ? undefined : action;
    const { client, sessions, calls, onWorkspaceChanged } = sessionBackedApi(generation);
    if (action === 'retry') client.saveGuidedSession.mockRejectedValueOnce(new Error('Cannot save workspace'));
    const screen = await mountSetup(client, vi.fn(), action === 'retry' ? {} : { onWorkspaceChanged });
    await screen.click(screen.button(setup.pickFolder));
    if (action === 'retry') {
      expect(screen.container.textContent).toContain('Cannot save workspace');
      expect(screen.onReady).not.toHaveBeenCalled();
      expect(screen.container.textContent).not.toContain(setup.useLineup);
      await screen.click(screen.button(setup.applyPath));
    } else {
      expect(calls).toEqual(['browse', 'save:/next:/next']);
      expect(onWorkspaceChanged).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ path: '/next', generation }));
      if (generation) expect(client.saveGuidedSession).toHaveBeenCalledExactlyOnceWith({ workspace_path: '/next' }, { path: '/next', generation });
    }
    expect(sessions.get('/repo')?.brainstorm.latest_rfc_draft).toBe('# Old draft');
    expect(sessions.get('/next')?.brainstorm.latest_rfc_draft).toBe('# Existing next draft');
    expect(sessions.get('/next')?.workspace_path).toBe('/next');
    await screen.click(screen.button(setup.useLineup));
    expect(screen.onReady).toHaveBeenCalledOnce();
    expect(sessions.get('/next')?.workspace_path).toBe('/next');
  });

  test.each([false, true])('notifies the actual workspace after the selected path fails to persist (conflict: %s)', async (conflict) => {
    const { client, sessions, onWorkspaceChanged } = sessionBackedApi(2);
    const actual = { ...repo, path: conflict ? '/third' : '/next', generation: conflict ? 3 : 2 };
    client.getWorkspaceInfo.mockResolvedValueOnce(repo).mockResolvedValue(actual);
    const message = conflict ? 'Workspace changed before the path was saved' : 'Cannot save workspace';
    client.saveGuidedSession.mockRejectedValueOnce(conflict
      ? new ApiError(409, message, { code: 'WORKSPACE_CHANGED' }) : new Error(message));
    const screen = await mountSetup(client, vi.fn(), { onWorkspaceChanged });

    await screen.click(screen.button(setup.pickFolder));

    expect(client.getWorkspaceInfo).toHaveBeenCalledTimes(2);
    expect(onWorkspaceChanged).toHaveBeenCalledWith(actual, message);
    expect(propsOf(pathField(screen)).value).toBe(actual.path);
    expect(screen.container.textContent).toContain(message);
    expect(screen.onReady).not.toHaveBeenCalled();
    expect(sessions.get('/next')?.brainstorm.latest_rfc_draft).toBe('# Existing next draft');
  });

  test.each([
    ['auto', '/repo', 1], ['auto', null, 1], ['continue', '/old', 1], ['accept', null, 1], ['manual', '/repo', 1], ['continue', '/repo', 2],
    ['handoff', '/repo', 2],
  ] as const)('%s with saved path %s writes through the session that owns the folder (generation %i)', async (action, saved, generation) => {
    const client = projectSession({ ...sessionFor('/repo', '# Draft'), workspace_path: saved, revision: 2 }, { ...repo, generation });
    const first = action === 'accept' || action === 'manual';
    const onWorkspaceChanged = vi.fn();
    const screen = await mountSetup(client, vi.fn(), {
      onWorkspaceChanged, workspaceHandoff: action === 'handoff', autoContinue: action === 'auto', firstUse: first ? 'first' : 'configured',
    });
    if (action !== 'auto') await screen.click(screen.button(first ? MESSAGES.en.guided.m3.lineup.firstUse[action] : setup.useLineup));
    // A host that remounts takes over a folder this session does not own: nothing is saved or continued for it.
    expect(onWorkspaceChanged).toHaveBeenCalledTimes(action === 'handoff' ? 1 : 0);
    expect(screen.onReady).toHaveBeenCalledTimes(action === 'handoff' ? 0 : 1);
    if (action === 'handoff') return expect(client.saveGuidedSession).not.toHaveBeenCalled();
    const target = [{ workspace_path: '/repo' }, { path: '/repo', generation }];
    // An owned write carries the loaded revision; another generation is written directly, never from this session.
    expect(client.saveGuidedSession.mock.calls).toEqual(generation === 2 ? [target] : saved === '/repo' ? [] : [[...target, 2]]);
  });

  test.each([true, false])('an automatic step paused while the path saves continues once (resumed before the receipt: %s)', async resumed => {
    const client = projectSession({ ...sessionFor('/repo', ''), workspace_path: null });
    const receipt = deferNext<GuidedSession>(client.saveGuidedSession);
    const screen = await mountSetup(client, vi.fn(), { autoContinue: true });
    await screen.rerender({ autoContinue: false });
    if (resumed) await screen.rerender({ autoContinue: true });
    await act(async () => receipt.resolve(sessionFor('/repo', '')));
    expect(screen.onReady).toHaveBeenCalledTimes(resumed ? 1 : 0);
    await screen.rerender({ autoContinue: true });
    expect(screen.onReady).toHaveBeenCalledOnce();
    expect(client.saveGuidedSession).toHaveBeenCalledOnce();
  });

  test('a conflict while saving the owned path keeps the wizard where it is and is not retried', async () => {
    const client = projectSession({ ...sessionFor('/old', ''), revision: 2 });
    client.saveGuidedSession.mockRejectedValueOnce(new ApiError(409, 'Session updated elsewhere', { code: 'SESSION_CONFLICT' }));
    const screen = await mountSetup(client, vi.fn(), { autoContinue: true });
    expect(screen.container.textContent).toContain('Session updated elsewhere');
    expect(client.saveGuidedSession).toHaveBeenCalledOnce();
    expect(screen.onReady).not.toHaveBeenCalled();
  });

  test('a supplied parent session flushes queued writes before switching and reports the persisted workspace', async () => {
    const { client, calls: events } = sessionBackedApi();
    const screen = await mountSetup(client, vi.fn(), {
      guidedSession: {
        ...parentSession('# Old draft'),
        save: vi.fn((patch: GuidedSessionPatch) => { events.push(`save:${patch.workspace_path}`); }),
        flush: vi.fn(async () => { events.push('flush'); return sessionFor('/repo', '# Old draft'); }),
      },
      onWorkspaceChanged: (info) => events.push(`changed:${info.path}`),
    });
    expect(client.getGuidedSession).not.toHaveBeenCalled();
    await screen.click(screen.button(setup.pickFolder));
    expect(events).toEqual(['flush', 'browse', 'save:/next', 'flush', 'changed:/next']);
  });

  test.each([['/next', false], ['/repo', true]])('opening %s starts a fresh scan the previous one cannot overwrite', async (path, ready) => {
    const { api, ...screen } = await mountSetup(setupApi(['installed_unauthenticated', 'missing']));
    const selection = deferNext<WorkspaceInfo>(api.selectWorkspace);
    await screen.click(screen.button(MESSAGES.en.guided.setup.login));
    await applyFolder(screen, path);
    const oldScan = deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
    api.scanCliRegistry.mockResolvedValueOnce(scanResponse(['missing', ready ? 'ready' : 'missing']));
    await act(async () => screen.focus());
    await act(async () => { selection.resolve({ ...repo, path }); });
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(3);
    const shows = (name: string) => screen.container.find('*', (node) => node.className === name) !== undefined;
    expect(shows('cli-summary-bar')).toBe(ready);
    await act(async () => { oldScan.resolve(scanResponse([ready ? 'missing' : 'ready', 'missing'])); });
    expect(shows('cli-summary-bar')).toBe(ready);
    expect(shows('guided-setup__drivers')).toBe(!ready);
  });

  test.each(['manual', 'before', 'after', 'edited'])('path failure survives losing recent paths: %s', async timing => {
    const { api, ...screen } = await mountSetup(setupApi(['ready', 'missing']));
    const selection = deferNext<WorkspaceInfo>(api.selectWorkspace);
    const loseHistory = () => screen.rerender({ recentPaths: undefined });
    expect(screen.container.textContent).not.toContain(setup.resetPath);
    const target = timing === 'manual' ? '/edited/path' : await chooseRecent(screen);
    if (timing === 'manual') await typePath(screen, target);
    expect(propsOf(pathField(screen)).value).toBe(target);
    expect(screen.container.textContent).toContain(setup.resetPath);
    await screen.click(screen.button(setup.applyPath));
    expect(api.selectWorkspace).toHaveBeenCalledWith(target);
    if (timing === 'edited') await typePath(screen, '/next');
    if (timing === 'before') await loseHistory();
    await act(async () => selection.reject(new Error('Missing folder')));
    const card = screen.container.find('*', node => node.className === 'guided-setup__card')!;
    if (timing === 'after') {
      expect(card.textContent).toContain('Missing folder');
      await loseHistory();
    }
    if (timing !== 'edited') expect(card.textContent).toContain('Missing folder');
    if (timing === 'manual') await screen.click(screen.button(setup.resetPath));
    else if (timing !== 'edited') await typePath(screen, '/next');
    expect(card.textContent).not.toContain('Missing folder');
    expect(propsOf(pathField(screen)).value).toBe(timing === 'manual' ? repo.path : '/next');
    if (timing === 'manual') expect(screen.container.textContent).not.toContain(setup.resetPath);
  });

  test.each(['/edited/path', '/next'])('a typed path %s holds actions until the folder is reset or opened', async path => {
    const { api, ...screen } = await mountSetup(setupApi(path === '/next' ? ['missing', 'ready'] : ['ready', 'missing']));
    expect(screen.container.textContent).not.toContain(setup.resetPath);
    await typePath(screen, path);
    expect(propsOf(pathField(screen)).value).toBe(path);
    expect(screen.container.textContent).toContain(setup.resetPath);
    expect(propsOf(screen.button(setup.useLineup)).disabled).toBe(true);
    expect(propsOf(screen.button(setup.applyPath))['data-primary']).toBe('true');
    // Said under the path field and again beside the button it holds.
    expect(screen.container.textContent!.split(setup.pathPending.replace('{path}', repo.path))).toHaveLength(3);

    await screen.click(screen.button(setup.resetPath));
    expect(propsOf(pathField(screen)).value).toBe(repo.path);
    expect(screen.container.textContent).not.toContain(setup.resetPath);
    expect(propsOf(screen.button(setup.useLineup)).disabled).toBe(false);

    await applyFolder(screen);
    expect(api.selectWorkspace).toHaveBeenCalledExactlyOnceWith('/next');
    await screen.click(screen.button(setup.useLineup));
    expect(screen.onReady).toHaveBeenCalledOnce();
  });

  test('typing a path while the first scan runs stops the automatic step into the current project', async () => {
    const api = setupApi(['missing', 'ready']);
    const scan = deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
    const screen = await mountSetup(api, vi.fn(), { autoContinue: true });
    await typePath(screen, '/next');
    await act(async () => { scan.resolve(scanResponse(['missing', 'ready'])); });
    expect(screen.onReady).not.toHaveBeenCalled();
  });
});

const readinessFor = ({ scan, lineup: recommended }: CliRegistryScanResponse, overrides: Partial<Setup.SetupReadinessInput> = {}): Setup.SetupReadinessInput => ({
  workspace: repo, drivers: [dsh, claudeDriver], scan, recommended, ...overrides,
});
describe('workspaceReadiness', () => {
  const scanned = scanResponse(['missing', 'ready']);
  const input = (overrides?: Partial<Setup.SetupReadinessInput>) => readinessFor(scanned, overrides);

  test.each(['workspace', 'scan', 'recommended'])('no verdict without %s', field => {
    expect(Setup.workspaceReadiness(input({ [field]: null }))).toBeNull();
  });

  test.each<Record<string, string> | undefined>([undefined, { critical_executor: 'claude_sub' }, {}])('ready with roles %j', roles => {
    expect(Setup.workspaceReadiness(input(), roles)).toEqual({ state: 'ready', reasons: [] });
  });

  test.each([
    [noHistory, scanned, ['no_git']],
    [{ ...repo, has_commits: false }, scanResponse(['missing', 'installed_unauthenticated']), ['no_commits', 'no_team']],
  ] as const)('blocked workspace %j', (workspace, result, codes) => {
    expect(Setup.workspaceReadiness(readinessFor(result, { workspace }))).toEqual({ state: 'blocked', reasons: codes.map(code => ({ code })) });
  });

  test('partly ready: a team can run, but a tool the chosen team uses is not ready', () => {
    expect(Setup.workspaceReadiness(input(), { tactical_planner: 'dsh_opencode', critical_executor: 'claude_sub' }))
      .toEqual({ state: 'partial', reasons: [{ code: 'tools_unavailable', providers: ['dsh_opencode'] }] });
  });
});

describe('GuidedSetupStep readiness for the workbench', () => {
  type Rechecked = Awaited<ReturnType<Setup.SetupReadinessReport['recheck']>>;
  const opus = model('claude-opus-5-5', ['claude_sub'], 'flagship', 1);
  const sonnet = model('claude-sonnet-5-5', ['claude_sub'], 'standard', 2);
  const readyApi = <T extends object>(services: T) => ({ ...setupApi(['ready', 'ready']), ...services });
  const startCheck = ({ recheck }: Setup.SetupReadinessReport, mode?: 'launch') => act(async () => ({ recheck, stale: recheck(mode) }));
  const delayedRead = <T, U>(initial: T, next: Promise<U>) =>
    vi.fn<() => Promise<T | U>>().mockImplementationOnce(async () => initial).mockImplementationOnce(() => next);
  const channelText = (screen: Screen, part: 'models' | 'window') => byAttr(screen, `data-channel-${part}`, 'claude_sub')?.textContent;

  function failRegistry(api = setupApi(['missing', 'ready'])) {
    api.getCliRegistry.mockRejectedValueOnce(new Error('Registry unavailable'));
    return api;
  }
  const sessionForRepo = (bound = true) => ({
    ...parentSession(), workspace: bound ? { path: repo.path, generation: 3 } : undefined,
  });

  test.each(['resolve', 'reject', 'retry', 'prereq', 'GET resolve', 'GET reject', 'GET failure'])('a superseded install scan cannot undo readiness (%s)', async outcome => {
    const prereq = outcome === 'prereq';
    const guidedSession = sessionForRepo();
    const { api, screen, reports } = await mountReporting(prereq ? prereqApi() : undefined, { guidedSession });
    if (!prereq) await screen.click(screen.button(MESSAGES.en.guided.m3.cliSummary.details));
    const old = deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
    const install = outcome.startsWith('GET') && deferNext<CliInstallResult>(api.installCli);
    await openInstall(screen, { label: prereq ? 'Install Node.js' : 'Install', confirm: true });
    const latest = scanResponse(['ready', 'ready']);
    api.scanCliRegistry.mockResolvedValueOnce(latest);
    const rescan = () => screen.button(MESSAGES.en.guided.setup.rescan);
    const retry = outcome === 'retry' || outcome === 'GET failure';
    const info = deferNext<WorkspaceInfo>(api.getWorkspaceInfo);
    const { stale } = await startCheck(reports.at(-1)!);
    if (install) {
      await act(async () => install.resolve(installResult()));
      expect(api.scanCliRegistry).toHaveBeenCalledTimes(2);
    }
    const result = await act(async () => {
      if (retry) info.reject(new Error('offline'));
      else info.resolve(repo);
      return stale;
    });
    if (retry) {
      expect(result).toBeNull();
      await screen.rerender({ retryCheck: reports.at(-1)!.recheck });
      expect(propsOf(rescan()).disabled).toBe(false);
      await screen.click(rescan());
      expect(api.getWorkspaceInfo).toHaveBeenCalledTimes(3);
      await screen.rerender({});
    } else expect(result?.scan).toEqual(latest.scan);
    if (prereq) await screen.click(screen.button(MESSAGES.en.guided.m3.cliSummary.details));
    expect(reports.at(-1)!.checking).toBe(false);
    const proceed = screen.button(MESSAGES.en.guided.setup.useLineup);
    expect(propsOf(proceed).disabled).toBe(false);
    expect(propsOf(rescan()).disabled).toBe(false);
    const saving = install && deferNext<GuidedSession>(guidedSession.flush);
    if (saving) await screen.click(proceed);
    await act(async () => outcome.endsWith('reject') ? old.reject(new Error('offline')) : old.resolve(scanResponse(['missing', 'ready'])));
    if (saving) {
      expect(reports.at(-1)!.checking).toBe(true);
      await act(async () => saving.resolve(guidedSession.session));
      expect(screen.onReady).toHaveBeenCalledOnce();
    }
    expect(reports.at(-1)!.checking).toBe(false);
    expect(reports.at(-1)!.input.scan).toEqual(latest.scan);
    expect(screen.container.textContent).toContain(MESSAGES.en.guided.setup.scanSummary(2, 2));
    expect(dshCard(screen).textContent).not.toContain(MESSAGES.en.guided.setup.needsLogin);
  });

  test.each([true, false])('accepting a team across two checks remembers a visible block (%s)', async blocked => {
    const saved = deferred<void>();
    const accept = vi.fn(() => saved.promise);
    const { api, reports, screen } = await mountReporting(undefined, { firstUse: 'first', onAcceptRecommendation: accept });
    await screen.click(screen.button(MESSAGES.en.guided.m3.lineup.firstUse.accept));
    api.getWorkspaceInfo.mockResolvedValueOnce({ ...repo, has_commits: !blocked });
    for (const state of [blocked ? 'blocked' : 'ready', 'ready']) {
      await act(async () => { await reports.at(-1)!.recheck(); });
      expect(Setup.workspaceReadiness(reports.at(-1)!.input)?.state).toBe(state);
    }
    await act(async () => saved.resolve());
    expect(accept).toHaveBeenCalledOnce();
    expect(screen.onReady).toHaveBeenCalledTimes(blocked ? 0 : 1);
  });

  test.each([
    'install', 'switched', 'check', 'launch', 'check bound', 'launch bound',
    'check requested bound', 'launch requested', 'check prereq bound', 'check prereq', 'launch prereq', 'check requested after',
  ])('focus during %s respects the current probe', async mode => {
    const bound = mode.endsWith('bound');
    const prereq = mode.includes('prereq');
    const api = prereq ? prereqApi() : setupApi(['missing', 'installed_unauthenticated']);
    api.getWorkspaceInfo.mockResolvedValue(bound ? repo : boundRepo);
    const { screen, reports } = await mountReporting(api);
    const delayed = (prereq || mode.includes('requested')) && deferNext<CliLoginResult | CliInstallResult>(prereq ? api.installCli : api.loginCli);
    if (prereq) await openInstall(screen, { label: 'Install Node.js', confirm: true });
    else await screen.click(screen.button(MESSAGES.en.guided.setup.login));
    if (delayed && !prereq) await act(async () => screen.focus());
    const conflict = new ApiError(409, 'changed', { code: 'WORKSPACE_CHANGED' });
    const pending = deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
    const after = mode.endsWith('after');
    const ready = scanResponse(['ready', after ? 'installed_unauthenticated' : 'ready']);
    if (mode === 'install' || mode === 'switched') {
      const command = deferNext<CliInstallResult>(api.installCli);
      await openInstall(screen, { confirm: true });
      await act(async () => screen.focus());
      const direct = deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
      await act(async () => command.resolve(installResult()));
      expect(api.scanCliRegistry).toHaveBeenCalledTimes(3);
      if (mode === 'switched') {
        api.getWorkspaceInfo.mockResolvedValueOnce(repo);
        api.scanCliRegistry.mockResolvedValueOnce(ready);
        await act(reports.at(-1)!.recheck);
      }
      await act(async () => direct.reject(conflict));
      await act(async () => pending.resolve(ready));
    } else {
      api.getWorkspaceInfo.mockResolvedValueOnce(bound ? boundRepo : repo);
      const launch = mode.startsWith('launch');
      const { stale: check } = await startCheck(reports.at(-1)!, launch ? 'launch' : undefined);
      await act(async () => screen.focus());
      if (delayed && !after) await act(async () => delayed.resolve(prereq ? installResult({ id: 'node' }) : loginResult()));
      const signal = launch ? undefined : expect.any(AbortSignal);
      const args = bound ? [signal, identity] : launch ? [] : [signal];
      expect(api.scanCliRegistry.mock.calls.slice(1)).toEqual([['/repo', true, ...args]]);
      // Installing a prerequisite after the check started needs one fresh probe in that same check.
      if (prereq && !bound) api.scanCliRegistry.mockResolvedValueOnce(ready);
      await act(async () => bound ? pending.reject(conflict) : pending.resolve(prereq ? scanResponse(['missing', 'missing']) : ready));
      if (bound) expect(await check).toBeNull();
      else expect((await check)?.scan).toEqual(ready.scan);
      if (prereq) {
        const [, first, ...repeated] = api.scanCliRegistry.mock.calls;
        expect(repeated).toEqual(bound ? [] : [first]);
      }
      if (after && delayed) {
        api.scanCliRegistry.mockResolvedValueOnce(ready);
        await act(async () => delayed.resolve(loginResult()));
        expect(api.scanCliRegistry).toHaveBeenLastCalledWith('/repo', true);
      }
    }
    const blocked = bound || mode === 'install';
    expect(reports.at(-1)!.input.scan).toEqual(blocked ? null : ready.scan);
    if (blocked) expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.setup.useLineup);
    expect(screen.onReady).not.toHaveBeenCalled();
  });

  test('reports what readiness is computed from, and Continue follows the same verdict', async () => {
    const { api, screen, reports } = await mountReporting(firstFolder({ ...repo, has_commits: false }));
    const first = reports.at(-1)!;
    expect(first.checking).toBe(false);
    expect(Setup.workspaceReadiness(first.input)).toEqual({ state: 'blocked', reasons: [{ code: 'no_commits' }] });
    expect(propsOf(screen.button(MESSAGES.en.guided.setup.useLineup)).disabled).toBe(true);

    const fresh = await act(first.recheck);
    expect(api.getWorkspaceInfo).toHaveBeenCalledTimes(2);
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(2);
    expect(Setup.workspaceReadiness(fresh!)).toEqual({ state: 'ready', reasons: [] });
    expect(Setup.workspaceReadiness(reports.at(-1)!.input)).toEqual({ state: 'ready', reasons: [] });
    expect(propsOf(screen.button(MESSAGES.en.guided.setup.useLineup)).disabled).toBe(false);
  });

  test.each([false, true])('reports checking until the first folder read (supersede initial scan: %s)', async supersede => {
    const api = setupApi(['missing', 'ready']);
    const info = deferNext<WorkspaceInfo>(api.getWorkspaceInfo);
    const initial = supersede && deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
    const { reports } = await mountReporting(api);
    expect(reports.length).toBeGreaterThan(0);
    expect(reports.every((report) => report.checking)).toBe(true);
    await act(async () => { info.resolve(repo); });
    if (initial) {
      await act(async () => { await reports.at(-1)!.recheck(); });
      await act(async () => initial.resolve(scanResponse(['missing', 'missing'])));
    }
    expect(reports.at(-1)!.checking).toBe(false);
    expect(Setup.workspaceReadiness(reports.at(-1)!.input)?.state).toBe('ready');
  });

  test.each(['/next', '/beta'])('an unversioned recheck after a folder switch takes the latest path %s', async path => {
    const { api, screen, reports } = await mountReporting();
    await applyFolder(screen);
    const scan = deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
    await screen.click(screen.button(MESSAGES.en.guided.m3.cliSummary.rescan));
    expect(api.scanCliRegistry).toHaveBeenLastCalledWith('/next', true, expect.objectContaining({ aborted: false }));
    expect(reports.at(-1)!.waiting).toBe('tools');
    api.getWorkspaceInfo.mockResolvedValue({ ...repo, path });
    const fresh = await act(reports.at(-1)!.recheck);
    expect(fresh?.workspace?.path).toBe(path);
    expect(api.scanCliRegistry).toHaveBeenLastCalledWith(path, true, expect.any(AbortSignal));
    await act(async () => scan.resolve(scanResponse(['missing', 'missing'])));
    expect(reports.at(-1)!.input.scan).toEqual(fresh!.scan);
    expect(Setup.workspaceReadiness(fresh!)?.state).toBe('ready');
  });

  test('a bound workspace rejects a different project on the very first check', async () => {
    const guidedSession = sessionForRepo();
    const { api, reports } = await mountReporting(firstFolder({ ...repo, path: '/beta', generation: 4 }), { guidedSession });
    expect(api.scanCliRegistry).not.toHaveBeenCalled();
    expect(reports.at(-1)!.input.workspace).toBeNull();
    expect((await act(reports.at(-1)!.recheck))?.workspace).toEqual(repo);
  });

  test.each([false, true])('a full recheck stays on its session workspace after an initial failure: %s', async failed => {
    const owner = { ...repo, generation: 3 };
    const client = projectSession(sessionFor('/repo', ''), owner, owner);
    if (failed) failRegistry(client);
    const { reports } = await mountReporting(client);
    if (failed) {
      expect(reports.at(-1)!.checking).toBe(false);
      expect(Setup.workspaceReadiness(reports.at(-1)!.input)).toBeNull();
    }
    const check = () => act(reports.at(-1)!.recheck);
    for (const moved of [{ path: '/beta', generation: undefined }, { path: '/beta', generation: 4 }, { generation: 5 }]) {
      client.getWorkspaceInfo.mockResolvedValueOnce({ ...owner, ...moved });
      expect(await check()).toBeNull();
      expect(client.scanCliRegistry).toHaveBeenCalledTimes(failed ? 0 : 1);
      expect(reports.at(-1)!.input.workspace).toEqual(failed ? null : owner);
    }
    expect((await check())?.workspace).toEqual(owner);
    expect(client.scanCliRegistry).toHaveBeenLastCalledWith(repo.path, true, expect.any(AbortSignal), { path: repo.path, generation: 3 });
    client.getWorkspaceInfo.mockResolvedValueOnce(repo);
    expect((await check())?.workspace).toEqual(repo);
    expect(client.scanCliRegistry).toHaveBeenLastCalledWith(repo.path, true, expect.any(AbortSignal));
    client.scanCliRegistry.mockRejectedValueOnce(new ApiError(409, 'changed', { code: 'WORKSPACE_CHANGED' }));
    expect(await check()).toBeNull();
    expect(Setup.workspaceReadiness(reports.at(-1)!.input)).toBeNull();
  });

  test.each([
    ['getWorkspaceInfo', 'getCliRegistry', 'rescan'], ['getWorkspaceInfo', 'getCliRegistry', 'recheck'],
    ['getCliRegistry', 'getWorkspaceInfo', 'rescan'], ['getCliRegistry', 'getWorkspaceInfo', 'recheck'],
  ] as const)('a first load that failed on %s, then on %s, is completed by %s', async (first, second, action) => {
    const last_used = { roles: sixRoles, model_overrides: { bulk_worker: 'claude_sub:claude-opus-5-5@medium' } };
    const api = Object.assign(prereqApi(), {
      getRoles: vi.fn(async () => ({ providers: { claude_sub: {} } })),
      getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used })),
    });
    const scanned = scanResponse(['prereq_missing', 'ready'], { prereq_missing: ['node'] });
    api.scanCliRegistry.mockResolvedValue(scanned);
    api.getLineupProfiles.mockReturnValueOnce(new Promise(() => {}));
    api[first].mockRejectedValueOnce(new Error('First read failed'));
    const onFirstUseRead = vi.fn();
    const { screen, reports } = await mountReporting(api, { autoContinue: true, onFirstUseRead });
    let fresh: Rechecked = null;
    const retry = () => action === 'rescan' ? screen.click(screen.button(MESSAGES.en.guided.setup.rescan))
      : act(async () => { fresh = await reports[0].recheck(); });
    expect(screen.container.textContent).toContain('First read failed');

    api[second].mockRejectedValueOnce(new Error('Second read failed'));
    await retry();
    expect(screen.container.textContent).toContain('Second read failed');
    expect(reports.at(-1)!.checking).toBe(false);
    expect(fresh).toBeNull();
    expect(api.scanCliRegistry).not.toHaveBeenCalled();
    expect(screen.onReady).not.toHaveBeenCalled();

    await retry();
    expect(screen.container.textContent).not.toContain('read failed');
    expect(api.scanCliRegistry.mock.calls).toEqual([['/repo', true, expect.any(AbortSignal)]]);
    expect(propsOf(pathField(screen)).value).toBe('/repo');
    const complete = readinessFor(scanned, { configuredProviders: ['claude_sub'] });
    expect(reports.at(-1)).toMatchObject({ checking: false, input: complete });
    if (action === 'recheck') expect(fresh).toEqual(complete);
    expect(onFirstUseRead).toHaveBeenLastCalledWith('configured');
    expect(screen.onReady).toHaveBeenCalledOnce();
    expect(screen.onReady.mock.calls[0][0].model_overrides.bulk_worker).toBe(last_used.model_overrides.bulk_worker);
    await screen.click(screen.button(MESSAGES.en.guided.m3.cliSummary.details));
    expect(dshCard(screen).textContent).toContain('Download Node.js');

    // Complete now: a rescan is only a scan again.
    await screen.click(screen.button(MESSAGES.en.guided.setup.rescan));
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(2);
    expect([api.getWorkspaceInfo, api.getCliRegistry, api.getLineupProfiles].map((read) => read.mock.calls.length)).toEqual([3, 3, 3]);
  });

  test.each(['GET', 'POST', 'recheck', 'saved key'].flatMap(newer => ['resolve', 'reject'].map(ending => [ending, newer])))(
    'a retry that %ss late, after a %s replaced it, changes nothing, and a typed path waits for the user', async (ending, newer) => {
    const api = withKeys();
    const loaded = newer === 'GET' || newer === 'POST';
    if (!loaded) api.getWorkspaceInfo.mockRejectedValueOnce(new Error('Folder unavailable'));
    const { screen, reports } = await mountReporting(api, { autoContinue: !loaded, onToast: vi.fn() });
    const post = newer === 'POST';
    const late = deferNext<CliRegistryScanResponse | WorkspaceInfo>(post ? api.scanCliRegistry : api.getWorkspaceInfo);
    await typePath(screen, '/typed');
    const { recheck, stale } = await startCheck(reports.at(-1)!);
    const [signal] = api.getWorkspaceInfo.mock.lastCall!;
    if (post) expect(api.scanCliRegistry.mock.lastCall![2]).toBe(signal);
    if (newer !== 'saved key') await act(async () => { await recheck(); });
    else await saveKey(screen, 'DEEPSEEK_API_KEY', 'sk-new');
    expect(signal.aborted).toBe(true);
    expect(api.scanCliRegistry.mock.lastCall![2].aborted).toBe(false);
    expect(Setup.workspaceReadiness(reports.at(-1)!.input)?.state).toBe('ready');
    await act(async () => {
      if (ending === 'resolve') late.resolve(post ? scanResponse(['missing', 'missing']) : { ...repo, path: '/old' });
      else late.reject(new Error('Late failure'));
      expect(await stale).toBeUndefined();
    });
    expect(reports.at(-1)!.input.workspace).toEqual(repo);
    expect(Setup.workspaceReadiness(reports.at(-1)!.input)?.state).toBe('ready');
    if (loaded) expect(api.scanCliRegistry).toHaveBeenCalledTimes(post ? 3 : 2);
    else expect(api.scanCliRegistry.mock.calls).toEqual([['/repo', true, expect.any(AbortSignal)]]);
    expect(screen.container.textContent).not.toContain('Late failure');
    expect(propsOf(pathField(screen)).value).toBe('/typed');
    expect(api.selectWorkspace).not.toHaveBeenCalled();
    expect(screen.onReady).not.toHaveBeenCalled();
  });

  test.each(['success', 'failure', 'pending scan'])('legacy switch retires the previous GET: %s', async stage => {
    const { client, calls } = sessionBackedApi();
    const { screen, reports } = await mountReporting(client);
    const browse = client.browseWorkspace.getMockImplementation()!;
    const pick = deferNext<Awaited<ReturnType<typeof browse>>>(client.browseWorkspace);
    await screen.click(screen.button(MESSAGES.en.guided.setup.pickFolder));
    const old = deferNext<WorkspaceInfo>(client.getWorkspaceInfo);
    const { stale } = await startCheck(reports.at(-1)!);
    const scan = deferNext<CliRegistryScanResponse>(client.scanCliRegistry);
    const next = scanResponse(['ready', 'ready']);
    await act(async () => pick.resolve(await browse()));
    if (stage !== 'pending scan') await act(async () => scan.resolve(next));
    await act(async () => {
      if (stage === 'failure') old.reject(new Error('Late failure'));
      else old.resolve(repo);
      expect(await stale).toBeUndefined();
    });
    expect(reports.at(-1)!.checking).toBe(stage === 'pending scan');
    if (stage === 'pending scan') expect(screen.container.textContent).toContain(MESSAGES.en.guided.setup.browsing);
    if (stage === 'pending scan') await act(async () => scan.resolve(next));
    expect(calls).toEqual(['browse', 'save:/next:/next']);
    expect(client.scanCliRegistry.mock.calls).toEqual([['/repo', false, expect.any(AbortSignal)], ['/next']]);
    expect(reports.at(-1)).toMatchObject({ checking: false, input: { workspace: { path: '/next' }, scan: next.scan } });
    expect(propsOf(pathField(screen)).value).toBe('/next');
    expect(screen.container.textContent).not.toContain('Late failure');
  });

  test.each([
    'folder', 'scan', 'unmount', 'switch failure', 'unmount failure', 'bound switch failure', 'bound unmount failure',
  ])('drops a replaced retry (%s)', async stage => {
    const failed = stage.endsWith('failure');
    const unmount = stage.includes('unmount');
    const initial = stage.startsWith('bound') ? firstFolder(boundRepo) : undefined;
    const { api, screen, reports } = await mountReporting(failed ? initial : failRegistry());
    if (!failed) {
      expect(reports.at(-1)!.checking).toBe(false);
      expect(Setup.workspaceReadiness(reports.at(-1)!.input)).toBeNull();
    }
    const pending = deferNext<CliRegistryScanResponse | WorkspaceInfo>(stage === 'scan' ? api.scanCliRegistry : api.getWorkspaceInfo);
    const { recheck, stale } = await startCheck(reports.at(-1)!);
    if (unmount) await screen.unmount();
    await act(async () => {
      if (!unmount && !failed) dispatchWorkspaceChanged({ path: '/other', generation: 2 });
      if (!unmount) dispatchWorkspaceChanged({ path: '/repo', generation: failed ? 2 : 3 });
      if (failed) pending.reject(new Error('Late failure'));
      else pending.resolve(stage === 'scan' ? scanResponse(['ready', 'ready']) : repo);
      expect(await stale).toBeUndefined();
    });
    expect(screen.container.textContent).not.toContain('Late failure');
    expect(api.getWorkspaceInfo.mock.lastCall![0].aborted).toBe(true);
    if (failed && !unmount) {
      const next = { ...repo, generation: 2 };
      api.getWorkspaceInfo.mockResolvedValueOnce(next);
      expect((await act(recheck))?.workspace).toEqual(next);
    }
    if (failed) return;
    expect(reports.at(-1)!.input.scan).toBeNull();
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(stage === 'scan' ? 1 : 0);
    if (stage === 'unmount') return;
    const fresh = await act(recheck);
    expect(Setup.workspaceReadiness(fresh!)?.state).toBe('ready');
  });

  test.each(['key', 'settings', 'switch', 'key failure', 'settings failure', 'check failed'])('first acceptance survives refresh: %s', async source => {
    const save = vi.fn<(team: RecommendedLineup) => Promise<void>>().mockResolvedValue(undefined);
    const { api, screen, reports } = await mountReporting(withKeys(), { firstUse: 'first', onToast: vi.fn(), onAcceptRecommendation: save });
    const pending = deferNext<void>(save);
    await screen.click(screen.button(MESSAGES.en.guided.m3.lineup.firstUse.accept));
    api.scanCliRegistry.mockResolvedValue({ ...scanResponse(['ready', 'ready']), lineup: teamOf(everyRole(sixRoles, 'dsh_opencode')) });
    if (source === 'check failed') api.getWorkspaceInfo.mockRejectedValueOnce(new Error('Folder unavailable'));
    if (source.startsWith('settings') || source === 'check failed') await act(reports.at(-1)!.recheck);
    else await saveKey(screen, 'DEEPSEEK_API_KEY', 'sk-new');
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(source === 'check failed' ? 1 : 2);
    if (source === 'switch') dispatchWorkspaceChanged({ path: '/other', generation: 2 });
    if (source.endsWith('failure')) {
      await act(async () => pending.reject(new Error('Save failed')));
      expect(screen.container.textContent).toContain(MESSAGES.en.guided.m3.lineup.firstUse.failed);
      await screen.click(screen.button(MESSAGES.en.guided.m3.lineup.firstUse.accept));
      expect(save).toHaveBeenCalledTimes(2);
    } else await act(async () => pending.resolve());
    expect(screen.onReady.mock.calls).toEqual(source === 'switch' || source === 'check failed' ? [] : [save.mock.calls.at(-1)]);
    if (source === 'check failed') {
      await typePath(screen, '/unconfirmed');
      await act(reports.at(-1)!.recheck);
      expect(screen.onReady).not.toHaveBeenCalled();
      await typePath(screen, repo.path);
      expect(screen.onReady.mock.calls).toEqual([save.mock.calls[0]]);
    }
  });

  test.each([
    ['auto', false], ['manual', false], ['continue', false],
    ['auto', true], ['manual', true], ['continue', true], ['legacy initial', true], ['legacy refresh', true],
  ] as const)('a successful check during %s folder save completes entry once (paused: %s)', async (action, paused) => {
    const guidedSession = sessionForRepo(action.startsWith('legacy'));
    const saved = deferNext<GuidedSession>(guidedSession.flush);
    const manual = vi.fn();
    const configure = Boolean(guidedSession.workspace) || action === 'manual';
    const api = setupApi(['missing', 'ready']);
    const versioned = { ...repo, ...guidedSession.workspace };
    if (action === 'legacy refresh') api.getWorkspaceInfo.mockResolvedValueOnce(versioned);
    const { screen, reports } = await mountReporting(api, { guidedSession, autoContinue: action === 'auto',
      firstUse: configure ? 'first' : undefined, onConfigureManually: manual });
    const { lineup } = MESSAGES.en.guided.m3;
    if (action !== 'auto') await screen.click(screen.button(configure ? lineup.firstUse.manual : MESSAGES.en.guided.setup.useLineup));
    expect(guidedSession.flush).toHaveBeenCalledOnce();
    if (action === 'legacy initial') api.getWorkspaceInfo.mockResolvedValueOnce(versioned);
    await act(reports.at(-1)!.recheck);
    expect(screen.onReady).not.toHaveBeenCalled();
    if (paused) await screen.rerender({ handoffPaused: () => true });
    await act(async () => saved.resolve(guidedSession.session));
    if (paused) {
      expect(screen.onReady).not.toHaveBeenCalled();
      expect(manual).not.toHaveBeenCalled();
      await screen.rerender({});
    }
    expect(screen.onReady).toHaveBeenCalledOnce();
    expect(manual).toHaveBeenCalledTimes(configure ? 1 : 0);
  });

  test.each([true, false])('a saved key retries the failed initial read after switching (browse: %s)', async browse => {
    const api = withKeys(failRegistry(setupApi(['missing', 'ready'], boundRepo)));
    const pending = deferNext<WorkspaceInfo>(api.selectWorkspace);
    const browseWorkspace = async () => ({ cancelled: true, path: null, workspace: await pending.promise });
    const { screen } = await mountReporting(Object.assign(api, { browseWorkspace }), { onToast: vi.fn() });
    if (browse) await screen.click(screen.button(MESSAGES.en.guided.setup.pickFolder));
    else await applyFolder(screen);
    await saveKey(screen, 'DEEPSEEK_API_KEY', 'sk-new');
    await act(async () => browse ? pending.resolve(repo) : pending.reject(new Error('Cannot open folder')));
    expect(screen.container.textContent).not.toMatch(/TypeError|Cannot destructure|Cannot read properties/);
    expect(api.getCliRegistry).toHaveBeenCalledTimes(2);
    expect(api.scanCliRegistry).toHaveBeenCalledExactlyOnceWith(repo.path, true, expect.any(AbortSignal), identity);
  });
  describe.each(['/next', '/repo'])('opening %s', path => {
    test.each([
      'key first', 'scan first', 'source conflict', 'late source', 'switch failed', 'both failed',
    ])('keeps the refresh with the right folder: %s', async order => {
      const late = order === 'late source';
      const login = late || order === 'source conflict' || order === 'both failed';
      const target = { path, generation: 2 };
      const api = setupApi(login ? ['installed_unauthenticated', 'missing'] : ['missing', 'ready'], boundRepo);
      const getModelCatalog = vi.fn(async () => catalogOf(false, opus));
      const keys = withKeys(api);
      const { screen, reports } = await mountReporting(late ? api : Object.assign({}, keys, { getModelCatalog }), { onToast: vi.fn() });
      if (login) await screen.click(screen.button(MESSAGES.en.guided.setup.login));
      const save = !late && deferNext<CredentialStatus[]>(keys.saveCredentials);
      if (save) await saveKey(screen, 'DEEPSEEK_API_KEY', 'sk-new');
      const selection = deferNext<WorkspaceInfo>(api.selectWorkspace);
      await applyFolder(screen, path);
      const source = login && deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
      if (source) await act(async () => screen.focus());
      const pending = order === 'scan first' && deferNext<CliRegistryScanResponse>(api.scanCliRegistry);
      const selected = () => act(async () => selection.resolve({ ...repo, ...target }));
      if (pending) await selected();
      if (save) await act(async () => save.resolve([]));
      if (source && !late) await act(async () => source.reject(new ApiError(409, 'Old folder changed', { code: 'WORKSPACE_CHANGED' })));
      const failed = order.endsWith('failed');
      const ready = !late || path === repo.path;
      api.scanCliRegistry.mockResolvedValueOnce(scanResponse(['missing', ready ? 'ready' : 'missing']));
      if (failed) await act(async () => selection.reject(new Error('Cannot open folder')));
      else if (pending) await act(async () => pending.resolve(scanResponse(['missing', 'missing'])));
      else await selected();
      expect(api.scanCliRegistry.mock.calls).toEqual([
        [repo.path, false, expect.any(AbortSignal), identity],
        ...(source || failed ? [[repo.path, true, undefined, identity]] : []),
        ...(pending ? [[path, false, undefined, target]] : []),
        ...(failed ? [] : [[path, !late, undefined, target]]),
      ]);
      if (failed) return expect(screen.container.textContent).toContain('Cannot open folder');
      if (late && source) {
        const shows = (name: string) => screen.container.find('*', node => node.className === name) !== undefined;
        expect(shows('cli-summary-bar')).toBe(ready);
        await act(async () => source.resolve(scanResponse([ready ? 'missing' : 'ready', 'missing'])));
        expect(shows('cli-summary-bar')).toBe(ready);
        expect(shows('guided-setup__drivers')).toBe(!ready);
      } else {
        expect(getModelCatalog).toHaveBeenCalledTimes(2);
        expect(screen.container.textContent).not.toContain('Old folder changed');
        expect(reports.some(report => report.input.scan?.drivers.every(entry => entry.status === 'missing'))).toBe(false);
        expect(Setup.workspaceReadiness(reports.at(-1)!.input)?.state).toBe('ready');
      }
    });
  });

  test.each(['GET', 'POST', 'Git first', 'Git last', 'init first', 'init switch', 'commit last', 'commit first', 'init failure'])('%s during a full check', async stage => {
    const ready = boundRepo;
    const api = withKeys(setupApi(['missing', 'ready'], ready));
    const git = stage.includes(' ');
    const direct = git && !stage.startsWith('Git');
    const commit = stage.startsWith('commit');
    const before = direct && !commit ? { ...noHistory, generation: 1 } : { ...ready, is_git_repo: !git || commit, has_commits: false };
    if (direct) api.getWorkspaceInfo.mockResolvedValueOnce(before);
    const { screen, reports } = await mountReporting(api, { onToast: vi.fn() });
    if (!direct) expect(Setup.workspaceReadiness(reports.at(-1)!.input)?.state).toBe('ready');
    const init = direct && deferNext<WorkspaceInfo & { created: boolean }>(api.initGitWorkspace);
    if (init) {
      const setup = MESSAGES.en.guided.setup;
      await screen.click(screen.button(commit ? setup.createFirstCommit : setup.initGit));
      expect(api.initGitWorkspace).toHaveBeenCalledOnce();
      if (stage === 'init switch') {
        dispatchWorkspaceChanged({ path: '/other', generation: 2 });
        await act(async () => init.resolve({ ...ready, created: true }));
        expect(screen.container.textContent).not.toContain(setup.gitEnabledDone);
        expect(reports.at(-1)!.input.workspace).toEqual(before);
        return screen.unmount();
      }
    }
    if (stage !== 'GET') api.getWorkspaceInfo.mockResolvedValueOnce(before);
    const pending = deferNext<CliRegistryScanResponse | WorkspaceInfo>(stage === 'GET' ? api.getWorkspaceInfo : api.scanCliRegistry);
    const { stale: check } = await startCheck(reports.at(-1)!);
    const update = git && deferNext<WorkspaceInfo>(api.getWorkspaceInfo);
    if (init) await act(async () => init.resolve({ ...ready, created: true }));
    else if (git) await act(async () => dispatchWorkspaceReadinessChanged(ready));
    else await saveKey(screen, 'DEEPSEEK_API_KEY', 'sk-new');
    if (update && !stage.endsWith('last')) await act(async () => update.resolve(ready));
    await act(async () => {
      if (stage === 'GET' || stage === 'init failure') pending.reject(new Error('Folder unavailable'));
      else pending.resolve(scanResponse(['missing', 'ready']));
      const result = await check;
      if (stage === 'GET' || stage === 'init failure') expect(result).toBeNull();
      else expect(result?.workspace?.has_commits).toBe(stage.endsWith('first'));
      if (stage === 'POST') expect(api.scanCliRegistry.mock.calls.map(call => call[3])).toEqual([identity, identity, identity]);
    });
    if (update && stage.endsWith('last')) await act(async () => update.resolve(ready));
    if (git) expect(reports.at(-1)!.input.workspace).toEqual(ready);
    if (stage === 'GET' || stage === 'init failure') await screen.rerender({ retryCheck: reports.at(-1)!.recheck });
    else expect(Setup.workspaceReadiness(reports.at(-1)!.input)?.reasons).toEqual(git ? [] : [{ code: 'no_commits' }]);
    expect(propsOf(screen.button(MESSAGES.en.guided.setup.useLineup)).disabled).toBe(!git || stage === 'init failure');
  });

  test.each(['getWorkspaceInfo', 'scanCliRegistry'] as const)('a failed check (%s) needs a full panel retry', async read => {
    const { api, screen, reports } = await mountReporting();
    api[read].mockRejectedValueOnce(new Error('Scan unavailable'));
    const fresh = await act(reports.at(-1)!.recheck);
    expect(fresh).toBeNull();
    expect(screen.container.textContent).toContain('Scan unavailable');
    await screen.rerender({ retryCheck: reports.at(-1)!.recheck });
    expect(propsOf(screen.button(MESSAGES.en.guided.setup.useLineup)).disabled).toBe(true);
    api.getWorkspaceInfo.mockResolvedValueOnce({ ...repo, branch: 'updated' });
    await act(async () => dispatchWorkspaceReadinessChanged({ path: repo.path, generation: 1 }));
    expect(reports.at(-1)!.input.workspace?.branch).toBe('updated');
    expect(propsOf(screen.button(MESSAGES.en.guided.setup.useLineup)).disabled).toBe(true);
    api.getWorkspaceInfo.mockResolvedValueOnce({ ...repo, has_commits: false });
    await screen.click(screen.button(MESSAGES.en.guided.m3.cliSummary.rescan));
    expect(Setup.workspaceReadiness(reports.at(-1)!.input)?.reasons).toEqual([{ code: 'no_commits' }]);
  });

  test('automatic, manual and over-stage confirmation hand on the same team', async () => {
    const { useLineup, nextStepNote, pathPlaceholder } = MESSAGES.en.guided.setup;
    const teams: RecommendedLineup[] = [];
    for (const mode of ['auto', 'manual', 'stage']) {
      const autoContinue = mode === 'auto';
      const continueLabel = mode === 'stage' ? 'Done' : undefined;
      const saveLastUsedLineup = vi.fn(async () => ({ profiles: [], last_used: null }));
      const screen = await mountSetup({ ...setupApi(['missing', 'ready']), saveLastUsedLineup }, vi.fn(), { autoContinue, continueLabel });
      expect(screen.onReady).toHaveBeenCalledTimes(autoContinue ? 1 : 0);
      if (continueLabel) {
        expect(screen.container.textContent).not.toContain(useLineup);
        expect(screen.container.textContent).not.toContain(nextStepNote);
      } else expect(screen.container.textContent).toContain(nextStepNote);
      expect(propsOf(pathField(screen)).placeholder).toBe(pathPlaceholder);
      if (!autoContinue) await screen.click(screen.button(continueLabel ?? useLineup));
      expect(screen.onReady).toHaveBeenCalledOnce();
      expect(saveLastUsedLineup).toHaveBeenCalledOnce();
      teams.push(screen.onReady.mock.calls[0][0]);
      await screen.unmount();
    }
    expect(teams.slice(1)).toEqual([teams[0], teams[0]]);
  });

  test.each(['team', 'history'])('does not continue on its own without %s', async missing => {
    const api = missing === 'team' ? setupApi(['missing', 'missing']) : setupApi(['missing', 'ready'], { ...noHistory });
    const { screen } = await mountReporting(api, { autoContinue: true });
    expect(screen.onReady).not.toHaveBeenCalled();
  });

  test.each(['success', 'no additions', 'version', 'version failure', 'generation', 'unmount', 'key saved', 'key failure',
    'key read', 'key read failure', 'key late'])('checking latest models: %s', async scenario => {
    const getModelCatalog = vi.fn(async () => catalogOf(false,
      { ...opus, context_window: 200_000 }, { ...sonnet, context_window: 400_000 },
    ));
    const fetch = vi.fn<() => Promise<Response>>();
    const response = deferNext<Response>(fetch);
    const onCatalogSynced = vi.fn();
    const api = Object.assign(new BatonApiClient('', fetch), withKeys(setupApi(['ready', 'ready'])), {
      mode: 'local' as const, getModelCatalog, getWorktreePresets: vi.fn(), getRoles: vi.fn(async () => null),
    });
    const sync = vi.spyOn(api, 'syncModelCatalog');
    const screen = await mountSetup(api, vi.fn(), { providersOnly: true, onCatalogSynced, onToast: vi.fn() });
    expect(getModelCatalog).toHaveBeenCalled();
    expect(channelText(screen, 'models')).toBe(MESSAGES.en.settings.providerCards.modelsCount(2));
    expect(channelText(screen, 'window')).toBe(MESSAGES.en.settings.providerCards.contextSummary('200K-400K'));
    expect(api.getWorktreePresets).not.toHaveBeenCalled();
    expect(sync).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
    await screen.click(screen.button(MESSAGES.en.guided.setup.syncModels));
    expect(sync).toHaveBeenCalledExactlyOnceWith(true);
    expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/models/catalog/sync', expect.objectContaining({
      method: 'POST', body: JSON.stringify({ force: true }),
    }));
    const version = scenario.startsWith('version');
    if (version) await screen.rerender({ catalogVersion: 1 });
    if (scenario === 'generation') dispatchWorkspaceChanged({ path: '/repo', generation: 2 });
    if (scenario === 'unmount') await screen.unmount();
    const late = scenario === 'key late' && deferNext<ReturnType<typeof catalogOf>>(getModelCatalog);
    if (scenario.startsWith('key')) {
      if (scenario === 'key saved' || scenario === 'key failure') deferNext(api.scanCliRegistry);
      await saveKey(screen, 'DEEPSEEK_API_KEY', 'sk-new');
      expect(api.scanCliRegistry).toHaveBeenCalledTimes(2);
    }
    const overlap = version || late || scenario.startsWith('key read');
    if (overlap) expect(getModelCatalog).toHaveBeenCalledTimes(2);
    const failed = scenario.endsWith('failure');
    const catalog = catalogOf(false, opus);
    if (!failed) getModelCatalog.mockResolvedValue(catalog);
    const added_count = scenario === 'no additions' ? 0 : 3;
    if (failed) await act(async () => response.reject(new Error('Offline')));
    else await act(async () => response.resolve(Response.json({ ok: true, added_count, catalog })));
    if (late) await act(async () => late.resolve(catalogOf(false, opus, sonnet)));
    if (overlap && !failed) expect(getModelCatalog).toHaveBeenCalledTimes(3);
    const applied = !failed && scenario !== 'generation' && scenario !== 'unmount';
    expect(onCatalogSynced).toHaveBeenCalledTimes(applied ? 1 : 0);
    if (scenario !== 'unmount') expect(channelText(screen, 'models')).toBe(MESSAGES.en.settings.providerCards.modelsCount(applied ? 1 : 2));
    if (failed) expect(screen.container.textContent).toContain(MESSAGES.en.guided.setup.modelsSyncFailed);
    if (applied) expect(screen.container.textContent).toContain(MESSAGES.en.guided.setup.modelsSyncedDone(added_count));
    if (scenario !== 'success' && scenario !== 'no additions') return;
    expect(getModelCatalog).toHaveBeenCalledOnce();
    await screen.click(screen.button(MESSAGES.en.guided.setup.rescan));
    expect(getModelCatalog).toHaveBeenCalledTimes(2);
  });

  test.each([true, false])('preset discovery does not hold the first scan or a workspace switch (deferred: %s)', async deferredScan => {
    const gate = deferred<null>();
    const { api, ...screen } = await mountSetup({
      ...setupApi(['ready', 'ready'], deferredScan ? boundRepo : repo), getWorktreePresets: vi.fn().mockReturnValue(gate.promise),
    }, vi.fn(), { deferInitialScan: deferredScan });
    if (deferredScan) {
      expect(api.scanCliRegistry).not.toHaveBeenCalled();
      await screen.rerender({ deferInitialScan: false });
      expect(api.scanCliRegistry).toHaveBeenCalledExactlyOnceWith(repo.path, false, expect.any(AbortSignal), identity);
    } else expect(api.scanCliRegistry).toHaveBeenCalledExactlyOnceWith(repo.path, false, expect.any(AbortSignal));
    await applyFolder(screen);
    expect(api.getWorktreePresets).toHaveBeenCalledTimes(2);
    expect(screen.container.textContent).toContain(MESSAGES.en.guided.setup.folderSelected);
    await screen.click(screen.button(MESSAGES.en.guided.setup.applyPath));
    expect(api.getWorktreePresets).toHaveBeenCalledTimes(3);
    await screen.unmount();
    gate.resolve(null);
  });

  test('ignores Enter on the workspace path input during IME composition', async () => {
    const { api, ...screen } = await mountSetup(setupApi(['missing', 'ready'], boundRepo));
    await typePath(screen, '/next');
    const onKeyDown = propsOf(pathField(screen)).onKeyDown as (event: object) => void;
    const preventDefault = vi.fn();

    await act(async () => {
      onKeyDown({ key: 'Enter', repeat: true, preventDefault });
      onKeyDown({ key: 'Enter', nativeEvent: { isComposing: true }, preventDefault });
      onKeyDown({ key: 'Enter', keyCode: 229, nativeEvent: { isComposing: false }, preventDefault });
    });
    expect(api.selectWorkspace).not.toHaveBeenCalled();
    expect(preventDefault).not.toHaveBeenCalled();
    await screen.click(screen.button(MESSAGES.en.guided.m3.cliSummary.rescan));
    expect(api.scanCliRegistry).toHaveBeenLastCalledWith(repo.path, true, undefined, identity);
    await act(async () => {
      onKeyDown({ key: 'Enter', keyCode: 13, nativeEvent: { isComposing: false }, preventDefault });
      await Promise.resolve();
    });
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(api.selectWorkspace).toHaveBeenCalledExactlyOnceWith('/next');
  });

  test('updating initialRoles, initialModelOverrides, onFirstUseRead, or locale does not re-run the initial load or CLI scan', async () => {
    const { api, screen, reports } = await mountReporting(undefined, { initialRoles: null, initialModelOverrides: null, onFirstUseRead: vi.fn() });
    const loads = () => [api.getWorkspaceInfo, api.getCliRegistry, api.scanCliRegistry].map((read) => read.mock.calls.length);
    expect(loads()).toEqual([1, 1, 1]);
    expect(reports.at(-1)?.checking).toBe(false);
    const reportsBefore = reports.length;

    for (const locale of ['en', 'zh'] as const) await screen.rerender({
      locale,
      initialRoles: { ...sixRoles },
      initialModelOverrides: { tactical_planner: 'claude_sub:claude-opus-5-5@medium' },
      onFirstUseRead: vi.fn(),
    });

    expect(loads()).toEqual([1, 1, 1]);
    expect(reports.slice(reportsBefore).every((report) => !report.checking)).toBe(true);
  });

  test('reads provider names lightly on entry and after a switch; settings keep the full config', async () => {
    const api = readyApi({
      getRoles: vi.fn().mockResolvedValue({ providers: { codex_sub: {} } }),
      getConfiguredProviders: vi.fn()
        .mockResolvedValueOnce({ providers: { claude_sub: {}, dsh_opencode: {} } })
        .mockResolvedValueOnce({ providers: { dsh_opencode: {} } }),
    });
    const { screen, providers } = await mountReporting(api);
    expect(providers()).toEqual(['claude_sub', 'dsh_opencode']);
    await applyFolder(screen);
    expect(providers()).toEqual(['dsh_opencode']);
    expect(api.getConfiguredProviders).toHaveBeenCalledTimes(2);
    expect(api.getRoles).not.toHaveBeenCalled();
    await screen.unmount();

    const settings = await mountReporting(api, { providersOnly: true });
    expect(settings.providers()).toEqual(['codex_sub']);
    expect(api.getConfiguredProviders).toHaveBeenCalledTimes(2);
  });

  test('ignores stale initGit and applyWorkspace responses after a concurrent workspace switch', async () => {
    const nonGit: WorkspaceInfo = { ...noHistory, generation: 1 };
    const api = setupApi(['ready', 'ready'], nonGit);
    const initGate = deferNext<WorkspaceInfo & { created: boolean }>(api.initGitWorkspace);
    const screen = await mountSetup(api);
    await screen.click(screen.button(MESSAGES.en.guided.setup.initGit));
    expect(api.initGitWorkspace).toHaveBeenCalledTimes(1);

    await act(async () => {
      dispatchWorkspaceChanged({ path: '/other', generation: 2 });
      initGate.resolve({ ...nonGit, is_git_repo: true, has_commits: true, created: true });
      await initGate.promise;
    });
    expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.setup.gitEnabledDone);
  });

  // Clients without the light read fall back to the full roles config, behind the same switch check.
  test.each(['getConfiguredProviders', 'getRoles'])('a list from %s that arrives after another switch is dropped', async (read) => {
    const rolesGate = deferred<{ providers: Record<string, unknown> }>();
    const presetsGate = deferred<Pick<WorktreePresetsResponse, 'workspace' | 'shared_dirs' | 'copy_files' | 'candidates'>>();
    const { screen, providers } = await mountReporting(readyApi({
      [read]: delayedRead({ providers: { claude_sub: {} } }, rolesGate.promise),
      getWorktreePresets: delayedRead(null, presetsGate.promise),
    }));
    expect(providers()).toEqual(['claude_sub']);
    await applyFolder(screen);
    await act(async () => {
      dispatchWorkspaceChanged({ path: '/third', generation: 3 });
      rolesGate.resolve({ providers: { codex_sub: {} } });
      presetsGate.resolve({
        workspace: { path: '/next', generation: 2 },
        shared_dirs: ['node_modules'],
        copy_files: ['.env'],
        candidates: { shared_dirs: [], copy_files: [] },
      });
      await Promise.all([rolesGate.promise, presetsGate.promise]);
    });
    expect(screen.container.textContent).not.toContain(MESSAGES.en.guided.setup.folderSelected);
    expect(providers()).toBeUndefined();
    await screen.unmount();
  });

  test.each(['version first', 'registry first', 'version failed'])('catalog during initial load: %s', async order => {
    const other = deferred<ReturnType<typeof catalogOf>>();
    const api = readyApi({ getModelCatalog: delayedRead(catalogOf(false, opus), other.promise) });
    const registry = deferNext<unknown>(api.getCliRegistry);
    const { screen } = await mountReporting(api, { providersOnly: true });
    await screen.rerender({ catalogVersion: 1 });
    expect(api.getModelCatalog).toHaveBeenCalledTimes(2);
    const finish = () => act(async () => other.resolve(catalogOf(false, opus, sonnet)));
    if (order === 'version first') await finish();
    if (order === 'version failed') await act(async () => other.reject(new Error('Offline')));
    await act(async () => registry.resolve(await api.getCliRegistry.getMockImplementation()!()));
    if (order === 'registry first') await finish();
    expect(channelText(screen, 'models')).toBe(MESSAGES.en.settings.providerCards.modelsCount(order === 'version failed' ? 1 : 2));
  });

  test.each(['api change', 'failed recheck', 'new scan', 'folder change', 'second scan', 'scan then switch'])('30s catalog refetch after %s', async scenario => {
    vi.useFakeTimers();
    const late = deferred<ReturnType<typeof catalogOf>>();
    const initial = catalogOf(true, opus);
    const fresh = catalogOf(false, opus, sonnet);
    const api = readyApi({ getModelCatalog: delayedRead(initial, late.promise) });
    const folder = scenario === 'folder change';
    const { screen, reports } = await mountReporting(api, { providersOnly: !folder, firstUse: 'first' });
    if (scenario === 'failed recheck') {
      api.getWorkspaceInfo.mockRejectedValueOnce(new Error('Folder unavailable'));
      expect(await act(reports.at(-1)!.recheck)).toBeNull();
    }
    const tick = () => act(async () => { vi.advanceTimersByTime(Setup.STALE_CATALOG_REFETCH_MS); });
    if (scenario === 'second scan' || scenario === 'scan then switch') await act(reports.at(-1)!.recheck);
    else await tick();
    expect(api.getModelCatalog).toHaveBeenCalledTimes(2);
    if (folder) {
      await applyFolder(screen);
      expect(api.scanCliRegistry).toHaveBeenLastCalledWith('/next');
      await act(async () => late.resolve(catalogOf(false, sonnet)));
      expect(screen.container.textContent).toContain(opus.label);
      return;
    }
    const count = MESSAGES.en.settings.providerCards.modelsCount;
    if (scenario === 'api change') {
      await screen.rerender({ api: readyApi({ getModelCatalog: vi.fn().mockResolvedValue(fresh) }) });
    } else if (scenario === 'scan then switch') {
      await screen.rerender({ api: readyApi({ getModelCatalog: delayedRead(initial, Promise.resolve(fresh)) }) });
      await act(async () => late.resolve(initial));
      await tick();
    } else if (scenario !== 'failed recheck') {
      api.getModelCatalog.mockResolvedValue(fresh);
      await act(reports.at(-1)!.recheck);
    }
    const failed = scenario === 'failed recheck';
    expect(channelText(screen, 'models')).toBe(count(failed ? 1 : 2));
    if (scenario !== 'scan then switch') await act(async () => late.resolve(failed ? fresh : catalogOf(false, opus)));
    expect(channelText(screen, 'models')).toBe(count(2));
    if (failed) expect(screen.container.textContent).toContain('Folder unavailable');
  });
});
