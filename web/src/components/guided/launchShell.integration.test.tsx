import { act, useState } from 'react';
import { expect, onTestFinished, test, vi } from 'vitest';
import { ApiError, BatonApiClient, emptySceneTable, type CliDriver, type GuidedSession, type WorkspaceInfo } from '../../api/client';
import { checkRfcReadiness } from '../../api/offlineRfc';
import { MESSAGES } from '../../i18n/messages';
import { dispatch, LAUNCH_NOW_SEC, launchDom } from '../../testSupport/launch';
import { collectElements, deferred, findAncestor, propsOf, type TestElement } from '../../testSupport/reactDom';
import type { ProviderQuotaEntry } from '../../types/graph';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import type { ReviewSettings } from './reviewSeparation';
import { LaunchPolicySlot } from './LaunchPolicySlot';
import { SceneModeOffer } from './SceneModeOffer';
import { GuidedWorkbench, type GuidedWorkbenchProps } from './GuidedWorkbench';

const RFC = '# Service status\n\n## Goals\n\nShow the latest health check to operators.\n\n'
  + '## Constraints\n\nKeep the existing health API.\n\n## Non-Goals\n\nAdding login.\n\n'
  + '## Architecture & Deliverables\n\nAdd a status page.\n\n## Verification & Acceptance Criteria\n\n'
  + '1. Show the result and timestamp.\n\n```bash\nnpm test\n```\n';
const codex: CliDriver = {
  id: 'codex', name: 'Codex', tier: 'official', binary: 'codex', summary_en: '', summary_zh: '', prereq: [],
  install_cmd: ['npm', 'install', '-g', 'codex'], login_cmd: ['codex', 'login'], official_url: 'https://example.invalid',
  command_template: [], version_cmd: [], provider_ids: ['codex_sub'], env_keys: [],
};
const repo: WorkspaceInfo = { path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false };
const roles = { brainstorm_and_final_gate: 'codex_sub', critical_executor: 'codex_sub' };

const LINEUP = { roles, model_overrides: {} };

