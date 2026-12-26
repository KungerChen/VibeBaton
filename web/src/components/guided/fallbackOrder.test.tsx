import { act } from 'react';
import { expect, test, vi } from 'vitest';
import { BatonApiClient, type GuidedSession } from '../../api/client';
import { launchDom } from '../../testSupport/launch';
import type { GuidedBrainstormStepProps } from './GuidedBrainstormStep';
import { GuidedWorkbench } from './GuidedWorkbench';
import type { LaunchPolicySlotProps } from './LaunchPolicySlot';

// Only what the launch confirmation hands to its policy slot matters here.
const step = vi.hoisted(() => ({ disabled: false, props: {} as unknown }));
vi.mock('./GuidedBrainstormStep', async (original) => ({
  ...await original<typeof import('./GuidedBrainstormStep')>(),
  GuidedBrainstormStep: (props: GuidedBrainstormStepProps) => {
    step.props = props;
    const summary = { roles: [], meteredProviders: [], blocked: false };
    return typeof props.policySlot === 'function' ? props.policySlot({ summary, subscriptionOnly: false, disabled: step.disabled }) : null;
  },
}));

const WORKSPACE = { path: '/repo', generation: 7 };
const FALLBACK = [{ provider: 'claude_sub', model: 'opus@high' }, { provider: 'opencode_http', model: 'zai:glm@high' }];
const lineup = { roles: { critical_executor: 'codex_sub' }, model_overrides: {} };

async function mountWorkbench(disabled = false) {
  step.disabled = disabled;
  const { render } = launchDom();
  const save = vi.fn((_body: Record<string, unknown>) => Response.json({ role: {} }));
  const client = new BatonApiClient('', async (url, init) => {
    if (init?.method !== 'PUT' || url !== '/api/config/roles/critical_executor') throw new Error(`Unexpected request ${String(url)}`);
    return save(JSON.parse(String(init.body)));
  });
  client.mode = 'local';
  const session: GuidedSession = {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null, open_human_gate: null, open_drawer: null,
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: { mode: 'overnight', lineup, preset: null, panel_enabled: false, launch_request_id: null },
  };
  vi.spyOn(client, 'getGuidedSession').mockResolvedValue({ ...session, workspace: WORKSPACE });
  vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue({ path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false });
  vi.spyOn(client, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [], tags: [] });
  vi.spyOn(client, 'scanCliRegistry').mockResolvedValue({
    scan: { drivers: [], http_api_keys_present: [], scanned_at: 1 }, lineup: { ...lineup, ready: true, source: 'cli', notes_en: '', notes_zh: '' },
  });
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'getRolesConfig').mockResolvedValue({
    config_path: '', workspace: WORKSPACE, budget_profile: 'balanced', providers: {}, model_catalog: [],
    policies: { approval_policy: { gates: [], preset: 'custom' }, review_separation: 'default' },
    roles: { critical_executor: { provider: 'codex_sub', model: 'gpt', fallback: FALLBACK.map(({ provider, model }) => `${provider}:${model}`) } },
  });
  vi.spyOn(client, 'previewLaunchReview').mockResolvedValue({ policy: 'default', active: true, conflicts: [], alternatives: {}, disabled_reasons: {} });
  let slot: Partial<LaunchPolicySlotProps> = {};
  const onToast = vi.fn();
  await render(<GuidedWorkbench client={client} apiMode="local" locale="en" liveSnapshot={null} onFollowRun={() => {}} onToast={onToast}
    reviewSeparation={{ workspace: WORKSPACE, policy: 'default', legacyProject: false, roles: ['critical_executor'] }}
    policySlot={(props) => { slot = props; return null; }} />);
  const brainstorm = () => step.props as GuidedBrainstormStepProps;
  await vi.waitFor(async () => {
    await act(async () => {});
    expect(brainstorm().fallbacks).toBeDefined();
  });
  return { client, save, onToast, brainstorm, reorder: (role: string) => slot.reorder?.(role) };
}

test('a new fallback order is saved to the project and shown without a new recommendation', async () => {
  const { client, save, onToast, brainstorm, reorder } = await mountWorkbench();
  const before = brainstorm();
  const [first, second] = before.fallbacks!.critical_executor as string[];
  save.mockReturnValue(Response.json({ role: { provider: 'codex_sub', model: 'gpt', fallback: [FALLBACK[1], FALLBACK[0]] } }));
  const order = reorder('critical_executor');
  if (!order) throw new Error('The configured role cannot be reordered');
  expect(order.onToast).toBe(onToast);
  vi.mocked(client.getRolesConfig).mockClear();
  await act(async () => { await order.onChange([second, first], 1, 0); });
  // Only the order goes out, bound to the project it was read from.
  expect(save).toHaveBeenCalledExactlyOnceWith({ fallback: [FALLBACK[1], FALLBACK[0]], expected_workspace: WORKSPACE });
  expect(brainstorm().fallbacks).toEqual({ critical_executor: [second, first] });
  expect(brainstorm().defaultsVersion).toBe(before.defaultsVersion);
  expect(client.getRolesConfig).not.toHaveBeenCalled();
});

test('a refused order leaves the fallbacks as they were, and an outdated list is read again', async () => {
  const { client, save, brainstorm, reorder } = await mountWorkbench();
  const before = brainstorm().fallbacks;
  save.mockReturnValue(Response.json({ code: 'ROLE_CHANGED', error: 'changed' }, { status: 409 }));
  const order = reorder('critical_executor');
  if (!order) throw new Error('The configured role cannot be reordered');
  await act(async () => { await expect(order.onChange([], 1, 0)).rejects.toMatchObject({ code: 'ROLE_CHANGED' }); });
  expect(brainstorm().fallbacks).toBe(before);

  const config = await client.getRolesConfig();
  config.roles.critical_executor.fallback = ['claude_sub:opus@high'];
  await act(async () => { order.onStale?.(); });
  expect(brainstorm().fallbacks).toEqual({ critical_executor: ['claude_sub:opus@high'] });
});

test.each([
  ['a panel member', '1 · UX & Copy', false],
  ['a confirmation that is locked', 'critical_executor', true],
])('%s has no order to save', async (_what, role, disabled) => {
  const { reorder } = await mountWorkbench(disabled);
  expect(reorder(role)).toBe(false);
});
