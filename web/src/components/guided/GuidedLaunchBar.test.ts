import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import {
  ApiError, BatonApiClient, type ApprovalPolicySummary, type GuidedSession, type LaunchNotReadyEntry, type ModelCatalogEntry,
  type UnattendedClient, type UnattendedPreview,
  type RecommendedLineup, type RoleFallbackWarning, type WorkflowRecommendation,
} from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { APPROVAL_GATES, gatesForPreset, type ApprovalGate } from '../../policy/approvalPolicy';
import * as modelPickerModule from '../ui/ModelPicker';
import type { ModelPickerOption, ModelPickerProps } from '../ui/ModelPicker';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { CrossReviewLaunchContext } from '../inspector/launchWizard';
import {
  applySavedPanelists, assignPanelist, fallbackWarningText, flowLine, GuidedLaunchBar, LaunchApprovalContext, LaunchNotReadyHints, launchConfirmation,
  mergeTeamRows, notReadyHint, panelEffort, panelistRows, panelistsShareOneModel, panelToggleState, recommendationHeadline,
  recommendationReasons, requestFlow, rfcTitle, synthesizerLabel, teamRows, type GuidedLaunchBarProps, type LaunchApprovalFields,
} from './GuidedLaunchBar';
import { LAUNCH_NOW_SEC, launchDom, launchInput } from '../../testSupport/launch';
import { launchReadiness } from './launchReadiness';
import { formatQuotaPillText, type NormalizedProviderQuota } from './QuotaStatus';
import { LaunchPolicySlot } from './LaunchPolicySlot';
import { buildSnapshot } from './crossReview';
import { initialWorkflow, isStaleRecommendation, launchRequest, refreshedRecommendation, startKeyedLaunch } from './GuidedBrainstormStep';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';

const lineup: RecommendedLineup = {
  ready: true, roles: { planner: 'codex_sub' },
  model_overrides: { planner: 'codex_sub:gpt-6.2-sol@high' }, source: 'cli', notes_en: '', notes_zh: '',
};
const recommendation: WorkflowRecommendation = {
  mode: 'overnight', preset: null, size: 'large',
  lineup: { roles: lineup.roles, model_overrides: lineup.model_overrides!, size: 'medium' },
  reason_code: 'large_relay', explanation_key: 'workflow.large_relay',
  explanation_codes: ['size_estimated', 'large_relay', 'synthesizer_credentials_missing'],
  fallback: true, size_changed: true, substitutions: [],
};
const session: GuidedSession = {
  schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: 'previous-run',
  brainstorm: { messages: [], checklist: [], latest_rfc_draft: '# old', selected_l0_model: null, has_online_draft: true },
  workflow: { mode: 'panel', preset: 'specialist_panel', panel_enabled: true,
    lineup: { roles: lineup.roles, model_overrides: lineup.model_overrides!, size: 'medium' }, launch_request_id: 'old-key' },
  open_human_gate: null, open_drawer: null,
};

function props(overrides: Partial<GuidedLaunchBarProps> = {}): GuidedLaunchBarProps {
  return {
    recommendation, lineup, mode: 'overnight', previousSize: 'medium', showSwitch: true,
    panelFailure: MESSAGES.en.guided.m3.recommendation.reasons.synthesizer_credentials_missing,
    providers: ['codex_sub'], catalog: BUILTIN_MODEL_CATALOG,
    profiles: [{ id: 'one', name: 'My team', roles: lineup.roles, model_overrides: lineup.model_overrides!, updated_at: 1 }],
    pending: false, disabled: false, configIsDefault: false, onLineupChange: vi.fn(), onModeChange: vi.fn(),
    onSwitch: vi.fn(), onDismissSwitch: vi.fn(), onLaunch: vi.fn(), ...overrides,
  };
}

const copy = MESSAGES.en.guided.m3.recommendation;

describe('GuidedLaunchBar', () => {
  test.each([
    ['en', 'Lineup recommended for &quot;Eco&quot; budget', 'Custom lineup - does not change with the budget profile',
      'Planning, implementation, and milestone review use dedicated roles.'],
    ['zh', '阵容按「节省」档推荐', '手动调整的阵容，不随预算档位变化', '规划、施工和里程碑评审由各自的角色负责。'],
  ] as const)('explains automatic and hand-edited lineups in %s', (locale, automatic, custom, relayReason) => {
    vi.stubGlobal('window', { localStorage: { getItem: () => locale } });
    try {
      const render = (customized: boolean) => renderToStaticMarkup(createElement(I18nProvider, {
        children: createElement(GuidedLaunchBar, props({
          lineup: { ...lineup, budget: 'eco', customized },
          recommendation: { ...recommendation, size: 'medium', reason_code: 'medium_relay',
            explanation_codes: ['size_estimated', 'medium_relay'] },
        })),
      }));
      expect(render(false)).toContain(automatic);
      expect(render(false)).toContain(relayReason);
      const edited = render(true);
      expect(edited).toContain(custom);
      expect(edited).not.toContain(automatic);
    } finally { vi.unstubAllGlobals(); }
  });

  test('shows one conclusion, the ordered reasons and the disabled panel reason', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props()));
    expect(html).toContain('Recommended plan');
    expect(html).toContain('This is a large project. The team below will build it automatically');
    expect(html).toContain('Judged a large project from what the blueprint lists.');
    expect(html).toContain(copy.reasons.large_relay);
    expect(html).toContain(copy.reasons.synthesizer_credentials_missing);
    expect(html).toMatch(/type="checkbox" role="switch"[^>]*disabled=""/);
    expect(html).toContain(copy.panelHelp);
    expect(html).toContain(copy.panelUnavailable);
    expect(html).not.toContain('Overnight');
  });

  test('the team table shows display names, never raw provider:model@effort strings', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props()));
    expect(html).not.toContain('codex_sub:gpt-6.2-sol@high');
    const team = html.slice(html.indexOf('guided-launch-bar__team'), html.indexOf('guided-launch-bar__panel'));
    expect(team).not.toMatch(/\w+:[\w.-]+@\w+/);
    for (const header of ['Role', 'Tool', 'Model', 'Thinking effort']) expect(team).toContain(header);
  });

  test('offers role, tool, model, effort and saved lineup controls in the drawer', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props()));
    for (const value of ['Adjust team', 'Tool', 'Model', 'Thinking effort', 'My team', 'codex_sub']) expect(html).toContain(value);
    expect(html).toContain('<details');
    expect(html).toContain('class="guided-setup__input"');
    expect(html).not.toMatch(/#[0-9a-f]{6}/i);
  });

  test('a partly ready panel stays available and names the missing specialists', () => {
    const partial = { ...recommendation, missing_panelists: ['codex_sub', 'dsh_opencode'] };
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ recommendation: partial, panelFailure: null })));
    expect(html).toContain('Some specialists are not ready (OpenAI Codex, DeepSeek Harness · OpenCode Go)');
    expect(html).not.toMatch(/role="switch"[^>]*disabled=""/);
  });

  test('a pending start disables the launch action and leaves the size switch visible', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ pending: true })));
    expect(html).toMatch(/<button[^>]*action-dock__primary[^>]*disabled=""/);
    expect(html).toContain(MESSAGES.en.guided.m3.launch.launching);
    expect(html).toContain('data-current-size="medium"');
  });

  test('does not show the size switch when sizes match or the user dismissed it', () => {
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, props({ showSwitch: false })))).not.toContain('workflow-switch-pill');
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, props({ previousSize: 'large' })))).not.toContain('workflow-switch-pill');
  });

  test('explains a disabled size switch only when the recommended panel is unavailable', () => {
    const hint = MESSAGES.en.guided.m3.workflowSwitch.disabled;
    const pill = (html: string) => html.slice(html.indexOf('workflow-switch-pill'), html.indexOf('workflow-switch-pill__actions'));
    const panel = { ...recommendation, mode: 'panel' as const };

    expect(pill(renderToStaticMarkup(createElement(GuidedLaunchBar, props({ recommendation: panel }))))).toContain(hint);
    const locked = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ recommendation: panel, panelFailure: null, pending: true })));
    expect(pill(locked)).not.toContain(hint);
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, props({ panelFailure: null }))).includes(hint)).toBe(false);
  });
});

describe('default project lineup notice', () => {
  test.each(['en', 'zh'] as const)('shows the notice and a project-config link in %s', (locale) => {
    vi.stubGlobal('window', { localStorage: { getItem: () => locale } });
    try {
      const html = renderToStaticMarkup(createElement(I18nProvider, {
        children: createElement(GuidedLaunchBar, props({ configIsDefault: true, onOpenBudget: vi.fn() })),
      }));
      const launch = MESSAGES[locale].guided.m3.launch;
      expect(html).toContain(launch.defaultLineupNotice);
      const link = /<a[^>]*\sdata-open-project-config[^>]*>(.*?)<\/a>/.exec(html);
      assert(link);
      expect(link[0]).toContain('href="#/settings/workflow?group=roles"');
      expect(link[1]).toBe(launch.defaultLineupOpenConfig);
    } finally { vi.unstubAllGlobals(); }
  });

  test('renders independently of the lineup budget sentence', () => {
    const notice = MESSAGES.en.guided.m3.launch.defaultLineupNotice;
    const withoutBudget = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ configIsDefault: true })));
    expect(withoutBudget).toContain(notice);
    expect(withoutBudget).not.toContain('data-lineup-budget');
    for (const variant of [{ ...lineup, budget: 'eco' as const }, { ...lineup, customized: true }]) {
      const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ configIsDefault: true, lineup: variant })));
      expect(html).toContain('data-lineup-budget');
      expect(html).toContain(notice);
    }
  });

  test('renders neither the notice nor the link when the config is not the default', () => {
    const launch = MESSAGES.en.guided.m3.launch;
    for (const configIsDefault of [false, undefined]) {
      const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ configIsDefault, onOpenBudget: vi.fn() })));
      expect(html).not.toContain(launch.defaultLineupNotice);
      expect(html).not.toContain(launch.defaultLineupOpenConfig);
      expect(html).not.toContain('data-open-project-config');
    }
  });

  test('shows the notice alone when there is no project-config action', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ configIsDefault: true })));
    expect(html).toContain(MESSAGES.en.guided.m3.launch.defaultLineupNotice);
    expect(html).not.toContain('data-open-project-config');
  });
});

describe('effort pickers follow the server lists', () => {
  const geminiCli = { ...lineup, roles: { planner: 'gemini_sub', coder: 'codex_sub' },
    model_overrides: { planner: 'gemini_sub:gemini-2.5-pro', coder: 'codex_sub:gpt-6.2-sol@high' } };
  const models: ModelCatalogEntry[] = [
      { id: 'gemini-2.5-pro', label: 'Gemini 2.5 Pro', family: 'gemini', providers: ['gemini_sub'], status: 'legacy' as const,
        cost_tier: 'flagship' as const, rank: 1, efforts: [], default_effort: 'medium',
        provider_efforts: { gemini_sub: [] }, effort_sources: { gemini_sub: 'cli_declared' as const } },
      { id: 'gpt-6.2-sol', label: 'GPT-6.2 Sol', family: 'openai', providers: ['codex_sub'], status: 'latest' as const,
        cost_tier: 'standard' as const, rank: 1, efforts: ['low', 'medium', 'high'], default_effort: 'high',
        provider_efforts: { codex_sub: ['low', 'medium', 'high'] }, effort_sources: { codex_sub: 'default' as const } },
  ];
  const catalog = { ...BUILTIN_MODEL_CATALOG, models };

  test('a tool without effort shows a note, and unconfirmed levels are marked unverified', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ lineup: geminiCli, catalog })));
    expect(html).toContain(MESSAGES.en.guided.setup.effortUnsupported);
    expect(html).toContain('guided-launch-bar__unverified');
    expect(html.match(/guided-launch-bar__effort-none/g)).toHaveLength(1);
  });
});

