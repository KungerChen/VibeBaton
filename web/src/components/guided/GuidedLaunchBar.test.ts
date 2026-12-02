import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import type { GuidedSession, ModelCatalogEntry, RecommendedLineup, WorkflowRecommendation } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import {
  applySavedPanelists, assignPanelist, flowLine, GuidedLaunchBar, launchConfirmation, mergeTeamRows, panelEffort, panelistRows,
  panelistsShareOneModel, panelToggleState, recommendationHeadline,
  recommendationReasons, requestFlow, rfcTitle, teamRows, type GuidedLaunchBarProps,
} from './GuidedLaunchBar';
import { initialWorkflow, isStaleRecommendation, launchRequest, refreshedRecommendation } from './GuidedBrainstormStep';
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
    pending: false, disabled: false, onLineupChange: vi.fn(), onModeChange: vi.fn(),
    onSwitch: vi.fn(), onDismissSwitch: vi.fn(), onLaunch: vi.fn(),
    ...overrides,
  };
}

const copy = MESSAGES.en.guided.m3.recommendation;

describe('GuidedLaunchBar', () => {
  test.each([
    ['en', 'Lineup recommended for &quot;Eco&quot; budget', 'Custom lineup - does not change with the budget profile',
      'Planning, implementation, and milestone review use dedicated roles.'],
    ['zh', '阵容按「节省」档推荐', '手动调整的阵容，不随预算档位变化', '规划、施工和里程碑审校由各自的角色负责。'],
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
    } finally {
      vi.unstubAllGlobals();
    }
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
    expect(html).toContain('Some specialists are not ready (OpenAI Codex, DSH)');
    expect(html).not.toMatch(/role="switch"[^>]*disabled=""/);
  });

  test('a pending start disables the launch action and leaves the size switch visible', () => {
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ pending: true })));
    expect(html).toMatch(/class="guided-launch-bar__launch" disabled=""/);
    expect(html).toContain(MESSAGES.en.guided.m3.launch.launching);
    expect(html).toContain('data-current-size="medium"');
  });

  test('does not show the size switch when sizes match or the user dismissed it', () => {
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, props({ showSwitch: false })))).not.toContain('workflow-switch-pill');
    expect(renderToStaticMarkup(createElement(GuidedLaunchBar, props({ previousSize: 'large' })))).not.toContain('workflow-switch-pill');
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
      .toMatchObject({ tool: 'DSH', model: '工具默认', effort: '' });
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
      .toBe('这是个小项目，建议用精简团队自动施工。');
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
    expect(MESSAGES.zh.guided.m3.launch.flowFullSmall).toContain('逐任务审校');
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
      mode: m3.launch.modePanel,
      flow: { text: m3.launch.flowFullSmall, reason: m3.launch.flowWhy.panel_mode },
      budget: 'Balanced',
      missingSections: null,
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

  test('the card shows the flow, labels each per-run choice and confirms in place of the start button', () => {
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
    expect(html).not.toContain('class="guided-launch-bar__launch"');
    for (const text of ['Health endpoint', 'OpenAI Codex', m3.launch.modePanel, m3.launch.flowFullSmall,
      m3.launch.flowWhy.panel_mode, 'Balanced', m3.launch.projectDefault, m3.launch.changeBudget, m3.launch.confirm,
      'The document is missing these sections: Constraints.']) {
      expect(html).toContain(text);
    }
    const closed = renderToStaticMarkup(createElement(GuidedLaunchBar, props({ flow: { text: 'Flow sentence.', reason: null } })));
    expect(closed).toContain('class="guided-launch-bar__launch"');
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

  test('chosen specialists replace the recommended ones on the card, with a way back', () => {
    const chosen = assignPanelist(planned, 'ux_copy', { provider: 'dsh_opencode' }, BUILTIN_MODEL_CATALOG);
    const html = renderToStaticMarkup(createElement(GuidedLaunchBar, panelProps({ panelists: chosen })));
    const flash = BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'deepseek-v4.1-flash')!.label;
    expect(/guided-launch-bar__confirm-team">(.*?)<\/ul>/.exec(html)![1]).toContain(`UX &amp; Copy: DSH · ${flash}`);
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
      mode: 'panel',
      panelFailure: null,
      providers: ['claude_sub', 'codex_sub'],
      panelAutoTeam: true,
      onPanelAutoTeamChange: vi.fn(),
      savedPanelists: customPanelists,
      onRestoreSavedPanelists: vi.fn(),
      recommendation: { ...recommendation, panelists: recPanelists, panel_blocked: null, panel_ranking_as_of: '2026-11-23' },
    })));
    expect(autoWithSaved).toContain(MESSAGES.en.guided.m3.recommendation.panelAutoTeam);
    expect(autoWithSaved).toContain(MESSAGES.en.guided.m3.recommendation.panelRestoreLast);

    const edited = renderToStaticMarkup(createElement(GuidedLaunchBar, props({
      mode: 'panel',
      panelFailure: null,
      panelists: customPanelists,
      onPanelistsChange: vi.fn(),
      panelAutoTeam: false,
      onPanelAutoTeamChange: vi.fn(),
      recommendation: { ...recommendation, panelists: recPanelists, panel_blocked: null, panel_ranking_as_of: '2026-11-23' },
    })));
    expect(edited).toContain(copy.panelSaveReminder.replaceAll('"', '&quot;'));
    expect(edited).not.toContain(MESSAGES.en.guided.m3.recommendation.panelRestoreLast);
  });

  test('the English panel save reminder names project settings and uses ASCII', () => {
    expect(copy.panelSaveReminder).toContain('project settings');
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
      onConfirm: vi.fn(), onCancelConfirm: vi.fn(), onBindingRowChange: vi.fn(),
      ...overrides,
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
    expect(section.slice(0, section.indexOf(m3.launch.bindingsTitle)))
      .not.toMatch(/<details(?![^>]*\bopen\b)/);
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
