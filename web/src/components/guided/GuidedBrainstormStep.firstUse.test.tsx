import { act } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  emptySceneTable, type BlueprintCard, type BrainstormTurnResult, type ChecklistItem, type GuidedSession,
  type GuidedSessionPatch, type PanelSpecialist, type RecommendedLineup, type WorkflowRecommendation,
} from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, deferred, mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import * as launchBarModule from './GuidedLaunchBar';
import {
  GuidedBrainstormStep, type GuidedBrainstormApi, type GuidedBrainstormStepProps, type LaunchPayload,
} from './GuidedBrainstormStep';
import type { FirstUseState, ModelUpgradeSession } from './GuidedWorkbench';

const LINEUP: RecommendedLineup = {
  ready: true,
  roles: { brainstorm_and_final_gate: 'claude_sub', critical_executor: 'claude_sub', bulk_worker: 'claude_sub' },
  model_overrides: {
    critical_executor: 'claude_sub:claude-opus-5-5@high', bulk_worker: 'claude_sub:claude-sonnet-5-5@medium',
  }, source: 'cli', notes_en: 'Ready', notes_zh: '就绪',
};

const PANELISTS: PanelSpecialist[] = [
  { id: 'ux_copy', perspective: 'UX', provider: 'claude_sub', model: 'claude-sonnet-5-5@low' },
  { id: 'security', perspective: 'Security', provider: 'codex_sub', model: 'gpt-6.2-sol@high' },
];

function recommendation(overrides: Partial<WorkflowRecommendation> = {}): WorkflowRecommendation {
  return {
    mode: 'overnight', preset: null, size: 'medium',
    lineup: { roles: LINEUP.roles, model_overrides: LINEUP.model_overrides ?? {}, size: 'medium' },
    reason_code: 'medium_relay', explanation_key: 'workflow.medium_relay', fallback: false, size_changed: null,
    explanation_codes: ['size_estimated', 'medium_relay'], substitutions: [], panelists: [], panel_blocked: null,
    panel_ranking_as_of: null, flow: 'full', flow_reason: 'size_not_small', ...overrides,
  };
}

function readyCard(): BlueprintCard {
  return {
    title: 'Roadmap', summary: 'Ship the first launch gate.',
    deliverables: ['web/src/components/guided/GuidedBrainstormStep.tsx'], touched_areas: ['web/'],
    verification_plan: ['npm --prefix web test'], readiness_score: 96, ready_to_launch: true,
  };
}

function readyTurn(rec: WorkflowRecommendation = recommendation()): BrainstormTurnResult {
  const checklist: ChecklistItem[] = (['what', 'who', 'scope', 'limits', 'done'] as const).map((id) => ({
    id, status: 'clear', value: `${id} value`,
  }));
  return {
    reply: 'Blueprint ready', rfc_markdown: '# Roadmap\n\n## Goals\n- Ship the first launch gate.\n',
    blueprint: readyCard(), provider_used: 'claude_sub:claude-opus-5-5@high', offline: false,
    guide: { question: '', options: [], checklist }, error: null, recommendation: rec,
  };
}

function savedSession(options: {
  customized?: boolean;
  rec?: WorkflowRecommendation;
  workflow?: Partial<GuidedSession['workflow']>;
} = {}): GuidedSession {
  const turn = readyTurn(options.rec);
  const workflow = {
    mode: options.rec?.mode ?? 'overnight', lineup: {
      roles: { ...LINEUP.roles }, model_overrides: { ...(LINEUP.model_overrides ?? {}) }, size: 'medium',
      ...(options.customized === undefined ? {} : { customized: options.customized }),
    }, preset: null, panel_enabled: options.rec?.mode === 'panel', launch_request_id: null, ...options.workflow,
  } as GuidedSession['workflow'];
  return {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null, brainstorm: {
      messages: [], checklist: [], latest_rfc_draft: turn.rfc_markdown, selected_l0_model: null,
      has_online_draft: true, guided_turn_snapshot: JSON.stringify(turn),
    }, workflow, open_human_gate: null, open_drawer: null,
  };
}