describe('unified model pickers in the team editor', () => {
  const sol: ModelCatalogEntry = {
    id: 'gpt-6.2-sol', label: 'GPT-6.2 Sol', family: 'openai', providers: ['codex_sub'], status: 'latest',
    cost_tier: 'standard', rank: 1, efforts: ['low', 'medium', 'high'], default_effort: 'high',
    provider_efforts: { codex_sub: ['low', 'medium', 'high'] }, provider_speeds: { codex_sub: ['fast'] },
    context_window: 200_000, provider_context_windows: { codex_sub: 400_000, openai_http: 1_000_000 },
  };
  const catalog = { ...BUILTIN_MODEL_CATALOG, models: [sol] };

  test('display resolves ranked ties once per catalog and preserves global fallback', () => {
    let reads = 0;
    const models = ['global', 'slow', 'best', 'tie'].map((label, index) => ({
      ...sol, label, providers: [index ? 'codex_sub' : 'other'],
      get rank() { reads++; return index === 1 ? 9 : 1; },
    }));
    const members = Array.from({ length: 12 }, (_, i) => ({
      id: String(i), perspective: 'UX', provider: i ? 'codex_sub' : 'missing', model: sol.id,
    }));
    const team = {
      roles: Object.fromEntries(members.map(m => [m.id, m.provider])),
      model_overrides: Object.fromEntries(members.map(m => [m.id, m.provider + ':' + m.model])),
    };
    const expected = members.map((_, i) => i ? 'best' : 'global');
    expect(teamRows(team, { ...catalog, models }, 'en', '').map(row => row.model)).toEqual(expected);
    expect(panelistRows(members, { ...catalog, models }, 'en', MESSAGES.en.guided.m3).map(row => row.model)).toEqual(expected);
    expect(reads).toBeLessThanOrEqual(8);
    expect(teamRows(team, catalog, 'en', '')[1].model).toBe(sol.label);
  });

  test('both DSH channel selectors update only their own seat', async () => {
    const { doc, render } = launchDom();
    const providers = ['dsh_deepseek', 'dsh_opencode'];
    const [provider, next] = providers;
    let reads = 0;
    const models = [sol.id, 'another'].map(id => ({ ...sol, id, providers, get rank() { reads++; return 1; } }));
    const onLineupChange = vi.fn(), onPanelistsChange = vi.fn();
    const panelists = [{ id: 'ux_copy', perspective: 'UX', provider, model: sol.id }];
    await render(createElement(GuidedLaunchBar, props({
      mode: 'panel', panelFailure: null, providers, panelists, onPanelistsChange, onLineupChange,
      lineup: { ...lineup, roles: { planner: provider }, model_overrides: { planner: provider + ':' + sol.id } },
      recommendation: { ...recommendation, panelists }, catalog: { ...catalog, models },
    })));
    const channels = collectElements(doc.body, el => el.tagName === 'SELECT' && propsOf(el).value === provider);
    expect(channels).toHaveLength(2);
    expect(reads).toBe(2);
    const select = (el: TestElement) => (propsOf(el).onChange as (event: object) => void)({ currentTarget: { value: next } });
    select(channels[0]);
    expect(onLineupChange).toHaveBeenCalledWith(expect.objectContaining({ roles: { planner: next } }));
    expect(onPanelistsChange).not.toHaveBeenCalled();
    select(channels[1]);
    expect(onPanelistsChange).toHaveBeenCalledWith([expect.objectContaining({ id: 'ux_copy', provider: next })]);
    expect(onLineupChange).toHaveBeenCalledTimes(1);
  });

  test('role and specialist pickers carry auto, custom, channel windows, effort, +fast and disabled reasons', () => {
    const spy = vi.spyOn(modelPickerModule, 'ModelPicker');
    try {
      renderToStaticMarkup(createElement(GuidedLaunchBar, props({
        lineup: { ...lineup, model_overrides: { planner: 'codex_sub:gpt-6.2-sol@high+fast' } },
        catalog, providers: ['claude_sub'],
      })));
      const role = spy.mock.calls.map(call => call[0]).find(picker => String(picker.id).includes('-role-'));
      assert(role);
      expect(role.allowAuto).toBe(true);
      expect(role.autoLabel).toBe(MESSAGES.en.guided.setup.modelGroupLatest);
      expect(role.allowCustom).toBe(true);
      expect(role.options.find(option => option.id === 'gpt-6.2-sol')).toMatchObject({
        label: 'GPT-6.2 Sol', provider: 'codex_sub', model: 'gpt-6.2-sol',
        effort: 'high', speed: 'fast', contextWindow: 400_000,
        provider_context_windows: { codex_sub: 400_000, openai_http: 1_000_000 },
      });
      expect(role.getOptionDisabledReason?.({ id: 'x', label: 'x', provider: 'codex_sub', model: 'x' }))
        .toBe(MESSAGES.en.guided.m3.l0Model.toolNotReady);
      expect(role.getOptionDisabledReason?.({ id: 'x', label: 'x', provider: 'claude_sub', model: 'x' })).toBeNull();

      spy.mockClear();
      const panelists = [{ id: 'ux_copy', perspective: 'UX', provider: 'codex_sub', model: 'custom-unknown@high' }];
      renderToStaticMarkup(createElement(GuidedLaunchBar, props({
        lineup: { ...lineup, model_overrides: { planner: 'codex_sub:custom-unknown@high' } },
        mode: 'panel', panelFailure: null, providers: ['codex_sub'],
        panelists, onPanelistsChange: vi.fn(), catalog, recommendation: { ...recommendation, panelists },
      })));
      const panelist = spy.mock.calls.map(call => call[0]).find(picker => String(picker.id).includes('-panelist-'));
      assert(panelist);
      expect(panelist.allowAuto).toBeFalsy();
      expect(panelist.allowCustom).toBe(true);
      expect(panelist.options.map(option => option.id)).toContain('custom-unknown');
      expect(panelist.options.find(option => option.id === 'custom-unknown')).toMatchObject({
        label: 'custom-unknown', effort: 'high',
      });
    } finally { spy.mockRestore(); }
  });

  test('a cooling provider is sorted after ready options with a cooldown hint', async () => {
    const spy = vi.spyOn(modelPickerModule, 'ModelPicker');
    let role: ModelPickerProps | undefined;
    try {
      renderToStaticMarkup(createElement(GuidedLaunchBar, props({
        lineup: { ...lineup, model_overrides: { planner: 'codex_sub:gpt-6.2-sol@high' } },
        catalog, providers: ['claude_sub', 'codex_sub'],
        quotas: [{
          provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 60, consecutive_429s: 1,
          reset_at: null, quota_kind: 'unknown', rate_limit_summary: '',
        }],
        nowSec: LAUNCH_NOW_SEC,
      })));
      role = spy.mock.calls.map(call => call[0]).find(picker => String(picker.id).includes('-role-planner'));
    } finally { spy.mockRestore(); }
    assert(role);
    expect(role.sortContext?.readyProviders).toEqual(['claude_sub', 'codex_sub']);
    expect(role.sortContext?.cooldownProviders).toEqual(new Set(['codex_sub']));

    const { doc, render } = launchDom();
    const ready: ModelPickerOption = { id: 'claude_sub:opus', label: 'Claude Opus', provider: 'claude_sub', model: 'opus' };
    await render(createElement(modelPickerModule.ModelPicker, {
      options: [...role.options, ready],
      sortContext: role.sortContext,
      value: '', onChange: vi.fn(), locale: 'en', ariaLabel: 'Model',
    }));
    const trigger = collectElements(doc.body, el => el.getAttribute('aria-haspopup') === 'listbox')[0];
    await act(async () => (propsOf(trigger).onClick as () => void)());
    const rows = collectElements(doc.body, el => el.getAttribute('role') === 'option');
    const ids = rows.map(row => row.getAttribute('data-model-picker-option')).filter(Boolean);
    expect(ids).toEqual(['claude_sub:opus', 'gpt-6.2-sol']);
    const cooling = rows.find(row => row.getAttribute('data-model-picker-option') === 'gpt-6.2-sol');
    expect(cooling?.textContent).toContain(MESSAGES.en.modelPicker.cooldown);
  });

  test('passes subscriptionOnly from the policy slot into the picker context', () => {
    const spy = vi.spyOn(modelPickerModule, 'ModelPicker');
    try {
      renderToStaticMarkup(createElement(GuidedLaunchBar, props({
        lineup: { ...lineup, model_overrides: { planner: 'codex_sub:gpt-6.2-sol@high' } },
        catalog,
        policySlot: createElement(LaunchPolicySlot, {
          locale: 'en', subscriptionOnly: true, onToggle: vi.fn(),
          summary: { roles: [], meteredProviders: [], blocked: false },
        }),
      })));
      const role = spy.mock.calls.map(call => call[0]).find(picker => String(picker.id).includes('-role-planner'));
      assert(role);
      expect(role.sortContext?.subscriptionOnly).toBe(true);
      expect(role.sortContext?.cooldownProviders).toEqual(new Set());
    } finally { spy.mockRestore(); }
  });
});

