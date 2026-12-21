import { act } from 'react';
import { expect, onTestFinished, test, vi } from 'vitest';
import { BatonApiClient, type CliDriver, type GuidedSession, type WorkspaceInfo } from '../../api/client';
import { checkRfcReadiness } from '../../api/offlineRfc';
import { MESSAGES } from '../../i18n/messages';
import { LAUNCH_NOW_SEC, launchDom } from '../../testSupport/launch';
import { collectElements, findAncestor, type TestElement } from '../../testSupport/reactDom';
import type { ProviderQuotaEntry } from '../../types/graph';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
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

async function mountShell(workspace = repo, quotas: ProviderQuotaEntry[] = []) {
  const { doc, render } = launchDom();
  vi.useFakeTimers({ now: LAUNCH_NOW_SEC * 1000, toFake: ['Date', 'setTimeout', 'clearTimeout'] });
  onTestFinished(() => { vi.useRealTimers(); });
  const client = new BatonApiClient('', async url => { throw new Error(String(url)); });
  client.mode = 'local';
  const session: GuidedSession = {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
    brainstorm: {
      messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false,
      guided_entry: 'paste', guided_pasted_rfc: RFC,
    },
    workflow: { mode: 'overnight', lineup: LINEUP, preset: null, panel_enabled: false, launch_request_id: null },
    open_human_gate: null, open_drawer: null,
  };
  vi.spyOn(client, 'cachedQuotas').mockReturnValue(quotas);
  vi.spyOn(client, 'getGuidedSession').mockResolvedValue(session);
  vi.spyOn(client, 'saveGuidedSession').mockResolvedValue(session);
  vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue(workspace);
  vi.spyOn(client, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [codex], tags: [] });
  vi.spyOn(client, 'scanCliRegistry').mockResolvedValue({
    scan: { drivers: [{ id: 'codex', status: 'ready', binary_path: null, version: null, prereq_missing: [],
      reason_en: '', reason_zh: '' }], http_api_keys_present: [], scanned_at: LAUNCH_NOW_SEC },
    lineup: { ready: true, roles, source: 'cli', notes_en: '', notes_zh: '' },
  });
  vi.spyOn(client, 'getL0Models').mockResolvedValue({ models: [], auto_selected: null });
  vi.spyOn(client, 'queryModelUpgrades').mockResolvedValue({ refreshing: false, upgrades: [] });
  vi.spyOn(client, 'refreshModelCatalogInBackground').mockResolvedValue({ ok: true, started: false });
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {
    path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24,
  } });
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: {
    ...LINEUP, profile_id: null, profile_name: null, updated_at: 1,
  } });
  vi.spyOn(client, 'getRolesConfig').mockResolvedValue({
    budget_profile: 'balanced', config_path: '', providers: {}, roles: {}, model_catalog: [],
    limits: { max_invocations: 20, max_model_minutes: 0, max_reported_cost_usd: 0 },
  });
  const readiness = checkRfcReadiness(RFC);
  expect(readiness.safe_for_overnight).toBe(true);
  vi.spyOn(client, 'checkRfc').mockResolvedValue(readiness);
  vi.spyOn(client, 'recommendBlueprint').mockResolvedValue({ readiness, recommendation: {
    mode: 'overnight', preset: null, size: 'medium', lineup: LINEUP, reason_code: 'medium_relay',
    explanation_key: 'workflow.medium_relay', fallback: false, size_changed: null,
    explanation_codes: [], substitutions: [], flow: 'full',
  } });
  vi.spyOn(client, 'saveLastUsedLineup').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'proposeBindings').mockResolvedValue({
    status: 'no_criteria', commands: [], criteria: [], bindings: [], model: null, error: null,
  });


  const props: GuidedWorkbenchProps = { client, apiMode: 'local', locale: 'en', liveSnapshot: null,
    liveNowSec: LAUNCH_NOW_SEC, onFollowRun: vi.fn() };
  const show = (changes: Partial<GuidedWorkbenchProps> = {}) => render(<GuidedWorkbench {...props} {...changes} />);
  await show();
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  const hidden = (el: TestElement) => el.hasAttribute('hidden') || el.hasAttribute('inert')
    || el.getAttribute('aria-hidden') === 'true' || (el.tagName === 'DIALOG' && !el.open);
  const primary = () => collectElements(doc.body, el => el.getAttribute('data-primary') === 'true'
    && !hidden(el) && !findAncestor(el, hidden));
  const find = (name: string) => collectElements(doc.body, el => el.className.split(' ').includes(name))[0];
  const click = (el: TestElement) => act(async () => {
    el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
  return { doc, primary, find, click, show };
}

test.each([
  [repo, 'other', 'ready', 0],
  [repo, 'codex_sub', 'cooldown', 1],
  [{ ...repo, has_commits: false }, 'codex_sub', 'blocked', 2],
] as const)('工作区和渠道变化时胶囊与发车栏同步显示 %s / %s / %s', async (workspace, provider, state, count) => {
  const { find } = await mountShell(workspace, [{
    provider, cooldown_until: LAUNCH_NOW_SEC + 60, consecutive_429s: 1, reset_at: null,
    quota_kind: 'unknown', rate_limit_summary: '',
  }]);
  for (const name of ['readiness-capsule', 'guided-launch-bar']) {
    expect(find(name).getAttribute('data-state')).toBe(state);
    expect(find(name).getAttribute('data-pending-count')).toBe(String(count));
  }
  if (state === 'ready') expect(find('readiness-capsule__quota-pill')).toBeUndefined();
});

test('真实蓝图只在确认区挂载策略，切页返回后恢复唯一发车操作', async () => {
  const { primary, find, click, show, doc } = await mountShell();
  const slots = { policySlot: <span className="policy" />, sceneOffer: <span className="offer" /> };
  await show(slots);
  expect(find('offer')).toBeDefined();
  expect(primary()).toHaveLength(1);
  expect(primary()[0].textContent).toBe(MESSAGES.en.guided.m3.launch.action);
  await click(primary()[0]);
  const [slot] = collectElements(doc.body, el => el.getAttribute('data-launch-policy-slot') === 'true');
  expect(slot.contains(find('policy'))).toBe(true);
  expect(primary()).toHaveLength(1);
  expect(primary()[0].textContent).toBe(MESSAGES.en.guided.m3.launch.confirm);
  await show({ ...slots, active: false });
  expect(primary()).toHaveLength(0);
  await show(slots);
  expect(find('policy')).toBeUndefined();
  expect(primary()[0].textContent).toBe(MESSAGES.en.guided.m3.launch.action);
});