function fakeServices(initial: GuidedSession) {
  const state = { session: structuredClone(initial) };
  const merge = (base: Record<string, unknown>, next: Record<string, unknown>): Record<string, unknown> =>
    Object.fromEntries([...new Set([...Object.keys(base), ...Object.keys(next)])].map((key) => {
      const [left, right] = [base[key], next[key]];
      const objects = right && typeof right === 'object' && !Array.isArray(right) && left && typeof left === 'object';
      return [key, key in next ? objects ? merge(left as Record<string, unknown>, right as Record<string, unknown>) : right : left];
    }));
  return {
    state, services: {
      getGuidedSession: vi.fn(async () => structuredClone(state.session)),
      saveGuidedSession: vi.fn(async (patch: GuidedSessionPatch) => {
        state.session = merge(state.session as unknown as Record<string, unknown>, patch as Record<string, unknown>) as unknown as GuidedSession;
        return structuredClone(state.session);
      }), resetGuidedSession: vi.fn(async () => structuredClone(state.session)),
      getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
      getModelCatalog: vi.fn(async () => ({ ...BUILTIN_MODEL_CATALOG, cache: {} })),
      getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used: null })), saveLineupProfile: vi.fn(),
      deleteLineupProfile: vi.fn(), saveLastUsedLineup: vi.fn(async () => ({ profiles: [], last_used: null })),
      getRolesConfig: vi.fn(async () => ({ budget_profile: 'balanced' })),
    },
  };
}