describe('recommendation display helpers', () => {
  test('adjacent roles on the same tool, model and effort share a row', () => {
    const row = (role: string, model: string) => ({ role, roleLabel: role, tool: 'Claude Code', model, effort: 'High' });
    const merged = mergeTeamRows([row('l0', 'Opus'), row('l1', 'Opus'), row('l2', 'Sonnet'), row('l3', 'Sonnet'),
      row('l4', 'Opus')], ', ');
    expect(merged.map((item) => item.roleLabel)).toEqual(['l0, l1', 'l2, l3', 'l4']);
    expect(merged[0].role).toBe('l0+l1');
    expect(mergeTeamRows([], ', ')).toEqual([]);
  });

  test('team rows use catalog model and effort labels', () => {
    const [row] = teamRows(lineup, BUILTIN_MODEL_CATALOG, 'en', 'Tool default');
    const model = BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'gpt-6.2-sol')!;
    const effort = BUILTIN_MODEL_CATALOG.efforts.find((entry) => entry.id === 'high')!;
    expect(row).toEqual({ role: 'planner', roleLabel: 'planner', tool: 'OpenAI Codex', model: model.label, effort: effort.label });
    expect(teamRows({ roles: { bulk_worker: 'dsh_opencode' }, model_overrides: {} }, BUILTIN_MODEL_CATALOG, 'zh', '工具默认')[0])
      .toMatchObject({ tool: 'DeepSeek Harness · OpenCode Go', model: '工具默认', effort: '' });
  });

  test.each([
    ['not_installed', 'claude_sub', null, null, 'Claude Code for L1 Tactical Planner is not installed',
      'L1 战术规划 的 Claude Code 未安装'],
    ['not_authenticated', 'codex_sub', 'codex login', null,
      'OpenAI Codex for L1 Tactical Planner is not signed in. Run `codex login` in a terminal.',
      'L1 战术规划 的 OpenAI Codex 未登录：在终端运行 `codex login`'],
    ['missing_key', 'anthropic_http', null, 'ANTHROPIC_API_KEY',
      'Anthropic API for L1 Tactical Planner is missing an API key. Check ANTHROPIC_API_KEY.',
      'L1 战术规划 的 Anthropic API 缺少密钥：检查 ANTHROPIC_API_KEY'],
    ['unknown', 'custom_cli', null, null, 'custom_cli for L1 Tactical Planner is unavailable. Run `baton doctor` to check.',
      'L1 战术规划 的 custom_cli 不可用，请运行 `baton doctor` 检查'],
  ] as const)('renders the %s hint for %s in both locales', (reason, provider, login_cmd, api_key_env, english, chinese) => {
    const entry: LaunchNotReadyEntry = { role: 'tactical_planner', provider, reason, login_cmd, api_key_env };
    expect(notReadyHint(entry, 'en')).toBe(english);
    expect(notReadyHint(entry, 'zh')).toBe(chinese);
  });

  test.each([['dsh', 'dsh_opencode'], ['gemini', 'gemini_sub'], ['agy', 'agy_sub']])(
    'directs the user to the interactive sign-in prompts for %s', (command, provider) => {
      const entry: LaunchNotReadyEntry = {
        role: 'tactical_planner', provider, reason: 'not_authenticated', login_cmd: command, api_key_env: null,
      };
      expect(notReadyHint(entry, 'en')).toContain(`Run \`${command}\` and follow the prompts to sign in.`);
      expect(notReadyHint(entry, 'zh')).toContain(`运行 \`${command}\` 并按提示登录`);
      expect(renderToStaticMarkup(createElement(LaunchNotReadyHints, { entries: [entry], locale: 'en' })))
        .toContain(`<code>${command}</code>`);
    },
  );

  test('lists one hint per blocked role in the launch bar', () => {
    const entries: LaunchNotReadyEntry[] = [
      { role: 'planner', provider: 'codex_sub', reason: 'not_installed', login_cmd: 'codex login', api_key_env: null },
      { role: 'reviewer', provider: 'openai_http', reason: 'missing_key', login_cmd: null, api_key_env: 'OPENAI_API_KEY' },
    ];
    const hints = renderToStaticMarkup(createElement(LaunchNotReadyHints, { entries, locale: 'en' }));
    expect(hints).toContain(MESSAGES.en.guided.m3.launch.notReadyTitle);
    expect(hints.match(/guided-launch-bar__not-ready-title/g)).toHaveLength(1);
    expect(hints).toContain(notReadyHint(entries[0], 'en'));
    expect(hints).toContain(notReadyHint(entries[1], 'en'));
    expect(hints.match(/<p[ >]/g)).toHaveLength(entries.length + 1);
    const bar = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ notReady: entries })));
    expect(bar).toContain(notReadyHint(entries[0], 'en'));
    expect(bar).toContain(notReadyHint(entries[1], 'en'));
  });

  test('marks a ready tool whose sign-in could not be verified', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ authUnverified: ['codex_sub'] })));
    expect(html).toContain('guided-launch-bar__login-unverified');
    expect(html).toContain(MESSAGES.en.guided.setup.loginUnverified);
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, props())))
      .not.toContain('guided-launch-bar__login-unverified');
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, props({ authUnverified: [] }))))
      .not.toContain('guided-launch-bar__login-unverified');
  });

  test('marks a selected specialist by provider ID, even when another tool has the same display name', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({
      mode: 'panel', authUnverified: ['dsh_opencode'], panelists: [
        { id: 'one', perspective: 'product', provider: 'dsh_opencode', model: 'one' },
        { id: 'two', perspective: 'quality', provider: 'dsh_deepseek', model: 'two' },
      ],
    })));
    expect(html.match(/guided-launch-bar__login-unverified/g)).toHaveLength(1);
    expect(html).toContain('one<span class="guided-launch-bar__login-unverified"');
  });

  test('describes a fallback warning with the role, primary tool and fallback', () => {
    const warning: RoleFallbackWarning = {
      code: 'role_fallback_only', role: 'tactical_planner', provider: 'claude_sub', fallback: 'codex_sub',
      reason: 'not_installed', login_cmd: 'claude auth login', api_key_env: null,
    };
    expect(fallbackWarningText(warning, 'en'))
      .toBe('L1 Tactical Planner is using fallback OpenAI Codex because Claude Code is not ready.');
    expect(fallbackWarningText(warning, 'zh')) .toBe('L1 战术规划 的主工具 Claude Code 未就绪，本次运行改用备用 OpenAI Codex。');
  });

  test('reasons keep backend order, fill names and stop at three', () => {
    const many = { ...recommendation, explanation_codes: ['size_from_model', 'large_relay', 'panelist_not_ready', 'provider_substituted'],
      missing_panelists: ['codex_sub'] };
    expect(recommendationReasons(many, copy)).toEqual([
      'The architect model sized this as a large project.', copy.reasons.large_relay, 'Some panel specialists are not ready: OpenAI Codex.',
    ]);
    expect(recommendationReasons({ ...recommendation, explanation_codes: ['mystery'] }, copy)).toEqual([copy.unknownReason]);
    const zh = MESSAGES.zh.guided.m3.recommendation;
    expect(recommendationHeadline({ ...recommendation, reason_code: 'small_eco', size: 'small' }, zh))
      .toBe('评估为小型项目，建议使用精简阵容自动施工。');
    expect(recommendationHeadline({ ...recommendation, lineup: null }, copy)).toBe(copy.headlines.no_lineup);
  });

  test('a small project describes its plan once, in the flow line that matches the run', () => {
    const small = { ...recommendation, size: 'small' as const, reason_code: 'small_eco',
      explanation_codes: ['size_estimated', 'small_eco', 'provider_substituted', 'eco_model_unavailable'] };
    expect(recommendationReasons(small, copy)).toEqual([
      'Judged a small project from what the blueprint lists.', copy.reasons.small_eco, copy.reasons.provider_substituted,
    ]);
    const m3 = MESSAGES.en.guided.m3;
    expect(flowLine({ flow: 'lean', reason: null, switchable: true }, 'small', m3)).toEqual({ text: m3.launch.flowLean, reason: null });
    expect(flowLine({ flow: 'full', reason: 'lean_flow_off', switchable: true }, 'small', m3))
      .toEqual({ text: m3.launch.flowFullSmall, reason: m3.launch.flowWhy.lean_flow_off });
    expect(flowLine({ flow: 'full', reason: 'size_not_small', switchable: false }, 'medium', m3))
      .toEqual({ text: m3.launch.flowFull, reason: m3.launch.flowWhy.size_not_small });
    expect(flowLine(null, 'small', m3)).toEqual({ text: m3.launch.flowChecking, reason: null });
    expect(flowLine('inherited', 'small', m3)).toEqual({ text: m3.launch.flowInherited, reason: null });
    expect(MESSAGES.zh.guided.m3.launch.flowFullSmall).toContain('逐项评审');
  });

  test('the panel switch is disabled with a reason only when the panel cannot run', () => {
    expect(panelToggleState('Needs a key.', false)).toEqual({ disabled: true, reason: 'Needs a key.' });
    expect(panelToggleState(null, false)).toEqual({ disabled: false, reason: null });
    expect(panelToggleState(null, true)).toEqual({ disabled: true, reason: null });
  });
});

describe('the flow this run will use', () => {
  const lean = { size: 'small' as const, flow: 'lean' as const, flow_reason: 'small_rfc_has_verification' };
  const smallLineup = { roles: { planner: 'codex_sub' }, model_overrides: {}, size: 'small' as const };
  const request = (extra: Record<string, unknown> = {}) => ({ mode: 'overnight' as const, lineup: smallLineup, ...extra });

  test('follows the engine checks in order: size, panel, the switch, then the check command', () => {
    expect(requestFlow(request({ lineup: { ...smallLineup, size: 'medium' } }), lean))
      .toEqual({ flow: 'full', reason: 'size_not_small', switchable: false });
    expect(requestFlow(request({ mode: 'panel' }), lean)).toEqual({ flow: 'full', reason: 'panel_mode', switchable: false });
    expect(requestFlow(request({ lean_flow: false }), lean)).toEqual({ flow: 'full', reason: 'lean_flow_off', switchable: true });
    expect(requestFlow(request(), lean)).toEqual({ flow: 'lean', reason: null, switchable: true });
    expect(requestFlow(request(), { size: 'small', flow: 'full' }))
      .toEqual({ flow: 'full', reason: 'no_verification_command', switchable: false });
  });

  test('is unknown until a small recommendation says whether the document has a check to run', () => {
    expect(requestFlow(request(), { size: 'small' })).toBeNull();
    expect(requestFlow(request(), { size: 'medium', flow: 'full' })).toBeNull();
    expect(requestFlow(request(), null)).toBeNull();
    expect(requestFlow(request({ lineup: { roles: {}, model_overrides: {} } }), null))
      .toEqual({ flow: 'full', reason: 'size_not_small', switchable: false });
  });

  test('the request carries lean_flow false only when the switch is off and the run would be lean', () => {
    const build = (leanFlow: boolean, extra: { mode?: 'overnight' | 'panel'; size?: 'small' | 'medium'; flow?: 'lean' | 'full' } = {}) =>
      launchRequest('# RFC', { ...smallLineup, size: extra.size ?? 'small' }, extra.mode ?? 'overnight', null, leanFlow,
        { size: extra.size ?? 'small', flow: extra.flow ?? 'lean' });
    expect(build(true)).toEqual({ rfc_markdown: '# RFC', mode: 'overnight', lineup: smallLineup, preset: null });
    expect(build(false)).toEqual({ rfc_markdown: '# RFC', mode: 'overnight', lineup: smallLineup, preset: null, lean_flow: false });
    for (const extra of [{ size: 'medium' as const }, { mode: 'panel' as const }, { flow: 'full' as const }]) {
      expect(build(false, extra), JSON.stringify(extra)).not.toHaveProperty('lean_flow');
    }
  });

  test('the request carries pause_after_plan true only when that switch is on', () => {
    const build = (pause?: boolean) => launchRequest('# RFC', { ...smallLineup, size: 'medium' }, 'overnight', null, true,
      { size: 'medium', flow: 'full' }, null, undefined, null, pause);
    expect(build(true)).toEqual({
      rfc_markdown: '# RFC', mode: 'overnight', lineup: { ...smallLineup, size: 'medium' }, preset: null, pause_after_plan: true,
    });
    expect(build(false)).not.toHaveProperty('pause_after_plan');
    expect(build()).not.toHaveProperty('pause_after_plan');
  });
});

describe('pause after planning switch', () => {
  const launch = MESSAGES.en.guided.m3.launch;
  const policy: ApprovalPolicySummary = { gates: gatesForPreset('smart_guard'), preset: 'smart_guard' };

  test.each(['en', 'zh'] as const)('sits right below the approval policy, off by default, even without the lean switch (%s)', (locale) => {
    vi.stubGlobal('window', { localStorage: { getItem: () => locale } });
    try {
      const copy = MESSAGES[locale].guided.m3.launch;
      const onChange = vi.fn();
      const html = renderToStaticMarkup(createElement(I18nProvider, {
        children: createElement(GuidedLaunchBar, props({
          approvalPolicy: policy, flow: { text: 'Flow sentence.', reason: null }, leanFlow: null,
          pauseAfterPlan: { checked: false, onChange },
        })),
      }));
      const block = html.slice(html.indexOf('data-pause-after-plan'));
      expect(html.indexOf('data-approval-policy')).toBeLessThan(html.indexOf('data-pause-after-plan'));
      expect(html.indexOf('data-pause-after-plan')).toBeLessThan(html.indexOf('guided-launch-bar__flow"'));
      expect(block).toMatch(/^[^>]*>\s*<label class="guided-launch-bar__panel-switch"><input type="checkbox" role="switch"/);
      expect(block.slice(0, block.indexOf('</label>'))).not.toContain('checked=""');
      expect(block).toContain(copy.pauseAfterPlan);
      expect(block).toContain(copy.pauseAfterPlanHint);
      expect(html).not.toContain(copy.leanSwitch);
      expect(onChange).not.toHaveBeenCalled();
    } finally { vi.unstubAllGlobals(); }
  });

  test('reports its change, shows when on, and is absent when not given (a revision)', async () => {
    const onChange = vi.fn();
    const { container, root: mounted } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
    const root = mounted as unknown as Root;
    const pauseSwitch = () => {
      const [block] = collectElements(container, (el) => el.getAttribute('data-pause-after-plan') !== null);
      return block && collectElements(block, (el) => el.tagName === 'INPUT')[0];
    };
    try {
      await act(async () => root.render(createElement(GuidedLaunchBar, props({ pauseAfterPlan: { checked: true, onChange } }))));
      expect(propsOf(pauseSwitch()!)).toMatchObject({ checked: true, role: 'switch', disabled: false });
      (propsOf(pauseSwitch()!).onChange as (event: object) => void)({ currentTarget: { checked: false } });
      expect(onChange).toHaveBeenCalledWith(false);
      await act(async () => root.render(createElement(GuidedLaunchBar, props({ pauseAfterPlan: { checked: false, onChange }, pending: true }))));
      expect(propsOf(pauseSwitch()!).disabled).toBe(true);
      await act(async () => root.render(createElement(GuidedLaunchBar, props({ pauseAfterPlan: null }))));
      expect(pauseSwitch()).toBeUndefined();
      expect(container.textContent).not.toContain(launch.pauseAfterPlan);
    } finally {
      act(() => root.unmount());
      vi.unstubAllGlobals();
    }
  });
});