async function mountShell(workspace = repo, quotas: ProviderQuotaEntry[] = [], provider = 'codex_sub', projectLock = false, reviewPolicy?: 'relaxed' | 'strict', runId: string | null = null) {
  const reviewEnabled = !!reviewPolicy;
  const roles = { ...LINEUP.roles, critical_executor: provider, ...reviewEnabled && { milestone_reviewer: provider } };
  const team = { ...LINEUP, roles };
  const { doc, render } = launchDom();
  vi.useFakeTimers({ now: LAUNCH_NOW_SEC * 1000, toFake: ['Date', 'setTimeout', 'clearTimeout'] });
  onTestFinished(() => { vi.useRealTimers(); });
  const client = new BatonApiClient('', async url => { throw new Error(String(url)); });
  client.mode = 'local';
  const session: GuidedSession = {
    schema_version: 1, active_stage: runId ? 'build' : 'blueprint', workspace_path: workspace.path, active_run_id: runId,
    brainstorm: {
      messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false,
      guided_entry: 'paste', guided_pasted_rfc: RFC,
    },
    workflow: { mode: 'overnight', lineup: team, preset: null, panel_enabled: false, launch_request_id: null },
    open_human_gate: null, open_drawer: null,
  };
  vi.spyOn(client, 'cachedQuotas').mockReturnValue(quotas);
  const identity = { path: workspace.path, generation: 7 };
  vi.spyOn(client, 'getGuidedSession').mockResolvedValue(session);
  vi.spyOn(client, 'previewLaunchReview').mockImplementation(async (_, policy) => ({
    policy, active: true, conflicts: [], alternatives: {}, disabled_reasons: {},
  }));
  let saved = session;
  vi.spyOn(client, 'saveGuidedSession').mockImplementation(async patch => {
    saved = { ...saved, workflow: { ...saved.workflow, ...patch.workflow, lineup: saved.workflow.lineup } };
    return saved;
  });
  const info = vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue(workspace);
  vi.spyOn(client, 'withRunWorkspace').mockReturnValue(client);
  vi.spyOn(client, 'getLaunchBase').mockResolvedValue({ branch: 'main', sha: '1a2b3c4d5e6f', current_branch: 'main', uncommitted: 0 });
  vi.spyOn(client, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [codex], tags: [] });
  vi.spyOn(client, 'scanCliRegistry').mockResolvedValue({
    scan: { drivers: [{ id: 'codex', status: 'ready', binary_path: null, version: null, prereq_missing: [],
      reason_en: '', reason_zh: '' }], http_api_keys_present: provider === 'openai_http' ? [provider] : [], scanned_at: LAUNCH_NOW_SEC },
    lineup: { ready: true, roles, source: 'cli', notes_en: '', notes_zh: '' },
  });
  vi.spyOn(client, 'getL0Models').mockResolvedValue({ models: [], auto_selected: null });
  vi.spyOn(client, 'queryModelUpgrades').mockResolvedValue({ refreshing: false, upgrades: [] });
  vi.spyOn(client, 'refreshModelCatalogInBackground').mockResolvedValue({ ok: true, started: false });
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {
    path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24,
  } });
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: {
    ...team, profile_id: null, profile_name: null, updated_at: 1,
  } });
  vi.spyOn(client, 'getRolesConfig').mockResolvedValue({
    ...(reviewEnabled && { workspace: identity }),
    budget_profile: 'balanced', config_path: '', providers: {}, model_catalog: [],
    policies: { ...(reviewEnabled && { review_separation: reviewPolicy, review_separation_defaulted: reviewPolicy === 'relaxed' }),
      subscription_only: projectLock, approval_policy: { gates: [], preset: 'custom' } },
    roles: { ...reviewEnabled && { milestone_reviewer: { provider, model: 'test', fallback: [] },
      brainstorm_and_final_gate: { provider, model: 'test', fallback: [] } },
      critical_executor: { provider, model: 'test', fallback: [projectLock ? 'openai_http:model' : 'codex_sub:model'] } },
    limits: { max_invocations: 20, max_model_minutes: 0, max_reported_cost_usd: 0 },
  });
  const readiness = checkRfcReadiness(RFC);
  expect(readiness.safe_for_overnight).toBe(true);
  vi.spyOn(client, 'checkRfc').mockResolvedValue(readiness);
  vi.spyOn(client, 'recommendBlueprint').mockResolvedValue({ readiness, recommendation: {
    mode: 'overnight', preset: null, size: 'medium', lineup: team, reason_code: 'medium_relay',
    explanation_key: 'workflow.medium_relay', fallback: false, size_changed: null,
    explanation_codes: [], substitutions: [], flow: 'full',
  } });
  vi.spyOn(client, 'saveLastUsedLineup').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'proposeBindings').mockResolvedValue({
    status: 'no_criteria', commands: [], criteria: [], bindings: [], model: null, error: null,
  });
  const start = vi.spyOn(client, 'startRun').mockRejectedValue(new Error('timeout'));
  const quotaRead = vi.spyOn(client, 'refreshQuotas').mockResolvedValue([]);
  const selected = vi.fn();
  const props: GuidedWorkbenchProps = { client, apiMode: 'local', locale: 'en', liveSnapshot: null,
    liveNowSec: LAUNCH_NOW_SEC, onFollowRun: vi.fn(), onSelectedTaskChange: selected };
  function Shell(changes: Partial<GuidedWorkbenchProps>) {
    const [subscriptionOnly, setSubscriptionOnly] = useState<boolean>();
    const [reviewSeparation, setReviewSeparation] = useState<ReviewSettings>();
    return <GuidedWorkbench {...props} subscriptionOnly={subscriptionOnly}
      reviewSeparation={reviewSeparation} setReviewSeparation={setReviewSeparation}
      policySlot={slot => <LaunchPolicySlot {...slot} locale="en" onToggle={setSubscriptionOnly} />} {...changes} />;
  }
  const show = (changes: Partial<GuidedWorkbenchProps> = {}) => render(<Shell {...changes} />);
  await show();
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  const hidden = (el: TestElement) => el.hasAttribute('hidden') || el.hasAttribute('inert')
    || el.getAttribute('aria-hidden') === 'true' || (el.tagName === 'DIALOG' && !el.open);
  const primary = () => collectElements(doc.body, el => el.getAttribute('data-primary') === 'true'
    && !hidden(el) && !findAncestor(el, hidden));
  const find = (name: string) => collectElements(doc.body, el => el.className.split(/\s+/).includes(name))[0];
  const click = (el: TestElement) => dispatch(el, new Event('click', { bubbles: true, cancelable: true }));
  const check = (state: string, count: number) => {
    for (const name of runId ? ['readiness-capsule'] : ['readiness-capsule', 'guided-launch-bar']) {
      expect(find(name).getAttribute('data-state')).toBe(state);
      expect(find(name).getAttribute('data-pending-count')).toBe(String(count));
    }
    return find('readiness-capsule');
  };
  const pending = deferred<WorkspaceInfo>();
  const hang = () => info.mockClear().mockReturnValueOnce(pending.promise);
  const refresh = () => click(find('readiness-capsule__refresh'));
  return { doc, primary, find, click, show, client, check, hang, pending, refresh, selected, start, quotaRead };
}