describe('GuidedBrainstormStep first-use launch gate', () => {
  afterEach(() => { unmountAll(); vi.unstubAllGlobals(); });

  async function mountBrainstorm(options: {
    locale?: 'en' | 'zh';
    firstUse?: FirstUseState;
    initial?: GuidedSession;
    extra?: Partial<GuidedBrainstormStepProps>;
    reducedMotion?: boolean;
  } = {}) {
    vi.stubGlobal('crypto', { randomUUID: () => 'first-use-key' });
    const { state, services } = fakeServices(options.initial ?? savedSession());
    const onLaunched = vi.fn();
    const api = {
      brainstormChat: vi.fn<GuidedBrainstormApi['brainstormChat']>(),
      startRun: vi.fn<GuidedBrainstormApi['startRun']>(async () => ({ run_id: 'run-42' })),
    };
    let current: GuidedBrainstormStepProps = {
      locale: options.locale ?? 'en', lineup: LINEUP, onLaunched, api, projectPath: '/repo',
      services: services as never, ...(options.firstUse ? { firstUse: options.firstUse } : {}), ...options.extra,
    };
    const { container, doc: document, render: renderRoot } = await mount(<GuidedBrainstormStep {...current} />, {
      setup: ({ win }) => {
        Object.assign(win, {
          matchMedia: () => ({ matches: options.reducedMotion ?? true }), addEventListener() {}, removeEventListener() {},
          localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        });
      },
    });
    const render = async () => renderRoot(<GuidedBrainstormStep {...current} />);
    const settle = async () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    await settle();
    await settle();
    const byClass = (name: string) => {
      const [found] = collectElements(container, (el) => {
        const classes = propsOf(el).className;
        return typeof classes === 'string' && classes.split(/\s+/).includes(name);
      });
      if (!found) throw new Error(`Expected .${name} in: ${container.textContent}`);
      return found;
    };
    const launchButton = () => propsOf(byClass('action-dock__primary'));
    const hasConfirm = () => {
      const dialog = collectElements(container, (el) => el.tagName === 'DIALOG' && el.open)[0];
      return !!dialog && collectElements(dialog, (el) => el.getAttribute('data-confirm-open') === 'true').length > 0;
    };
    const click = async (name: string) => act(async () => {
      (propsOf(byClass(name)).onClick as () => void)();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    const clickButton = async (text: string) => act(async () => {
      const target = collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === text)[0];
      if (!target) throw new Error(`Expected button ${text} in: ${container.textContent}`);
      (propsOf(target).onClick as () => void)();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    return {
      container, doc: document, state, services, api, onLaunched, byClass, launchButton, hasConfirm, click, clickButton, settle,
      rerender: async (next: Partial<GuidedBrainstormStepProps>) => {
        current = { ...current, ...next };
        await render();
        await settle();
      },
    };
  }

  test.each(['en', 'zh'] as const)('a first-time user without a customized lineup cannot launch and sees both ways out (%s)', async (locale) => {
    const lane = await mountBrainstorm({ locale, firstUse: 'first' });
    expect(lane.launchButton().disabled).toBe(true);
    expect(lane.container.textContent).toContain(MESSAGES[locale].guided.m3.lineup.firstUse.blocked);
    await lane.click('action-dock__primary');
    expect(lane.hasConfirm()).toBe(false);
    expect(lane.api.startRun).not.toHaveBeenCalled();
  });

  test('accepting the recommendation unlocks the first launch and starts the run', async () => {
    const lane = await mountBrainstorm({ firstUse: 'first' });
    expect(lane.launchButton().disabled).toBe(true);
    expect(lane.container.textContent).toContain(MESSAGES.en.guided.m3.lineup.firstUse.blocked);

    await lane.rerender({ firstUse: 'accepted' });
    expect(lane.launchButton().disabled).toBe(false);
    expect(lane.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.blocked);
    await lane.click('action-dock__primary');
    expect(lane.hasConfirm()).toBe(true);
    await lane.clickButton(MESSAGES.en.guided.m3.launch.back);
    expect(lane.hasConfirm()).toBe(false);
    expect(lane.api.startRun).not.toHaveBeenCalled();
    await lane.click('action-dock__primary');
    expect(lane.hasConfirm()).toBe(true);
    await lane.click('guided-launch-bar__confirm-start');
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledOnce();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({
      rfc_markdown: readyTurn().rfc_markdown, launch_request_id: 'first-use-key',
    }));
    expect(lane.onLaunched).toHaveBeenCalledWith('run-42');
  });

  test('changing a role lineup marks it customized and unlocks the first launch', async () => {
    const lane = await mountBrainstorm({ firstUse: 'first' });
    expect(lane.launchButton().disabled).toBe(true);
    expect(lane.state.session.workflow.lineup.customized).toBeUndefined();
    const role = collectElements(lane.container, (el) =>
      el.tagName === 'FIELDSET' && propsOf(el)['aria-label'] === 'L2 Critical Executor')[0];
    expect(role).toBeDefined();
    const trigger = collectElements(role, (el) =>
      el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox')[0];
    expect(trigger).toBeDefined();
    await act(async () => { (propsOf(trigger).onClick as () => void)(); });
    const option = collectElements(lane.doc.body, (el) =>
      propsOf(el)['data-model-picker-option'] === 'claude-sonnet-5-5')[0];
    expect(option).toBeDefined();
    await act(async () => {
      (propsOf(option).onClick as () => void)();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await lane.settle();
    expect(lane.state.session.workflow.lineup.customized).toBeUndefined();
    expect(lane.launchButton().disabled).toBe(false);
    expect(lane.container.textContent).toContain('Claude Sonnet 5.5');
    expect(lane.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.blocked);
    await lane.click('action-dock__primary');
    expect(lane.hasConfirm()).toBe(true);
    await lane.click('guided-launch-bar__confirm-start');
    await lane.settle();
    expect(lane.state.session.workflow.lineup.customized).toBe(true);
    expect(lane.state.session.workflow.lineup.model_overrides?.critical_executor).toContain('claude-sonnet-5-5');
    expect(lane.api.startRun.mock.calls[0][0].lineup.model_overrides.critical_executor).toContain('claude-sonnet-5-5');
  });

  test.each(['configured', 'failed', 'accepted'] as const)('the first-use gate does not restrict the %s state', async (firstUse) => {
    const lane = await mountBrainstorm({ firstUse });
    expect(lane.launchButton().disabled).toBe(false);
    expect(lane.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.blocked);
    await lane.click('action-dock__primary');
    expect(lane.hasConfirm()).toBe(true);
    await lane.click('guided-launch-bar__confirm-start');
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledOnce();
  });

  test('a pending launch replay skips the first-use gate and keeps the saved request unchanged', async () => {
    const panelRec = recommendation({
      mode: 'panel', size: 'large',
      lineup: { roles: LINEUP.roles, model_overrides: LINEUP.model_overrides ?? {}, size: 'large' },
      panelists: PANELISTS,
    });
    const scenes = emptySceneTable();
    scenes.backend_core.review.push('claude_sub:claude-opus-5-5@high');
    const replay: LaunchPayload = {
      launch_request_id: 'retry-31', rfc_markdown: '# Blueprint\n\n## Goals\n- Replay this exact request.\n',
      mode: 'panel', preset: null,
      lineup: { roles: LINEUP.roles, model_overrides: LINEUP.model_overrides ?? {}, size: 'large' }, scenes,
      panelists: PANELISTS,
    };
    const checkReadiness = vi.fn(async () => false);
    const lane = await mountBrainstorm({
      firstUse: 'first', initial: savedSession({
        rec: panelRec, customized: false, workflow: {
          mode: 'panel', panel_enabled: true, launch_request_id: replay.launch_request_id,
          guided_pending_launch: JSON.stringify(replay),
        },
      }), extra: { checkReadiness },
    });
    expect(lane.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.blocked);
    expect(lane.launchButton().disabled).toBe(false);
    await lane.click('action-dock__primary');
    expect(lane.hasConfirm()).toBe(true);
    await lane.click('guided-launch-bar__confirm-start');
    await lane.settle();
    expect(checkReadiness).not.toHaveBeenCalled();
    expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(replay);
  });

  test('the gate lifts for a customized lineup while other launch checks stay effective', async () => {
    const reason = MESSAGES.en.guided.m3.readiness.noGit;
    const blocked = await mountBrainstorm({
      firstUse: 'first', initial: savedSession({ customized: true }),
      extra: { launchBlock: reason, onOpenSetup: vi.fn() },
    });
    expect(blocked.container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.blocked);
    expect(blocked.launchButton().disabled).toBe(true);
    expect(blocked.container.textContent).toContain(MESSAGES.en.guided.m3.readiness.launchBlocked.replace('{reason}', reason));
    await blocked.click('action-dock__primary');
    expect(blocked.hasConfirm()).toBe(false);
  });

  test('a customized lineup with no other blocker can launch', async () => {
    const allowed = await mountBrainstorm({ firstUse: 'first', initial: savedSession({ customized: true }) });
    expect(allowed.launchButton().disabled).toBe(false);
    await allowed.click('action-dock__primary');
    expect(allowed.hasConfirm()).toBe(true);
  });

  test('forwards the lineup editor request and upgrade session and applies upgraded selections', async () => {
    const renderBar = vi.spyOn(launchBarModule, 'GuidedLaunchBar');
    try {
      const onLineupEditorOpened = vi.fn();
      const upgradeSession: ModelUpgradeSession = {
        skipped: new Set(['model-upgrade:claude_sub:opus-4.6->opus-4.7']), onSkip: vi.fn(),
      };
      const panelRec = recommendation({
        mode: 'panel', size: 'large',
        lineup: { roles: LINEUP.roles, model_overrides: LINEUP.model_overrides ?? {}, size: 'large' },
        panelists: PANELISTS,
      });
      const lane = await mountBrainstorm({
        firstUse: 'accepted', initial: savedSession({ rec: panelRec }),
        extra: { lineupEditorRequested: true, onLineupEditorOpened, upgradeSession },
      });
      const bar = renderBar.mock.lastCall?.[0];
      expect(bar?.lineupEditorRequested).toBe(true);
      expect(bar?.onLineupEditorOpened).toBe(onLineupEditorOpened);
      expect(bar?.upgradeSession).toBe(upgradeSession);
      expect(bar?.onUpgradesApplied).toBeTypeOf('function');

      const upgradedScenes = emptySceneTable();
      upgradedScenes.frontend_core.review.push('claude_sub:claude-opus-5-5@high');
      const upgradedPanelists: PanelSpecialist[] = [
        { id: 'ux_copy', perspective: 'UX', provider: 'claude_sub', model: 'claude-fable-5-2@low' },
        { id: 'security', perspective: 'Security', provider: 'codex_sub', model: 'gpt-6.2-astra@high' },
      ];
      await act(async () => {
        bar?.onUpgradesApplied?.({
          lineup: {
            roles: LINEUP.roles, model_overrides: {
              critical_executor: 'claude_sub:claude-fable-5-2@high',
              bulk_worker: 'claude_sub:claude-sonnet-5-5@medium',
            }, size: 'large',
          }, panelists: upgradedPanelists, scenes: upgradedScenes,
        });
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      await lane.settle();
      // Upgrades stay local to the confirmation preview until the launch is confirmed.
      expect(lane.state.session.workflow.lineup.model_overrides?.critical_executor).toBe('claude_sub:claude-opus-5-5@high');
      expect(lane.state.session.workflow.lineup.customized).toBeUndefined();
      await lane.click('action-dock__primary');
      expect(lane.hasConfirm()).toBe(true);
      await lane.click('guided-launch-bar__confirm-start');
      await lane.settle();
      expect(lane.api.startRun).toHaveBeenCalledOnce();
      const payload = lane.api.startRun.mock.calls[0][0];
      expect(payload.lineup.model_overrides).toEqual({
        critical_executor: 'claude_sub:claude-fable-5-2@high', bulk_worker: 'claude_sub:claude-sonnet-5-5@medium',
      });
      expect(payload.panelists).toEqual(upgradedPanelists);
      expect(payload.scenes).toEqual(upgradedScenes);
      expect(lane.state.session.workflow.lineup.model_overrides?.critical_executor).toBe('claude_sub:claude-fable-5-2@high');
    } finally { renderBar.mockRestore(); }
  });

  test('sets aria-busy on the transcript only while typewriter animation is active', async () => {
    const blank: GuidedSession = {
      schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
      brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
      workflow: {
        mode: 'overnight', lineup: { roles: { ...LINEUP.roles }, model_overrides: {}, size: 'medium' },
        preset: null, panel_enabled: false, launch_request_id: null,
      },
      open_human_gate: null, open_drawer: null,
    };
    const lane = await mountBrainstorm({ initial: blank, reducedMotion: false });
    const longReply = 'This is a sufficiently long assistant reply so that the typewriter animation splits it across multiple frames for accessibility verification.';
    lane.api.brainstormChat.mockResolvedValueOnce({
      ...readyTurn(),
      reply: longReply,
    });

    const input = collectElements(lane.container, (node) => node.tagName === 'TEXTAREA' && node.className.includes('guided-brainstorm__input'))[0];
    expect(input).toBeDefined();
    await act(async () => {
      (propsOf(input).onChange as (event: { target: { value: string } }) => void)({ target: { value: 'Build a CLI tool' } });
    });
    const form = collectElements(lane.container, (node) => node.tagName === 'FORM')[0];
    await act(async () => {
      (propsOf(form).onSubmit as (event: { preventDefault(): void }) => void)({ preventDefault() {} });
    });
    await lane.settle();

    const transcript = () => collectElements(lane.container, (node) => node.className.includes('guided-brainstorm__transcript'))[0];
    expect(transcript()?.getAttribute('aria-busy')).toBe('true');

    // Clicking the transcript cancels typing and clears aria-busy.
    await act(async () => {
      (propsOf(transcript()).onClick as () => void)();
    });
    expect(transcript()?.getAttribute('aria-busy')).toBe('false');
  });

  test('does not invoke post-await callbacks after unmount during launch or sendText', async () => {
    const startGate = deferred<{ run_id: string }>();
    const onBusyChange = vi.fn();
    const lane = await mountBrainstorm({
      firstUse: 'accepted',
      extra: { onBusyChange },
    });
    lane.api.startRun.mockImplementationOnce(() => startGate.promise);

    await lane.click('action-dock__primary');
    expect(lane.hasConfirm()).toBe(true);
    await lane.click('guided-launch-bar__confirm-start');
    expect(onBusyChange).toHaveBeenCalledWith(true);

    onBusyChange.mockClear();
    unmountAll();
    await act(async () => {
      startGate.resolve({ run_id: 'run-after-unmount' });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(lane.onLaunched).not.toHaveBeenCalled();
    expect(onBusyChange).not.toHaveBeenCalled();

    // Also verify sendText unmount safety.
    const chatGate = deferred<BrainstormTurnResult>();
    const onBusyChangeSend = vi.fn();
    const blank: GuidedSession = {
      schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
      brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
      workflow: {
        mode: 'overnight', lineup: { roles: { ...LINEUP.roles }, model_overrides: {}, size: 'medium' },
        preset: null, panel_enabled: false, launch_request_id: null,
      },
      open_human_gate: null, open_drawer: null,
    };
    const lane2 = await mountBrainstorm({ initial: blank, extra: { onBusyChange: onBusyChangeSend } });
    lane2.api.brainstormChat.mockImplementationOnce(() => chatGate.promise);
    const input = collectElements(lane2.container, (node) => node.tagName === 'TEXTAREA' && node.className.includes('guided-brainstorm__input'))[0];
    await act(async () => {
      (propsOf(input).onChange as (event: { target: { value: string } }) => void)({ target: { value: 'Hello' } });
    });
    const form = collectElements(lane2.container, (node) => node.tagName === 'FORM')[0];
    await act(async () => {
      (propsOf(form).onSubmit as (event: { preventDefault(): void }) => void)({ preventDefault() {} });
    });
    expect(onBusyChangeSend).toHaveBeenCalledWith(true);

    onBusyChangeSend.mockClear();
    unmountAll();
    await act(async () => {
      chatGate.resolve(readyTurn());
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(onBusyChangeSend).not.toHaveBeenCalled();
  });
});