describe('launch confirmation', () => {
  const m3 = MESSAGES.en.guided.m3;
  const pair = { planner: 'codex_sub:gpt-6.2-sol@high', coder: 'codex_sub:gpt-6.2-sol@high' };
  const saved = {
    launch_request_id: 'saved-key', rfc_markdown: '\n# Health endpoint\n\n## Goals\n- Add it.\n', mode: 'panel' as const,
    lineup: { roles: { planner: 'codex_sub', coder: 'codex_sub' }, model_overrides: pair, size: 'small' as const }, preset: null,
  };
  const context = { locale: 'en' as const, copy: m3, inherited: false, budget: 'Balanced', missingSections: [] };

  test('the title is the first line heading, with a fixed fallback', () => {
    expect(rfcTitle('\n  \n# Health endpoint  \n## Goals')).toBe('Health endpoint');
    expect(rfcTitle('Intro line\n# Later heading')).toBeNull();
    expect(rfcTitle('## Second level')).toBeNull();
    expect(rfcTitle('')).toBeNull();
    expect(launchConfirmation({ ...saved, rfc_markdown: 'No heading' }, BUILTIN_MODEL_CATALOG, null, context).title)
      .toBe(m3.launch.untitled);
  });

  test('renders exactly the request it will send, with display names only', () => {
    const view = launchConfirmation(saved, BUILTIN_MODEL_CATALOG, { size: 'small', flow: 'lean' }, context);
    const model = BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'gpt-6.2-sol')!.label;
    const effort = BUILTIN_MODEL_CATALOG.efforts.find((entry) => entry.id === 'high')!.label;
    expect(view).toEqual({
      title: 'Health endpoint',
      team: [{ role: 'planner+coder', roleLabel: 'planner, coder', tool: 'OpenAI Codex', model, effort }],
      mode: m3.launch.modePanel, flow: { text: m3.launch.flowFullSmall, reason: m3.launch.flowWhy.panel_mode },
      budget: 'Balanced', missingSections: null,
    });
    expect(JSON.stringify(view)).not.toMatch(/codex_sub|gpt-6\.2-sol@high/);
    const overnight = launchConfirmation({ ...saved, mode: 'overnight', lean_flow: false }, BUILTIN_MODEL_CATALOG,
      { size: 'small', flow: 'lean' }, { ...context, missingSections: ['Constraints', 'Acceptance Criteria'] });
    expect(overnight.mode).toBe(m3.recommendation.overnight);
    expect(overnight.flow.reason).toBe(m3.launch.flowWhy.lean_flow_off);
    expect(overnight.missingSections).toBe(
      'The document is missing these sections: Constraints, Acceptance Criteria. You can still start the build.');
    expect(launchConfirmation(saved, BUILTIN_MODEL_CATALOG, null, { ...context, inherited: true }).flow)
      .toEqual({ text: m3.launch.flowInherited, reason: null });
  });

  test('the card shows the flow, labels each per-run choice and confirms in a modal', () => {
    const view = launchConfirmation(saved, BUILTIN_MODEL_CATALOG, { size: 'small', flow: 'lean' },
      { ...context, missingSections: ['Constraints'] });
    const onConfirm = vi.fn();
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({
      flow: { text: 'Flow sentence.', reason: 'Why not lean.' }, leanFlow: { checked: false, onChange: vi.fn() },
      confirmation: view, onConfirm, onCancelConfirm: vi.fn(), onOpenBudget: vi.fn(),
    })));
    expect(html).toContain('Flow sentence.');
    expect(html).toContain('Why not lean.');
    expect(html).toContain(m3.launch.leanSwitch);
    expect(html.match(/type="checkbox" role="switch"/g)).toHaveLength(2);
    // Both the suggested workflow switch and loading a saved team affect only this run.
    expect(html.match(/guided-launch-bar__scope">This run only</g)).toHaveLength(8);
    expect(html).toMatch(/<dialog[^>]*>[\s\S]*guided-launch-bar__confirm/);
    // Without a run limits row, the budget row keeps the link to project settings.
    expect(html).toContain('data-open-budget');
    for (const text of ['Health endpoint', 'OpenAI Codex', m3.launch.modePanel, m3.launch.flowFullSmall,
      m3.launch.flowWhy.panel_mode, 'Balanced', m3.launch.projectDefault, m3.launch.changeBudget, m3.launch.confirm,
      'The document is missing these sections: Constraints.']) { expect(html).toContain(text); }
    const closed = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ flow: { text: 'Flow sentence.', reason: null } })));
    expect(closed).toContain('action-dock__primary');
    expect(closed).not.toContain('Use the lean flow');
    expect(closed.match(/guided-launch-bar__scope">This run only</g)).toHaveLength(4);
  });
});

describe('workflow restoration', () => {
  test('uses the backend revalidated previous lineup and rejects an unavailable panel', () => {
    const result = initialWorkflow(recommendation, session, lineup);
    expect(result.lineup.roles).toEqual(session.workflow.lineup.roles);
    expect(result.lineup.model_overrides).toEqual(session.workflow.lineup.model_overrides);
    expect(result.mode).toBe('overnight');
    expect(result.showSwitch).toBe(true);
  });

  test('replaces an invalid previous lineup with the backend repair and only proposes actual size changes', () => {
    const repaired = { ...recommendation, lineup: { roles: { planner: 'gemini_sub' }, model_overrides: {}, size: 'medium' as const },
      size: 'medium' as const, size_changed: false, explanation_codes: ['provider_substituted'] };
    const result = initialWorkflow(repaired, session, lineup);
    expect(result.lineup.roles).toEqual({ planner: 'gemini_sub' });
    expect(result.showSwitch).toBe(false);
    expect(initialWorkflow(recommendation, { ...session, active_run_id: null }, lineup).showSwitch).toBe(false);
  });
});

describe('panel specialists', () => {
  const panelists = [
    { id: 'ux', perspective: 'UX & Copy', provider: 'codex_sub', model: 'gpt-6.2-sol@high' },
    { id: 'legal', perspective: 'Licensing', provider: 'codex_sub', model: 'gpt-6.2-sol' },
  ];
  const model = BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'gpt-6.2-sol')!.label;

  test('a checked panel lists each specialist by perspective, tool and model', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar,
      props({ mode: 'panel', panelFailure: null, recommendation: { ...recommendation, panelists } })));
    expect(html).toContain(copy.panelMembers);
    expect(html).toContain(`UX &amp; Copy: OpenAI Codex · ${model}`);
    expect(html).toContain(`Licensing: OpenAI Codex · ${model}`);
    // The option values of the team editor carry raw ids; the list itself must not.
    expect(/guided-launch-bar__confirm-team">(.*?)<\/ul>/.exec(html)![1]).not.toMatch(/codex_sub|gpt-6\.2-sol/);
  });

  test('the list is absent while the panel is off or the specialists are unknown', () => {
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar,
      props({ panelFailure: null, recommendation: { ...recommendation, panelists } })))).not.toContain(copy.panelMembers);
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, props({ mode: 'panel', panelFailure: null }))))
      .not.toContain(copy.panelMembers);
  });

  test('the built-in perspectives are translated; custom ones are shown as written', () => {
    const zh = MESSAGES.zh.guided.m3.recommendation;
    expect(panelistRows(panelists, BUILTIN_MODEL_CATALOG, 'zh', MESSAGES.zh.guided.m3).map((row) => row.roleLabel))
      .toEqual([zh.panelPerspectives['UX & Copy'], 'Licensing']);
  });
});