function cooldown(provider = 'codex_sub', summary = ''): ProviderQuotaEntry[] {
  return [{
    provider, cooldown_until: LAUNCH_NOW_SEC + 60, consecutive_429s: 1, reset_at: null,
    quota_kind: 'unknown', rate_limit_summary: summary,
  }];
}

test.each([[true, null], [false, null], [false, 'r1']] as const)('replaced check ignores late quotas (new cooldown: %s, run: %s)', async (limited, runId) => {
  const { client, find, check, hang, pending, refresh, selected, quotaRead: quotas } = await mountShell(repo, [], 'codex_sub', false, undefined, runId);
  const old = deferred<ProviderQuotaEntry[]>(), latest = deferred<ProviderQuotaEntry[]>();
  quotas.mockReturnValueOnce(old.promise).mockReturnValueOnce(latest.promise);
  hang();
  await refresh();
  await act(async () => { await vi.advanceTimersByTimeAsync(3999); });
  expect(find('readiness-capsule__refresh').hasAttribute('data-retry-wait')).toBe(false);
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  expect(find('readiness-capsule__refresh').getAttribute('data-retry-wait')).toBe('folder');
  await refresh();
  expect(client.getWorkspaceInfo).toHaveBeenCalledTimes(2);
  await act(async () => pending.resolve({ ...repo, path: '/other' }));
  check('ready', 0);
  expect(find('readiness-capsule').hasAttribute('data-failed')).toBe(false);
  if (runId) expect(find('guided-workbench__live')).toBeDefined();
  expect(selected).toHaveBeenLastCalledWith(runId, null);
  expect(quotas).toHaveBeenCalledTimes(1);
  await refresh();
  await act(async () => latest.resolve(limited ? cooldown() : []));
  check(limited ? 'cooldown' : 'ready', Number(limited));
  await act(async () => old.resolve(limited ? [] : cooldown()));
  check(limited ? 'cooldown' : 'ready', Number(limited));
  expect(quotas.mock.calls[0][0]?.aborted).toBe(true);
});

test.each([
  [repo, 'other', 'ready', 0],
  [{ ...repo, path: '/other' }, 'other', 'ready', 0],
  [repo, 'codex_sub', 'cooldown', 1],
  [{ ...repo, has_commits: false }, 'codex_sub', 'blocked', 2],
] as const)('工作区和渠道变化时胶囊与开始施工栏同步显示 %s / %s / %s', async (workspace, provider, state, count) => {
  const { find, check } = await mountShell(workspace, cooldown(provider));
  check(state, count);
  expect(find('readiness-capsule__folder').textContent).toBe(workspace.path.slice(1));
  if (state === 'ready') expect(find('readiness-capsule__quota-pill')).toBeUndefined();
});