describe('specialists the user chooses', () => {
  const planned = [
    { id: 'ux_copy', perspective: 'UX & Copy', provider: 'claude_sub', model: 'claude-opus-5-5@medium' },
    { id: 'visual_structure', perspective: 'Visual & Structure', provider: 'codex_sub', model: 'gpt-6.2-sol@medium' },
    { id: 'source_safety', perspective: 'Source & Safety', provider: 'codex_sub', model: 'gpt-6.2-astra@medium' },
  ];
  const panelProps = (overrides: Partial<GuidedLaunchBarProps> = {}) => props({
    mode: 'panel', panelFailure: null, providers: ['claude_sub', 'codex_sub', 'dsh_opencode'],
    recommendation: { ...recommendation, panelists: planned, panel_ranking_as_of: '2026-11-23' },
    onPanelistsChange: vi.fn(), ...overrides,
  });
  const readyProviders = ['claude_sub', 'codex_sub'];

  test('a saved team uses current perspectives and coerces an illegal effort', () => {
    const saved = [{ ...planned[0], perspective: 'Old perspective', model: 'claude-opus-5-5@invalid' }, ...planned.slice(1)];
    expect(applySavedPanelists([...saved].reverse(), planned, readyProviders, BUILTIN_MODEL_CATALOG)).toEqual(planned);
    expect(saved[0].model).toBe('claude-opus-5-5@invalid');
  });

  test.each([
    { reason: 'ids differ', saved: [{ ...planned[0], id: 'unknown' }, ...planned.slice(1)], providers: readyProviders },
    { reason: 'an extra id is present', saved: [...planned, { ...planned[0], id: 'extra' }], providers: readyProviders },
    { reason: 'a provider is unready', saved: planned, providers: ['claude_sub'] },
    { reason: 'a model is unavailable', saved: [{ ...planned[0], model: 'retired-model' }, ...planned.slice(1)], providers: readyProviders },
    { reason: 'all specialists use the same model', saved: planned.map((member) => ({
      ...member, provider: 'codex_sub', model: 'gpt-6.2-sol@high',
    })), providers: readyProviders },
  ])('rejects saved specialists when $reason', ({ saved, providers }) => {
    expect(applySavedPanelists(saved, planned, providers, BUILTIN_MODEL_CATALOG)).toBeNull();
  });

  test('the restore button is hidden for a saved team with an unready provider', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps({
      providers: ['codex_sub'], savedPanelists: planned, onRestoreSavedPanelists: vi.fn(),
    })));
    expect(html).not.toContain(copy.panelRestoreLast);
  });

  test('effort is medium, else the next level up, else the nearest below', () => {
    const order = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
    expect(panelEffort(['low', 'medium', 'high'], order)).toBe('medium');
    expect(panelEffort(['low', 'high', 'max'], order)).toBe('high');
    expect(panelEffort(['minimal', 'low'], order)).toBe('low');
    expect(panelEffort([], order)).toBe('');
  });

  test('another tool takes its first model and an effort it accepts; the others are untouched', () => {
    const next = assignPanelist(planned, 'ux_copy', { provider: 'dsh_opencode' }, BUILTIN_MODEL_CATALOG);
    expect(next[0]).toEqual({ ...planned[0], provider: 'dsh_opencode', model: 'deepseek-v4.1-flash@high' });
    expect(next.slice(1)).toEqual(planned.slice(1));
    expect(assignPanelist(planned, 'ux_copy', { model: 'claude-fable-5-2' }, BUILTIN_MODEL_CATALOG)[0].model)
      .toBe('claude-fable-5-2@medium');
    expect(assignPanelist(planned, 'ux_copy', { effort: 'high' }, BUILTIN_MODEL_CATALOG)[0].model)
      .toBe('claude-opus-5-5@high');
    const refreshedOnly = [{ ...planned[0], provider: 'codex_sub', model: 'gpt-6.3-sol@low' }, ...planned.slice(1)];
    expect(assignPanelist(refreshedOnly, 'ux_copy', { effort: 'medium' }, BUILTIN_MODEL_CATALOG)[0])
      .toEqual({ ...refreshedOnly[0], model: 'gpt-6.3-sol@medium' });
  });

  test('all on one model is told apart from two sharing one', () => {
    const opus = { provider: 'claude_sub', model: 'claude-opus-5-5@high' };
    expect(panelistsShareOneModel(planned)).toBe(false);
    expect(panelistsShareOneModel([planned[0], { ...planned[1], ...opus }, planned[2]])).toBe(false);
    expect(panelistsShareOneModel(planned.map((member) => ({ ...member, ...opus, model: 'claude-opus-5-5@low' })))).toBe(true);
  });

  test('the editor is offered for a checked panel and names the source of the list', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps()));
    expect(html).toContain(copy.panelEdit);
    expect(html).toContain('Picked by Arena leaderboard ranks as of 2026-11-23');
    expect(html).not.toContain(copy.panelCustom);
    expect(html).not.toContain(copy.panelReset);
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps({ mode: 'overnight' })))).not.toContain(copy.panelEdit);
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps({ onPanelistsChange: undefined }))))
      .not.toContain(copy.panelEdit);
  });

  test('the same-model block shows on the specialist list, outside the closed editor', () => {
    const same = planned.map((member) => ({ ...member, provider: 'claude_sub', model: 'claude-opus-5-5@medium' }));
    const alert = `<p role="alert" class="guided-launch-bar__panel-hint">${copy.panelSameModel}</p>`;
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps({ panelists: same })));
    expect(html).toContain(alert);
    expect(html.indexOf(alert)).toBeLessThan(html.indexOf('guided-launch-bar__panel-editor'));
    // Also shown when the specialists cannot be edited at all.
    const readOnly = renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps({ panelists: same, onPanelistsChange: undefined })));
    expect(readOnly).toContain(alert);
  });

  test('cross-review explains itself, and its dialog names specialists and synthesizer by display names', () => {
    const m3 = MESSAGES.en.guided.m3;
    const synthesizer = { provider: 'codex_sub', model: 'gpt-6.2-sol' };
    const rec = { ...recommendation, panelists: planned, panel_ranking_as_of: '2026-11-23', panel_synthesizer: synthesizer };
    const snapshot = buildSnapshot({ panelists: planned, panel_synthesizer: synthesizer });
    assert(snapshot);
    const render = (confirmation: NonNullable<Parameters<typeof CrossReviewLaunchContext.Provider>[0]['value']>['confirmation']) =>
      renderToStaticMarkup(createElement(CrossReviewLaunchContext.Provider, {
        value: { dispatch: vi.fn(), pendingSnapshot: null, updatedPlan: null, confirmation },
        children: createElement(GuidedLaunchBar, panelProps({ recommendation: rec })),
      }));
    const off = render({ status: 'off', enabled: false, snapshot: null });
    expect(off).toContain(copy.crossReviewHelp.replaceAll("'", '&#x27;'));
    expect(off).toContain(MESSAGES.en.guided.crossReview.plannedCallsChange(4, snapshot.planned_calls).replace('>', '&gt;'));

    const dialog = render({ status: 'confirming', enabled: false, snapshot, planChanged: false });
    const seats = [...dialog.matchAll(/data-cross-review-seat="([^"]+)" title="([^"]+)">(.*?)<\/li>/g)];
    expect(seats.map(([, id, title]) => [id, title])).toEqual(
      snapshot.seats.map(({ id, provider, model, effort }) => [id, `${provider}:${model}@${effort}`]));
    const rows = panelistRows(planned, BUILTIN_MODEL_CATALOG, 'en', m3);
    seats.forEach(([, , , text], index) => {
      expect(text).toContain(`${rows[index].roleLabel.replace('&', '&amp;')}: </span>`);
      expect(text).toContain([rows[index].tool, rows[index].model, rows[index].effort].filter(Boolean).join(' · '));
      expect(text).not.toMatch(/claude_sub|codex_sub/);
    });
    const label = synthesizerLabel(snapshot, BUILTIN_MODEL_CATALOG, 'en', m3);
    const sol = BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'gpt-6.2-sol')!.label;
    expect(label).toBe(`OpenAI Codex · ${sol}`);
    expect(dialog).toContain(`data-cross-review-synthesizer="true" title="codex_sub:gpt-6.2-sol">${label}</span>`);
  });

  test('chosen specialists replace the recommended ones on the card, with a way back', () => {
    const chosen = assignPanelist(planned, 'ux_copy', { provider: 'dsh_opencode' }, BUILTIN_MODEL_CATALOG);
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps({ panelists: chosen })));
    const flash = BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'deepseek-v4.1-flash')!.label;
    expect(/guided-launch-bar__confirm-team">(.*?)<\/ul>/.exec(html)![1]).toContain(`UX &amp; Copy: DeepSeek Harness · OpenCode Go · ${flash}`);
    expect(html).toContain(copy.panelCustom);
    expect(html).not.toContain('Picked by Arena');
    expect(html).toContain(copy.panelReset);
    expect(html).not.toContain(copy.panelSameModel);
    const same = planned.map((member) => ({ ...member, provider: 'claude_sub', model: 'claude-opus-5-5@medium' }));
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps({ panelists: same })))).toContain(copy.panelSameModel);
  });

  test('the request carries the chosen specialists only for a panel run', () => {
    const chosenLineup = { roles: lineup.roles, model_overrides: lineup.model_overrides!, size: 'medium' as const };
    expect(launchRequest('# RFC', chosenLineup, 'panel', null, true, recommendation, planned).panelists).toEqual(planned);
    expect(launchRequest('# RFC', chosenLineup, 'panel', null, true, recommendation)).not.toHaveProperty('panelists');
    expect(launchRequest('# RFC', chosenLineup, 'overnight', null, true, recommendation, planned)).not.toHaveProperty('panelists');
  });
});

describe('lean flow team', () => {
  const m3 = MESSAGES.en.guided.m3;
  const roles = { tactical_planner: 'codex_sub', milestone_reviewer: 'codex_sub', critical_executor: 'dsh_opencode',
    bulk_worker: 'dsh_opencode' };
  const team: RecommendedLineup = { ...lineup, roles, model_overrides: {} };

  test('the card and the team editor list only the roles a lean run calls', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ lineup: team, leanTeam: true })));
    expect(html).toContain('L1 Milestone Reviewer');
    expect(html).toContain('L2 Critical Executor');
    expect(html).not.toContain('L1 Tactical Planner');
    expect(html).not.toContain('L3 ');
    expect(html.match(/<fieldset/g)).toHaveLength(2);
    expect(html).toContain(m3.lineup.leanNote);
  });

  test('a full run still lists every role', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ lineup: team })));
    expect(html.match(/<fieldset/g)).toHaveLength(4);
    expect(html).not.toContain(m3.lineup.leanNote);
  });

  test('the flow sentence and lean switch sit above the team table and the team drawer', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({
      lineup: team, leanTeam: true, flow: { text: 'Flow sentence.', reason: null }, leanFlow: { checked: true, onChange: vi.fn() },
    })));
    const flow = html.indexOf('guided-launch-bar__flow"');
    expect(flow).toBeGreaterThan(-1);
    expect(flow).toBeLessThan(html.indexOf('guided-launch-bar__team"'));
    expect(flow).toBeLessThan(html.indexOf('guided-launch-bar__drawer"'));
    expect(m3.lineup.leanNote).toContain('above');
  });

  test('the confirmation of a lean run lists the same two roles; a team without them is shown whole', () => {
    const context = { locale: 'en' as const, copy: m3, inherited: false, budget: 'Balanced', missingSections: [] };
    const request = { rfc_markdown: '# T', mode: 'overnight' as const,
      lineup: { roles, model_overrides: {}, size: 'small' as const } };
    const lean = launchConfirmation(request, BUILTIN_MODEL_CATALOG, { size: 'small', flow: 'lean' }, context);
    expect(lean.team.map((row) => row.role)).toEqual(['milestone_reviewer', 'critical_executor']);
    const full = launchConfirmation({ ...request, lean_flow: false }, BUILTIN_MODEL_CATALOG, { size: 'small', flow: 'lean' }, context);
    expect(full.team.flatMap((row) => row.role.split('+'))).toHaveLength(4);
    const custom = launchConfirmation({ ...request, lineup: { ...request.lineup, roles: { planner: 'codex_sub' } } },
      BUILTIN_MODEL_CATALOG, { size: 'small', flow: 'lean' }, context);
    expect(custom.team.map((row) => row.role)).toEqual(['planner']);
  });
});

describe('a blueprint saved before the panel facts were reported', () => {
  const panelists = [{ id: 'ux', perspective: 'UX & Copy', provider: 'codex_sub', model: 'gpt-6.2-sol' }];
  const panel = { panelists, panel_blocked: null, panel_ranking_as_of: '2026-11-23' };
  const fresh: WorkflowRecommendation = { ...recommendation, size: 'medium', reason_code: 'medium_relay', ...panel };

  test('is asked for again, and only once', () => {
    expect(isStaleRecommendation(recommendation)).toBe(true);
    // Saved with the specialists but before the picked panel: its list is the old fixed one.
    expect(isStaleRecommendation({ ...recommendation, panelists })).toBe(true);
    expect(isStaleRecommendation({ ...recommendation, panelists: [], panel_blocked: null })).toBe(false);
    expect(isStaleRecommendation({ ...recommendation, size: 'small', ...panel })).toBe(true);
    expect(isStaleRecommendation({ ...recommendation, size: 'small', flow: 'lean', ...panel })).toBe(false);
    // A server that reports nothing about the panel still ends the asking.
    const older: WorkflowRecommendation = { ...recommendation, size: 'medium' };
    expect(isStaleRecommendation(refreshedRecommendation(recommendation, older))).toBe(false);
  });

  test('keeps its size and team and takes only the panel facts', () => {
    expect(refreshedRecommendation(recommendation, fresh)).toEqual({ ...recommendation, ...panel });
    expect(refreshedRecommendation(recommendation, { ...fresh, panelists: [], panel_blocked: 'panel_needs_two_models' }))
      .toEqual({ ...recommendation, panelists: [], panel_blocked: 'panel_needs_two_models', panel_ranking_as_of: '2026-11-23' });
  });

  test('a small one without a flow is still replaced whole', () => {
    const small: WorkflowRecommendation = { ...recommendation, size: 'small' };
    expect(refreshedRecommendation(small, { ...fresh, flow: 'full' })).toEqual({ ...fresh, flow: 'full' });
    expect(refreshedRecommendation(null, fresh)).toEqual(fresh);
  });
});

describe('a panel that cannot be formed', () => {
  const blocked: WorkflowRecommendation = { ...recommendation, size: 'small', explanation_codes: ['small_eco'],
    reason_code: 'small_eco', panelists: [], panel_blocked: 'panel_needs_two_models' };

  test('falls back to the automatic build at any project size', () => {
    const workflow = initialWorkflow(blocked, { ...session, workflow: { ...session.workflow, mode: 'panel' } }, lineup);
    expect(workflow.mode).toBe('overnight');
  });

  test('the switch is off and says why; the picked specialists show where their ranks came from', () => {
    const reason = MESSAGES.en.guided.m3.recommendation.reasons.panel_needs_two_models;
    const off = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ recommendation: blocked, panelFailure: reason })));
    expect(off).toMatch(/type="checkbox" role="switch"[^>]*disabled=""/);
    expect(off).toContain(reason);
    const on = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ mode: 'panel', panelFailure: null,
      recommendation: { ...recommendation, panelists: [{ id: 'ux', perspective: 'UX & Copy', provider: 'codex_sub', model: 'gpt-6.2-sol' }],
        panel_blocked: null, panel_ranking_as_of: '2026-11-23' } })));
    expect(on).toContain('Picked by Arena leaderboard ranks as of 2026-11-23 (Arena, CC BY 4.0).');
  });

  test('auto-team switch, save reminder after manual edit, and one-click restore render in panel mode', () => {
    const recPanelists = [
      { id: 'ux', perspective: 'UX & Copy', provider: 'codex_sub', model: 'gpt-6.2-sol' },
      { id: 'safety', perspective: 'Source & Safety', provider: 'claude_sub', model: 'claude-opus-5-5' },
    ];
    const customPanelists = [
      { id: 'ux', perspective: 'UX & Copy', provider: 'claude_sub', model: 'claude-opus-5-5' },
      { id: 'safety', perspective: 'Source & Safety', provider: 'codex_sub', model: 'gpt-6.2-sol' },
    ];
    const autoWithSaved = renderToStaticMarkup(createElement(GuidedLaunchBar, props({
      mode: 'panel', panelFailure: null, providers: ['claude_sub', 'codex_sub'], panelAutoTeam: true,
      onPanelAutoTeamChange: vi.fn(), savedPanelists: customPanelists, onRestoreSavedPanelists: vi.fn(),
      recommendation: { ...recommendation, panelists: recPanelists, panel_blocked: null, panel_ranking_as_of: '2026-11-23' },
    })));
    expect(autoWithSaved).toContain(MESSAGES.en.guided.m3.recommendation.panelAutoTeam);
    expect(autoWithSaved).toContain(MESSAGES.en.guided.m3.recommendation.panelRestoreLast);

    const edited = renderToStaticMarkup(createElement(GuidedLaunchBar, props({
      mode: 'panel', panelFailure: null, panelists: customPanelists, onPanelistsChange: vi.fn(), panelAutoTeam: false,
      onPanelAutoTeamChange: vi.fn(),
      recommendation: { ...recommendation, panelists: recPanelists, panel_blocked: null, panel_ranking_as_of: '2026-11-23' },
    })));
    expect(edited).toContain(copy.panelSaveReminder.replaceAll('"', '&quot;'));
    expect(edited).not.toContain(MESSAGES.en.guided.m3.recommendation.panelRestoreLast);
  });

  test('the English panel save reminder says the specialists are remembered for restore and uses ASCII', () => {
    expect(copy.panelSaveReminder).toContain('this run only');
    expect(copy.panelSaveReminder).toContain('restore');
    expect(copy.panelSaveReminder).not.toContain('project settings');
    for (const label of [copy.panelAutoTeam, copy.panelAutoTeamHint, copy.panelSaveReminder, copy.panelRestoreLast]) {
      expect(label).toMatch(/^[\x20-\x7e]+$/);
    }
  });
});

describe('acceptance checks in the launch confirmation', () => {
  const m3 = MESSAGES.en.guided.m3;
  const CHECK = 'python -m unittest discover -s tests';
  const WEB = 'npm --prefix web test';
  const pair = { planner: 'codex_sub:gpt-6.2-sol@high', coder: 'codex_sub:gpt-6.2-sol@high' };
  const saved = {
    launch_request_id: 'saved-key', rfc_markdown: '\n# Health endpoint\n\n## Goals\n- Add it.\n', mode: 'overnight' as const,
    lineup: { roles: { planner: 'codex_sub', coder: 'codex_sub' }, model_overrides: pair, size: 'small' as const }, preset: null,
  };
  const context = { locale: 'en' as const, copy: m3, inherited: false, budget: 'Balanced', missingSections: [] };
  const rows = [
    { criterion_index: 1, criterion_text: 'The check command passes.', gate_commands: [CHECK], source: 'human_confirmed' as const },
    { criterion_index: 2, criterion_text: 'A person reads it.', gate_commands: [], source: 'none' as const },
  ];
  const bindings = { status: 'ready' as const, commands: [CHECK, WEB], rows };
  const card = (bindingsView: unknown, overrides: Partial<GuidedLaunchBarProps> = {}) => {
    const view = launchConfirmation(saved, BUILTIN_MODEL_CATALOG, { size: 'small', flow: 'lean' }, context);
    return renderToStaticMarkup(createElement(GuidedLaunchBar, props({
      confirmation: { ...view, bindings: bindingsView } as never,
      onConfirm: vi.fn(), onCancelConfirm: vi.fn(), onBindingRowChange: vi.fn(), ...overrides,
    })));
  };
  const confirmSection = (html: string) => html.slice(html.indexOf('guided-launch-bar__confirm'));

  test('shows one row per criterion with every command, expanded, and a way to clear a row', () => {
    const section = confirmSection(card(bindings));
    expect(section).toContain(m3.launch.bindingsTitle);
    expect(section).toContain(m3.launch.bindingsNote);
    expect(section).toContain(rows[0].criterion_text);
    expect(section).toContain(rows[1].criterion_text);
    expect(section).toContain(CHECK);
    expect(section).toContain(WEB);
    expect(section).toContain(m3.launch.bindingsNoBinding);
    expect(section).toContain(m3.launch.bindingsClear);
    // The table is visible when the confirmation opens, not inside a closed <details>.
    expect(section.slice(0, section.indexOf(m3.launch.bindingsTitle))) .not.toMatch(/<details(?![^>]*\bopen\b)/);
    expect(section).toContain(m3.launch.confirm);
  });

  test('keeps revision binding checkboxes and Clear enabled until pending or read-only', () => {
    const locked = { locked: true, panelFailure: null };
    const editable = card(bindings, locked);
    expect(editable).toMatch(/<fieldset disabled="" class="guided-launch-bar__role"/);
    expect(editable).toMatch(/role="switch"[^>]*disabled=""/);

    for (const [html, disabled] of [
      [editable, false],
      [card(bindings, { ...locked, onBindingRowChange: undefined }), true],
      [card(bindings, { ...locked, pending: true }), true],
    ] as const) {
      const row = html.slice(html.indexOf('guided-launch-bar__bindings')).split('</tr>')[0];
      const controls = row.match(/<(?:input|button)\b[^>]*>/g) ?? [];
      expect(controls).toHaveLength(bindings.commands.length + 1);
      for (const control of controls) expect(control.includes(' disabled=""'), control).toBe(disabled);
    }
  });

  test('an edited row shows exactly its commands, so the parent records human_edited', () => {
    const edited = [{ ...rows[0], gate_commands: [WEB], source: 'human_edited' as const }, rows[1]];
    const section = confirmSection(card({ ...bindings, rows: edited }));
    const row = section.slice(section.indexOf(rows[0].criterion_text)).split('</tr>')[0];
    expect(row).toContain(WEB);
    expect(row).toContain('checked=""');
    expect(section).toContain(m3.launch.bindingsNoBinding);
  });

  test('a failed or unavailable proposal leaves the table empty and never blocks the start', () => {
    for (const [status, label] of [
      ['loading', m3.launch.bindingsLoading],
      ['unavailable', m3.launch.bindingsUnavailable],
      ['none', m3.launch.bindingsNone],
    ] as const) {
      const section = confirmSection(card({ status, commands: [], rows: [] }));
      expect(section).toContain(label);
      const start = section.slice(section.indexOf('guided-launch-bar__confirm-start'));
      expect(start.slice(0, start.indexOf('>') + 1)).not.toContain('disabled');
    }
  });
});