test('真实蓝图只在确认区挂载策略，切页返回后恢复唯一开始施工操作', async () => {
  const { primary, find, click, show, doc } = await mountShell();
  const table = emptySceneTable();
  const slots = { policySlot: <span className="policy" />, sceneOffer: (
    <SceneModeOffer locale="en" onChoose={vi.fn()} onHide={vi.fn()} sceneMode={{
      state: 'unset', eligible: true, customized: false, usable_models: 6, families: 3, min_models: 4, min_families: 2,
      table, recommended: { table, sources: {}, ranking_as_of: null }, options: [], adjustments: [],
    }} />
  ) };
  await show(slots);
  expect(find('guided-launch-bar').contains(find('scene-mode-offer'))).toBe(true);
  const [toggle] = collectElements(find('action-dock__secondary'), el => el.hasAttribute('aria-expanded'));
  await click(toggle);
  for (const attr of ['hidden', 'inert']) expect(find('guided-launch-bar__recommendation').hasAttribute(attr)).toBe(true);
  await click(toggle);
  expect(find('guided-launch-bar__recommendation').hasAttribute('inert')).toBe(false);
  expect(primary()).toHaveLength(1);
  expect(primary()[0].textContent).toBe(MESSAGES.en.guided.m3.launch.action);
  await click(primary()[0]);
  const [slot] = collectElements(doc.body, el => el.getAttribute('data-launch-policy-slot') === 'true');
  expect(find('scene-mode-offer')).toBeUndefined();
  expect(find('modal').open).toBe(true);
  expect(slot.contains(find('policy'))).toBe(true);
  expect(primary()).toHaveLength(1);
  expect(primary()[0].textContent).toBe(MESSAGES.en.guided.m3.launch.confirm);
  await show({ ...slots, active: false });
  expect(primary()).toHaveLength(0);
  await show(slots);
  expect(find('policy')).toBeUndefined();
  expect(primary()[0].textContent).toBe(MESSAGES.en.guided.m3.launch.action);
});

test('确认弹窗写明施工起点和不包含的改动', async () => {
  const { click, primary, client, doc, show } = await mountShell();
  const launch = MESSAGES.en.guided.m3.launch;
  const start = () => collectElements(doc.body, el => el.hasAttribute('data-launch-start'))[0].textContent;
  const reopen = async () => {
    await click(collectElements(doc.body, el => el.tagName === 'BUTTON' && el.textContent === launch.back)[0]);
    await click(primary()[0]);
  };
  await click(primary()[0]);
  expect(start()).toBe('main@1a2b3c4');

  // 每次打开都重新读取。
  vi.mocked(client.getLaunchBase).mockResolvedValue({ branch: 'main', sha: '9f8e7d6c5b4a', current_branch: 'dev', uncommitted: 3 });
  await reopen();
  expect(start()).toContain('main@9f8e7d6');
  expect(start()).toContain(launch.startOtherBranch.replace('{branch}', 'dev'));
  expect(start()).toContain(launch.startUncommitted.replace('{count}', '3'));

  vi.mocked(client.getLaunchBase).mockResolvedValue({ branch: 'main', sha: null, current_branch: 'dev', uncommitted: 0 });
  await reopen();
  expect(start()).toBe(launch.startMissing.replace('{branch}', 'main'));

  vi.mocked(client.getLaunchBase).mockRejectedValue(new Error('offline'));
  await reopen();
  expect(start()).toBe(launch.startFailed);

  // 弹窗开着时又读一次，比如刚拖过备用顺序，读完之前仍显示原来的，不会少几行再补回来。
  let asked = 0;
  vi.mocked(client.getLaunchBase).mockImplementation(() => { asked += 1; return new Promise(() => {}); });
  await show({ onToast: () => {} });
  expect([asked, start()]).toEqual([1, launch.startFailed]);
});

test('配置抽屉保留输入和检查结果，切页后不重开', async () => {
  const { find, click, show, primary, client } = await mountShell();
  const scans = vi.mocked(client.scanCliRegistry).mock.calls.length;
  const toggle = find('readiness-capsule__pill');
  toggle.focus();
  await click(toggle);
  expect(find('sheet').open).toBe(true);
  expect(primary().length).toBeLessThanOrEqual(1);
  const input = find('guided-setup__input');
  const change = propsOf(input).onChange as (event: { target: { value: string } }) => void;
  await act(async () => change({ target: { value: '/draft' } }));
  await click(find('sheet__close'));
  expect(find('sheet').hasAttribute('inert')).toBe(true);
  expect(find('sheet').hasAttribute('hidden')).toBe(true);
  expect(find('guided-launch-bar').getAttribute('data-state')).toBe('ready');
  await click(toggle);
  expect(find('guided-setup__input').value).toBe('/draft');
  expect(client.scanCliRegistry).toHaveBeenCalledTimes(scans);
  await show({ active: false });
  await show();
  expect(find('sheet').open).toBe(false);
  expect(primary()).toHaveLength(1);
});

test.each(['panel', 'refresh button'])('tools checked from the launch page (%s) bring the team there up to date', async (way) => {
  const { find, click, show, client, doc, refresh } = await mountShell();
  await show({ defaultsVersion: 1 });
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  const asked = vi.mocked(client.recommendBlueprint).mock.calls.length;
  if (way === 'panel') {
    await click(find('readiness-capsule__pill'));
    const [done] = collectElements(doc.body, el => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.guided.m3.readiness.done);
    await click(done);
  } else await refresh();
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  expect(client.recommendBlueprint).toHaveBeenCalledTimes(asked + 1);
});

test('the note about a missing project config goes once Settings wrote one', async () => {
  const { show, client, doc } = await mountShell({ ...repo, config_is_default: true });
  expect(doc.body.textContent).toContain(MESSAGES.en.guided.m3.launch.defaultLineupNotice);
  vi.mocked(client.getWorkspaceInfo).mockResolvedValue(repo);
  await show({ defaultsVersion: 1 });
  expect(doc.body.textContent).not.toContain(MESSAGES.en.guided.m3.launch.defaultLineupNotice);
});

test('quota summary opens every channel and preserves full details during a slow check', async () => {
  const { click, find, hang, quotaRead } = await mountShell(repo, [...cooldown(), ...cooldown('openai_http', 'Hourly limit')], 'openai_http');
  const pill = find('readiness-capsule__quota-pill');
  expect(pill.textContent).toBe('Provider Quotas 2');
  quotaRead.mockReturnValue(deferred<ProviderQuotaEntry[]>().promise);
  hang();
  await click(find('readiness-capsule__refresh'));
  await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
  expect(pill.textContent).toBe('+2');
  await click(pill);
  expect(find('ui-popover').textContent).toContain('OpenAI Codex');
  expect(find('ui-popover').textContent).toContain('OpenAI API');
  expect(find('ui-popover').textContent).toContain('Hourly limit');
});