describe('approval policy for this launch', () => {
  const policyCopy = MESSAGES.en.approvalPolicy;
  const m3 = MESSAGES.en.guided.m3;
  const smartGuard: ApprovalPolicySummary = { gates: gatesForPreset('smart_guard'), preset: 'smart_guard' };
  const stepByStep: ApprovalPolicySummary = { gates: gatesForPreset('step_by_step'), preset: 'step_by_step' };
  const request = launchRequest('# Policy run', { roles: { planner: 'codex_sub' }, model_overrides: {}, size: 'medium' },
    'overnight', null, true, recommendation);
  const view = launchConfirmation(request, BUILTIN_MODEL_CATALOG, null, {
    locale: 'en', copy: m3, inherited: false, budget: 'Balanced', missingSections: [],
  });
  let interactiveRoot: Root | undefined;

  afterEach(async () => {
    await act(async () => interactiveRoot?.unmount());
    interactiveRoot = undefined;
    vi.unstubAllGlobals();
  });

  const bar = (overrides: Partial<GuidedLaunchBarProps> = {}) => renderToStaticMarkup(createElement(I18nProvider, {
    children: createElement(GuidedLaunchBar, props({ approvalPolicy: smartGuard, ...overrides })),
  }));
  const primaryButtons = (html: string) => html.match(/<button\b[^>]*\sdata-primary="[^"]*"[^>]*>[\s\S]*?<\/button>/g) ?? [];

  async function renderInteractive(overrides: Partial<GuidedLaunchBarProps> = {}, prepare?: (fields: LaunchApprovalFields) => void) {
    const { container, root: mounted } = stubTestDom(createRoot, { locale: 'en', stubGlobal: vi.stubGlobal });
    const root = mounted as unknown as Root;
    interactiveRoot = root;
    const render = (changes: Partial<GuidedLaunchBarProps> = {}) => act(async () => root.render(createElement(I18nProvider, {
      children: createElement(LaunchApprovalContext.Provider, {
        value: prepare ? { policy: smartGuard, inherited: false, saved: null, prepare } : null,
      }, createElement(GuidedLaunchBar, props({ approvalPolicy: smartGuard, ...overrides, ...changes }))),
    })));
    await render();
    const find = (predicate: (element: TestElement) => boolean) => collectElements(container, predicate)[0];
    const control = (type: string, value: string) => find((element) => element.tagName === 'INPUT'
      && propsOf(element).type === type && propsOf(element).value === value);
    const select = (preset: string) => act(async () => {
      const radio = control('radio', preset);
      assert(radio);
      (propsOf(radio).onChange as () => void)();
    });
    const click = (name: string) => act(async () => {
      const button = find((element) => element.tagName === 'BUTTON' && element.textContent === name);
      assert(button, name);
      button.dispatchEvent(new Event('click', { bubbles: true }));
    });
    const displayedPreset = () => find((element) => element.hasAttribute('data-approval-policy'));
    const confirm = async () => {
      await render({ confirmation: view });
      await click(m3.launch.confirm);
    };
    return { container, control, select, click, render, displayedPreset, confirm, find };
  }

  test.each(['blocked', 'cooldown'] as const)('%s explains the gate without launching', async state => {
    const onLaunch = vi.fn();
    const launchResult = launchReadiness(launchInput(state === 'blocked'
      ? { blockingReasons: ['Missing workspace'] }
      : { quotas: [{ provider: 'codex_sub', cooldown_until: 1_800_000_060, consecutive_429s: 1,
        reset_at: null, quota_kind: 'unknown', rate_limit_summary: '' }] }));
    const { find, click, container, render } = await renderInteractive({ launchResult, disabled: true, onLaunch });
    const trigger = find(el => el.className.includes('action-dock__primary'));
    expect(trigger.getAttribute('aria-disabled')).toBe('true');
    const summary = find(el => el.className.includes('action-dock__summary'));
    expect(summary.textContent).toContain(m3.readiness[state]);
    expect(summary.textContent).toContain(m3.readiness.pendingCount.replace('{count}', '1'));
    if (state === 'blocked') await click(m3.launch.action);
    else await act(async () => {
      trigger.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Enter' }));
    });
    const [panel] = collectElements(container.ownerDocument.body, el => el.className.includes('action-dock__reason'));
    expect(panel.textContent).toContain(state === 'blocked' ? 'Missing workspace' : 'Codex');
    expect(onLaunch).not.toHaveBeenCalled();
    await render({ pending: true });
    expect(propsOf(trigger).disabled).toBe(true);
    await render({ disabled: false, launchResult: launchReadiness(launchInput({ checking: true })) });
    expect(propsOf(trigger).disabled).toBe(true);
    await render({ disabled: false, confirmation: view });
    expect(propsOf(find(el => el.className.includes('guided-launch-bar__confirm-start'))).disabled).toBe(true);
  });

  test('folds size and recommendation together, keeping the toggle reachable', async () => {
    const { container, click } = await renderInteractive();
    const folded = () => collectElements(container, el => el.hasAttribute('hidden') && el.hasAttribute('inert'));
    await click(m3.recommendation.title);
    expect(folded()).toHaveLength(2);
    expect(collectElements(folded()[1], el => el.tagName === 'BUTTON').length).toBeGreaterThan(0);
    await click(m3.recommendation.title);
    expect(folded()).toHaveLength(0);
  });

  test.each(['back', 'Escape', 'backdrop', 'inactive'])('controlled modal closes via %s', async via => {
    const onCancelConfirm = vi.fn();
    const { find, render, click, container } = await renderInteractive({ onCancelConfirm });
    const trigger = find(el => el.className.includes('action-dock__primary'));
    trigger.focus();
    await render({ confirmation: view });
    const dialog = find(el => el.tagName === 'DIALOG' && el.open);
    find(el => el.className.includes('modal__close')).focus();
    const slot = find(el => el.getAttribute('data-launch-policy-slot') === 'true');
    expect(dialog.contains(slot)).toBe(true);
    expect(slot.textContent).toBe('');
    expect(trigger.hasAttribute('data-primary')).toBe(false);
    await render({ confirmation: view, policySlot: createElement('span', null, 'Policy') });
    expect(slot.textContent).toBe('Policy');
    if (via === 'inactive') await render({ confirmation: view, active: false });
    else if (via === 'back') await click(m3.launch.back);
    else await act(async () => {
      dialog.dispatchEvent(Object.assign(new Event(via === 'Escape' ? 'keydown' : 'click',
        { bubbles: true, cancelable: true }), { key: via }));
    });
    expect(onCancelConfirm).toHaveBeenCalledOnce();
    await render();
    expect(trigger.getAttribute('data-primary')).toBe('true');
    expect(container.ownerDocument.activeElement === trigger).toBe(true);
  });

  const workspace = { path: '/repo', generation: 3 };
  const preview: UnattendedPreview = {
    workspace, confirmation: 'reviewed', approval_policy: smartGuard, pause_after_plan: false,
    settings: { enabled: true, use_recommended_limits: false, confirm_node_budget: true }, limits: {
      invocations: { warn: 12, stop: 20 }, model_minutes: { warn: 42, stop: 70 },
      reported_cost_usd: { warn: 45, stop: null }, rework: { warn: 4, stop: 6 },
    }, usage: { invocations: 4, model_minutes: 13, reported_cost_usd: 2, rework: 1 },
    remaining: { invocations: 16, model_minutes: 57, reported_cost_usd: null, rework: 5 },
    history_coverage: { reported: 3, total: 6 }, coverage: { reported: 3, total: 4 },
  };

  test('AC13/14 confirms only the reviewed phase edits and preserves the independent launch choices', async () => {
    const client = new BatonApiClient('');
    const bound = client.withRunWorkspace(workspace);
    const load = vi.fn<UnattendedClient['previewUnattended']>(async body => ({
      ...preview, limits: { ...preview.limits, ...body.unattended?.limits },
      confirmation: body.unattended?.use_recommended_limits ? 'edited' : 'initial',
    }));
    client.previewUnattended = bound.previewUnattended = load;
    const bind = vi.spyOn(client, 'withRunWorkspace').mockReturnValue(bound);
    const prepare = vi.fn();
    const onConfirm = vi.fn();
    const { container, render, select, find, click } = await renderInteractive({
      upgradeContext: { client, workspace, request, sceneMode: () => client.getSceneMode() }, onConfirm,
    }, prepare);
    await select('final_gate_only');
    expect(load).not.toHaveBeenCalled();
    await render({ confirmation: view });
    expect(bind).toHaveBeenCalledWith(workspace);
    expect(load.mock.calls[0][0]).toMatchObject({ expected_workspace: workspace, size: 'medium', approval_policy: ['final_merge'] });
    for (const label of ['3/6 (50%)', '3/4 (75%)', 'Unknown', 'Reminder only', '57', MESSAGES.en.unattended.costHint]) {
      expect(container.textContent).toContain(label);
    }
    const change = (input: TestElement, currentTarget: object) => act(async () => {
      (propsOf(input).onChange as (e: object) => void)({ currentTarget });
    });
    const stop = find(el => propsOf(el)['aria-label'] === 'Model invocations · Pause at');
    await change(stop, { valueAsNumber: 12 });
    expect(propsOf(find(el => el.textContent === m3.launch.confirm)).disabled).toBe(true);
    expect(load).toHaveBeenCalledOnce();
    await change(stop, { valueAsNumber: 25 });
    await change(find(el => propsOf(el).type === 'checkbox' && el.parentNode?.textContent === MESSAGES.en.unattended.useRecommended),
      { checked: true });
    expect(prepare).not.toHaveBeenCalled();
    await click(m3.launch.confirm);
    const fields = { approval_policy: ['final_merge'], unattended: { confirmation: 'edited', use_recommended_limits: true,
      limits: { invocations: { warn: 12, stop: 25 } } } };
    expect(prepare).toHaveBeenCalledWith(fields);
    expect(onConfirm).toHaveBeenCalledWith(fields);
  });

  test('AC13 rejects stale previews, requires another click after 409 and never re-previews a saved attempt', async () => {
    let finish!: (value: UnattendedPreview) => void;
    const load = vi.fn<UnattendedClient['previewUnattended']>().mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const budgetSource = { client: { previewUnattended: load }, workspace };
    const onConfirm = vi.fn();
    const { container, click, render, find } = await renderInteractive({ confirmation: view, budgetSource, onConfirm });
    const blocked = () => propsOf(find(el => el.textContent === m3.launch.confirm)).disabled;
    expect(blocked()).toBe(true);
    const next = { ...budgetSource, workspace: { ...workspace, generation: 4 } };
    load.mockResolvedValueOnce(preview);
    await render({ budgetSource: next });
    expect(load.mock.calls[0][1]?.aborted).toBe(true);
    expect(blocked()).toBe(true);
    const fresh = { ...preview, workspace: next.workspace, settings: { ...preview.settings, use_recommended_limits: true } };
    load.mockResolvedValueOnce(fresh);
    await click(`${MESSAGES.en.unattended.limits} · ${MESSAGES.en.guided.relay.retry}`);
    await act(async () => finish(preview));
    expect(container.textContent).toContain(`Unattended mode · On · ${policyCopy.presets.custom}`);
    expect(container.textContent).not.toContain(MESSAGES.en.unattended.useRecommended);
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenCalledWith({ unattended: { confirmation: 'reviewed' } });
    const conflict = new ApiError(409, 'changed', { code: 'UNATTENDED_PREVIEW_CHANGED' });
    load.mockResolvedValueOnce({ ...fresh, confirmation: 'updated' });
    await render({ budgetSource: { ...next, conflict } });
    expect(container.textContent).toContain(MESSAGES.en.unattended.UNATTENDED_PREVIEW_CHANGED);
    expect(onConfirm).toHaveBeenCalledOnce();
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenLastCalledWith({ unattended: { confirmation: 'updated' } });
    const savedLaunch = { unattended: { confirmation: 'updated' } };
    await render({ savedLaunch, locked: true });
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenLastCalledWith(savedLaunch);
    expect(load).toHaveBeenCalledTimes(4);
  });

  test('AC13 no capability or disabled mode keeps legacy limits and sends no unattended fields', async () => {
    const load = vi.fn<UnattendedClient['previewUnattended']>().mockResolvedValue({
      ...preview, settings: { ...preview.settings, enabled: false },
    });
    const onConfirm = vi.fn();
    const { container, render, click } = await renderInteractive({
      confirmation: { ...view, limits: 'Legacy run limits' }, budgetSource: { client: {}, workspace }, onConfirm,
    });
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenCalledWith({});
    await render({ budgetSource: { client: { previewUnattended: load }, workspace } });
    expect(container.textContent).toContain('Legacy run limits');
    expect(container.textContent).toContain('Unattended mode · Off');
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenLastCalledWith({});
  });

  test('AC13 revisions show inherited balances without new limits, preferences or escalation authorization', async () => {
    const load = vi.fn<UnattendedClient['previewUnattended']>().mockResolvedValue(preview);
    const budgetSource = { client: { previewUnattended: load }, workspace, parentRunId: 'parent' };
    const onConfirm = vi.fn();
    const { container, click } = await renderInteractive({
      confirmation: view, budgetSource, locked: true, approvalPolicyInherited: true, onConfirm,
    });
    expect(load.mock.calls[0][0].parent_run_id).toBe('parent');
    expect(container.textContent).toContain('57');
    expect(container.querySelectorAll('input[type="number"]')).toHaveLength(0);
    expect(container.textContent).not.toContain(MESSAGES.en.unattended.useRecommended);
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenCalledWith({ unattended: { confirmation: 'reviewed' } });
  });

  test('shows the project preset and offers the picker for this run', () => {
    const inherited = bar();
    expect(inherited).toContain(`${m3.launch.approvalPolicy}: </span><strong>${policyCopy.presets.smart_guard}</strong>`);
    expect(inherited).toContain(`<summary>${policyCopy.changeForLaunch}<span class="guided-launch-bar__scope">${m3.launch.thisRunOnly}</span></summary>`);
    expect(inherited).toContain(policyCopy.runTitle);
    expect(inherited).toContain('data-approval-policy="smart_guard"');
    expect(inherited).not.toContain(policyCopy.useProjectDefault);
    for (const preset of ['step_by_step', 'smart_guard', 'final_gate_only']) {
      expect(inherited).toContain(`value="${preset}"`);
    }
  });

  test('the policy line says where the preset comes from: project default, this run only, or neither', () => {
    const summary = (html: string) => /guided-launch-bar__policy-summary"[^>]*>(.*?)<\/p>/.exec(html)![1];
    const projectDefault = `<span class="guided-launch-bar__scope">${m3.launch.projectDefault}</span>`;
    const thisRun = `<span class="guided-launch-bar__scope">${m3.launch.thisRunOnly}</span>`;
    expect(summary(bar())).toContain(projectDefault);
    const retry = bar({ savedLaunch: { approval_policy: 'final_gate_only' } });
    expect(summary(retry)).toContain(thisRun);
    expect(summary(retry)).not.toContain(projectDefault);
    // The legacy interactive default and a replan's inherited baseline are not the project default.
    for (const html of [bar({ mode: 'interactive' }), bar({ approvalPolicyInherited: true })]) {
      expect(summary(html)).not.toContain(projectDefault);
      expect(summary(html)).not.toContain(thisRun);
    }
    const confirmed = bar({ confirmation: view });
    const dt = /<dt>((?:(?!<dt)[^])*?)<\/dt>\s*<dd data-approval-confirm-preset/.exec(confirmed)![1];
    expect(dt).toBe(`${m3.launch.approvalPolicy}${projectDefault}`);
  });

  test.each([
    ['inherit', {}],
    ['override', { approval_policy: ['final_merge'] }],
    ['reset', {}],
    ['reselect default', {}],
  ] satisfies [string, LaunchApprovalFields][])('confirmed start: %s sends only the requested policy', async (action, expected) => {
    const fetchImpl = vi.fn<typeof fetch>(async () => Response.json({ run_id: 'new-run', daemon_pid: 1, status: 'STARTED' }));
    const client = new BatonApiClient('', fetchImpl);
    client.mode = 'local';
    const persistence = { save: vi.fn(), flush: vi.fn(), ensureLaunchRequestId: vi.fn(async () => 'launch-key') };
    const onConfirm = (approval: LaunchApprovalFields) => startKeyedLaunch({
      api: client, session, persistence, pending: null, request: { ...request, ...approval }, onPrepared: vi.fn(),
    });
    const { select, click, confirm } = await renderInteractive({ onConfirm });
    if (action !== 'inherit') await select('final_gate_only');
    if (action === 'reset') await click(policyCopy.useProjectDefault);
    if (action === 'reselect default') await select('smart_guard');
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(persistence.save).not.toHaveBeenCalled();
    await confirm();

    expect(fetchImpl).toHaveBeenCalledOnce();
    const [url, init] = fetchImpl.mock.calls[0];
    expect(url).toBe('/api/runs/start');
    expect(init?.method).toBe('POST');
    const payload = JSON.parse(String(init?.body));
    expect(payload).toEqual({ ...request, launch_request_id: 'launch-key', ...expected });
    expect(persistence.save).toHaveBeenLastCalledWith({
      workflow: { guided_pending_launch: JSON.stringify(payload), guided_launch_parent: session.active_run_id },
    });
    expect(smartGuard.gates).toEqual(gatesForPreset('smart_guard'));
  });

  test.each(['en', 'zh'] as const)('lists the effective preset, enabled gates and hard floor in %s', (locale) => {
    vi.stubGlobal('window', { localStorage: { getItem: () => locale } });
    const copy = MESSAGES[locale].approvalPolicy;
    const html = bar({ confirmation: view });
    const section = html.slice(html.indexOf('data-confirm-open'));
    for (const label of [MESSAGES[locale].guided.m3.launch.approvalPolicy, copy.presets.smart_guard, copy.enabledGates, copy.hardFloor]) {
      expect(section).toContain(label.replaceAll("'", '&#x27;'));
    }
    for (const gate of APPROVAL_GATES) {
      expect(section.includes(copy.kindLabels[gate]), gate).toBe(smartGuard.gates.includes(gate));
    }
    expect(section).toContain(MESSAGES[locale].guided.m3.launch.confirm);
  });

  test.each([
    ['closed', {}],
    ['disabled', { confirmation: view, disabled: true }],
    ['confirm', { confirmation: view }],
    ['pending', { confirmation: view, pending: true }],
    ['replan', { confirmation: view, locked: true, approvalPolicyInherited: true }],
    ['retry', { confirmation: view, savedLaunch: { approval_policy: 'final_gate_only' } }],
    ['unavailable', { confirmation: view, approvalPolicy: null }],
  ] satisfies [string, Partial<GuidedLaunchBarProps>][])('has one primary button in the %s state', (_name, overrides: Partial<GuidedLaunchBarProps>) => {
    const actions = primaryButtons(bar(overrides));
    const launchLabel = overrides.confirmation ? m3.launch.confirm : m3.launch.action;
    expect(actions).toHaveLength(1);
    expect(actions[0]).toContain('data-primary="true"');
    expect(actions[0]).toContain(overrides.confirmation ? 'guided-launch-bar__confirm-start' : 'action-dock__primary');
    expect(actions[0]).toContain(overrides.pending ? m3.launch.launching : launchLabel);
  });

  test('lets the host or cross-review dialog own the primary action while launch confirmation waits', () => {
    const inactive = bar({ primary: false, confirmation: view });
    expect(inactive).not.toContain('data-confirm-open');
    expect(primaryButtons(inactive)).toHaveLength(0);

    const crossReview = renderToStaticMarkup(createElement(CrossReviewLaunchContext.Provider, {
      value: {
        dispatch: vi.fn(), pendingSnapshot: null, updatedPlan: null,
        confirmation: { status: 'confirming', enabled: false, planChanged: false, snapshot: {
          seats: [], planned_calls: 1, synthesizer: { provider: 'codex_sub', model: 'gpt-6' },
        } },
      }, children: createElement(GuidedLaunchBar, props({ mode: 'panel', confirmation: view })),
    }));
    expect(crossReview).not.toContain('data-confirm-open');
    expect(primaryButtons(crossReview)).toHaveLength(1);
    expect(crossReview).toContain(MESSAGES.en.guided.crossReview.confirmEnable);
  });

  test('a replan pre-fills its inherited baseline and can reselect it with the team locked', async () => {
    const onConfirm = vi.fn();
    const { control, select, click, render, displayedPreset, confirm } = await renderInteractive({
      approvalPolicy: stepByStep, approvalPolicyInherited: true, locked: true, onConfirm,
    });
    expect(control('radio', 'step_by_step').checked).toBe(true);
    await confirm();
    expect(onConfirm).toHaveBeenLastCalledWith({});

    await render();
    await select('final_gate_only');
    expect(displayedPreset().textContent).toContain(policyCopy.presets.final_gate_only);
    await confirm();
    expect(onConfirm).toHaveBeenLastCalledWith({ approval_policy: ['final_merge'] });

    await render();
    await click(policyCopy.useInheritedPolicy);
    expect(displayedPreset().textContent).toContain(policyCopy.presets.step_by_step);
    await confirm();
    expect(onConfirm).toHaveBeenLastCalledWith({});
  });

  test('uses the legacy interactive baseline for a fresh launch and the parent baseline for a replan', () => {
    expect(bar({ mode: 'interactive', approvalPolicy: undefined })).toContain('data-approval-policy="step_by_step"');
    expect(bar({ mode: 'interactive', approvalPolicyInherited: true })).toContain('data-approval-policy="smart_guard"');
  });

  test('can clear a launch override if the project baseline becomes unavailable', async () => {
    const onConfirm = vi.fn();
    const { select, render, click } = await renderInteractive({ onConfirm });
    await select('final_gate_only');
    await render({ approvalPolicy: null });
    await click(policyCopy.useProjectDefault);
    await render({ approvalPolicy: null, confirmation: view });
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenCalledWith({});
  });

  test('a retry shows and submits the saved override even if a different policy was edited', async () => {
    const onConfirm = vi.fn();
    const { select, render, container, click } = await renderInteractive({ onConfirm });
    await select('step_by_step');
    const savedGates: ApprovalGate[] = ['milestone_signoff', 'final_merge'];
    await render({ savedLaunch: { approval_policy: savedGates }, confirmation: view, locked: true });
    expect(container.textContent).toContain(policyCopy.presets.custom);
    expect(container.textContent).toContain(policyCopy.kindLabels.milestone_signoff);
    expect(container.textContent).not.toContain(policyCopy.kindLabels.task_scope_amendment);
    expect(container.textContent).not.toContain(policyCopy.changeForLaunch);
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenLastCalledWith({ approval_policy: savedGates });

    await render({ savedLaunch: {}, confirmation: view, locked: true });
    expect(container.textContent).toContain(policyCopy.presets.smart_guard);
    await click(m3.launch.confirm);
    expect(onConfirm).toHaveBeenLastCalledWith({});
  });

  test('a hand-picked gate set marks both summaries as custom and reaches confirmation', async () => {
    const onConfirm = vi.fn();
    const { container, control, displayedPreset, confirm } = await renderInteractive({ onConfirm });
    const taskScope = control('checkbox', 'task_scope_amendment');
    await act(async () => (propsOf(taskScope).onChange as (event: { currentTarget: { checked: boolean } }) => void)({
      currentTarget: { checked: true },
    }));
    expect(displayedPreset().textContent).toContain(policyCopy.presets.custom);
    await confirm();
    expect(container.textContent).toContain(policyCopy.presets.custom);
    expect(container.textContent).toContain(policyCopy.kindLabels.task_scope_amendment);
    expect(onConfirm).toHaveBeenCalledWith({
      approval_policy: ['task_scope_amendment', 'milestone_amendment', 'final_merge'],
    });
  });

  test('renders task-routing note, adjust button, and confirmation item only when sceneModeOn is true', async () => {
    const onOpenSceneSettings = vi.fn();
    const { container, render } = await renderInteractive({});

    // Omitted -> identical output (no scene note, no adjust button)
    expect(collectElements(container, (el) => el.attributes['data-scene-launch-note'] === 'true')).toEqual([]);
    expect(collectElements(container, (el) => el.attributes['data-action'] === 'scene-adjust')).toEqual([]);

    // sceneModeOn without callback -> note and confirmation item rendered, no adjust button
    await render({ sceneModeOn: true, confirmation: view });
    const [note] = collectElements(container, (el) => el.attributes['data-scene-launch-note'] === 'true');
    const [confirmItem] = collectElements(container, (el) => el.attributes['data-scene-confirm-note'] === 'true');
    expect(note?.textContent).toContain(m3.lineup.sceneMode.launchLine);
    expect(confirmItem?.textContent).toContain(m3.lineup.sceneMode.launchLine);
    expect(collectElements(container, (el) => el.attributes['data-action'] === 'scene-adjust')).toEqual([]);

    // With onOpenSceneSettings -> adjust button rendered outside confirmation card and invokes callback
    await render({ sceneModeOn: true, onOpenSceneSettings, confirmation: view });
    const adjustButtons = collectElements(container, (el) => el.attributes['data-action'] === 'scene-adjust');
    expect(adjustButtons.length).toBe(1);
    await act(async () => { adjustButtons[0].dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
    expect(onOpenSceneSettings).toHaveBeenCalledTimes(1);
  });

  test('formats cooldown dockReason using the injected nowSec prop instead of Date.now()', async () => {
    const quota: NormalizedProviderQuota = {
      provider: 'codex_sub',
      displayName: 'OpenAI Codex',
      kind: 'reset_window',
      targetSec: LAUNCH_NOW_SEC + 3600,
      remainingSec: 3600,
      summary: 'Rate limited',
    };
    const expected = formatQuotaPillText(quota, 'en', LAUNCH_NOW_SEC);
    const systemNowText = formatQuotaPillText(quota, 'en', Date.now() / 1000);
    expect(expected).not.toBe(systemNowText);

    const { container } = await renderInteractive({
      nowSec: LAUNCH_NOW_SEC,
      launchResult: {
        state: 'cooldown',
        pendingCount: 1,
        items: [{ code: 'cooldown', quota }],
      },
    });
    const [primary] = collectElements(container, (el) => el.className.includes('action-dock__primary'));
    expect(primary).toBeDefined();
    await act(async () => { (propsOf(primary).onClick as () => void)(); });
    const [panel] = collectElements(container.ownerDocument.body, (el) => el.className.includes('action-dock__reason'));
    expect(panel?.textContent).toContain(expected);
    expect(panel?.textContent).not.toContain(systemNowText);
  });
});