test('Cooldown keyboard reasons close on leave and refresh keeps counts aligned', async () => {
  const identity = { path: repo.path, generation: 7 };
  const workspace = { ...repo, ...identity };
  const { find, show, client, check, hang, pending, refresh } = await mountShell(workspace, cooldown());
  check('cooldown', 1);
  const button = find('action-dock__primary');
  expect(find('guided-launch-bar__launch')).toBe(button);
  expect(button.getAttribute('aria-disabled')).toBe('true');
  await dispatch(button, Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Enter' }));
  expect(find('action-dock__reason')).toBeDefined();
  await show({ active: false });
  await show({ liveNowSec: LAUNCH_NOW_SEC + 1 });
  expect(find('action-dock__reason')).toBeUndefined();
  await show({ liveNowSec: LAUNCH_NOW_SEC + 60 });
  check('ready', 0);
  hang();
  const scans = vi.mocked(client.scanCliRegistry);
  const scan = await scans.mock.results[0].value;
  scans.mockResolvedValueOnce({
    ...scan, lineup: { ...scan.lineup, roles: { critical_executor: 'other' }, providers_ready: ['other'] },
  });
  await refresh();
  check('checking', 0);
  await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
  expect(find('readiness-capsule__refresh').getAttribute('data-retry-wait')).toBe('folder');
  await act(async () => pending.resolve({ ...workspace, path: '/other' }));
  expect(check('blocked', 1).getAttribute('data-failed')).toBe('true');
  expect(find('readiness-capsule__folder').textContent).toBe('repo');
  expect(scans).toHaveBeenCalledOnce();
  await refresh();
  expect(scans).toHaveBeenCalledTimes(2);
  expect(scans).toHaveBeenLastCalledWith(repo.path, true, expect.any(AbortSignal), identity);
  check('partial', 1);
});

test('Leaving during launch verification cancels confirmation and prevents stale launch', async () => {
  const { client, click, primary, find, show, hang, pending, start } = await mountShell();
  const scans = vi.mocked(client.scanCliRegistry);
  scans.mockClear();
  hang();
  await click(primary()[0]);
  await click(primary()[0]);
  expect(find('guided-launch-bar__confirm')).toBeDefined();
  await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
  expect(find('readiness-capsule__refresh').hasAttribute('data-retry-wait')).toBe(false);
  await show({ active: false });
  await show();
  expect(find('guided-launch-bar__confirm')).toBeUndefined();
  await act(async () => pending.resolve({ ...repo, generation: 7, has_commits: false }));
  expect(vi.mocked(client.getWorkspaceInfo).mock.lastCall).toEqual([]);
  expect(scans.mock.calls).toEqual([[repo.path, true, undefined, { path: repo.path, generation: 7 }]]);
  expect(start).not.toHaveBeenCalled();
  expect(find('guided-launch-bar').getAttribute('data-state')).toBe('blocked');
  expect(find('guided-launch-bar__confirm')).toBeUndefined();
});

test('Launch timeout error renders inside the open confirmation modal', async () => {
  const { start, click, primary, find } = await mountShell();
  start.mockRejectedValueOnce(new Error('network timeout'));
  await click(primary()[0]);
  expect(find('guided-launch-bar__confirm')).toBeDefined();
  await click(primary()[0]);
  const confirm = find('guided-launch-bar__confirm');
  expect(confirm).toBeDefined();
  expect(confirm.textContent).toContain('The start result is unknown');
});

async function confirmWithPolicy(provider?: string) {
  const shell = await mountShell(repo, [], provider);
  const { click, primary, find, doc } = shell;
  await click(primary()[0]);
  const [slot] = collectElements(doc.body, el => el.getAttribute('data-launch-policy-slot') === 'true');
  expect(slot.contains(find('launch-policy__fallbacks'))).toBe(true);
  const [control] = collectElements(slot, el => el.getAttribute('role') === 'switch');
  await click(control);
  expect(control.getAttribute('aria-checked')).toBe('true');
  return { ...shell, control };
}

test('Lab 带入蓝图后使用实际接纳的阵容预检', async () => {
  const { client, show } = await mountShell(repo, [], 'codex_sub', false, 'strict');
  const done = vi.fn();
  await show({ labLineup: { token: 123, mode: 'overnight', roles: { milestone_reviewer: 'codex_sub' },
    model_overrides: { milestone_reviewer: 'codex_sub:gpt-6.2-sol@high' } }, onLabLineupDone: done });
  expect(done).toHaveBeenCalledOnce();
  expect(client.previewLaunchReview).toHaveBeenCalledWith(expect.objectContaining({
    roles: expect.objectContaining({ critical_executor: 'codex_sub' }),
    model_overrides: expect.objectContaining({ milestone_reviewer: expect.stringContaining('codex_sub:gpt-6.2-sol') }),
  }), 'strict', false, { path: repo.path, generation: 7 });
});

test('评审阵容收敛后重新预检并按新阵容开始施工', async () => {
  const { click, primary, client, find, start } = await mountShell(repo, [], 'codex_sub', false, 'strict');
  const replacement = 'codex_sub:gpt-6.2-sol@high';
  vi.mocked(client.previewLaunchReview).mockResolvedValueOnce({
    policy: 'strict', active: true, disabled_reasons: {}, alternatives: { milestone_reviewer: [replacement] },
    conflicts: [{ node_id: 'milestone_reviewer', kind: 'cross_node', detail: '', suggestions: [replacement] }],
  });
  await click(primary()[0]);
  const [apply] = collectElements(find('launch-policy__conflicts'), el => el.tagName === 'BUTTON');
  await click(apply);
  const updated = expect.objectContaining({ model_overrides: expect.objectContaining({
    milestone_reviewer: expect.stringContaining('codex_sub:gpt-6.2-sol'),
  }) });
  expect(client.previewLaunchReview).toHaveBeenCalledWith(updated, expect.anything(), false, expect.anything());
  await click(primary()[0]);
  expect(start).toHaveBeenCalledWith(expect.objectContaining({ lineup: updated }));
});

test('旧项目切换到严格策略后，开始施工和重试沿用已保存的策略', async () => {
  const { click, primary, client, find, start } = await mountShell(repo, [], 'codex_sub', false, 'relaxed');
  const put = vi.spyOn(client, 'putConfigReviewSeparation').mockResolvedValue({ review_separation: 'strict' });
  await click(primary()[0]);
  expect(find('launch-policy__upgrade')).toBeDefined();
  const [strict] = collectElements(find('launch-policy__segmented'),
    el => el.getAttribute('role') === 'radio' && el.textContent === MESSAGES.en.launch.reviewSeparation.strict);
  await click(strict);
  expect(put).toHaveBeenCalledWith('strict', { path: repo.path, generation: 7 });
  expect(client.previewLaunchReview).toHaveBeenLastCalledWith(expect.anything(), 'strict', false, expect.anything());
  expect(find('launch-policy__upgrade')).toBeUndefined();
  await click(primary()[0]);
  expect(start).toHaveBeenCalledWith(expect.objectContaining({ review_separation: 'strict' }));
  await click(primary()[0]);
  expect(start.mock.calls[1][0]).toEqual(start.mock.calls[0][0]);
});

test('subscription switch freezes the lock for launch and retry', async () => {
  const { click, primary, start, control } = await confirmWithPolicy();
  await click(primary()[0]);
  expect(start).toHaveBeenCalledWith(expect.objectContaining({ subscription_only: true }));
  expect(control.hasAttribute('disabled')).toBe(true);
  await click(primary()[0]);
  expect(start.mock.calls[1][0]).toEqual(start.mock.calls[0][0]);
});

test('locked metered lineup blocks confirmation before dispatch', async () => {
  const { click, primary, start, find } = await confirmWithPolicy('openai_http');
  expect(find('launch-policy__blocked').textContent).toContain('openai_http');
  expect(primary()[0].hasAttribute('disabled')).toBe(true);
  await click(primary()[0]);
  expect(start).not.toHaveBeenCalled();
});

test.each(['prepare the launch', 'start it'])('a device that may not %s is told where to allow it, with nothing left to retry', async (step) => {
  const { click, primary, start, find, doc, client } = await confirmWithPolicy();
  const refusal = new ApiError(403, 'Starting runs from a paired device is disabled in Desktop Settings.', { code: 'REMOTE_LAUNCH_DISABLED' });
  start.mockRejectedValueOnce(refusal);
  const save = vi.mocked(client.saveGuidedSession), saved = save.getMockImplementation()!;
  if (step !== 'start it') save.mockImplementation(async (patch, ...rest) => {
    if (patch.workflow?.guided_pending_launch) throw refusal;
    return saved(patch, ...rest);
  });
  await click(primary()[0]);
  // The page's own error banner is out of sight behind the dialog.
  expect(find('guided-launch-bar__confirm')?.textContent).toContain(MESSAGES.en.guided.errors.remoteLaunchOff);
  expect(doc.body.textContent).not.toContain(MESSAGES.en.guided.m3.launch.uncertain);
  expect(start).toHaveBeenCalledTimes(step === 'start it' ? 1 : 0);
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  expect(save.mock.lastCall![0].workflow).toMatchObject({ guided_pending_launch: null });  // and that one is accepted
});

test('server policy refusal shows the blocked channels and releases the pending request', async () => {
  const { click, primary, start, find, control } = await confirmWithPolicy();
  start.mockRejectedValueOnce(new ApiError(400, 'blocked', { blocked_providers: ['openai_http'] }));
  await click(primary()[0]);
  const modal = find('guided-launch-bar__confirm');
  expect(modal.textContent).toContain(MESSAGES.en.guided.m3.launchPolicy.blockedTitle);
  expect(modal.textContent).toContain('openai_http');
  expect(modal.textContent).not.toContain(MESSAGES.en.guided.m3.launch.uncertain);
  expect(control.hasAttribute('disabled')).toBe(false);
  expect(primary()[0].hasAttribute('disabled')).toBe(true);
  await click(control);
  expect(find('launch-policy__blocked')).toBeUndefined();
  expect(primary()[0].hasAttribute('disabled')).toBe(false);
});

test('project lock includes configured fallbacks and can be overridden for one launch', async () => {
  const { start, click, primary, find } = await mountShell(repo, [], 'codex_sub', true);
  await click(primary()[0]);
  expect(find('launch-policy__fallback').textContent).toContain('openai_http:model');
  expect(find('launch-policy__blocked').textContent).toContain('openai_http');
  const [control] = collectElements(find('launch-policy'), el => el.getAttribute('role') === 'switch');
  expect(control.getAttribute('aria-checked')).toBe('true');
  await click(control);
  await click(primary()[0]);
  expect(start).toHaveBeenCalledWith(expect.objectContaining({ subscription_only: false }));
});
