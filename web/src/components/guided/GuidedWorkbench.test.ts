import {
  act, Children, createElement, isValidElement, useEffect, useLayoutEffect, type ReactElement, type ReactNode, type RefObject,
} from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import {
  ApiError, BatonApiClient, RepairPlanChangedError, type ApiMode, type RepairSnapshot, type CliDriver, type GuidedSession, type GuidedSessionPatch,
  type OpenDecision, type RecommendedLineup, type RoleFallbackWarning, type RunHandoff, type RunHandoffsResponse,
  type RunDiffResponse, type RunSnapshot, type StopAndReplanResult, type UpdateRunApprovalPolicyResult, type WorkflowLineup,
  type BlockedScope, type LiveOutputChunk, type NodeModelsResponse, type ReviewSeparationPreview, type WorkspaceInfo,
} from '../../api/client';
import { graphToFlow } from '../../engine/flowAdapter';
import { projectLiveRunCanvas, type LiveRunGraphView } from '../../engine/liveRunGraph';
import { MESSAGES } from '../../i18n/messages';
import { formatRoute, parseHash } from '../../lib/hashRoute';
import { dispatchLanding, registerLanding, setLandingNavigator, setLandingNotifier } from '../../lib/locationLanding';
import { deferred, elements, mount as mountDom, propsOf, unmountAll } from '../../testSupport/reactDom';
import type { LiveRunSnapshot, RunListItem } from '../../types/graph';
import type { WorkspaceIdentity } from '../../lib/workspaceEvents';
import workbenchSource from './GuidedWorkbench.tsx?raw';
import { BottomDock, type BottomDockProps, type DockAction } from './BottomDock';
import {
  ContextDrawer, FailedRunDecisionPanel, RelayNodePanel, RunDecisionPanel, RunHistorySelect, RunOverviewPanel, shortRunId, ShortRunId,
  TaskDecisionPolicyEditor, type RunDecisionPanelProps,
} from './ContextDrawer';
import type { FailureDiagnosisBinding } from './FailureDiagnosisSummary';
import { GuidedDecisionDrawer, type GuidedDecisionDrawerProps } from './GuidedDecisionDrawer';
import { HandoffCard } from './HandoffCard';
import { LiveCallOutput, type LiveCallOutputProps } from './LiveCallOutput';
import { GuidedFailedBanner } from './GuidedFailedBanner';
import { GuidedBrainstormStep, type GuidedBrainstormApi, type LaunchPayload } from './GuidedBrainstormStep';
import { GuidedSetupStep, type SetupReadinessInput, type SetupReadinessReport } from './GuidedSetupStep';
import { NodeDetailDrawer } from './NodeDetailDrawer';
import { NodeModelEditor, type NodeModelEditorProps } from './NodeModelEditor';
import { ReadinessCapsule } from './ReadinessCapsule';
import { recoveryCopy } from './recoveryCopy';
import type { GuidedSessionState } from './useGuidedSession';
import {
  canonicalLandingRoute,
  dockActionFor,
  GUIDED_STEPS,
  GuidedWorkbench,
  LaunchWarningsNotice,
  LANDING_IDS,
  landingRouteKey,
  landingStageForRun,
  nextStep,
  panelLandingFor,
  replanContextFromSession,
  runLevelDecision,
  signOffSummaryFromSnapshot,
  startReplannedRevision,
  stepFromRun,
  taskIdFromNodeId,
  unverifiedProviderIds,
  useGuidedWorkbenchView,
  waitingDecision,
  type GuidedWorkbenchProps,
  type RelaySelection,
} from './GuidedWorkbench';
import { useGuidedSignOffView, type GuidedSignOffPanelProps, type SignOffRevisionHandler } from './GuidedSignOffPanel';
import { SignoffDiffViewer, type SignoffDiffViewerProps } from './SignoffDiffViewer';
import { summarizeRepairFailures } from './FailureRecoverySection';
import { LEGACY_REPAIR_EVENTS, V1_REPAIR_EVENTS } from '../../engine/repairEvents.fixture';
import { compileLineAnnotations, draftKey } from './signoffAnnotations';
import { Button } from '../ui/button';
import { InspectorPanel } from '../ui/InspectorPanel';
import { Sheet } from '../ui/Sheet';
import { click, createPhase31Harness, server, sheet as drawer } from './GuidedWorkbench.phase31.testSupport';

/** The sign-off page is lazy, so its element is known by the props only it takes. */
function isSignOffPanel(node: ReactElement<Record<string, unknown>>): boolean {
  return 'lineageLoader' in node.props && 'finalizer' in node.props;
}

/** The canvas is lazy too; only its element takes the relay view together with the hand-picked models. */
function isLiveCanvas(node: ReactElement<Record<string, unknown>>): boolean {
  return 'handoffs' in node.props && 'manualModels' in node.props;
}

/** Two line notes as the sign-off page compiles them for a revision. */
const LINE_NOTES = compileLineAnnotations([
  { id: 'a', path: 'src/app.ts', side: 'new', start: 3, end: 4, quote: '+const a = 1;\n+const b = 2;', text: 'Use one constant.' },
  { id: 'b', path: 'tests/app.test.ts', side: 'old', start: 9, end: 9, quote: '-expect(a).toBe(1);', text: '这条断言要保留。' },
], ['src/app.ts', 'tests/app.test.ts']);

function snapshot(run: Record<string, unknown> | null, extra: Partial<LiveRunSnapshot> = {}): LiveRunSnapshot {
  return { run, milestones: [], tasks: [], events: [], quotas: [], ...extra };
}

const warning: RoleFallbackWarning = {
  code: 'role_fallback_only', role: 'tactical_planner', provider: 'claude_sub', fallback: 'codex_sub',
  reason: 'not_installed', login_cmd: 'claude auth login', api_key_env: null,
};

/** What the server answers once run r1 has been stopped for a new plan. */
const context: StopAndReplanResult = { ok: true, status: 'SUPERSEDED', run_id: 'r1',
  failed_tasks: [], last_errors: {}, current_sha: 'abc', run_summary: 'failed' };

describe('nextStep', () => {
  test('walks setup -> brainstorm -> live -> signoff and stays on signoff', () => {
    expect(GUIDED_STEPS).toEqual(['setup', 'brainstorm', 'live', 'signoff']);
    expect(nextStep('setup')).toBe('brainstorm');
    expect(nextStep('brainstorm')).toBe('live');
    expect(nextStep('live')).toBe('signoff');
    expect(nextStep('signoff')).toBe('signoff');
  });
});

describe('stepFromRun', () => {
  test('returns null until the run reports a status', () => {
    expect(stepFromRun(undefined)).toBeNull();
    expect(stepFromRun(null)).toBeNull();
    expect(stepFromRun('')).toBeNull();
    expect(stepFromRun(42)).toBeNull();
  });

  test('final-gate and completed runs go to sign-off', () => {
    expect(stepFromRun('READY_FOR_FINAL_GATE')).toBe('signoff');
    expect(stepFromRun('COMPLETED')).toBe('signoff');
    expect(stepFromRun(' completed ')).toBe('signoff');
  });

  test('every other status stays on the live build view', () => {
    for (const status of ['PLANNING', 'RUNNING', 'WAITING_HUMAN', 'PAUSED', 'FAILED']) {
      expect(stepFromRun(status), status).toBe('live');
    }
  });
});

describe('taskIdFromNodeId', () => {
  test('maps live task nodes to task ids and ignores other nodes', () => {
    expect(taskIdFromNodeId('live-task-M1-T2')).toBe('M1-T2');
    expect(taskIdFromNodeId('live-task-')).toBeNull();
    expect(taskIdFromNodeId('live-ms-M1')).toBeNull();
    expect(taskIdFromNodeId('live-planner')).toBeNull();
  });
});

describe('landing addresses', () => {
  test('declares the Build and Sign-Off landings this page owns', () => {
    expect(LANDING_IDS).toEqual([
      'run.build.overview',
      'run.build.setup',
      'run.build.decision',
      'run.build.failure',
      'run.build.task',
      'run.build.milestone',
      'run.build.export-case',
      'run.signoff.task',
    ]);
  });

  test('compares addresses without their one-shot location parameters', () => {
    const requested = parseHash('#/run/run-1/build?panel=overview&dock=timeline&ws=abc');
    const canonical = parseHash('#/run/run-1/build?ws=abc');
    expect(landingRouteKey(requested)).toBe(landingRouteKey(canonical));
    expect(landingRouteKey(requested)).toBe('#/run/run-1/build?ws=abc');
    expect(landingRouteKey(parseHash('#/run/run-1/build'))).toBe(landingRouteKey(parseHash('#/run/run-1/build?task=T1')));
    expect(landingRouteKey(null)).toBeNull();
    expect(landingRouteKey({ view: 'none' } as const)).toBe('none');
  });

  test('classifies the real stage from the run status', () => {
    expect(landingStageForRun('READY_FOR_FINAL_GATE')).toBe('signoff');
    expect(landingStageForRun(' completed ')).toBe('signoff');
    for (const status of ['RUNNING', 'WAITING_HUMAN', 'PAUSED', 'FAILED', 'PLANNING']) {
      expect(landingStageForRun(status), status).toBe('build');
    }
    expect(landingStageForRun(undefined)).toBeNull();
    expect(landingStageForRun('')).toBeNull();
  });

  test('canonicalises a mismatched stage, keeping dock and overlay sub-locations only', () => {
    const route = parseHash('#/run/run-1/signoff?section=evidence&criterion=2&dock=relay&overlay=glossary&term=rfc');
    const canonical = canonicalLandingRoute(route, landingStageForRun('RUNNING'));
    expect(canonical?.reason).toBe('stage_mismatch');
    expect(canonical?.route).toMatchObject({
      view: 'run', runId: 'run-1', stage: 'build', params: { dock: 'relay', overlay: 'glossary', term: 'rfc' },
    });
    expect(canonical?.dropped).toEqual(['run.signoff.criterion']);
    expect(formatRoute(canonical!.route)).toBe('#/run/run-1/build?dock=relay&overlay=glossary&term=rfc');
    expect(landingRouteKey(route)).not.toBe(formatRoute(canonical!.route));
    const linked = parseHash('#/run/run-1/signoff?section=evidence&ws=abc');
    expect(canonicalLandingRoute(linked, 'build')?.route).toMatchObject({ stage: 'build', workspaceKey: 'abc', });
  });

  test('leaves a matching stage alone and waits while the status is unknown', () => {
    const route = parseHash('#/run/run-1/build?panel=overview');
    expect(canonicalLandingRoute(route, 'build')).toBeNull();
    expect(canonicalLandingRoute(route, null)).toBeNull();
    expect(canonicalLandingRoute({ view: 'blueprint' } as const, 'build')).toBeNull();
  });
});

describe('panel landings', () => {
  const decidable = { decisionPending: false, failedDecidable: true };

  test('a FAILED run treats panel=decision exactly as panel=failure', () => {
    const failure = panelLandingFor('failure', 'FAILED', decidable);
    expect(failure).toEqual({ kind: 'failure' });
    expect(panelLandingFor('decision', 'FAILED', decidable)).toEqual(failure);
    expect(panelLandingFor('decision', 'FAILED', { ...decidable, decisionPending: true })).toEqual(failure);
  });

  test('failure is unavailable off a FAILED run and for an older failure', () => {
    expect(panelLandingFor('failure', 'RUNNING', decidable)).toEqual({ kind: 'unavailable' });
    for (const panel of ['decision', 'failure']) {
      expect(panelLandingFor(panel, 'FAILED', { ...decidable, failedDecidable: false }))
        .toEqual({ kind: 'unavailable', reason: 'only_latest_failure' });
    }
  });

  test('a pending decision keeps the drawer, otherwise the overview stays with no_decision', () => {
    expect(panelLandingFor('decision', 'WAITING_HUMAN', { ...decidable, decisionPending: true })).toEqual({ kind: 'decision' });
    expect(panelLandingFor('decision', 'RUNNING', decidable)).toEqual({ kind: 'unavailable', reason: 'no_decision' });
    expect(panelLandingFor('overview', 'RUNNING', decidable)).toEqual({ kind: 'overview' });
    expect(panelLandingFor('setup', 'RUNNING', decidable)).toEqual({ kind: 'setup' });
    expect(panelLandingFor('export-case', 'RUNNING', decidable)).toEqual({ kind: 'export-case' });
  });
});

describe('waitingDecision', () => {
  const attention = {
    id: 7, kind: 'human_attention_required', task_id: 'M1-T1', message: 'Merge conflict needs a call',
    payload_json: JSON.stringify({ category: 'waiting_human' }),
  };

  test.each(['RUNNING', 'PAUSED'])('is null for a %s run without an open decision', (status) => {
    expect(waitingDecision(null)).toBeNull();
    expect(waitingDecision(snapshot({ id: 'r1', status }, { events: [attention] }))).toBeNull();
  });

  test('reads the task and question from the latest waiting_human event', () => {
    const decision = waitingDecision(snapshot(
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Approve the conflicting change?' },
      { events: [attention] },
    ));
    expect(decision).toMatchObject({ taskId: 'M1-T1', question: 'Approve the conflicting change?', key: 'r1|M1-T1|7' });
    expect(decision?.options.map(({ id }) => id)).toEqual(['approve', 'reject']);
  });

  test('falls back to a WAITING_HUMAN task and returns null without any task id', () => {
    const run = { id: 'r1', status: 'WAITING_HUMAN', updated_at: 5 };
    expect(waitingDecision(snapshot(run, { tasks: [{ id: 'M1-T3', status: 'WAITING_HUMAN' }] }))?.taskId).toBe('M1-T3');
    expect(waitingDecision(snapshot(run))).toBeNull();
  });

  test.each(['WAITING_HUMAN', 'PAUSED'])('uses the exact typed blocker of a %s run when an earlier amendment belongs to the same task', (status) => {
    const record: OpenDecision = { decision_id: 'conflict', decision_kind: 'merge_conflict',
      task_id: 'M1-T1', milestone_id: 'M1', candidate_sha: 'candidate' };
    const decision = waitingDecision({
      ...snapshot({ id: 'r1', status }, { events: [
        { id: 5, kind: 'plan_amendment_requested', task_id: 'M1-T1' },
        { id: 6, kind: 'waiting_human_decision', task_id: 'M1-T1', message: 'Resolve the merge conflict', payload: record },
      ] }), open_decisions: [record],
    });
    expect(decision).toMatchObject({ key: 'r1|M1-T1|conflict', question: 'Resolve the merge conflict', record });
    expect(decision?.options[0].label_en).toBe('Approve');
  });

  test('ignores stale waiting_human events older than the latest human_decision', () => {
    const stale = {
      id: 3, kind: 'human_attention_required', task_id: 'M1-T1', message: 'Old question',
      payload_json: JSON.stringify({ category: 'waiting_human' }),
    };
    const resolved = { id: 4, kind: 'human_decision', task_id: 'M1-T1', message: 'Resolved' };
    const decision = waitingDecision(snapshot(
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'New milestone issue' },
      { tasks: [{ id: 'M1-T2', status: 'WAITING_HUMAN' }], events: [stale, resolved] },
    ));
    expect(decision?.taskId).toBe('M1-T2');
    expect(decision?.question).toBe('New milestone issue');
  });
});

describe('runLevelDecision', () => {
  const milestoneAsk = {
    id: 9, kind: 'human_attention_required', milestone_id: 'M2', message: 'The plan needs a change',
    payload_json: JSON.stringify({ category: 'waiting_human' }),
  };

  test('a waiting run whose decision names no task is a decision of the whole run', () => {
    const decision = runLevelDecision(snapshot(
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Change the plan?' }, { events: [milestoneAsk] },
    ));
    expect(decision).toEqual({ key: 'r1|run|9', question: 'Change the plan?', milestoneId: 'M2' });
    expect(runLevelDecision(snapshot({ id: 'r1', status: 'WAITING_HUMAN', updated_at: 4 })))
      .toEqual({ key: 'r1|run|4', question: '', milestoneId: null });
  });

  test('is null when the run is not waiting or the decision belongs to a task', () => {
    expect(runLevelDecision(null)).toBeNull();
    expect(runLevelDecision(snapshot({ id: 'r1', status: 'RUNNING' }, { events: [milestoneAsk] }))).toBeNull();
    expect(runLevelDecision(snapshot({ id: 'r1', status: 'WAITING_HUMAN' },
      { events: [milestoneAsk], tasks: [{ id: 'T1', status: 'WAITING_HUMAN' }] }))).toBeNull();
  });
});

describe('signOffSummaryFromSnapshot', () => {
  test('counts passed tasks and unions changed files from task events', () => {
    const summary = signOffSummaryFromSnapshot(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }, {
      tasks: [{ id: 'a', status: 'PASSED' }, { id: 'b', status: 'PASSED' }, { id: 'c', status: 'FAILED' }], events: [
        { kind: 'task_passed', payload_json: JSON.stringify({ changed_files: ['a.ts', 'b.ts'] }) },
        { kind: 'task_passed', payload: { changed_files: ['b.ts', 'c.ts'] } },
        { kind: 'note', payload_json: 'not json' },
      ],
    }));
    expect(summary).toEqual({ testsPassed: 2, testsTotal: 3, changedFiles: ['a.ts', 'b.ts', 'c.ts'], reportUrl: '' });
  });
});

describe('GuidedWorkbench', () => {
  test('the rail numbers only Blueprint, Build and Sign-Off; readiness is not a numbered step', () => {
    for (const locale of ['en', 'zh'] as const) {
      const html = renderToStaticMarkup(createElement(GuidedWorkbench, {
        locale, client: {} as BatonApiClient, liveSnapshot: null, onFollowRun: () => {},
      }));
      const steps = MESSAGES[locale].guided.steps;
      expect(steps.map(({ title }) => title)).toEqual(locale === 'en' ? ['Blueprint', 'Build', 'Sign-Off'] : ['蓝图', '施工', '验收']);
      const rail = /<ol class="guided-workbench__rail"[^>]*>([\s\S]*?)<\/ol>/.exec(html)?.[1] ?? '';
      expect(rail.match(/<li/g)).toHaveLength(3);
      for (const [index, { title }] of steps.entries()) {
        expect(rail).toContain(`<span class="guided-workbench__step-index" aria-hidden="true">${index + 1}</span>`);
        expect(rail).toContain(title);
      }
      expect(rail).not.toContain(MESSAGES[locale].guided.m3.stepper.setup);
      // Getting the folder and tools ready happens on the Blueprint page; later stages cannot be opened yet.
      expect(html).toContain('data-step="setup"');
      expect(rail.match(/<li [^>]*>/g)?.map((tag) => tag.includes('aria-current="step"'))).toEqual([true, false, false]);
      expect(rail.match(/<button [^>]*>/g)?.map((tag) => tag.includes('disabled'))).toEqual([false, true, true]);
      expect(rail).toContain(MESSAGES[locale].guided.workbench.stageNotReached);
    }
  });

  test('preserves customized team lineup; the Blueprint body has no workspace bar or step-1 return', () => {
    expect(workbenchSource).toContain('initialRoles={lineup?.roles ?? null}');
    expect(workbenchSource).toContain('apiMode={apiMode}');
    expect(workbenchSource).not.toContain('guided-workbench__team-bar');
    expect(workbenchSource).not.toContain('guided-workbench__step-btn');
  });

  test('lists only ready tools whose sign-in was not verified', () => {
    const verified = readinessInput();
    verified.scan!.drivers[0].auth_verified = true;
    expect(unverifiedProviderIds(verified)).toEqual([]);
    const unverified = readinessInput();
    unverified.scan!.drivers[0].auth_verified = false;
    expect(unverifiedProviderIds(unverified)).toEqual(['codex']);
    // Older scans omit the field; it reads as false.
    expect(unverifiedProviderIds(readinessInput())).toEqual(['codex']);
    expect(unverifiedProviderIds(readinessInput({ ready: false }))).toEqual([]);
    expect(unverifiedProviderIds(null)).toEqual([]);
    // A tool that still needs a key is not ready, so it is not an unverified sign-in; an empty list changes nothing.
    const keysMissing = readinessInput();
    keysMissing.scan!.drivers[0].keys_needed = ['DEEPSEEK_API_KEY'];
    expect(unverifiedProviderIds(keysMissing)).toEqual([]);
    const noKeysNeeded = readinessInput();
    noKeysNeeded.scan!.drivers[0].keys_needed = [];
    expect(unverifiedProviderIds(noKeysNeeded)).toEqual(['codex']);
  });

  test('shows fallback warnings as a non-blocking notice after a launch', () => {
    const html = renderToStaticMarkup(createElement(LaunchWarningsNotice, { warnings: [warning], locale: 'en' }));
    expect(html).toContain('role="status"');
    expect(html).toContain(MESSAGES.en.guided.m3.launch.fallbackTitle);
    expect(html).toContain('L1 Tactical Planner is using fallback OpenAI Codex because Claude Code is not ready.');
    expect(renderToStaticMarkup(createElement(LaunchWarningsNotice, { warnings: [], locale: 'en' }))).toBe('');
  });
});

function merge(base: Record<string, unknown>, patch: Record<string, unknown>): Record<string, unknown> {
  const result = { ...base };
  for (const [key, value] of Object.entries(patch)) {
    const existing = result[key];
    result[key] = value && typeof value === 'object' && !Array.isArray(value)
      && existing && typeof existing === 'object' && !Array.isArray(existing)
      ? merge(existing as Record<string, unknown>, value as Record<string, unknown>) : value;
  }
  return result;
}

function buildSession(): GuidedSession {
  const lineup = { ready: true, roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {}, source: 'cli', notes_en: '', notes_zh: '' };
  return {
    schema_version: 1, active_stage: 'build', workspace_path: '/repo',
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '# Original RFC', selected_l0_model: null, has_online_draft: true },
    workflow: { mode: 'overnight', lineup: { roles: lineup.roles, model_overrides: {} }, preset: null,
      panel_enabled: false, launch_request_id: null, guided_selected_lineup: lineup },
    active_run_id: 'r1', open_human_gate: null, open_drawer: null,
  };
}

const workspaceInfo: WorkspaceInfo = { path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false };
const codexDriver: CliDriver = {
  id: 'codex', name: 'Codex', tier: 'official', binary: 'codex', summary_en: '', summary_zh: '', prereq: [],
  install_cmd: [], login_cmd: [], official_url: '', command_template: [], version_cmd: [], provider_ids: ['codex'], env_keys: [],
};
const readyTeam: RecommendedLineup = {
  ready: true, roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {}, source: 'cli', notes_en: '', notes_zh: '',
};

/** What the wizard reports: the folder, one Codex tool and the team the scan recommends. */
function readinessInput(options: { ready?: boolean; workspace?: Partial<WorkspaceInfo> } = {}): SetupReadinessInput {
  const ready = options.ready ?? true;
  return {
    workspace: { ...workspaceInfo, ...options.workspace }, drivers: [codexDriver], scan: {
      drivers: [{ id: 'codex', status: ready ? 'ready' : 'missing', binary_path: null, version: null, prereq_missing: [],
        reason_en: '', reason_zh: '' }],
      http_api_keys_present: [], scanned_at: 1,
    }, recommended: ready ? readyTeam : { ready: false, roles: {}, source: 'cli', notes_en: '', notes_zh: '' },
  };
}

describe('GuidedWorkbench live interactions', () => {
  const localStudio = { local: true, onLab: false };
  let view: ReactNode;
  let stored: GuidedSession;
  let current: LiveRunSnapshot;
  let api: BatonApiClient;
  let follow: ReturnType<typeof vi.fn>;
  let resetSpy: ReturnType<typeof vi.fn>;
  let mode: ApiMode | null | undefined;
  /** Run store props for the tests that use them; empty for the others. */
  let extra: Partial<GuidedWorkbenchProps>;

  function find(predicate: (node: ReactElement<Record<string, unknown>>) => boolean) {
    const node = elements(view).find(predicate);
    assert(node, 'Expected a matching workbench element');
    return node;
  }

  const press = (node: ReactElement<Record<string, unknown>>) => act(async () => { (node.props.onClick as () => void)(); });
  const pressButton = (label: string) => press(find((node) => node.type === 'button' && node.props.children === label));

  async function mountAndConfirmStop() {
    await mount();
    await act(async () => { (find((node) => node.type === GuidedFailedBanner).props.onStopAndReplan as () => void)(); });
    await press(find((node) => node.type === 'button' && node.props.className === 'guided-workbench__button guided-workbench__button--primary'));
  }

  async function mount(findTarget?: (selector: string) => Element | null) {
    function Probe() {
      const workbench = useGuidedWorkbenchView({
        locale: 'en', client: api, apiMode: mode, liveSnapshot: current, onFollowRun: follow, onResetSession: resetSpy,
        ...extra,
      }, extra.draftRecovery);
      view = workbench;
      const ref = workbench.props.ref as RefObject<HTMLDivElement | null>;
      useLayoutEffect(() => {
        if (!findTarget) return;
        ref.current = { querySelector: findTarget } as unknown as HTMLDivElement;
        return () => { ref.current = null; };
      }, [ref]);
      return null;
    }
    const { render } = await mountDom(createElement(Probe));
    return () => render(createElement(Probe));
  }

  function setup(run: LiveRunSnapshot, stage: GuidedSession['active_stage'] = 'build') {
    vi.useFakeTimers();
    stored = { ...buildSession(), active_stage: stage };
    current = run;
    mode = undefined;
    extra = {};
    follow = vi.fn();
    resetSpy = vi.fn();
    api = {
      withRunWorkspace: () => api,
      getGuidedSession: vi.fn(async () => structuredClone(stored)),
      saveGuidedSession: vi.fn(async (patch: GuidedSessionPatch) => {
        stored = merge(stored, patch as Record<string, unknown>) as unknown as GuidedSession;
        return structuredClone(stored);
      }), resetGuidedSession: vi.fn(),
      getWorkspaceInfo: vi.fn(async () => ({ path: '/repo', config_is_default: false })),
      getRun: vi.fn(async () => current), getLatestRun: vi.fn(async () => snapshot({ id: 'r2', status: 'RUNNING' })),
      getRelayTimeline: vi.fn(async (id: string) => ({ run_id: id, calls: 0, lanes: [], range: null })),
      brainstormChat: vi.fn(async () => ({})), brainstormConfirm: vi.fn(), startRun: vi.fn(), resolveRunTask: vi.fn(),
    } as unknown as BatonApiClient;
  }

  afterEach(() => {
    dispatchLanding({ view: 'none' }, localStudio);
    setLandingNavigator();
    setLandingNotifier();
    unmountAll();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  async function land(hash: string, rerender: () => Promise<void>) {
    const route = parseHash(hash);
    assert(route.view === 'run');
    extra.route = route;
    await rerender();
    await act(async () => { dispatchLanding(route, localStudio); });
  }

  test('replaces a mismatched address before releasing its dock and glossary for dispatch', async () => {
    setup(snapshot({ id: 'r1', status: 'RUNNING' }));
    const replace = vi.fn();
    const ready = vi.fn();
    const navigate = vi.fn();
    const toast = vi.fn();
    setLandingNavigator(navigate);
    extra.onToast = toast;
    extra.onRouteChange = replace;
    extra.onRunLandingReady = ready;
    const wrongDock = vi.fn(() => 'done' as const);
    const dock = vi.fn(() => 'done' as const);
    const glossary = vi.fn(() => 'done' as const);
    const cleanup = [
      registerLanding('run.signoff.dock.relay', wrongDock),
      registerLanding('run.build.dock.relay', dock),
      registerLanding('overlay.glossary.term', glossary),
    ];
    try {
      const rerender = await mount();
      const state = { settingsBase: '#/run/r1/build' };
      Object.assign(window, { history: { state } });
      const requested = parseHash('#/run/r1/signoff?section=evidence&criterion=2&dock=relay&overlay=glossary&term=rfc');
      assert(requested.view === 'run');
      extra.route = requested;
      await rerender();
      expect(toast).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('Run stage has changed. Staying at Build.'), 'err');
      const canonical = parseHash('#/run/r1/build?dock=relay&overlay=glossary&term=rfc');
      expect(replace).toHaveBeenCalledExactlyOnceWith(canonical, { replace: true, state });
      expect(ready).not.toHaveBeenCalled();

      [extra.route] = replace.mock.calls[0];
      await rerender();
      expect(ready).toHaveBeenCalledExactlyOnceWith(canonical);
      await act(async () => { dispatchLanding(ready.mock.calls[0][0], localStudio); });
      expect(wrongDock).not.toHaveBeenCalled();
      expect(dock).toHaveBeenCalledOnce();
      expect(glossary).toHaveBeenCalledOnce();
      expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'run', runId: 'r1', stage: 'build' },
        { replace: true, state });
    } finally { for (const stop of cleanup) stop(); }
  });

  test('reports stage_mismatch through the dispatcher when the workbench has no toast callback', async () => {
    setup(relaySnapshot({}, { id: 'r1', status: 'COMPLETED' }), 'signoff');
    const notify = vi.fn();
    setLandingNotifier(notify);
    const rerender = await mount();
    await land('#/run/r1/build?task=T1', rerender);
    expect(notify).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      locationId: 'run.build.task', reason: 'stage_mismatch',
    }));
  });

  test('waits for the linked run before selecting its task and saves only the current run drawer', async () => {
    const tasks = [{ id: 'T1', milestone_id: 'M1' }, { id: 'T2', milestone_id: 'M1' }];
    const currentRun = relaySnapshot({ tasks }, { id: 'r1', status: 'RUNNING' });
    setup(currentRun);
    stored.open_drawer = { run_id: 'r1', task_id: 'T2' };
    extra.onSelectRun = vi.fn();
    const navigate = vi.fn();
    setLandingNavigator(navigate);
    const rerender = await mount();

    await land('#/run/older/build?task=T2', rerender);
    expect(extra.onSelectRun).toHaveBeenCalledExactlyOnceWith('older');
    expect(navigate).not.toHaveBeenCalled();
    current = relaySnapshot({ tasks }, { id: 'older', status: 'RUNNING' });
    await rerender();
    expect(find((node) => node.type === NodeDetailDrawer).props).toMatchObject({ runId: 'older', taskId: 'T2' });
    expect(api.saveGuidedSession).not.toHaveBeenCalled();

    navigate.mockClear();
    await land('#/run/r1/build?task=T1', rerender);
    expect(navigate).not.toHaveBeenCalled();
    current = currentRun;
    await rerender();
    expect(find((node) => node.type === NodeDetailDrawer).props).toMatchObject({ runId: 'r1', taskId: 'T1' });
    expect(navigate).toHaveBeenCalledTimes(1);
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(api.saveGuidedSession).toHaveBeenCalledExactlyOnceWith({ open_drawer: { run_id: 'r1', task_id: 'T1' } });
  });

  test('opens setup, export and the Sign-Off task through their landing handlers', async () => {
    const run = { id: 'r1', status: 'RUNNING' };
    const tasks = [{ id: 'T1', milestone_id: 'M1' }];
    setup(relaySnapshot({ tasks }, run));
    const notify = vi.fn();
    setLandingNotifier(notify);
    const rerender = await mount();

    await land('#/run/r1/build?panel=setup', rerender);
    expect(find((node) => node.type === Sheet).props.open).toBe(true);
    expect(find((node) => node.type === GuidedSetupStep)).toBeTruthy();
    await land('#/run/r1/build?dialog=export-case', rerender);
    expect(find((node) => 'anonymizeRunIdByDefault' in node.props).props).toMatchObject({ open: true, runId: 'r1' });

    current = relaySnapshot({ tasks }, { ...run, status: 'READY_FOR_FINAL_GATE' });
    await land('#/run/r1/signoff?task=T1', rerender);
    expect(find((node) => node.type === NodeDetailDrawer).props).toMatchObject({ runId: 'r1', taskId: 'T1' });
    const panel = find((node) => node.type === InspectorPanel);
    expect(panel.props).toMatchObject({ modal: true, title: MESSAGES.en.guided.nodeDetail.title });
    await act(async () => { (panel.props.onClose as () => void)(); });
    expect(elements(view).some((node) => node.type === InspectorPanel || node.type === NodeDetailDrawer)).toBe(false);
    await land('#/run/r1/signoff?task=missing', rerender);
    expect(notify).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ locationId: 'run.signoff.task', reason: 'item_missing' }));
  });

  test('a failure landing and the canvas use the same workspace-bound dialog without retrying', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    const client = new BatonApiClient();
    const workspace = { path: '/repo', generation: 7 };
    api.getRecovery = vi.fn();
    api.withRunWorkspace = vi.fn(() => client);
    api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace }));
    extra.onChangeRun = vi.fn();
    const rerender = await mount();
    const panel = find(node => node.type === FailedRunDecisionPanel);
    await act(async () => { (panel.props.onOpenRecovery as () => void)(); });
    const dialog = () => find(node => node.props.client === client && node.props.runId === 'r1' && !!node.props.onLater);
    const first = dialog();
    expect(api.withRunWorkspace).toHaveBeenCalledWith(workspace);
    await act(async () => { (first.props.onLater as () => void)(); });
    await land('#/run/r1/build?panel=failure', rerender);
    expect(dialog().type).toBe(first.type);
    current = snapshot({ id: 'r2', status: 'RUNNING' });
    extra.syncStatus = 'loading';
    await rerender();
    expect(dialog().key).toBe(first.key);
    expect(dialog().props.readingRun).toBe(true);
    extra.runWorkspace = { ...workspace, generation: 8 };
    await rerender();
    expect(elements(view).some(node => node.props.workspacePath === '/repo' && !!node.props.onLater)).toBe(false);
    follow.mockClear();
    await act(async () => { (first.props.diagnosis as { onRetried(): void }).onRetried(); });
    expect(follow).not.toHaveBeenCalled();
    expect(extra.onChangeRun).not.toHaveBeenCalled();
  });

  test('archiving a failed run closes recovery and restoring it requires a fresh click', async () => {
    const failed = (archived_at: number | null) => snapshot({ id: 'r1', status: 'FAILED', summary: 'Gate timed out', archived_at });
    setup(failed(null));
    api.getRecovery = vi.fn();
    extra.onChangeRun = vi.fn();
    const rerender = await mount();
    const panel = () => find(node => node.type === FailedRunDecisionPanel);
    const open = () => act(async () => { (panel().props.onOpenRecovery as () => void)(); });
    await open();
    const dialog = find(node => node.type !== FailedRunDecisionPanel && node.props.runId === 'r1' && !!node.props.onLater);
    current = failed(42);
    await rerender();
    expect(has(node => node.type === dialog.type)).toBe(false);
    const markup = renderToStaticMarkup(createElement(FailedRunDecisionPanel,
      panel().props as unknown as Parameters<typeof FailedRunDecisionPanel>[0]));
    expect(markup).toContain('Gate timed out');
    expect(markup.match(/<button[^>]*aria-haspopup="dialog"[^>]*>/)?.[0]).toContain('disabled');
    current = failed(null);
    await rerender();
    expect(has(node => node.type === dialog.type)).toBe(false);
    await open();
    expect(has(node => node.type === dialog.type)).toBe(true);
    expect(extra.onChangeRun).not.toHaveBeenCalled();
  });

  test.each([true, false])('a failed run shows one banner with its own actions (recovery supported: %s)', async (supported) => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    if (supported) api.getRecovery = vi.fn();
    api.withRunWorkspace = vi.fn(() => api);
    api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace: { path: '/repo', generation: 7 } }));
    const onChangeRun = vi.fn(async () => true);
    extra.onChangeRun = onChangeRun;
    await mount();
    const banners = () => elements(view).filter((node) => node.type === GuidedFailedBanner);
    await act(async () => { (find((node) => node.type === FailedRunDecisionPanel).props.onLater as () => void)(); });
    expect(banners()).toHaveLength(1);
    expect(banners()[0].props.primary).toBe(true);
    expect(elements(view).filter((node) => node.props['data-primary'] === 'true' || node.props.primary === true)).toHaveLength(1);
    const html = renderToStaticMarkup(banners()[0]);
    expect(html.match(/data-primary="true"/g)).toHaveLength(1);
    if (supported) {
      expect(html).toContain('role="status"');
      expect(html).not.toContain(MESSAGES.en.guided.m3.failed.retry);
      await act(async () => { (banners()[0].props.recovery as { onOpen(): void }).onOpen(); });
      expect(find((node) => node.props.runId === 'r1' && node.props.workspacePath === '/repo')).toBeTruthy();
      expect(onChangeRun).not.toHaveBeenCalled();
    } else {
      expect(html).toContain('role="alert"');
      expect(banners()[0].props.recovery).toBeUndefined();
      await act(async () => { (banners()[0].props.onRetry as () => void)(); });
      expect(onChangeRun).toHaveBeenCalledWith('r1', 'retry');
      await act(async () => { (banners()[0].props.onStopAndReplan as () => void)(); });
      expect(find((node) => node.props['data-confirm-open'] === 'true')).toBeTruthy();
    }
  });

  test('scrolls a failure landing to diagnosis, then to the banner after Later', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    extra.onChangeRun = vi.fn();
    const summary = { setAttribute: vi.fn(), removeAttribute: vi.fn(), scrollIntoView: vi.fn() };
    const banner = { setAttribute: vi.fn(), removeAttribute: vi.fn(), scrollIntoView: vi.fn() };
    const targets: Record<string, unknown> = { '.failure-diagnosis': summary, '.guided-failed-banner': banner };
    const rerender = await mount((selector) => targets[selector] as Element ?? null);

    await land('#/run/r1/build?panel=failure', rerender);
    expect(summary.scrollIntoView).toHaveBeenCalledTimes(1);
    expect(summary.setAttribute).toHaveBeenCalledWith('data-location-highlight', 'true');
    expect(banner.scrollIntoView).not.toHaveBeenCalled();

    await act(async () => { (find((node) => node.type === FailedRunDecisionPanel).props.onLater as () => void)(); });
    await land('#/run/r1/build?panel=decision', rerender);
    expect(summary.scrollIntoView).toHaveBeenCalledTimes(1);
    expect(banner.scrollIntoView).toHaveBeenCalledTimes(1);
    expect(banner.setAttribute).toHaveBeenCalledWith('data-location-highlight', 'true');
    expect(elements(view).some((node) => node.type === FailedRunDecisionPanel)).toBe(false);
  });

  // The repair panels read real run events, never a hand-built summary (M7 final review, AC20/AC30/AC31).
  test('hands the run repair state from its events to the failure drawer and to sign-off', async () => {
    const events = V1_REPAIR_EVENTS as unknown as Record<string, unknown>[];
    setup(snapshot({ id: 'r1', status: 'FAILED' }, { events }));
    extra.onChangeRun = vi.fn();
    const rerender = await mount();
    const failed = find((node) => node.type === FailedRunDecisionPanel).props.repair as ReturnType<typeof summarizeRepairFailures>;
    expect(failed).toEqual(summarizeRepairFailures(events));
    expect(failed.contract).toBe(1);
    expect(failed.nodes['task:T2']).toMatchObject({ unresolved: ['B001'], stopReason: 'budget_exhausted' });

    current = snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }, { events });
    await rerender();
    expect(find(isSignOffPanel).props.repair).toEqual(summarizeRepairFailures(events));
  });

  test('a legacy run hands a contract-less repair state, keeping the old retry form', async () => {
    const events = LEGACY_REPAIR_EVENTS as unknown as Record<string, unknown>[];
    setup(snapshot({ id: 'r1', status: 'FAILED' }, { events }));
    extra.onChangeRun = vi.fn();
    await mount();
    expect(find((node) => node.type === FailedRunDecisionPanel).props.repair).toEqual({ contract: null, nodes: {} });
  });

  test('a full live window re-reads the run history before offering any retry', async () => {
    const head = [{ id: 1, kind: 'run_created', payload_json: '{"repair_contract":1}' },
      { id: 2, kind: 'repair_stopped', task_id: 'A', milestone_id: 'M1',
        payload_json: '{"reason":"budget_exhausted","repairs_used":2,"repair_limit":2,"unresolved":["B001"]}' }];
    const tail = Array.from({ length: 200 }, (_, index) => ({ id: index + 3, kind: 'role_completed', task_id: 'B' }));
    setup(snapshot({ id: 'r1', status: 'FAILED' }, { events: tail }));
    extra.onChangeRun = vi.fn();
    const gate = deferred();
    vi.mocked(api.getRun).mockImplementation(async () => { await gate.promise; return snapshot({ id: 'r1', status: 'FAILED' }, { events: [...head, ...tail] }); });
    await mount();
    // Without run_created the live window cannot tell the contract, so nothing falls back to the legacy batch retry.
    expect(find((node) => node.type === FailedRunDecisionPanel).props.repair).toBeNull();
    await act(async () => { gate.resolve(); await gate.promise; });
    const repair = find((node) => node.type === FailedRunDecisionPanel).props.repair as ReturnType<typeof summarizeRepairFailures>;
    expect(repair.contract).toBe(1);
    expect(repair.nodes['task:A']).toEqual({ unresolved: ['B001'], repairsUsed: 2, repairLimit: 2, stopReason: 'budget_exhausted' });
    expect(api.getRun).toHaveBeenCalledWith('r1');
  });

  test('restores a pending gate and leaves the canvas and task inspector interactive across refresh', async () => {
    setup(snapshot({ id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Choose' }, {
      tasks: [{ id: 'T1', status: 'WAITING_HUMAN' }],
    }));
    stored.open_human_gate = { run_id: 'r1', task_id: 'T1' };
    await mount();
    expect(follow).toHaveBeenCalledWith('r1');
    expect(find((node) => node.type === GuidedDecisionDrawer).props.open).toBe(true);
    const canvas = find(isLiveCanvas);
    await act(async () => { (canvas.props.onSelect as (selection: RelaySelection) => void)({ kind: 'node', id: 'live-task-T1' }); vi.advanceTimersByTime(400); });
    expect(find((node) => node.type === NodeDetailDrawer).props.taskId).toBe('T1');
    expect(find((node) => node.type === GuidedDecisionDrawer)).toBeTruthy();
    expect(stored.open_drawer).toEqual({ run_id: 'r1', task_id: 'T1' });
    expect(stored.open_human_gate).toEqual({ run_id: 'r1', task_id: 'T1' });
    unmountAll();
    await mount();
    expect(find((node) => node.type === NodeDetailDrawer).props.taskId).toBe('T1');
    expect(find((node) => node.type === GuidedDecisionDrawer).props.open).toBe(true);
  });

  test('retries session restoration after the shared client finishes its initial health check', async () => {
    setup(snapshot({ id: 'r1', status: 'WAITING_HUMAN' }, { tasks: [{ id: 'T1', status: 'WAITING_HUMAN' }] }));
    mode = null;
    api.getGuidedSession = vi.fn().mockRejectedValueOnce(new ApiError(0, 'Not available in standalone demo'))
      .mockImplementation(async () => structuredClone(stored));
    const rerender = await mount();
    expect(follow).not.toHaveBeenCalled();
    mode = 'local';
    await rerender();
    expect(api.getGuidedSession).toHaveBeenCalledTimes(2);
    expect(follow).toHaveBeenCalledWith('r1');
    expect(find((node) => node.type === GuidedDecisionDrawer)).toBeTruthy();
  });

  test('confirms once, waits for the stopped run and saves failure context before opening Step 2', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED', summary: 'Build failed' }));
    const source = { path: '/repo', generation: 1 };
    const target = { path: '/other', generation: 2 };
    api.getGuidedSession = vi.fn(async () => ({ ...structuredClone(stored), workspace: source }));
    const stop = deferred<StopAndReplanResult>();
    const reading = deferred<LiveRunSnapshot>();
    const context: StopAndReplanResult = { ok: true, status: 'SUPERSEDED', run_id: 'r1',
      failed_tasks: [{ id: 'T1', title: 'Check' }, { id: 'T2', title: '' }],
      last_errors: { T1: 'Tests failed\n  at line 4' }, current_sha: 'abc', run_summary: 'Build failed' };
    api.stopAndReplan = vi.fn(() => stop.promise);
    api.getRun = vi.fn(() => reading.promise);
    await mount();
    const banner = find((node) => node.type === GuidedFailedBanner);
    expect(banner.props.detail).toBe('Build failed');
    await act(async () => { (banner.props.onStopAndReplan as () => void)(); });
    const confirm = find((node) => node.type === 'button' && node.props.className === 'guided-workbench__button guided-workbench__button--primary');
    await act(async () => { (confirm.props.onClick as () => void)(); (confirm.props.onClick as () => void)(); });
    expect(api.stopAndReplan).toHaveBeenCalledOnce();
    expect(find((node) => node.type === GuidedFailedBanner).props.busy).toBe(true);
    stored.active_stage = 'blueprint'; // The successful stop endpoint updates the server session.
    await act(async () => { stop.resolve(context); });
    expect(find((node) => node.type === 'section' && node.props['data-step'] === 'live')).toBeTruthy();
    expect(api.getRun).toHaveBeenCalledOnce();
    await act(async () => { reading.resolve(snapshot({ id: 'r1', status: 'SUPERSEDED' })); });
    expect(stored.active_stage).toBe('blueprint');
    expect(replanContextFromSession(stored)).toEqual(context);
    expect(find((node) => node.type === 'section' && node.props['data-step'] === 'brainstorm')).toBeTruthy();
    const details = 'Build failed\nT1 — Check\nT2\nT1: Tests failed\n  at line 4\nSHA: abc';
    expect(find((node) => node.type === 'pre').props.children).toBe(details);
    const brainstorm = find((node) => node.type === GuidedBrainstormStep);
    const chatApi = brainstorm.props.api as GuidedBrainstormApi;
    await act(async () => { await chatApi.brainstormChat({ messages: [{ role: 'user', content: 'Fix the checks' }] }); });
    expect(api.brainstormChat).toHaveBeenCalledWith(expect.objectContaining({
      expected_workspace: source,
      revision_context: { prior_rfc: '# Original RFC', requested_changes: 'Fix the checks' },
      failure_context: details,
    }));
    stored.brainstorm.latest_rfc_draft = '# Revised RFC';
    await act(async () => { await chatApi.brainstormChat({ messages: [{ role: 'user', content: 'Add coverage' }] }); });
    expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({
      expected_workspace: source, revision_context: { prior_rfc: '# Revised RFC', requested_changes: 'Add coverage' },
    }));
    vi.mocked(api.getGuidedSession).mockResolvedValueOnce({ ...stored, workspace: target });
    await act(async () => {
      await expect(chatApi.brainstormChat({ messages: [{ role: 'user', content: 'Next' }] }))
        .rejects.toMatchObject({ status: 409, code: 'WORKSPACE_CHANGED' });
    });
    stored.active_run_id = 'another-run';
    await act(async () => {
      await expect(chatApi.brainstormChat({ messages: [{ role: 'user', content: 'Next' }] }))
        .rejects.toThrow(MESSAGES.en.guided.m3.brainstorm.stale);
    });
    expect(api.brainstormChat).toHaveBeenCalledTimes(2);
  });

  test.each([
    { gates: undefined, hasWarnings: false },
    { gates: ['final_merge'] as const, hasWarnings: true },
    { gates: ['final_merge'] as const, hasWarnings: false, unattended: { confirmation: 'inherited' } },
    { gates: undefined, hasWarnings: false, fromLab: true },
  ])('forwards revision bindings and policy and shows the success toast %j', async ({ gates, hasWarnings, unattended, fromLab }) => {
    setup(snapshot({ id: 'r1', status: 'SUPERSEDED' }));
    const toast = vi.fn();
    extra.onToast = toast;
    const context: StopAndReplanResult = { ok: true, status: 'SUPERSEDED', run_id: 'r1',
      failed_tasks: [], last_errors: {}, current_sha: 'abc', run_summary: 'Build failed' };
    const payload: LaunchPayload = {
      launch_request_id: 'revision-key', rfc_markdown: '# Revised RFC', mode: 'overnight', preset: null,
      lineup: { roles: readyTeam.roles, model_overrides: {} },
      criterion_bindings: [{ criterion_index: 1, criterion_text: 'The revised check passes.',
        gate_commands: ['npm test'], source: 'human_edited' }],
    };
    stored.active_stage = 'blueprint';
    stored.brainstorm.replan_contexts = { r1: JSON.stringify(context) };
    stored.workflow.guided_pending_launch = { ...payload, ...(gates ? { approval_policy: gates } : {}), unattended };
    // The parent's team is the server's to keep. One taken for this revision has to be sent.
    if (fromLab) stored.workflow.lineup.remembered = false;
    const lineup = fromLab ? payload.lineup : undefined;
    const warnings = hasWarnings ? { warnings: [warning] } : {};
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(Response.json({
      run_id: 'r1', status: 'SUPERSEDED', revision_run_id: 'r2', ...warnings,
    }));
    const wireClient = new BatonApiClient('', fetchImpl);
    wireClient.mode = 'local';
    const requestChanges = vi.spyOn(wireClient, 'requestChanges');
    api.requestChanges = wireClient.requestChanges.bind(wireClient);

    await mount();
    const launchProps = find((node) => node.type === GuidedBrainstormStep).props;
    const result = await (launchProps.api as GuidedBrainstormApi).startRun(payload);
    expect(result).toEqual({ run_id: 'r2', ...warnings });
    const note = `Revised blueprint:\n\n${payload.rfc_markdown}`;
    expect(requestChanges).toHaveBeenCalledWith('r1', note, payload.criterion_bindings, gates, unattended, lineup);
    expect(fetchImpl).toHaveBeenCalledWith('/api/runs/r1/request-changes', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ note, criterion_bindings: payload.criterion_bindings, approval_policy: gates, unattended, lineup }),
    });
    await act(async () => {
      (launchProps.onLaunched as (id: string, warnings?: readonly RoleFallbackWarning[]) => void)(result.run_id, result.warnings);
    });
    expect(toast).toHaveBeenNthCalledWith(1, MESSAGES.en.guided.m3.revision.created, 'ok');
    if (hasWarnings) expect(toast).toHaveBeenNthCalledWith(2,
      'L1 Tactical Planner is using fallback OpenAI Codex because Claude Code is not ready.', 'warn');
    expect(toast).toHaveBeenCalledTimes(hasWarnings ? 2 : 1);
  });

  test.each([['', false], [' with a preference save warning', true]] as const)(
    'a saved launch sends the reviewed limits and approval together through the scoped client%s', async (_, warn) => {
    setup(snapshot(null));
    const toast = vi.fn();
    extra.onToast = toast;
    stored.active_stage = 'blueprint';
    stored.active_run_id = null;
    const workspace = { path: '/repo', generation: 7 };
    const payload: LaunchPayload = { launch_request_id: 'k', rfc_markdown: '# RFC', mode: 'overnight',
      preset: null, lineup: { roles: readyTeam.roles, model_overrides: {} } };
    const unattended = { confirmation: 'reviewed', use_recommended_limits: true, limits: { rework: { warn: 4, stop: 8 } } };
    stored.workflow.guided_pending_launch = JSON.stringify({ ...payload, unattended, approval_policy: ['final_merge'] });
    api.getGuidedSession = vi.fn(async () => ({ ...structuredClone(stored), workspace }));
    const send = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ run_id: 'r2', recommendation_not_saved: warn }));
    const wire = new BatonApiClient('', send);
    wire.mode = 'local';
    api.withRunWorkspace = wire.withRunWorkspace.bind(wire);
    await mount();
    const result = await (brainstorm().props.api as GuidedBrainstormApi).startRun(payload);
    expect(result.run_id).toBe('r2');
    expect(toast).toHaveBeenCalledTimes(warn ? 1 : 0);
    if (warn) expect(toast).toHaveBeenCalledWith(MESSAGES.en.unattended.notSaved, 'err');
    expect(send.mock.calls[0][0]).toBe(`/api/runs/start?expected_workspace=${encodeURIComponent(JSON.stringify(workspace))}`);
    expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toEqual({ ...payload, unattended, approval_policy: ['final_merge'] });
  });

  test('a new launch previews its repair path in the loaded workspace and passes a 409 change back unchanged', async () => {
    setup(snapshot(null), 'blueprint');
    stored.active_run_id = null;
    const source = { path: '/repo', generation: 3 };
    api.getGuidedSession = vi.fn(async () => ({ ...structuredClone(stored), workspace: source }));
    const lineup: WorkflowLineup = { roles: { critical_executor: 'codex' }, model_overrides: { critical_executor: 'gpt-x@medium' } };
    const shown: RepairSnapshot = { version: 1, workspace: source, allow_repair_effort_step_up: true,
      lineup_digest: 'l', scenes_digest: 's', plans: {} };
    const changed = { ...shown, version: 2 };
    const fetchImpl = vi.fn<typeof fetch>() .mockResolvedValueOnce(Response.json({ repair_snapshot: shown }))
      .mockResolvedValueOnce(Response.json({ code: 'REPAIR_PLAN_CHANGED', error: 'changed', repair_snapshot: changed },
        { status: 409 }));
    const wire = new BatonApiClient('', fetchImpl);
    wire.mode = 'local';
    api.withRunWorkspace = (workspace: WorkspaceIdentity) => wire.withRunWorkspace(workspace);
    await mount();
    const launchApi = find((node) => node.type === GuidedBrainstormStep).props.api as GuidedBrainstormApi;
    const scoped = `?expected_workspace=${encodeURIComponent(JSON.stringify(source))}`;

    const body = { lineup, allow_repair_effort_step_up: true };
    await expect(launchApi.previewRepair!(body, new AbortController().signal)).resolves.toEqual({ repair_snapshot: shown });
    expect(fetchImpl.mock.calls[0][0]).toBe(`/api/runs/repair-preview${scoped}`);
    expect(JSON.parse(fetchImpl.mock.calls[0][1]!.body as string)).toEqual(body);

    // The saved pending launch carries the confirmed snapshot; the start request sends it as saved.
    const payload: LaunchPayload = { launch_request_id: 'k1', rfc_markdown: '# RFC', mode: 'overnight', preset: null, lineup,
      allow_repair_effort_step_up: true, repair_snapshot: shown };
    stored.workflow.guided_pending_launch = JSON.stringify(payload);
    await act(async () => {
      await expect(launchApi.startRun(payload)).rejects.toSatisfy((failure: unknown) =>
        failure instanceof RepairPlanChangedError && failure.snapshot.version === 2);
    });
    expect(fetchImpl.mock.calls[1][0]).toBe(`/api/runs/start${scoped}`);
    expect(JSON.parse(fetchImpl.mock.calls[1][1]!.body as string)).toMatchObject({ launch_request_id: 'k1',
      allow_repair_effort_step_up: true, repair_snapshot: shown });
  });

  test('a stopped run\'s revision gets no repair preview and sends no repair fields', async () => {
    setup(snapshot({ id: 'r1', status: 'SUPERSEDED' }));
    const context: StopAndReplanResult = { ok: true, status: 'SUPERSEDED', run_id: 'r1',
      failed_tasks: [], last_errors: {}, current_sha: 'abc', run_summary: 'Build failed' };
    stored.active_stage = 'blueprint';
    stored.brainstorm.replan_contexts = { r1: JSON.stringify(context) };
    const payload = { launch_request_id: 'revision-key', rfc_markdown: '# Revised RFC', mode: 'overnight' as const, preset: null,
      lineup: { roles: readyTeam.roles, model_overrides: {} }, allow_repair_effort_step_up: true,
      repair_snapshot: { version: 1, workspace: { path: '/repo', generation: 1 }, allow_repair_effort_step_up: true,
        lineup_digest: 'l', scenes_digest: 's', plans: {} } };
    stored.workflow.guided_pending_launch = payload;
    api.requestChanges = vi.fn(async () => ({ run_id: 'r1', status: 'SUPERSEDED', revision_run_id: 'r2' })) as never;
    await mount();
    const launchApi = find((node) => node.type === GuidedBrainstormStep).props.api as GuidedBrainstormApi;
    expect(launchApi.previewRepair).toBeUndefined();
    await expect(launchApi.startRun(payload)).resolves.toEqual({ run_id: 'r2' });
    expect(JSON.stringify(vi.mocked(api.requestChanges).mock.calls)).not.toContain('repair');
  });

  test('a superseded 409 removes actions and returns to the current run', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED', summary: 'failed' }));
    api.stopAndReplan = vi.fn().mockRejectedValue(new ApiError(409, 'old run', { code: 'RUN_SUPERSEDED' }));
    await mountAndConfirmStop();
    expect(elements(view).some((node) => node.type === GuidedFailedBanner || node.type === GuidedDecisionDrawer)).toBe(false);
    await pressButton('Go to current run');
    expect(follow).toHaveBeenLastCalledWith('r2');
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(stored.active_run_id).toBe('r2');
  });

  test('returning from an old run follows the run already selected by the server session', async () => {
    setup(snapshot({ id: 'r1', status: 'SUPERSEDED' }));
    api.getRun = vi.fn(async () => snapshot({ id: 'r2', status: 'RUNNING' }));
    await mount();
    stored.active_run_id = 'r2';
    await pressButton('Go to current run');
    expect(api.getRun).toHaveBeenCalledWith('r2');
    expect(follow).toHaveBeenLastCalledWith('r2');
    expect(api.saveGuidedSession).not.toHaveBeenCalled();
  });

  test('a workspace switch during "Go to current run" does not follow the old workspace run', async () => {
    setup(snapshot({ id: 'r1', status: 'SUPERSEDED' }));
    api.getRun = vi.fn(async () => snapshot({ id: 'r2', status: 'RUNNING' }));
    await mount();
    const reading = deferred<GuidedSession>();
    api.getGuidedSession = vi.fn(() => reading.promise);
    await pressButton('Go to current run');
    // The workbench is keyed by workspace, so a switch unmounts this instance.
    unmountAll();
    await act(async () => { reading.resolve({ ...structuredClone(stored), active_run_id: 'r2' }); });
    expect(follow).not.toHaveBeenCalledWith('r2');
    expect(api.saveGuidedSession).not.toHaveBeenCalled();
  });

  test('unmounting while stopAndReplan is awaiting does not follow the old run or save session', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED', summary: 'Build failed' }));
    const stop = deferred<StopAndReplanResult>();
    const context: StopAndReplanResult = { ok: true, status: 'SUPERSEDED', run_id: 'r1',
      failed_tasks: [{ id: 'T1', title: 'Check' }], last_errors: { T1: 'Tests failed' },
      current_sha: 'abc', run_summary: 'Build failed' };
    api.stopAndReplan = vi.fn(() => stop.promise);
    await mount();
    const banner = find((node) => node.type === GuidedFailedBanner);
    await act(async () => { (banner.props.onStopAndReplan as () => void)(); });
    const confirm = find((node) => node.type === 'button' && node.props.className === 'guided-workbench__button guided-workbench__button--primary');
    await act(async () => { (confirm.props.onClick as () => void)(); });
    expect(api.stopAndReplan).toHaveBeenCalledOnce();
    const savesBeforeUnmount = vi.mocked(api.saveGuidedSession).mock.calls.length;
    follow.mockClear();
    // The workbench is keyed by workspace, so a switch unmounts this instance mid-flight.
    unmountAll();
    await act(async () => { stop.resolve(context); });
    expect(follow).not.toHaveBeenCalled();
    expect(vi.mocked(api.saveGuidedSession).mock.calls.length).toBe(savesBeforeUnmount);
  });

  test.each(['build', 'signoff'] as const)('only a marked limit pause can raise stops in %s without resuming', async stage => {
    const workspace = { path: '/repo', generation: 8 };
    const limit = { warn: 2, stop: 4 };
    const usage = { invocations: 4, model_minutes: 2, rework: 5, reported_cost_usd: 1 };
    const unattended: RunSnapshot['unattended'] = {
      actions: [], merge_sha: null, unresolved: [], usage, coverage: { reported: 1, total: 1 },
      limits: { invocations: limit, model_minutes: limit, rework: limit, reported_cost_usd: limit },
      remaining: { invocations: 0, model_minutes: 2, rework: 0, reported_cost_usd: 3 },
    };
    const paused = snapshot({ id: 'r1', status: 'PAUSED' }, { telemetry: {
      elapsed_sec: 4, models: [], stages: [], limit_state: {
        limit_pause: { limit: 'max_invocations', event_id: 42, limit_value: 4, measured_value: 4 },
      } as NonNullable<RunSnapshot['telemetry']>['limit_state'],
    } });
    setup(paused);
    mode = 'local';
    stored.active_stage = stage;
    api.withRunWorkspace = vi.fn(() => api);
    api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace }));
    api.controlRun = vi.fn();
    api.updateRunLimits = vi.fn();
    const saving = deferred<typeof unattended>();
    const save = vi.fn().mockRejectedValueOnce(new Error('usage changed')).mockResolvedValueOnce(unattended)
      .mockReturnValueOnce(saving.promise);
    api.updatePhaseLimits = save;
    const rerender = await mount();
    const fields = () => elements(view).filter(node => node.type === 'input' && node.props.type === 'number');
    expect(fields()).toHaveLength(0);
    extra.liveSnapshot = { ...paused, unattended };
    await rerender();
    follow.mockClear();
    expect(fields().map(node => [node.props.name, node.props.min])).toEqual([['invocations', 5], ['rework', 6]]);
    const submit = () => act(async () => {
      const form = find(node => node.type === 'form' && node.props['aria-label'] === MESSAGES.en.unattended.limits);
      (form.props.onSubmit as (event: unknown) => void)({ preventDefault() {}, currentTarget: { elements: {
        namedItem: (name: string) => ({ valueAsNumber: name === 'rework' ? 8 : 9 }),
      } } });
    });
    await submit();
    expect(save).toHaveBeenCalledWith('r1', { invocations: { warn: 2, stop: 9 }, rework: { warn: 2, stop: 8 } }, workspace);
    expect(find(node => node.props.role === 'alert' && node.props.children === 'usage changed')).toBeTruthy();
    expect(follow).not.toHaveBeenCalled();
    await submit();
    expect(follow).toHaveBeenCalledExactlyOnceWith('r1');
    await submit();
    extra.runWorkspace = { ...workspace, generation: 9 };
    await rerender();
    await act(async () => saving.resolve(unattended));
    expect(follow).toHaveBeenCalledTimes(1);
    extra.liveSnapshot = { ...paused, unattended, telemetry: null };
    await rerender();
    expect(fields()).toHaveLength(0);
    expect(find(node => node.props.children === MESSAGES.en.guided.workbench.resumeRun)).toBeTruthy();
    expect(api.controlRun).not.toHaveBeenCalled();
    expect(api.updateRunLimits).not.toHaveBeenCalled();
  });

  test.each(['live', 'signoff'] as const)('blocks the palette during stop confirmation on %s', async stage => {
    setup(snapshot({ id: 'r1', status: 'PAUSED' }), stage === 'live' ? 'build' : 'signoff');
    await mount();
    const label = MESSAGES.en.guided.m3.failed.replan;
    const step = () => find(node => node.props['data-step'] === stage);
    const marked = () => elements(step()).some(node => node.props['aria-label'] === label
      && node.props['data-confirm-open'] === 'true');
    expect(marked()).toBe(false);
    const stop = find(node => node.type === 'button' && node.props.children === label);
    await act(async () => { (stop.props.onClick as () => void)(); });
    expect(marked()).toBe(true);
    const notice = find(node => node.props['data-confirm-open'] === 'true');
    expect(renderToStaticMarkup(notice)).toContain('uncommitted changes in the takeover worktree');
  });

  test('a workspace switch during Resume does not follow the old workspace run', async () => {
    setup(snapshot({ id: 'r1', status: 'PAUSED' }));
    useStore({ controlsBusy: true });
    const resuming = deferred<unknown>();
    api.controlRun = vi.fn(() => resuming.promise) as unknown as BatonApiClient['controlRun'];
    const rerender = await mount();
    const resume = () => find((node) => node.type === 'button' && node.props.children === MESSAGES.en.guided.workbench.resumeRun);
    expect(resume().props.disabled).toBe(true); // The overview already sent a request.
    extra.controlsBusy = false;
    await rerender();
    follow.mockClear();
    expect(resume().props.disabled).toBe(false);
    await act(async () => { (resume().props.onClick as () => void)(); });
    expect(api.controlRun).toHaveBeenCalledWith('r1', 'resume');
    expect(overview().props.controls).toMatchObject({ busy: true }); // The banner sent it this time.
    unmountAll();
    await act(async () => { resuming.resolve({}); });
    expect(follow).not.toHaveBeenCalled();
  });

  test('does not send a stop request if its recovery intent cannot be saved', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    api.stopAndReplan = vi.fn();
    api.saveGuidedSession = vi.fn().mockRejectedValue(new Error('session write failed'));
    await mountAndConfirmStop();
    expect(api.stopAndReplan).not.toHaveBeenCalled();
    expect(find((node) => node.props.role === 'alert' && node.props.children === 'session write failed')).toBeTruthy();
    expect(find((node) => node.type === GuidedFailedBanner).props.busy).toBe(false);
  });

  test('does not stop the previous run when the session changes during intent persistence', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    api.stopAndReplan = vi.fn();
    api.saveGuidedSession = vi.fn(async (patch: GuidedSessionPatch) => {
      stored.active_run_id = 'r2';
      stored = merge(stored, patch as Record<string, unknown>) as unknown as GuidedSession;
      return structuredClone(stored);
    });
    await mountAndConfirmStop();
    expect(api.stopAndReplan).not.toHaveBeenCalled();
    expect(stored.active_run_id).toBe('r2');
    expect(find((node) => node.props.children === 'Go to current run')).toBeTruthy();
  });

  test('STOP_PENDING stays retryable rather than falsely marking the run superseded', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    api.stopAndReplan = vi.fn().mockRejectedValue(new ApiError(409, 'still settling', { code: 'STOP_PENDING' }));
    await mountAndConfirmStop();
    expect(find((node) => node.props.children === 'Retry stop')).toBeTruthy();
    expect(find((node) => node.props.role === 'alert' && node.props.children === 'still settling')).toBeTruthy();
    expect(elements(view).some((node) => node.props.children === 'Go to current run')).toBe(false);
    expect(stored.replan_pending).toEqual({ r1: JSON.stringify({ run_id: 'r1', result: null }) });
    current = snapshot({ id: 'r1', status: 'PAUSED' });
    unmountAll();
    await mount();
    expect(find((node) => node.props.children === 'Retry stop')).toBeTruthy();
    expect(elements(view).some((node) => node.props.children === MESSAGES.en.guided.workbench.resumeRun)).toBe(false);
  });

  test('restores an already returned stop result and waits through a non-superseded snapshot', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    const context: StopAndReplanResult = { ok: true, status: 'SUPERSEDED', run_id: 'r1',
      failed_tasks: [], last_errors: { T1: 'failed' }, current_sha: 'abc', run_summary: 'failed' };
    stored.active_stage = 'blueprint';
    stored.replan_pending = { r1: JSON.stringify({ run_id: 'r1', result: context }) };
    api.getRun = vi.fn(async () => current);
    api.stopAndReplan = vi.fn();
    await mount();
    expect(find((node) => node.type === 'section' && node.props['data-step'] === 'live')).toBeTruthy();
    expect(api.stopAndReplan).not.toHaveBeenCalled();
    expect(stored.replan_pending).toEqual({ r1: JSON.stringify({ run_id: 'r1', result: context }) });
    current = snapshot({ id: 'r1', status: 'SUPERSEDED' });
    await act(async () => { vi.advanceTimersByTime(1500); });
    expect(find((node) => node.type === 'section' && node.props['data-step'] === 'brainstorm')).toBeTruthy();
    expect(stored.replan_pending).toEqual({ r1: null });
    expect(replanContextFromSession(stored)).toEqual(context);
  });

  test('does not overwrite a newer active run when the previous stop finishes', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }), 'blueprint');
    stored.replan_pending = { r1: JSON.stringify({ run_id: 'r1', result: context }) };
    const reading = deferred<LiveRunSnapshot>();
    api.getRun = vi.fn(() => reading.promise);
    await mount();
    stored.active_run_id = 'r2';
    stored.active_stage = 'build';
    await act(async () => { reading.resolve(snapshot({ id: 'r1', status: 'SUPERSEDED' })); });
    expect(stored.active_run_id).toBe('r2');
    expect(stored.active_stage).toBe('build');
    expect(stored.brainstorm.replan_contexts).toBeUndefined();
    expect(find((node) => node.props.children === 'Go to current run')).toBeTruthy();
  });

  test('a concurrent run switch during the session write preserves the newer stop and stays read-only', async () => {
    setup(snapshot({ id: 'r1', status: 'SUPERSEDED' }), 'blueprint');
    stored.replan_pending = { r1: JSON.stringify({ run_id: 'r1', result: context }) };
    api.getRun = vi.fn(async () => snapshot({ id: 'r1', status: 'SUPERSEDED' }));
    api.saveGuidedSession = vi.fn(async (patch: GuidedSessionPatch) => {
      if (patch.brainstorm?.replan_contexts) {
        stored.active_run_id = 'r2';
        stored.active_stage = 'build';
        stored.replan_pending = { ...(stored.replan_pending as Record<string, unknown>),
          r2: JSON.stringify({ run_id: 'r2', result: null }) };
      }
      stored = merge(stored, patch as Record<string, unknown>) as unknown as GuidedSession;
      return structuredClone(stored);
    });
    await mount();
    expect(stored.active_run_id).toBe('r2');
    expect(stored.active_stage).toBe('build');
    expect(stored.replan_pending).toEqual({ r1: null, r2: JSON.stringify({ run_id: 'r2', result: null }) });
    expect(replanContextFromSession(stored)).toBeNull();
    expect(find((node) => node.props.children === 'Go to current run')).toBeTruthy();
  });

  test('keeps strictly two direct grid children (.guided-workbench__rail and __body) when session is present', async () => {
    setup(snapshot({ id: 'r1', status: 'RUNNING' }));
    await mount();
    const grid = find((node) => node.type === 'div' && node.props.className === 'guided-workbench');
    const directChildren = Children.toArray(grid.props.children as ReactNode).filter(
      (child): child is ReactElement<Record<string, unknown>> => isValidElement(child) && typeof child.type === 'string',
    );
    expect(directChildren.map((child) => child.props.className)).toEqual([
      'guided-workbench__rail',
      'guided-workbench__body',
    ]);
    const body = directChildren[1];
    const sessionBar = elements(body).find(
      (node) => typeof node.props.className === 'string' && node.props.className.includes('guided-workbench__session-bar'),
    );
    expect(sessionBar).toBeTruthy();
  });

  test('invokes onResetSession after resetGuidedSession resolves', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    const workspace = { path: '/repo', generation: 7 };
    api.getGuidedSession = vi.fn(async () => ({ ...buildSession(), workspace }));
    api.resetGuidedSession = vi.fn(async () => structuredClone(buildSession()));
    await mount();
    await pressButton(MESSAGES.en.guided.m3.session.reset);
    await pressButton(MESSAGES.en.guided.m3.session.confirmReset);
    expect(api.resetGuidedSession).toHaveBeenCalledExactlyOnceWith(workspace);
    expect(resetSpy).toHaveBeenCalledTimes(1);
  });

  test('guards session writes in effects, selectRelay, and onReady while resetSession is in flight', async () => {
    setup(relaySnapshot());
    const pendingReset = deferred<GuidedSession>();
    api.resetGuidedSession = vi.fn(() => pendingReset.promise);
    const rerender = await mount();
    vi.mocked(api.saveGuidedSession).mockClear();

    await pressButton(MESSAGES.en.guided.m3.session.reset);
    const confirm = find((node) => node.type === 'button' && node.props.children === MESSAGES.en.guided.m3.session.confirmReset);

    let resetDone: Promise<unknown> | undefined;
    await act(async () => { resetDone = (confirm.props.onClick as () => unknown)() as Promise<unknown>; });
    expect(api.resetGuidedSession).toHaveBeenCalledTimes(1);

    // Trigger selectRelay while reset is in flight: must not throw 'Session is not ready to save'.
    await expect(select({ kind: 'node', id: 'live-task-T1' })).resolves.toBeUndefined();

    // Trigger live WAITING_HUMAN and READY_FOR_FINAL_GATE effects while reset is in flight.
    current = relaySnapshot(
      { tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Approve?' },
    );
    await expect(rerender()).resolves.toBeUndefined();

    current = relaySnapshot({}, { id: 'r1', status: 'READY_FOR_FINAL_GATE' });
    await expect(rerender()).resolves.toBeUndefined();

    expect(api.saveGuidedSession).not.toHaveBeenCalled();

    const freshSession = buildSession();
    freshSession.active_stage = 'setup';
    freshSession.active_run_id = null;
    await act(async () => { pendingReset.resolve(freshSession); await resetDone; });
    expect(resetSpy).toHaveBeenCalledTimes(1);
    expect(body().props['data-step']).toBe('setup');
  });

  const readinessCopy = MESSAGES.en.guided.m3.readiness;
  const body = () => find((node) => node.props.className === 'guided-workbench__body');
  const capsule = () => find((node) => node.type === ReadinessCapsule);
  const wizard = () => find((node) => node.type === GuidedSetupStep);
  const sheet = () => find((node) => node.type === Sheet);
  const brainstorm = () => find((node) => node.type === GuidedBrainstormStep);
  const shownStep = () => body().props['data-step'];
  const sharedLaunchResult = () => {
    expect(capsule().props.launchResult).toBeDefined();
    if (shownStep() === 'brainstorm') expect(brainstorm().props.launchResult).toBe(capsule().props.launchResult);
    return capsule().props.launchResult;
  };

  /** The wizard reports what it read; `recheck` stands in for reading the folder and scanning again. */
  async function report(input: SetupReadinessInput, recheck = vi.fn(async (): Promise<SetupReadinessInput | null> => input)) {
    await act(async () => {
      (wizard().props.onReadiness as (value: SetupReadinessReport) => void)({ input, checking: false, recheck });
    });
    return recheck;
  }

  function atStage(stage: GuidedSession['active_stage']) {
    setup(snapshot(null), stage);
    stored.active_run_id = null;
  }

  async function openStage(stage: GuidedSession['active_stage'], input?: SetupReadinessInput) {
    atStage(stage);
    await mount();
    if (input) await report(input);
  }

  test('the rail marks the stage of the restored run among its three numbered steps', async () => {
    setup(snapshot({ id: 'r1', status: 'RUNNING' }));
    await mount();
    const rail = find((node) => node.type === 'ol');
    const steps = elements(rail.props.children as ReactNode).filter((node) => node.type === 'li');
    // Children.toArray prefixes each key with ".$".
    expect(steps.map((step) => String(step.key).replace(/^\.\$/, ''))).toEqual(['brainstorm', 'live', 'signoff']);
    expect(steps.map((step) => step.props['aria-current'])).toEqual([undefined, 'step', undefined]);
  });

  test('a new session that is ready goes straight to Blueprint through the saved stage, without showing the wizard', async () => {
    await openStage('setup');
    expect(body().props['data-step']).toBe('setup');
    expect(sheet().props.open).toBe(false);
    expect(wizard()).toBeTruthy();
    expect(wizard().props.autoContinue).toBe(false);
    expect(find((node) => node.props.role === 'status' && node.props.children === readinessCopy.checkingHint)).toBeTruthy();
    await report(readinessInput());
    expect(wizard().props.autoContinue).toBe(true);
    expect(sheet().props.open).toBe(false);
    // autoContinue runs the wizard's own Continue, which hands its team to onReady.
    await act(async () => { (wizard().props.onReady as (team: RecommendedLineup) => void)(readyTeam); });
    expect(stored.active_stage).toBe('blueprint');
    expect(body().props['data-step']).toBe('brainstorm');
    expect(wizard().props.autoContinue).toBe(false);
    expect(sheet().props.open).toBe(false);
    expect(wizard()).toBeTruthy();
  });

  test.each(['saving the stage', 'restoring a draft'])('a session conflict while %s stops the wizard until the session is reloaded', async (writing) => {
    atStage('setup');
    const workspace = { path: '/repo', generation: 7 };
    api.getGuidedSession = vi.fn(async () => ({ ...structuredClone(stored), revision: 3, workspace }));
    vi.mocked(api.saveGuidedSession).mockRejectedValueOnce(new ApiError(409, 'Session updated elsewhere', { code: 'SESSION_CONFLICT' }));
    extra.draftRecovery = new Map([['/repo', { guided_input: 'Unsent notes' }]]);
    await mount();
    await report(readinessInput());
    const { sessionConflict } = MESSAGES.en.guided.m3.launch;
    const shows = (text: string) => elements(view).some((node) => node.props.children === text);
    const ready = () => act(async () => { (wizard().props.onReady as (team: RecommendedLineup) => void)(readyTeam); });
    await act(async () => { (capsule().props.onToggle as () => void)(); });
    if (writing === 'saving the stage') await ready();
    else await pressButton(MESSAGES.en.guided.m3.session.restoreDraft);
    // Continuing again neither writes nor moves on, and nothing claims a check is still running.
    await ready();
    expect(api.saveGuidedSession).toHaveBeenCalledExactlyOnceWith(expect.anything(), workspace, 3);
    expect([shownStep(), sheet().props.open, wizard().props.autoContinue]).toEqual(['setup', false, false]);
    expect([shows(sessionConflict), shows(readinessCopy.checkingHint), shows(readinessCopy.openSetup)]).toEqual([true, false, false]);

    await pressButton(MESSAGES.en.guided.m3.brainstorm.reload);
    expect(api.getGuidedSession).toHaveBeenCalledTimes(2);
    expect([shows(sessionConflict), shows(readinessCopy.checkingHint)]).toEqual([false, true]);
    expect(shows(MESSAGES.en.guided.m3.session.unsavedDraft)).toBe(true);
    await report(readinessInput());
    expect(wizard().props.autoContinue).toBe(true);
    await ready();
    expect([stored.active_stage, shownStep()]).toEqual(['blueprint', 'brainstorm']);
  });

  test('shows launch warnings on the live build after a successful launch', async () => {
    atStage('blueprint');
    extra.onSelectRun = vi.fn();
    const rerender = await mount();
    await act(async () => {
      (brainstorm().props.onLaunched as (id: string, warnings?: readonly RoleFallbackWarning[]) => void)('r1', [warning]);
    });
    expect(body().props['data-step']).toBe('live');
    const notice = find((node) => node.type === LaunchWarningsNotice);
    expect(notice.props.warnings).toEqual([warning]);
    const html = renderToStaticMarkup(createElement(LaunchWarningsNotice,
      notice.props as Parameters<typeof LaunchWarningsNotice>[0]));
    expect(html).toContain('role="status"');
    expect(html).toContain(MESSAGES.en.guided.m3.launch.fallbackTitle);
    expect(html).toContain('L1 Tactical Planner is using fallback OpenAI Codex because Claude Code is not ready.');

    await land('#/run/older/build', rerender);
    expect(elements(view).some((node) => node.type === LaunchWarningsNotice)).toBe(false);
  });

  test('a session left on setup with something missing opens the wizard and names the reason on the capsule', async () => {
    await openStage('setup', readinessInput({ ready: false }));
    expect(sheet().props.open).toBe(true);
    expect(wizard().props.autoContinue).toBe(false);
    expect(capsule().props.readiness).toEqual({ state: 'blocked', reasons: [{ code: 'no_team' }] });
    expect(sharedLaunchResult()).toMatchObject({ state: 'blocked', pendingCount: 1 });
    expect(body().props['data-step']).toBe('setup');
    expect(stored.active_stage).toBe('setup');
  });

  test('turning red during Build never moves the stage back; the wizard opens only when asked', async () => {
    setup(snapshot({ id: 'r1', status: 'RUNNING' }));
    await mount();
    await report(readinessInput({ workspace: { has_commits: false } }));
    expect(capsule().props.readiness).toEqual({ state: 'blocked', reasons: [{ code: 'no_commits' }] });
    expect(body().props['data-step']).toBe('live');
    expect(sheet().props.open).toBe(false);
    expect(wizard()).toBeTruthy();
    await act(async () => { (capsule().props.onToggle as () => void)(); });
    expect(sheet().props.open).toBe(true);
    expect(body().props['data-step']).toBe('live');
    // Continue inside the wizard during a run only closes it.
    await act(async () => { (wizard().props.onReady as (team: RecommendedLineup) => void)(readyTeam); vi.advanceTimersByTime(500); });
    expect(sheet().props.open).toBe(false);
    expect(wizard()).toBeTruthy();
    expect(body().props['data-step']).toBe('live');
    expect(stored.active_stage).toBe('build');
    expect(api.saveGuidedSession).not.toHaveBeenCalled();
  });

  test('Blueprint with something missing opens the wizard on entry and blocks the launch with a linked reason', async () => {
    await openStage('blueprint');
    expect(body().props['data-step']).toBe('brainstorm');
    expect(brainstorm().props.launchBlock).toBeNull();
    expect(sheet().props.open).toBe(false);
    expect(wizard()).toBeTruthy();
    await report(readinessInput({ workspace: { is_git_repo: false, branch: null, has_commits: false } }));
    expect(sheet().props.open).toBe(true);
    expect(brainstorm().props.launchBlock).toBe(readinessCopy.noGit);
    expect(sharedLaunchResult()).toMatchObject({ state: 'blocked', pendingCount: 1 });
    expect(body().props['data-step']).toBe('brainstorm');
    await pressButton(readinessCopy.hide);
    expect(sheet().props.open).toBe(false);
    expect(wizard()).toBeTruthy();
    await act(async () => { (brainstorm().props.onOpenSetup as () => void)(); });
    expect(sheet().props.open).toBe(true);
    await report(readinessInput());
    expect(brainstorm().props.launchBlock).toBeNull();
    expect(stored.active_stage).toBe('blueprint');
  });

  test('checks again on a manual refresh and right before a launch; only a blocked or failed check stops it', async () => {
    await openStage('blueprint');
    // Like the real wizard, a successful recheck applies the fresh scan and reports it before resolving.
    const recheck = vi.fn(async (): Promise<SetupReadinessInput | null> => null);
    const scanned = (input: SetupReadinessInput) => async () => {
      (wizard().props.onReadiness as (value: SetupReadinessReport) => void)({ input, checking: false, recheck });
      return input;
    };
    recheck.mockImplementation(scanned(readinessInput()));
    await report(readinessInput(), recheck);
    expect(sharedLaunchResult()).toMatchObject({ state: 'ready', pendingCount: 0 });
    recheck.mockImplementationOnce(scanned(readinessInput({ ready: false })));
    const team: WorkflowLineup = { roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {} };
    const check = () => brainstorm().props.checkReadiness as (lineup: WorkflowLineup) => Promise<boolean>;
    let allowed: boolean | undefined;
    await act(async () => { allowed = await check()(team); });
    expect(recheck).toHaveBeenCalledOnce();
    expect(allowed).toBe(false);
    expect(capsule().props.readiness).toEqual({ state: 'blocked', reasons: [{ code: 'no_team' }] });
    expect(sharedLaunchResult()).toMatchObject({ state: 'blocked', pendingCount: 1 });
    recheck.mockImplementationOnce(scanned(readinessInput()));
    await act(async () => { allowed = await check()(team); });
    expect(capsule().props.readiness).toEqual({ state: 'ready', reasons: [] });
    expect(allowed).toBe(true);
    expect(sharedLaunchResult()).toMatchObject({ state: 'ready', pendingCount: 0 });
    // A tool the launched team uses is not ready: partly ready does not stop it; the server checks the team.
    recheck.mockImplementationOnce(scanned(readinessInput()));
    await act(async () => { allowed = await check()({ ...team, roles: { brainstorm_and_final_gate: 'claude_sub' } }); });
    expect(allowed).toBe(true);
    recheck.mockResolvedValueOnce(null);
    await act(async () => { allowed = await check()(team); });
    expect(allowed).toBe(false);
    expect(capsule().props.failed).toBe(true);
    expect(brainstorm().props.launchBlock).toBe(readinessCopy.checkFailed);
    expect(sharedLaunchResult()).toMatchObject({ state: 'blocked', pendingCount: 1 });
    await act(async () => { (capsule().props.onRefresh as () => void)(); });
    expect(recheck).toHaveBeenCalledTimes(5);
    expect(capsule().props.failed).toBe(false);
    expect(sharedLaunchResult()).toMatchObject({ state: 'ready', pendingCount: 0 });
  });

  test('a changed team is checked against the tools the last scan found', async () => {
    await openStage('blueprint', readinessInput());
    expect(capsule().props.readiness).toEqual({ state: 'ready', reasons: [] });
    expect(sharedLaunchResult()).toMatchObject({ state: 'ready', pendingCount: 0 });
    const owner = brainstorm().props.guidedSession as GuidedSessionState;
    await act(async () => { owner.save({ workflow: { lineup: { roles: { brainstorm_and_final_gate: 'claude_sub' } } } }); });
    expect(capsule().props.readiness).toEqual({ state: 'partial', reasons: [{ code: 'tools_unavailable', providers: ['claude_sub'] }] });
    expect(sharedLaunchResult()).toMatchObject({ state: 'partial', pendingCount: 1 });
    expect(brainstorm().props.launchBlock).toBeNull();
  });

  test('the task drawer and the Sign-Off total get what tells a real zero from a cost nobody reported', async () => {
    setup(snapshot({ id: 'r1', status: 'RUNNING' }, {
      tasks: [{ id: 'T1', status: 'PASSED' }, { id: 'T2', status: 'PASSED' }],
      events: [{ kind: 'role_completed', task_id: 'T1', payload_json: JSON.stringify({ cost_usd: 0 }) }],
    }));
    stored.open_drawer = { run_id: 'r1', task_id: 'T1' };
    const rerender = await mount();
    expect(find((node) => node.type === NodeDetailDrawer).props.costReported).toBe(true);
    const canvas = find(isLiveCanvas);
    await act(async () => { (canvas.props.onSelect as (selection: RelaySelection) => void)({ kind: 'node', id: 'live-task-T2' }); });
    expect(find((node) => node.type === NodeDetailDrawer).props.costReported).toBe(false);

    const billing = { total_prompt_tokens: 0, total_completion_tokens: 0, total_cached_tokens: 0, total_tokens: 0,
      total_cost_usd: 0, has_exact_billing: true, total_calls: 3, reported_calls: 1 };
    current = snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }, { telemetry: { elapsed_sec: 1, stages: [], models: [], billing } });
    await rerender();
    const panel = find(isSignOffPanel);
    expect(panel.props.summary).toMatchObject({ totalCostUsd: 0, usage: billing });
  });

  // Over a stage the button applies the team and closes the wizard (during a run it only closes it),
  // so only the setup screen may promise "Continue to Blueprint".
  test.each([
    ['setup', undefined],
    ['blueprint', 'Done'],
    ['a run', 'Done'],
  ] as const)('the wizard button on %s has the label %s (none means "Continue to Blueprint")', async (where, label) => {
    if (where === 'a run') setup(snapshot({ id: 'r1', status: 'RUNNING' }));
    else atStage(where);
    await mount();
    await report(readinessInput({ ready: where !== 'setup' }));
    expect(wizard().props.continueLabel).toBe(label);
    expect([readinessCopy.done, MESSAGES.zh.guided.m3.readiness.done]).toEqual(['Done', '完成']);
  });

  test('the capsule sits in the row of "Start a new session" and names the folder; Blueprint has no workspace bar', async () => {
    await openStage('blueprint', readinessInput());
    const bar = find((node) => typeof node.props.className === 'string' && node.props.className.includes('guided-workbench__session-bar'));
    const inBar = elements(bar.props.children as ReactNode);
    expect(inBar.some((node) => node.type === ReadinessCapsule)).toBe(true);
    expect(inBar.some((node) => node.type === 'button' && node.props.children === MESSAGES.en.guided.m3.session.reset)).toBe(true);
    expect(capsule().props.workspacePath).toBe('/repo');
    expect(elements(view).some((node) => node.props.className === 'guided-workbench__team-bar')).toBe(false);
  });

  function relaySnapshot(extra: Partial<LiveRunSnapshot> = {}, run: Record<string, unknown> = { id: 'r1', status: 'RUNNING' }) {
    return snapshot(run, {
      milestones: [{ id: 'M1', title: 'Core', status: 'RUNNING' }],
      tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'PASSED' },
        { id: 'T2', milestone_id: 'M1', title: 'Check', status: 'RUNNING' }],
      events: [{ id: 5, kind: 'task_passed', task_id: 'T1' }], ...extra,
    });
  }
  function relayHandoff(id: string, recorded: boolean): RunHandoff {
    return { id, from: { kind: 'planner', id: null }, to: { kind: 'task', id: 'T1' }, recorded, event_ids: [], at: null,
      invocations: [], changed_files: null, receipts: [], review: null, takeover: { status: null, holder: null }, blocked_reason: null };
  }
  const drawer = () => find((node) => node.type === ContextDrawer);
  const relay = () => find(isLiveCanvas);
  async function select(selection: RelaySelection | null, owner?: string) {
    await act(async () => { (relay().props.onSelect as (value: RelaySelection | null) => void)(selection); });
    if (owner) expect(drawer().props.owner).toBe(owner);
  }
  async function mountSelected(...selection: Parameters<typeof select>) {
    const rerender = await mount();
    await select(...selection);
    return rerender;
  }

  test('selecting a node or an edge only changes the drawer and never leaves the live view', async () => {
    setup(relaySnapshot());
    const handoffs = [relayHandoff('planner>task:T1', true), relayHandoff('task:T1>milestone:M1', false)];
    api.getRunHandoffs = vi.fn(async () => ({ run_id: 'r1', handoffs }));
    await mount();
    expect(drawer().props.owner).toBe('overview');
    expect(find((node) => node.type === RunOverviewPanel).props.primaryAction).toBe(true);
    expect(relay().props.handoffs).toEqual(handoffs);
    const graph = relay().props.view;
    const followed = follow.mock.calls.length;
    const saved = vi.mocked(api.saveGuidedSession).mock.calls.length;

    await select({ kind: 'node', id: 'live-ms-M1' }, 'node');
    expect(find((node) => node.type === RelayNodePanel).props.node).toMatchObject({ id: 'live-ms-M1' });
    await select({ kind: 'edge', id: 'live-edge-live-planner-to-live-task-T1' }, 'handoff');
    expect(find((node) => node.type === HandoffCard).props).toMatchObject({
      handoff: handoffs[0], fromLabel: '01_PLAN · Tactical Plan', toLabel: 'T1 · Write',
    });
    await select({ kind: 'edge', id: 'live-edge-live-task-T2-to-live-ms-M1' });
    expect(find((node) => node.type === HandoffCard).props.handoff).toBeNull();
    await select({ kind: 'node', id: 'live-task-T1' }, 'task');
    expect(find((node) => node.type === NodeDetailDrawer).props).toMatchObject({ taskId: 'T1' });
    await select(null);
    expect(drawer().props.owner).toBe('overview');
    expect(find((node) => node.type === NodeDetailDrawer).props.taskId).toBeNull();
    await act(async () => { vi.advanceTimersByTime(400); });

    expect(relay().props.view).toBe(graph);
    expect(body().props['data-step']).toBe('live');
    expect(follow).toHaveBeenCalledTimes(followed);
    const patches = vi.mocked(api.saveGuidedSession).mock.calls.slice(saved).map(([patch]) => patch);
    expect(patches.length).toBeGreaterThan(0);
    expect(patches.every((patch) => Object.keys(patch).join() === 'open_drawer')).toBe(true);
    expect(stored.open_drawer).toBeNull();
  });

  test('the drawer returns to the overview when the selected object leaves the snapshot', async () => {
    setup(relaySnapshot());
    const rerender = await mount();
    for (const id of ['live-task-T2', 'live-ms-M1']) {
      current = relaySnapshot();
      await rerender();
      await select({ kind: 'node', id });
      expect(drawer().props.owner).not.toBe('overview');
      current = relaySnapshot({ milestones: [], tasks: [] });
      await rerender();
      expect(drawer().props.owner).toBe('overview');
      expect(find((node) => node.type === RunOverviewPanel)).toBeTruthy();
    }
  });

  test('a pending decision owns the drawer and names its task; once answered the selection is back', async () => {
    setup(relaySnapshot({ tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Keep it?' }));
    await mount();
    expect(drawer().props.owner).toBe('decision');
    await select({ kind: 'edge', id: 'live-edge-live-planner-to-live-task-T1' }, 'decision');
    const gate = find((node) => node.type === GuidedDecisionDrawer);
    expect(gate.props).toMatchObject({ open: true, taskId: 'T1', primary: true,
      title: 'Task T1 needs a decision from you', submitLabel: 'Reply to task T1' });
    expect(elements(view).some((node) => node.type === HandoffCard)).toBe(false);
    await act(async () => { (gate.props.onResolved as () => void)(); });
    expect(drawer().props.owner).toBe('handoff');
    expect(elements(view).some((node) => node.type === GuidedDecisionDrawer)).toBe(false);
  });

  /** Run r1 waiting for `decision`; a decision that names task T1 leaves that task waiting too. */
  const waitingOn = (decision: OpenDecision, human_prompt: string): RunSnapshot => ({
    ...relaySnapshot(decision.task_id ? { tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'WAITING_HUMAN' }] } : {},
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt }),
    open_decisions: [decision],
  });

  test('an auth-expired decision shows its sign-in notice in the build banner', async () => {
    const auth: OpenDecision = {
      decision_id: 'auth-task', decision_kind: 'general', milestone_id: 'M1', task_id: 'T1', candidate_sha: null,
      reason: 'auth_expired', provider: 'claude_sub', login_cmd: 'claude auth login', api_key_env: null,
    };
    setup(waitingOn(auth, 'Sign in again'));
    await mount();

    const banner = find((node) => node.props['data-auth-expired'] === 'true');
    expect(banner.props.role).toBe('status');
    expect(renderToStaticMarkup(createElement('div', null, banner)))
      .toContain('Claude Code login has expired: run <code>claude auth login</code> in a terminal, then continue');
  });

  test('a custom CLI auth-expired decision without a command still shows a localized banner', async () => {
    const auth: OpenDecision = {
      decision_id: 'auth-custom', decision_kind: 'general', milestone_id: 'M1', task_id: 'T1', candidate_sha: null,
      reason: 'auth_expired', provider: 'my_custom_cli', login_cmd: null, api_key_env: null,
    };
    setup(waitingOn(auth, 'Sign in again'));
    await mount();

    const banner = find((node) => node.props['data-auth-expired'] === 'true');
    expect(renderToStaticMarkup(createElement('div', null, banner)))
      .toContain('my_custom_cli login has expired: sign in again, then continue');
  });

  test.each([
    ['en', 'The gate command npm test could not start (FileNotFoundError: missing shell). Fix the cause, then continue.'],
    ['zh', '门禁命令 npm test 启动失败（FileNotFoundError: missing shell），请排除故障，再选「批准」。'],
  ] as const)('a gate environment error decision names its command and reason in the banner (%s)', async (locale, notice) => {
    const environment: OpenDecision = {
      decision_id: 'env-task', decision_kind: 'general', milestone_id: 'M1', task_id: 'T1', candidate_sha: null,
      reason: 'gate_environment_error', command: 'npm test', environment_error: 'FileNotFoundError: missing shell',
    };
    setup(waitingOn(environment, 'The gate could not start'));
    extra = { locale };
    await mount();

    const banner = find((node) => node.props['data-gate-environment-error'] === 'true');
    expect(banner.props.role).toBe('status');
    const html = renderToStaticMarkup(createElement('div', null, banner));
    expect(html).toContain(notice);
    expect(html).toContain('npm test');
    expect(html).toContain('FileNotFoundError: missing shell');
    expect(html).not.toContain('data-auth-expired');
  });

  test('a run-level auth-expired decision repeats the localized sign-in copy inside its card', async () => {
    const auth: OpenDecision = {
      decision_id: 'auth-run', decision_kind: 'general', milestone_id: null, task_id: null, candidate_sha: null,
      reason: 'auth_expired', provider: 'codex_sub', login_cmd: 'codex login', api_key_env: null,
    };
    setup(waitingOn(auth, 'Sign in again'));
    extra = { locale: 'zh' };
    await mount();

    const panel = find((node) => node.type === RunDecisionPanel);
    expect(panel.props.question).toBe('OpenAI Codex 登录已失效：请在终端运行 `codex login`，再选「批准」');
    const html = renderToStaticMarkup(createElement(RunDecisionPanel, panel.props as unknown as Parameters<typeof RunDecisionPanel>[0]));
    expect(html).toContain('登录已失效');
    expect(html).toContain('codex login');
  });

  test('a milestone without an eligible reviewer offers the choices the server lists', async () => {
    const blocked: OpenDecision = {
      decision_id: 'blocked', decision_kind: 'general', milestone_id: 'M1', task_id: null, candidate_sha: 'sha',
      reason: 'review_separation_unsatisfiable', options: ['reassign_reviewer', 'waive_once', 'redo', 'abort'],
      blocked_reviewers: ['claude-opus-5-6'],
    };
    setup(waitingOn(blocked, '当前没有符合职责分离要求的模型。'));
    api.resolveRun = vi.fn<BatonApiClient['resolveRun']>().mockResolvedValue({ run_id: 'r1', decision: 'waive_once', daemon_pid: 1 });
    await mount();
    expect(elements(view).some((node) => node.type === RunDecisionPanel)).toBe(false);
    const form = find((node) => node.type === GuidedDecisionDrawer).props as unknown as GuidedDecisionDrawerProps;
    expect(form.options.map(({ id }) => id)).toEqual(blocked.options);
    expect(form).toMatchObject({ runId: 'r1', taskId: '', decisionId: 'blocked', primary: true });
    await form.resolver!({ runId: 'r1', taskId: '', choice: 'waive_once', note: '', decisionId: 'blocked',
      expectedPolicyVersion: 0, idempotencyKey: 'k', autoApproveSameKind: false });
    expect(api.resolveRun).toHaveBeenCalledWith('r1', expect.objectContaining({ decision: 'waive_once', decision_id: 'blocked' }));
  });

  test('a paused run shows the question that keeps it from resuming, and answers it', async () => {
    const again: OpenDecision = { decision_id: 'again', decision_kind: 'general', milestone_id: 'M1', task_id: null,
      candidate_sha: 'sha', prompt: 'Review the same candidate again?' };
    setup({ ...relaySnapshot({}, { id: 'r1', status: 'PAUSED' }), open_decisions: [again] } as RunSnapshot);
    api.resolveRun = vi.fn<BatonApiClient['resolveRun']>().mockResolvedValue({ run_id: 'r1', decision: 'approve', daemon_pid: null });
    api.controlRun = vi.fn().mockRejectedValue(new ApiError(409, 'Run r1 has open human decisions', { code: 'RUN_BUSY' }));
    await mount();
    const resume = () => find((node) => node.props.children === MESSAGES.en.guided.workbench.resumeRun);
    const banner = (text: string) => elements(view).some((node) => node.type === 'span' && node.props.children === text);
    expect(banner(MESSAGES.en.guided.errors.openDecision)).toBe(true);
    await act(async () => { (resume().props.onClick as () => void)(); });
    expect(find((node) => node.props.role === 'alert').props.children).toBe(MESSAGES.en.guided.errors.openDecision);
    const panel = find((node) => node.type === RunDecisionPanel);
    expect(panel.props).toMatchObject({ question: again.prompt, milestoneId: 'M1', decisionId: 'again', primary: true });
    const options = { decision_id: 'again', expected_policy_version: 0, idempotency_key: 'k' };
    await act(async () => { await (panel.props.onDecide as RunDecisionPanelProps['onDecide'])('r1', 'approve', '', options); });
    expect(api.resolveRun).toHaveBeenCalledWith('r1', { decision: 'approve', note: '', ...options });
    expect(elements(view).some((node) => node.type === RunDecisionPanel || node.props.role === 'alert')).toBe(false);
    expect(banner(MESSAGES.en.guided.workbench.pausedBanner)).toBe(true);
    expect(resume().props.disabled).toBe(false);
  });

  test('a blocked task offers what the server still takes, not what its opening event listed', async () => {
    const blocked: OpenDecision = {
      decision_id: 'blocked', decision_kind: 'general', milestone_id: 'M1', task_id: 'T1', candidate_sha: 'sha',
      reason: 'review_separation_unsatisfiable', options: ['redo', 'abort'], blocked_reviewers: [],
    };
    setup({
      ...relaySnapshot({
        tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'WAITING_HUMAN' }],
        events: [{ id: 9, kind: 'waiting_human_decision', task_id: 'T1', message: 'Blocked', payload_json: JSON.stringify({
          decision_id: 'blocked', options: ['reassign_reviewer', 'redo', 'abort'] }) }],
      }, { id: 'r1', status: 'WAITING_HUMAN' }),
      open_decisions: [blocked],
    } as RunSnapshot);
    await mount();
    const form = find((node) => node.type === GuidedDecisionDrawer).props as unknown as GuidedDecisionDrawerProps;
    expect(form.options.map(({ id }) => id)).toEqual(['redo', 'abort']);
  });

  test('a run-level approve refused as still not signed in uses the localized refusal', async () => {
    const auth: OpenDecision = {
      decision_id: 'auth-run', decision_kind: 'general', milestone_id: 'M1', task_id: null, candidate_sha: null,
      reason: 'auth_expired', provider: 'codex_sub', login_cmd: 'codex login', api_key_env: null,
    };
    setup(waitingOn(auth, 'Sign in again'));
    api.resolveRun = vi.fn<BatonApiClient['resolveRun']>().mockRejectedValue(new ApiError(409, 'Still not ready', {
      code: 'PROVIDER_STILL_NOT_READY', provider: 'codex_sub', reason: 'not_authenticated',
      login_cmd: 'codex login', api_key_env: null,
    }));
    await mount();

    const decide = find((node) => node.type === RunDecisionPanel).props.onDecide as (
      id: string, action: 'approve', note: string, options: Record<string, unknown>,
    ) => Promise<boolean>;
    await expect(decide('r1', 'approve', '', {
      decision_id: 'auth-run', expected_policy_version: 0, idempotency_key: 'auth-key',
    })).rejects.toThrow(MESSAGES.en.guided.decision.authExpired.stillNotReady);
  });

  test('task and milestone landings keep the pending decision and reveal the selection after resolution', async () => {
    setup(relaySnapshot({ tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Keep it?' }));
    const rerender = await mount();
    await land('#/run/r1/build?task=T1', rerender);
    expect(drawer().props.owner).toBe('decision');
    expect(drawer().props.pendingSelectionNotice).toBe(true);
    await land('#/run/r1/build?milestone=M1', rerender);
    expect(drawer().props.owner).toBe('decision');
    expect(drawer().props.pendingSelectionNotice).toBe(true);
    const pending = find((node) => node.type === GuidedDecisionDrawer);
    await act(async () => { (pending.props.onResolved as () => void)(); });
    expect(drawer().props.owner).toBe('node');
    expect(find((node) => node.type === RelayNodePanel).props.node).toMatchObject({ id: 'live-ms-M1' });
    expect(drawer().props.pendingSelectionNotice).toBe(false);
  });

  test('pins B and hides all decision actions when only A remains', async () => {
    const a: OpenDecision = { decision_id: 'A', decision_kind: 'task_scope_amendment', milestone_id: 'M1',
      task_id: 'T1', candidate_sha: 'task-sha' };
    const b: OpenDecision = { ...a, decision_id: 'B', task_id: null, decision_kind: 'milestone_amendment' };
    const run = relaySnapshot({ tasks: [{ id: 'T1', milestone_id: 'M1', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN' });
    const initial: RunSnapshot = { ...run, open_decisions: [a, b] };
    setup(initial);
    extra.runWorkspace = { path: '/repo', generation: 1, workspace_key: 'abc' };
    const notify = vi.fn();
    setLandingNotifier(notify);
    const rerender = await mount();
    const hash = '#/run/r1/build?ws=abc&decision=B';
    await land(hash, rerender);
    expect(find(node => node.type === RunDecisionPanel).props).toMatchObject({ decisionId: 'B', openDecisions: [b] });
    const remaining: RunSnapshot = { ...run, open_decisions: [a] };
    current = remaining;
    await land(hash, rerender);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ reason: 'handled' }));
    expect(elements(view).some(node => node.type === GuidedDecisionDrawer || node.type === RunDecisionPanel)).toBe(false);
  });

  test('a saved policy selects the newly exempt decision, then the fresh snapshot supplies the guarded task submission', async () => {
    const task: OpenDecision = { decision_id: 'task-1', decision_kind: 'task_scope_amendment', milestone_id: 'M1',
      task_id: 'T1', candidate_sha: 'task-sha' };
    const milestone: OpenDecision = { ...task, decision_id: 'milestone-1', task_id: null, decision_kind: 'milestone_amendment' };
    const initial: RunSnapshot = {
      ...relaySnapshot({ tasks: [{ id: 'T1', milestone_id: 'M1', status: 'WAITING_HUMAN' }] }, { id: 'r1', status: 'WAITING_HUMAN' }),
      approval_policy: { version: 1, preset: 'step_by_step',
        gates: ['task_scope_amendment', 'milestone_amendment', 'milestone_signoff', 'final_merge'] },
      open_decisions: [task, milestone],
    };
    setup(initial);
    api.resolveRun = vi.fn<BatonApiClient['resolveRun']>().mockResolvedValue({ run_id: 'r1', decision: 'approve', daemon_pid: null });
    const rerender = await mount();
    const draft = () => find((node) => node.type === GuidedDecisionDrawer).props as unknown as GuidedDecisionDrawerProps;
    expect(draft()).toMatchObject({ decisionId: task.decision_id, approvalPolicy: initial.approval_policy, openDecisions: [task, milestone] });
    const policyCallback = find((node) => node.type === TaskDecisionPolicyEditor).props.onPolicyUpdated as
      (runId: string, result: UpdateRunApprovalPolicyResult) => void;
    const saved: UpdateRunApprovalPolicyResult = { version: 2, preset: 'custom',
      gates: ['task_scope_amendment', 'milestone_signoff', 'final_merge'], open_decisions: [task, milestone],
      newly_exempt_decision_ids: [milestone.decision_id] };
    await act(async () => { policyCallback('r1', saved); });
    expect(find((node) => node.type === RunDecisionPanel).props).toMatchObject({
      decisionId: milestone.decision_id, approvalPolicy: saved, newlyExemptDecisionIds: [milestone.decision_id],
    });
    expect(follow).toHaveBeenLastCalledWith('r1');

    const fresh: RunSnapshot = { ...initial, approval_policy: saved, open_decisions: [task] };
    current = fresh;
    await rerender();
    expect(draft().newlyExemptDecisionIds).toEqual([]);
    await draft().resolver!({ runId: 'r1', taskId: 'T1', choice: 'approve', note: 'Proceed',
      decisionId: task.decision_id, expectedPolicyVersion: 2, idempotencyKey: 'approve-1', autoApproveSameKind: true });
    expect(api.resolveRun).toHaveBeenCalledWith('r1', { decision: 'approve', note: 'Proceed', decision_id: task.decision_id,
      expected_policy_version: 2, idempotency_key: 'approve-1', auto_approve_same_kind: true });
    expect(api.resolveRunTask).not.toHaveBeenCalled();
  });

  test('handoffs are read again when the run moves on, and a failed read keeps the last records with a retry', async () => {
    setup(relaySnapshot());
    const first = [relayHandoff('planner>task:T1', true)];
    const read = vi.fn<(runId: string) => Promise<RunHandoffsResponse>>().mockResolvedValueOnce({ run_id: 'r1', handoffs: first });
    api.getRunHandoffs = read;
    const rerender = await mount();
    expect(read).toHaveBeenCalledOnce();
    expect(read).toHaveBeenCalledWith('r1');
    current = { ...current };
    await rerender();
    expect(read).toHaveBeenCalledOnce();

    read.mockRejectedValueOnce(new Error('offline'));
    current = relaySnapshot({ events: [{ id: 6, kind: 'task_started', task_id: 'T2' }] });
    await rerender();
    expect(read).toHaveBeenCalledTimes(2);
    expect(relay().props.handoffs).toEqual(first);
    const retryButton = () => elements(view).find((node) => node.type === 'button' && node.props.children === MESSAGES.en.guided.relay.retry);
    expect(find((node) => node.props.children === MESSAGES.en.guided.relay.handoffsFailed)).toBeTruthy();
    const late = deferred<RunHandoffsResponse>();
    read.mockReturnValueOnce(late.promise);
    await act(async () => { (retryButton()!.props.onClick as () => void)(); });
    expect(read).toHaveBeenCalledTimes(3);

    const second = [relayHandoff('planner>task:T1', true), relayHandoff('task:T1>milestone:M1', true)];
    read.mockResolvedValueOnce({ run_id: 'r1', handoffs: second });
    current = relaySnapshot({ events: [{ id: 6, kind: 'task_started', task_id: 'T2' }] }, { id: 'r1', status: 'PAUSED' });
    await rerender();
    expect(read).toHaveBeenCalledTimes(4);
    expect(relay().props.handoffs).toEqual(second);
    expect(retryButton()).toBeUndefined();
    await act(async () => { late.resolve({ run_id: 'r1', handoffs: [] }); });
    expect(relay().props.handoffs).toEqual(second);
  });

  function nodeModelsOf(overrides: Partial<NodeModelsResponse> = {}): NodeModelsResponse {
    return {
      run_id: 'r1', editable: true, tasks: [
        { id: 'T1', title: 'Write', milestone_id: 'M1', status: 'PASSED', editable: false,
          execute_model: 'codex_sub:gpt-6.2-sol@high', review_model: null },
        { id: 'T2', title: 'Check', milestone_id: 'M1', status: 'PENDING', editable: true, execute_model: null, review_model: null },
      ],
      milestones: [{ id: 'M1', title: 'Core', status: 'RUNNING', editable: true, review_model: null, fix_model: null }],
      options: { execute: [], review: [] }, ...overrides,
    };
  }
  const plannedSnapshot = (t2 = 'PENDING', run: Record<string, unknown> = { id: 'r1', status: 'RUNNING' }) => relaySnapshot({
    tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'PASSED' }, { id: 'T2', milestone_id: 'M1', title: 'Check', status: t2 }],
  }, run);
  const modelEditor = () => elements(view).find((node) => node.type === NodeModelEditor) as
    ReactElement<NodeModelEditorProps> | undefined;

  test('节点预检绑定当前运行的工作区并把结果传回编辑器', async () => {
    setup(plannedSnapshot());
    mode = 'local';
    const workspace = { path: '/repo', generation: 7 };
    extra.runWorkspace = workspace;
    api.getNodeModels = vi.fn(async () => nodeModelsOf());
    const preview = { policy: 'strict' as const, active: true, conflicts: [], alternatives: {}, disabled_reasons: {} };
    api.previewNodeModels = vi.fn(async () => preview);
    await mountSelected({ kind: 'node', id: 'live-task-T2' });
    const changes = modelEditor()!.props.current;
    await act(async () => { await modelEditor()!.props.onRequestPreview!(changes); });
    expect(api.previewNodeModels).toHaveBeenCalledWith('r1', changes, workspace);
    expect(modelEditor()!.props.reviewSeparationPreview).toEqual(preview);
  });

  test('the task drawer and the milestone panel carry the model editor; marked nodes are the ones chosen by hand', async () => {
    setup(plannedSnapshot());
    const read = vi.fn(async (_runId: string) => nodeModelsOf());
    api.getNodeModels = read;
    await mount();
    expect(read).toHaveBeenCalledExactlyOnceWith('r1');
    expect(relay().props.manualModels).toEqual({ 'live-task-T1': 'Execution model: OpenAI Codex / gpt-6.2-sol@high' });
    expect(modelEditor()).toBeUndefined();

    await select({ kind: 'node', id: 'live-task-T2' }, 'task');
    expect(modelEditor()?.props).toMatchObject({
      editable: true, options: { execute: [], review: [] },
      current: { node_kind: 'task', target_id: 'T2', execute_model: null, review_model: null },
    });
    await select({ kind: 'node', id: 'live-ms-M1' }, 'node');
    expect(modelEditor()?.props).toMatchObject({
      editable: true, current: { node_kind: 'milestone', target_id: 'M1', review_model: null, fix_model: null },
    });
    await select({ kind: 'node', id: 'live-task-T1' });
    expect(modelEditor()?.props.editable).toBe(false);
    expect(read).toHaveBeenCalledOnce();
  });

  test('the live status also decides: a task the server still calls editable is read-only once it runs', async () => {
    setup(plannedSnapshot('RUNNING'));
    api.getNodeModels = vi.fn(async () => nodeModelsOf());
    await mountSelected({ kind: 'node', id: 'live-task-T2' });
    expect(modelEditor()?.props.editable).toBe(false);
    for (const status of ['PASSED', 'FAILED', 'SKIPPED']) {
      unmountAll();
      setup(relaySnapshot({ milestones: [{ id: 'M1', title: 'Core', status }] }));
      api.getNodeModels = vi.fn(async () => nodeModelsOf());
      await mountSelected({ kind: 'node', id: 'live-ms-M1' });
      expect(modelEditor()?.props.editable, status).toBe(false);
    }
    unmountAll();
    setup(plannedSnapshot());
    api.getNodeModels = vi.fn(async () => nodeModelsOf({ editable: false }));
    await mountSelected({ kind: 'node', id: 'live-task-T2' });
    expect(modelEditor()?.props.editable).toBe(false);
  });

  test('a save shows the answer and reads again; NODE_NOT_EDITABLE reads again and the editor turns read-only', async () => {
    setup(plannedSnapshot());
    const read = vi.fn(async (_runId: string) => nodeModelsOf());
    api.getNodeModels = read;
    const saved = nodeModelsOf({ tasks: [nodeModelsOf().tasks[0],
      { ...nodeModelsOf().tasks[1], execute_model: 'claude_sub:claude-opus-5-5@high' }] });
    const put = vi.fn<BatonApiClient['putNodeModel']>().mockResolvedValueOnce(saved);
    api.putNodeModel = put;
    await mountSelected({ kind: 'node', id: 'live-task-T2' });
    const body = { node_kind: 'task', target_id: 'T2', execute_model: 'claude_sub:claude-opus-5-5@high', review_model: null } as const;
    read.mockReturnValueOnce(new Promise(() => {}));
    await act(async () => { await modelEditor()!.props.onSave(body); });
    expect(put).toHaveBeenCalledExactlyOnceWith('r1', body);
    expect(read).toHaveBeenCalledTimes(2);
    expect(modelEditor()?.props.current).toMatchObject({ execute_model: 'claude_sub:claude-opus-5-5@high' });
    expect(Object.keys(relay().props.manualModels as object)).toEqual(['live-task-T1', 'live-task-T2']);

    put.mockRejectedValueOnce(new ApiError(409, 'Task T2 is RUNNING', { code: 'NODE_NOT_EDITABLE' }));
    read.mockResolvedValueOnce(nodeModelsOf({ tasks: [nodeModelsOf().tasks[0], { ...nodeModelsOf().tasks[1], editable: false }] }));
    let refusal: unknown;
    await act(async () => { await modelEditor()!.props.onSave(body).catch((failure: unknown) => { refusal = failure; }); });
    expect(refusal).toBeInstanceOf(ApiError);
    expect(read).toHaveBeenCalledTimes(3);
    expect(modelEditor()?.props.editable).toBe(false);

    put.mockRejectedValueOnce(new ApiError(400, 'bad model', { code: 'invalid_model' }));
    await act(async () => { await modelEditor()!.props.onSave(body).catch(() => {}); });
    expect(read).toHaveBeenCalledTimes(3);
  });

  test('canvas labels follow manual choices until a node actually calls its model, and clear with the choice', async () => {
    const defaults = nodeModelsOf();
    const opus = 'claude_sub:claude-opus-5-5@medium';
    const option = { provider: 'claude_sub', model: 'claude-opus-5-5', label: 'Claude Opus 5.5',
      family: 'claude', efforts: ['medium'], default_effort: 'medium' };
    const manual = nodeModelsOf({
      tasks: [defaults.tasks[0], { ...defaults.tasks[1], execute_model: opus, review_model: opus }],
      milestones: [{ ...defaults.milestones[0], review_model: opus, fix_model: 'codex_sub:repair@high' }],
      options: { execute: [option], review: [option] },
    });
    const planned = plannedSnapshot();
    const allocated = { id: 6, kind: 'task_allocated', task_id: 'T2', message: 'Allocated T2 to codex_sub:gpt-6.3-astra@medium+fast' };
    setup({ ...planned, events: [...planned.events, allocated] });
    extra = { locale: 'zh' };
    const read = vi.fn(async () => manual);
    api.getNodeModels = read;
    const rerender = await mount();
    const card = (id: string) => {
      const graph = relay().props.view as LiveRunGraphView;
      return graphToFlow(projectLiveRunCanvas(graph.graph).graph, graph.nodeStates).nodes.find(n => n.id === id)?.data;
    };
    expect(relay().props.manualModels).toMatchObject({ 'live-task-T2': expect.stringContaining('执行模型：Claude Code / Claude Opus 5.5 · 中') });
    expect(card('live-task-T2')).toMatchObject({ provider: 'claude_sub', model: 'Claude Opus 5.5 · 中',
      reviewer_provider: 'claude_sub', reviewer_model: 'Claude Opus 5.5 · 中' });
    expect(card('live-ms-M1')).toMatchObject({ provider: 'claude_sub', model: 'Claude Opus 5.5 · 中' });
    current = { ...current, events: [...current.events, { id: 7, kind: 'milestone_fix_round', milestone_id: 'M1' }] };
    await rerender();
    expect(card('live-ms-M1')).toMatchObject({ provider: 'codex_sub', model: 'repair@high' });
    current = { ...plannedSnapshot('RUNNING'), events: [...current.events,
      { id: 8, kind: 'role_invoked', task_id: 'T2', message: 'Invoking bulk_worker (codex_sub/actual)' },
      { id: 9, kind: 'role_invoked', task_id: 'T2', message: 'Invoking micro_orchestrator (codex_sub/check)' },
      { id: 10, kind: 'role_invoked', milestone_id: 'M1', message: 'Invoking milestone_reviewer (codex_sub/audit)' },
    ] };
    await rerender();
    expect(card('live-task-T2')).toMatchObject({ model: 'actual', reviewer_model: 'check' });
    expect(card('live-ms-M1')?.model).toBe('audit');
    read.mockResolvedValueOnce(defaults);
    current = { ...planned, events: [allocated, { id: 11, kind: 'node_model_updated', task_id: 'T2' }] };
    await rerender();
    expect(card('live-task-T2')).toMatchObject({ provider: 'codex_sub', model: 'gpt-6.3-astra@medium+fast' });
    expect(card('live-task-T2')?.reviewer_model).toBeUndefined();
    expect(card('live-ms-M1')?.model).toBeUndefined();
  });

  test.each(['live-task-T2', 'live-ms-M1'])('archive immediately locks %s models and restore reloads them', async id => {
    const paused = (archived_at: number | null) => plannedSnapshot('PENDING', { id: 'r1', status: 'PAUSED', archived_at });
    setup(paused(null));
    const read = vi.fn(async () => nodeModelsOf());
    api.getNodeModels = read;
    const rerender = await mountSelected({ kind: 'node', id });
    expect(modelEditor()?.props.editable).toBe(true);
    const archived = deferred<NodeModelsResponse>();
    read.mockReturnValueOnce(archived.promise);
    current = paused(42);
    await rerender();
    expect(modelEditor()?.props.editable).toBe(false);
    await act(async () => { archived.resolve(nodeModelsOf({ editable: false })); });
    await rerender();
    expect(read).toHaveBeenCalledTimes(2);
    current = paused(null);
    await rerender();
    expect(read).toHaveBeenCalledTimes(3);
    expect(modelEditor()?.props.editable).toBe(true);
  });

  test('a node_model_updated event and a status change read the choices again', async () => {
    setup(plannedSnapshot());
    const read = vi.fn(async (_runId: string) => nodeModelsOf());
    api.getNodeModels = read;
    const rerender = await mount();
    const updated = { id: 7, kind: 'node_model_updated', task_id: 'T2' };
    current = { ...plannedSnapshot(), events: [...plannedSnapshot().events, { id: 6, kind: 'task_started', task_id: 'T2' }] };
    await rerender();
    expect(read).toHaveBeenCalledOnce();
    current = { ...plannedSnapshot(), events: [...plannedSnapshot().events, updated] };
    await rerender();
    expect(read).toHaveBeenCalledTimes(2);
    const paused = plannedSnapshot('PENDING', { id: 'r1', status: 'PAUSED' });
    current = { ...paused, events: [...paused.events, updated] };
    await rerender();
    expect(read).toHaveBeenCalledTimes(3);
  });

  test('without the call, or when it fails, there is no editor and no mark, and the canvas works as before', async () => {
    setup(plannedSnapshot());
    await mountSelected({ kind: 'node', id: 'live-task-T2' }, 'task');
    expect(find((node) => node.type === NodeDetailDrawer).props.taskId).toBe('T2');
    expect(modelEditor()).toBeUndefined();
    expect(relay().props.manualModels).toBeUndefined();

    unmountAll();
    setup(plannedSnapshot());
    api.getNodeModels = vi.fn(async () => { throw new ApiError(500, 'boom'); });
    await mountSelected({ kind: 'node', id: 'live-ms-M1' });
    expect(find((node) => node.type === RelayNodePanel).props.node).toMatchObject({ id: 'live-ms-M1' });
    expect(modelEditor()).toBeUndefined();
    expect(relay().props.manualModels).toBeUndefined();
  });

  /** A drawer panel the owner puts in front; DrawerPanel hides every panel that is not the owner. */
  const shownPanel = (panel: string) => elements(view).find((node) => typeof node.type === 'function'
    && node.type.name === 'DrawerPanel' && node.props.panel === panel && node.props.owner === panel);

  test('a run waiting on plan_signoff answers it in the run decision card', async () => {
    const plan: OpenDecision = { decision_id: 'plan-1', decision_kind: 'plan_signoff', milestone_id: null, task_id: null,
      candidate_sha: null };
    setup({ ...plannedSnapshot('PENDING', { id: 'r1', status: 'WAITING_HUMAN',
      human_prompt: 'The plan is ready: 1 milestones, 2 tasks.' }), open_decisions: [plan] } as RunSnapshot);
    api.getNodeModels = vi.fn(async () => nodeModelsOf());
    api.resolveRun = vi.fn<BatonApiClient['resolveRun']>().mockResolvedValue({ run_id: 'r1', decision: 'approve', daemon_pid: null });
    const rerender = await mount();
    expect(drawer().props.owner).toBe('decision');
    expect(shownPanel('decision')).toBeDefined();
    expect(find((node) => node.type === RunDecisionPanel).props).toMatchObject({
      decisionKind: 'plan_signoff', decisionId: 'plan-1', milestoneId: null,
    });
    expect(elements(view).some((node) => node.type === GuidedDecisionDrawer)).toBe(false);

    // While the decision waits, a selected task shows its details and model editor in front.
    await select({ kind: 'node', id: 'live-task-T2' }, 'task');
    expect(drawer().props.pendingSelectionNotice).toBe(false);
    expect(shownPanel('decision')).toBeUndefined();
    const taskPanel = shownPanel('task');
    assert(taskPanel, 'Expected the task panel in front');
    expect(elements(taskPanel.props.children as ReactNode).find((node) => node.type === NodeModelEditor)?.props)
      .toMatchObject({ editable: true, current: { node_kind: 'task', target_id: 'T2' } });

    // So does a selected milestone, with its panel and editor.
    await select({ kind: 'node', id: 'live-ms-M1' }, 'node');
    const milestonePanel = shownPanel('node');
    assert(milestonePanel, 'Expected the milestone panel in front');
    expect(elements(milestonePanel.props.children as ReactNode).find((node) => node.type === NodeModelEditor)?.props)
      .toMatchObject({ editable: true, current: { node_kind: 'milestone', target_id: 'M1' } });

    // A node lists its handoffs, so one of those opens in front as well; clearing the selection brings the decision back.
    await select({ kind: 'edge', id: 'live-edge-live-planner-to-live-task-T1' }, 'handoff');
    await select({ kind: 'node', id: 'live-ms-M1' });
    await select(null);
    expect(drawer().props.owner).toBe('decision');
    expect(shownPanel('decision')).toBeDefined();

    // The decision's own address brings the card back in front of a selected node.
    await select({ kind: 'node', id: 'live-ms-M1' });
    await land('#/run/r1/build?panel=decision', rerender);
    expect(drawer().props.owner).toBe('decision');
    extra.route = undefined;
    await rerender();

    // The task's own back button also returns to the card, which then approves the plan.
    await select({ kind: 'node', id: 'live-task-T2' }, 'task');
    await act(async () => { (find((node) => node.type === NodeDetailDrawer).props.onBack as () => void)(); });
    expect(drawer().props.owner).toBe('decision');
    const decide = find((node) => node.type === RunDecisionPanel).props.onDecide as (
      id: string, action: 'approve', note: string, options: Record<string, unknown>,
    ) => Promise<boolean>;
    const options = { decision_id: 'plan-1', expected_policy_version: 0, idempotency_key: 'plan-key' };
    await act(async () => { expect(await decide('r1', 'approve', '', options)).toBe(true); });
    expect(api.resolveRun).toHaveBeenCalledExactlyOnceWith('r1', { decision: 'approve', note: '', ...options });
    expect(drawer().props.owner).toBe('overview');
  });

  test('while plan_signoff waits, the task panel back button names the decision card; otherwise it keeps its label', async () => {
    const plan: OpenDecision = { decision_id: 'plan-1', decision_kind: 'plan_signoff', milestone_id: null, task_id: null,
      candidate_sha: null };
    setup({ ...plannedSnapshot('PENDING', { id: 'r1', status: 'WAITING_HUMAN',
      human_prompt: 'The plan is ready: 1 milestones, 2 tasks.' }), open_decisions: [plan] } as RunSnapshot);
    api.getNodeModels = vi.fn(async () => nodeModelsOf());
    await mountSelected({ kind: 'node', id: 'live-task-T2' }, 'task');
    expect(find((node) => node.type === NodeDetailDrawer).props.backLabel)
      .toBe(MESSAGES.en.guided.decision.planSignoff.back);

    unmountAll();
    setup(plannedSnapshot());
    api.getNodeModels = vi.fn(async () => nodeModelsOf());
    await mountSelected({ kind: 'node', id: 'live-task-T2' }, 'task');
    expect(find((node) => node.type === NodeDetailDrawer).props.backLabel).toBeUndefined();
  });

  test('any other run decision keeps the drawer while a node is selected', async () => {
    const amendment: OpenDecision = { decision_id: 'amend-1', decision_kind: 'milestone_amendment', milestone_id: 'M1',
      task_id: null, candidate_sha: null };
    setup({ ...plannedSnapshot('PENDING', { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Change the plan?' }),
      open_decisions: [amendment] } as RunSnapshot);
    api.getNodeModels = vi.fn(async () => nodeModelsOf());
    await mount();
    for (const id of ['live-task-T2', 'live-ms-M1']) {
      await select({ kind: 'node', id });
      expect(drawer().props.owner, id).toBe('decision');
      expect(drawer().props.pendingSelectionNotice, id).toBe(true);
      expect(shownPanel('decision'), id).toBeDefined();
    }
    expect(shownPanel('task')).toBeUndefined();
  });

  const relayCopy = MESSAGES.en.guided.relay;
  const OLD = 'run-old-abc123';
  const recentRuns: RunListItem[] = [
    { id: 'r1', status: 'RUNNING', mode: 'overnight', created_at: 2, updated_at: 2, finished_at: null, elapsed_sec: 5,
      passed_tasks: 1, total_tasks: 2, passed_milestones: 0, total_milestones: 1 },
    { id: OLD, status: 'COMPLETED', mode: 'overnight', created_at: 1, updated_at: 1, finished_at: 1, elapsed_sec: 9,
      passed_tasks: 1, total_tasks: 1, passed_milestones: 1, total_milestones: 1 },
  ];
  const has = (predicate: (node: ReactElement<Record<string, unknown>>) => boolean) => elements(view).some(predicate);
  const overview = () => find((node) => node.type === RunOverviewPanel);
  async function selectHistory(id: string) {
    const history = overview().props.history as { onSelect(runId: string): void };
    await act(async () => { history.onSelect(id); });
  }
  const viewOld = () => selectHistory(OLD);
  async function mountOld() {
    const rerender = await mount();
    await viewOld();
    return rerender;
  }
  function useStore(more: Partial<GuidedWorkbenchProps> = {}) {
    const store = { onSelectRun: vi.fn(), onChangeRun: vi.fn(async () => true) };
    extra = { recentRuns, syncStatus: 'synced', controlsBusy: false, ...store, ...more };
    return store;
  }

  test('乱序返回的节点预览以最后一次请求为准，切换节点或运行后丢弃迟到结果', async () => {
    setup(plannedSnapshot());
    mode = 'local';
    useStore({ runWorkspace: { path: '/repo', generation: 7 } });
    api.getNodeModels = vi.fn(async (runId: string) => nodeModelsOf({ run_id: runId }));
    const answers: ReturnType<typeof deferred<ReviewSeparationPreview>>[] = [];
    api.withRunWorkspace = vi.fn(() => api);
    api.previewNodeModels = vi.fn(() => {
      const answer = deferred<ReviewSeparationPreview>();
      answers.push(answer);
      return answer.promise;
    });
    const preview = (name: string): ReviewSeparationPreview =>
      ({ policy: 'strict', active: true, conflicts: [], alternatives: { T2: [name] }, disabled_reasons: {} });
    const request = () => { void modelEditor()!.props.onRequestPreview!(modelEditor()!.props.current); };
    const answer = (index: number) => act(async () => { answers[index].resolve(preview(String(index))); });
    const shown = () => modelEditor()!.props.reviewSeparationPreview;
    const rerender = await mount();

    await select({ kind: 'node', id: 'live-task-T2' });
    request();
    request();
    await answer(1);
    expect(shown()).toEqual(preview('1'));
    await answer(0);
    expect(shown()).toEqual(preview('1'));
    // A late failure is dropped as well.
    request();
    request();
    await answer(3);
    await act(async () => { answers[2].reject(new Error('offline')); });
    expect(shown()).toEqual(preview('3'));

    request();
    await select({ kind: 'node', id: 'live-ms-M1' });
    expect(shown()).toBeNull();
    request();
    await answer(5);
    await answer(4);
    expect(shown()).toEqual(preview('5'));

    await select({ kind: 'node', id: 'live-task-T2' });
    request();
    await select(null);
    await viewOld();
    current = plannedSnapshot('PENDING', { id: OLD, status: 'RUNNING' });
    await rerender();
    await select({ kind: 'node', id: 'live-task-T2' });
    await answer(6);
    expect(shown()).toBeNull();
    request();
    expect(api.previewNodeModels).toHaveBeenLastCalledWith(OLD, expect.anything(), { path: '/repo', generation: 7 });
    await answer(7);
    expect(shown()).toEqual(preview('7'));
  });

  test('a model save answered after another run is shown leaves that run\'s models alone', async () => {
    setup(plannedSnapshot());
    useStore();
    const older = nodeModelsOf({ run_id: OLD });
    api.getNodeModels = vi.fn(async (runId: string) => runId === OLD ? older : nodeModelsOf());
    const answer = deferred<NodeModelsResponse>();
    api.putNodeModel = vi.fn(() => answer.promise);
    const rerender = await mountSelected({ kind: 'node', id: 'live-task-T2' });
    const chosen = 'claude_sub:claude-opus-5-5@high';
    const saving = modelEditor()!.props.onSave({ node_kind: 'task', target_id: 'T2', execute_model: chosen, review_model: null });
    await select(null);
    await viewOld();
    current = plannedSnapshot('PENDING', { id: OLD, status: 'RUNNING' });
    await rerender();
    await select({ kind: 'node', id: 'live-task-T2' });
    expect(modelEditor()?.props.current).toMatchObject({ target_id: 'T2', execute_model: null });

    // Any later read stays unanswered, so only the late save answer could change what is shown.
    vi.mocked(api.getNodeModels).mockImplementation(() => new Promise(() => {}));
    const [t1, t2] = nodeModelsOf().tasks;
    await act(async () => {
      answer.resolve(nodeModelsOf({ tasks: [t1, { ...t2, execute_model: chosen }] }));
      await saving;
    });
    expect(modelEditor()?.props.current).toMatchObject({ target_id: 'T2', execute_model: null });
    expect(Object.keys(relay().props.manualModels as object)).toEqual(['live-task-T1']);
  });

  test('outside Build the run history sits in the top row: a run can be opened from Sign-Off and from Blueprint', async () => {
    const topHistory = () => elements(view).find((node) => node.type === RunHistorySelect);
    // Build: the run overview holds the history, so the top row does not repeat it.
    setup(relaySnapshot());
    const building = useStore();
    await mount();
    expect(overview().props.history).toBeTruthy();
    expect(topHistory()).toBeUndefined();
    expect(building.onSelectRun).not.toHaveBeenCalled();
    unmountAll();

    // Sign-Off has no drawer: the parent run stays reachable from the top row.
    setup(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }), 'signoff');
    const signing = useStore();
    await mount();
    expect(body().props['data-step']).toBe('signoff');
    expect(topHistory()!.props).toMatchObject({ runs: recentRuns, value: 'r1' });
    const saved = vi.mocked(api.saveGuidedSession).mock.calls.length;
    await act(async () => { (topHistory()!.props.onSelect as (id: string) => void)(OLD); });
    expect(signing.onSelectRun).toHaveBeenCalledWith(OLD);
    expect(find((node) => node.props['data-viewing-run'] === OLD)).toBeTruthy();
    expect(vi.mocked(api.saveGuidedSession).mock.calls.length).toBe(saved);
    unmountAll();

    // Blueprint with no run: an older run opens, and the way back leads to the blueprint.
    atStage('blueprint');
    const drafting = useStore();
    await mount();
    expect(body().props['data-step']).toBe('brainstorm');
    expect(topHistory()!.props.value).toBe('');
    await act(async () => { (topHistory()!.props.onSelect as (id: string) => void)(OLD); });
    expect(drafting.onSelectRun).toHaveBeenCalledWith(OLD);
    expect(body().props['data-step']).toBe('signoff');
    await pressButton(relayCopy.backToBlueprint);
    expect(body().props['data-step']).toBe('brainstorm');
    expect(has((node) => node.props['data-viewing-run'] === OLD)).toBe(false);
  });

  test('the dock is absent in Blueprint and present in Build and Sign-Off, with every receipt of the run', async () => {
    await openStage('blueprint');
    expect(body().props['data-step']).toBe('brainstorm');
    expect(has((node) => node.type === BottomDock)).toBe(false);
    unmountAll();

    setup(relaySnapshot());
    const receipt = { event_id: 7, scope: 'task' as const, target_id: 'T1', command: 'npm test', exit_code: 1, passed: false,
      duration_sec: 1, output_tail: 'failed', created_at: 7 };
    api.getRunHandoffs = vi.fn(async () => ({ run_id: 'r1', handoffs: [], receipts: [receipt] }));
    await mount();
    expect(body().props['data-step']).toBe('live');
    expect(find((node) => node.type === BottomDock).props).toMatchObject({ runId: 'r1', receipts: [receipt] });
    unmountAll();

    setup(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }), 'signoff');
    // An older server lists no receipts at all: the dock shows none rather than waiting for them.
    api.getRunHandoffs = vi.fn(async () => ({ run_id: 'r1', handoffs: [] }));
    await mount();
    expect(body().props['data-step']).toBe('signoff');
    expect(find(isSignOffPanel)).toBeTruthy();
    expect(find((node) => node.type === BottomDock).props).toMatchObject({ runId: 'r1', receipts: [] });
  });

  describe('the main action of the dock', () => {
    const dockCopy = MESSAGES.en.guided.dock;
    const action = () => find((node) => node.type === BottomDock).props.action as DockAction | null;
    const press = (shown = action()) => act(async () => { shown!.onAct(); });
    const primaries = () => elements(view).filter((node) => node.props['data-primary'] === 'true' || node.props.primary === true
      || node.props.primaryAction === true || (node.props.action as DockAction | undefined)?.primary);

    test('a run ready for sign-off or completed offers sign-off; an unknown state offers nothing', () => {
      const enterSignOff = vi.fn();
      for (const status of ['READY_FOR_FINAL_GATE', 'COMPLETED']) {
        expect(dockActionFor(status, 'zh', { enterSignOff })).toEqual({ label: '进入验收', onAct: enterSignOff });
      }
      expect(dockActionFor('SUPERSEDED', 'en', { enterSignOff })).toBeNull();
    });

    test('names sign-off but keeps it unavailable while the run is under way', async () => {
      setup(relaySnapshot());
      const store = useStore();
      await mount();
      expect(action()).toMatchObject({ label: dockCopy.enterSignOff, disabledReason: dockCopy.signOffNotReady, primary: false });
      vi.mocked(api.saveGuidedSession).mockClear();
      await press();
      await act(async () => { vi.advanceTimersByTime(400); });
      expect(api.saveGuidedSession).not.toHaveBeenCalled();
      expect(store.onChangeRun).not.toHaveBeenCalled();
      expect(primaries()).toHaveLength(1);
    });

    test('resumes a paused run; a click on it after the run moved on does nothing', async () => {
      setup(relaySnapshot({}, { id: 'r1', status: 'PAUSED' }));
      useStore();
      const controlRun = vi.fn(async () => ({}));
      Object.assign(api, { controlRun });
      const rerender = await mount();
      const paused = action();
      expect(paused).toMatchObject({ label: MESSAGES.en.guided.workbench.resumeRun, primary: false });
      expect(paused!.disabledReason).toBeUndefined();
      expect(primaries()).toHaveLength(1);
      await press();
      expect(controlRun.mock.calls).toEqual([['r1', 'resume']]);

      extra = { ...extra, syncStatus: 'loading' };
      await rerender();
      expect(action()?.disabledReason).toBe(dockCopy.actionBusy);
      extra = { ...extra, syncStatus: 'synced' };
      current = relaySnapshot();
      await rerender();
      await press(paused);
      expect(controlRun).toHaveBeenCalledOnce();
    });

    test.each([true, false])('a failed run opens recovery or retries (recovery supported: %s)', async (supported) => {
      setup(relaySnapshot({}, { id: 'r1', status: 'FAILED' }));
      const store = useStore();
      if (supported) api.getRecovery = vi.fn();
      api.withRunWorkspace = vi.fn(() => api);
      api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace: { path: '/repo', generation: 7 } }));
      await mount();
      expect(action()).toMatchObject({ primary: false,
        label: supported ? recoveryCopy.en.title : MESSAGES.en.guided.m3.failed.retry });
      expect(primaries()).toHaveLength(1);
      await press();
      expect(store.onChangeRun.mock.calls).toEqual(supported ? [] : [['r1', 'retry']]);
      expect(has((node) => node.props.runId === 'r1' && node.props.workspacePath === '/repo')).toBe(supported);
    });

    test('is the main button when the page has no other: a failed run launched without a saved session', async () => {
      setup(relaySnapshot({}, { id: 'r1', status: 'FAILED' }));
      const store = useStore();
      api.getGuidedSession = vi.fn(async () => { throw new Error('offline'); });
      await mount();
      await act(async () => { (find((node) => node.type === GuidedSetupStep).props.onReady as (team: RecommendedLineup) => void)(readyTeam); });
      await act(async () => { (find((node) => node.type === GuidedBrainstormStep).props.onLaunched as (id: string) => void)('r1'); });
      await act(async () => { (find((node) => node.type === FailedRunDecisionPanel).props.onLater as () => void)(); });
      expect(action()?.primary).toBe(true);
      expect(primaries()).toHaveLength(1);
      await press();
      expect(store.onChangeRun).toHaveBeenCalledWith('r1', 'retry');
    });

    test('is absent on Sign-Off', async () => {
      setup(relaySnapshot({}, { id: 'r1', status: 'READY_FOR_FINAL_GATE' }));
      useStore();
      await mount();
      expect(action()).toBeNull();
      expect(primaries()).toHaveLength(1);
    });

    test('is absent for archived and stopping runs, and when nothing can retry', async () => {
      setup(relaySnapshot({}, { id: 'r1', status: 'PAUSED', archived_at: 5 }));
      useStore();
      const rerender = await mount();
      expect(action()).toBeNull();
      current = relaySnapshot({}, { id: 'r1', status: 'FAILED' });
      extra = { ...extra, onChangeRun: undefined };
      await rerender();
      expect(action()).toBeNull();

      current = relaySnapshot({}, { id: 'r1', status: 'PAUSED' });
      await rerender();
      expect(action()).not.toBeNull();
      api.stopAndReplan = vi.fn(() => new Promise<never>(() => {}));
      const replan = MESSAGES.en.guided.m3.failed.replan;
      const click = (node: ReactElement<Record<string, unknown>>) => act(async () => { (node.props.onClick as () => void)(); });
      await click(find((node) => node.type === 'button' && node.props.children === replan));
      expect(primaries()).toHaveLength(1);
      await click(find((node) => node.props['data-primary'] === 'true'));
      expect(action()).toBeNull();
    });

    test('is absent for an older run', async () => {
      setup(relaySnapshot());
      useStore();
      const rerender = await mountOld();
      current = relaySnapshot({}, { id: OLD, status: 'PAUSED' });
      await rerender();
      expect(find((node) => node.type === BottomDock).props.runId).toBe(OLD);
      expect(action()).toBeNull();
    });
  });

  test('a paused run linked at Sign-Off keeps that stage and the dock reads that run', async () => {
    setup(relaySnapshot());
    const onRouteChange = vi.fn();
    const store = useStore({
      route: { view: 'run', runId: OLD, stage: 'signoff' },
      recentRuns: recentRuns.map((row) => row.id === OLD ? { ...row, status: 'PAUSED' } : row), onRouteChange,
    });
    const rerender = await mount();
    expect(store.onSelectRun).toHaveBeenCalledWith(OLD);

    current = snapshot({ id: OLD, status: 'PAUSED' });
    await rerender();
    expect(body().props['data-step']).toBe('signoff');
    expect(find(isSignOffPanel).props.runId).toBe(OLD);
    expect(onRouteChange).not.toHaveBeenCalled();
    const { loadRelayTimeline } = find((node) => node.type === BottomDock).props as Pick<BottomDockProps, 'loadRelayTimeline'>;
    expect(api.getRelayTimeline).not.toHaveBeenCalled();
    assert(loadRelayTimeline);
    await expect(loadRelayTimeline()).resolves.toMatchObject({ run_id: OLD });
    expect(api.getRelayTimeline).toHaveBeenCalledExactlyOnceWith(OLD);
  });

  test('a run paused at Sign-Off can be looked back on and returned to', async () => {
    setup(relaySnapshot());
    const onRouteChange = vi.fn();
    const at = (stage: 'build' | 'signoff') => ({ view: 'run', runId: OLD, stage }) as const;
    useStore({ route: at('signoff'), recentRuns: recentRuns.map((row) => row.id === OLD ? { ...row, status: 'PAUSED' } : row), onRouteChange });
    const rerender = await mount();
    current = snapshot({ id: OLD, status: 'PAUSED' });
    await rerender();
    const stages = () => elements(view).filter((node) => node.props.className === 'guided-workbench__step-button');
    const looking = () => elements(view).find((node) => node.props['data-look-back'] !== undefined);
    await act(async () => { (stages()[1].props.onClick as () => void)(); });
    expect(onRouteChange).toHaveBeenLastCalledWith(at('build'), expect.anything());
    // The address now says Build and the status only says paused; the page still knows where it came from.
    extra = { ...extra, route: at('build') };
    await rerender();
    expect(body().props['data-step']).toBe('live');
    expect(stages()[2].props.disabled).toBe(false);
    const back = looking();
    assert(back, 'Expected the way back to Sign-Off');
    const button = elements(back.props.children as ReactNode).find((node) => node.type === 'button')!;
    await act(async () => { (button.props.onClick as () => void)(); });
    expect(onRouteChange).toHaveBeenLastCalledWith(at('signoff'), { replace: false });
    extra = { ...extra, route: at('signoff') };
    await rerender();
    expect(body().props['data-step']).toBe('signoff');
    expect(looking()).toBeUndefined();
  });

  test('the main button goes to what the run needs: nothing while it works, the repair once it failed, even on another run', async () => {
    setup(relaySnapshot());
    useStore({ onSelectRun: vi.fn() });
    const rerender = await mount();
    const primaries = () => elements(view).filter((node) => node.props['data-primary'] === 'true' || node.props.primary === true
      || (node.props.action as { primary?: boolean } | undefined)?.primary === true);
    expect(primaries()).toEqual([]);
    await select({ kind: 'node', id: 'live-task-T1' });
    expect(primaries()).toEqual([]);
    await select(null);

    // The run history lists the newest first; its failure can be decided although the session follows another run.
    extra = { ...extra, recentRuns: [...recentRuns].sort((a) => a.id === OLD ? -1 : 1) };
    await rerender();
    await viewOld();
    current = relaySnapshot({}, { id: OLD, status: 'FAILED', finished_at: 9 });
    await rerender();
    expect(primaries().map((node) => node.type)).toEqual([FailedRunDecisionPanel]);
  });

  test('viewing an older run says so and shows the way back, writes nothing and is not moved by another run', async () => {
    setup(relaySnapshot());
    const store = useStore();
    const rerender = await mount();
    await act(async () => { vi.advanceTimersByTime(400); });
    const saves = vi.mocked(api.saveGuidedSession).mock.calls.length;
    const followed = follow.mock.calls.length;
    expect(has((node) => node.props['data-viewing-run'] !== undefined)).toBe(false);

    await viewOld();
    expect(store.onSelectRun).toHaveBeenCalledWith(OLD);
    const indicator = find((node) => node.props['data-viewing-run'] === OLD);
    expect(renderToStaticMarkup(indicator)).toContain(relayCopy.viewingRun);
    // Going back is always possible, but it is not what the run needs next.
    expect(renderToStaticMarkup(indicator)).not.toContain('data-primary');
    // The store still holds the current run: none of it is shown as the older run.
    expect(find((node) => node.props.children === relayCopy.loadingRun('abc123'))).toBeTruthy();
    expect(has((node) => node.type === RunOverviewPanel || node.type === BottomDock)).toBe(false);

    current = snapshot({ id: OLD, status: 'COMPLETED' });
    await rerender();
    expect(body().props['data-step']).toBe('signoff');
    expect(find(isSignOffPanel).props.runId).toBe(OLD);
    expect(find((node) => node.type === BottomDock).props.runId).toBe(OLD);
    const rail = find((node) => node.type === 'ol');
    expect(elements(rail.props.children as ReactNode).filter((node) => node.type === 'li')
      .map((step) => step.props['aria-current'])).toEqual([undefined, undefined, 'step']);

    // Another run with a pending decision sends a snapshot: nothing of it appears here.
    current = relaySnapshot({ tasks: [{ id: 'T9', milestone_id: 'M1', title: 'Other', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Other run asks' });
    await rerender();
    expect(has((node) => node.type === GuidedDecisionDrawer || node.type === RunDecisionPanel
      || isSignOffPanel(node) || node.type === RunOverviewPanel)).toBe(false);
    expect(find((node) => node.props['data-viewing-run'] === OLD)).toBeTruthy();
    expect(find((node) => node.props.children === relayCopy.loadingRun('abc123'))).toBeTruthy();

    // A failed read offers a retry of the same run.
    extra = { ...extra, syncStatus: 'error' };
    await rerender();
    await pressButton(relayCopy.retry);
    expect(store.onSelectRun).toHaveBeenLastCalledWith(OLD);

    await act(async () => { vi.advanceTimersByTime(400); });
    expect(api.saveGuidedSession).toHaveBeenCalledTimes(saves);
    expect(stored).toMatchObject({ active_run_id: 'r1', active_stage: 'build', open_drawer: null, open_human_gate: null });
    expect(follow).toHaveBeenCalledTimes(followed);

    extra = { ...extra, syncStatus: 'synced' };
    await pressButton(relayCopy.backToCurrent);
    expect(follow).toHaveBeenLastCalledWith('r1');
    expect(has((node) => node.props['data-viewing-run'] !== undefined)).toBe(false);
    expect(body().props['data-step']).toBe('live');
    expect(find((node) => node.type === GuidedDecisionDrawer).props).toMatchObject({ runId: 'r1', taskId: 'T9' });
  });

  test('a task decision on a viewed run reaches that run and task, also after another run sent a snapshot', async () => {
    setup(relaySnapshot());
    const store = useStore();
    const rerender = await mountOld();
    const older = relaySnapshot({ tasks: [{ id: 'T4', milestone_id: 'M1', title: 'Old task', status: 'WAITING_HUMAN' }] },
      { id: OLD, status: 'WAITING_HUMAN', human_prompt: 'Keep it?' });
    current = older;
    await rerender();
    expect(drawer().props.owner).toBe('decision');
    expect(has((node) => node.type === GuidedFailedBanner)).toBe(false);

    current = relaySnapshot({ tasks: [{ id: 'T9', milestone_id: 'M1', title: 'Other', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN' });
    await rerender();
    expect(has((node) => node.type === GuidedDecisionDrawer)).toBe(false);
    current = older;
    await rerender();

    const gate = find((node) => node.type === GuidedDecisionDrawer);
    expect(gate.props).toMatchObject({ runId: OLD, taskId: 'T4', submitLabel: 'Reply to task T4' });
    const named = elements(gate.props.subtitle as ReactNode).find((node) => node.type === ShortRunId);
    expect(named?.props.runId).toBe(gate.props.runId);
    const resolve = gate.props.resolver as (payload: { runId: string; taskId: string; choice: 'approve'; note: string }) => Promise<unknown>;
    await act(async () => { await resolve({ runId: gate.props.runId as string, taskId: 'T4', choice: 'approve', note: 'ok' }); });
    expect(api.resolveRunTask).toHaveBeenCalledWith(OLD, { taskId: 'T4', choice: 'approve', note: 'ok' });
    const followed = follow.mock.calls.length;
    await act(async () => { (gate.props.onResolved as () => void)(); vi.advanceTimersByTime(400); });
    // The viewed run is read again; the current run is not followed and the session is untouched.
    expect(store.onSelectRun).toHaveBeenLastCalledWith(OLD);
    expect(follow).toHaveBeenCalledTimes(followed);
    expect(stored.open_human_gate).toBeNull();
  });

  test('a run-level decision names the viewed run on both buttons and sends that run with the note', async () => {
    setup(relaySnapshot());
    const store = useStore();
    const rerender = await mountOld();
    current = relaySnapshot({ events: [{ id: 8, kind: 'human_attention_required', milestone_id: 'M1', message: 'Plan needs a change',
      payload_json: JSON.stringify({ category: 'waiting_human' }) }] }, { id: OLD, status: 'WAITING_HUMAN', human_prompt: 'Change the plan?' });
    await rerender();
    expect(drawer().props.owner).toBe('decision');
    const panel = find((node) => node.type === RunDecisionPanel);
    expect(panel.props).toMatchObject({ runId: OLD, question: 'Change the plan?', milestoneId: 'M1' });
    const html = renderToStaticMarkup(createElement(RunDecisionPanel, panel.props as unknown as Parameters<typeof RunDecisionPanel>[0]));
    expect(html).toContain(relayCopy.approveRun);
    expect(html).toContain(relayCopy.rejectRun);
    expect(html).toContain(relayCopy.runDecisionMilestone('M1'));

    current = relaySnapshot({}, { id: 'r1', status: 'WAITING_HUMAN' });
    await rerender();
    expect(has((node) => node.type === RunDecisionPanel)).toBe(false);
    current = relaySnapshot({ events: [{ id: 8, kind: 'human_attention_required', milestone_id: 'M1',
      payload_json: JSON.stringify({ category: 'waiting_human' }) }] }, { id: OLD, status: 'WAITING_HUMAN', human_prompt: 'Change the plan?' });
    await rerender();
    const decide = find((node) => node.type === RunDecisionPanel).props.onDecide as
      (runId: string, action: 'approve' | 'reject', note: string) => Promise<boolean>;
    await act(async () => { await decide(OLD, 'reject', 'Too risky'); });
    expect(store.onChangeRun).toHaveBeenCalledWith(OLD, 'reject', 'Too risky');
    expect(drawer().props.owner).toBe('overview');
  });

  test('run controls in the overview name the shown run; stop goes through the existing confirmation', async () => {
    setup(relaySnapshot());
    const store = useStore({ controlsBusy: true });
    const rerender = await mount();
    const controls = overview().props.controls as { busy: boolean; synced: boolean; changeRun(runId: string, action: 'pause'): void };
    expect(controls).toMatchObject({ busy: true, synced: true });
    controls.changeRun('r1', 'pause');
    expect(store.onChangeRun).toHaveBeenCalledWith('r1', 'pause');
    expect(overview().props.onStop).toBeUndefined();

    current = relaySnapshot({}, { id: 'r1', status: 'FAILED' });
    await rerender();
    // The failure decision owns the drawer first; leaving it for later shows the overview again.
    await act(async () => { (find((node) => node.type === FailedRunDecisionPanel).props.onLater as () => void)(); });
    const stop = overview().props.onStop as () => void;
    expect(stop).toEqual(expect.any(Function));
    await act(async () => { stop(); });
    expect(find((node) => node.props.role === 'group' && node.props['aria-label'] === MESSAGES.en.guided.m3.failed.replan)).toBeTruthy();

    // Without the store props the overview has no run controls at all.
    extra = {};
    await rerender();
    expect(overview().props.controls).toBeUndefined();
    expect(overview().props.history).toBeUndefined();
  });

  test('a failed run opens a decision in the drawer: retry, stop and replan, or decide later', async () => {
    setup(relaySnapshot());
    const store = useStore();
    const rerender = await mount();
    // A passed task's error from an earlier attempt is not part of the failure.
    current = relaySnapshot({ tasks: [
      { id: 'T1', milestone_id: 'M1', title: 'Recovered', status: 'PASSED', last_error: 'Old timeout' },
      { id: 'T2', milestone_id: 'M1', title: 'Broken', status: 'FAILED', last_error: 'Gate timed out' },
    ] }, { id: 'r1', status: 'FAILED', summary: 'Milestone M3 failed.', updated_at: 50 });
    await rerender();
    expect(drawer().props.owner).toBe('decision');
    const panel = find((node) => node.type === FailedRunDecisionPanel);
    expect(panel.props).toMatchObject({ runId: 'r1', detail: ['Milestone M3 failed.', 'Gate timed out'].join('\n'), primary: true });
    const copy = MESSAGES.en.guided.m3.failed;
    const html = renderToStaticMarkup(createElement(FailedRunDecisionPanel,
      panel.props as unknown as Parameters<typeof FailedRunDecisionPanel>[0]));
    for (const text of [copy.decisionTitle(shortRunId('r1')), 'Milestone M3 failed.', copy.retry, copy.later]) {
      expect(html).toContain(text);
    }
    expect(html).toContain(copy.replan.replace('&', '&amp;'));

    await act(async () => { (panel.props.onRetry as (id: string) => void)('r1'); });
    expect(store.onChangeRun).toHaveBeenCalledWith('r1', 'retry');
    // The banner keeps the retry once the drawer decision is left for later.
    await act(async () => { (find((node) => node.type === FailedRunDecisionPanel).props.onLater as () => void)(); });
    expect(drawer().props.owner).toBe('overview');
    expect(has((node) => node.type === FailedRunDecisionPanel)).toBe(false);
    const banner = find((node) => node.type === GuidedFailedBanner);
    await act(async () => { (banner.props.onRetry as () => void)(); });
    expect(store.onChangeRun).toHaveBeenLastCalledWith('r1', 'retry');

    // A later failure of the same run asks again.
    current = relaySnapshot({}, { id: 'r1', status: 'FAILED', summary: 'Milestone M4 failed.', updated_at: 90 });
    await rerender();
    expect(drawer().props.owner).toBe('decision');
  });

  test('a latest run launched elsewhere asks too when it fails, without the session stop', async () => {
    setup(relaySnapshot());
    // A run started over MCP is the newest run but not the session's run.
    const store = useStore({ recentRuns: [...recentRuns].reverse() });
    const rerender = await mountOld();
    current = relaySnapshot({}, { id: OLD, status: 'FAILED', summary: 'Milestone M3 failed.' });
    await rerender();
    expect(drawer().props.owner).toBe('decision');
    const panel = find((node) => node.type === FailedRunDecisionPanel);
    expect(panel.props.runId).toBe(OLD);
    expect(panel.props.onStopAndReplan).toBeUndefined();
    await act(async () => { (panel.props.onRetry as (id: string) => void)(OLD); });
    expect(store.onChangeRun).toHaveBeenCalledWith(OLD, 'retry');
    const banner = find((node) => node.type === GuidedFailedBanner);
    expect(banner.props.onStopAndReplan).toBeUndefined();
    expect(banner.props.onRetry).toEqual(expect.any(Function));
  });

  test('the failed-run panel reads the shown run\'s diagnosis with each new event and reads the run again after a confirmed retry', async () => {
    setup(relaySnapshot());
    const store = useStore({ recentRuns: [...recentRuns].reverse() });
    const rerender = await mountOld();
    current = relaySnapshot({ events: [{ id: 41, kind: 'failure_diagnosis_completed' }] },
      { id: OLD, status: 'FAILED', summary: 'Milestone M3 failed.' });
    await rerender();
    const panel = find((node) => node.type === FailedRunDecisionPanel);
    const binding = panel.props.diagnosis as FailureDiagnosisBinding;
    expect(binding).toMatchObject({ client: api, refreshKey: 41 });
    expect(panel.props.onStopAndReplan).toBeUndefined();
    await act(async () => { binding.onRetried(); });
    expect(store.onSelectRun).toHaveBeenLastCalledWith(OLD);
    expect(store.onChangeRun).not.toHaveBeenCalled();
  });

  test('diagnosis events of the same failure keep the failed-run panel mounted and a decision left for later', async () => {
    setup(relaySnapshot());
    useStore();
    const rerender = await mount();
    const failed = (updated_at: number, finished_at: number, events: Record<string, unknown>[] = []) =>
      relaySnapshot({ events }, { id: 'r1', status: 'FAILED', summary: 'Milestone M1 failed.', updated_at, finished_at });
    current = failed(50, 50);
    await rerender();
    const key = find((node) => node.type === FailedRunDecisionPanel).key;
    // Every logged event moves the run's updated_at; a chat turn must not remount the panel and close its dialog.
    current = failed(61, 50, [{ id: 42, kind: 'failure_chat_turn' }]);
    await rerender();
    const panel = find((node) => node.type === FailedRunDecisionPanel);
    expect(panel.key).toBe(key);
    expect((panel.props.diagnosis as FailureDiagnosisBinding).refreshKey).toBe(42);
    // "Later" holds through the diagnosis events of the same failure...
    await act(async () => { (panel.props.onLater as () => void)(); });
    current = failed(70, 50, [{ id: 43, kind: 'failure_diagnosis_completed' }]);
    await rerender();
    expect(has((node) => node.type === FailedRunDecisionPanel)).toBe(false);
    // ...and a new failure after a retry asks again.
    current = failed(90, 88, [{ id: 60, kind: 'run_failed' }]);
    await rerender();
    expect(find((node) => node.type === FailedRunDecisionPanel).key).not.toBe(key);
  });

  test('an older run that failed offers no stop and none of the current run\'s banners', async () => {
    setup(relaySnapshot());
    useStore();
    const rerender = await mountOld();
    current = relaySnapshot({}, { id: OLD, status: 'FAILED', summary: 'Old failure' });
    await rerender();
    expect(overview().props.onStop).toBeUndefined();
    expect(has((node) => node.type === GuidedFailedBanner)).toBe(false);
    expect(has((node) => node.type === FailedRunDecisionPanel)).toBe(false);
    current = relaySnapshot({}, { id: OLD, status: 'PAUSED' });
    await rerender();
    expect(has((node) => node.props.className === 'guided-workbench__paused')).toBe(false);
    expect(overview().props.snapshot).toBe(current);
  });

  test('an unexpectedly exited executor shows a dedicated recovery banner with the Resume action in EN and ZH', async () => {
    setup(relaySnapshot({}, { id: 'r1', status: 'PAUSED', summary: 'Recovered after unexpected executor exit' }));
    useStore();
    const rerender = await mount();
    const enBanner = find((node) => node.props.className === 'guided-workbench__paused');
    expect(renderToStaticMarkup(enBanner)).toContain(MESSAGES.en.guided.workbench.executorRecoveredBanner);
    expect(renderToStaticMarkup(enBanner)).toContain(MESSAGES.en.guided.workbench.resumeRun);

    // Also recognizes the latest executor_recovered event even if summary was customized, in Chinese.
    extra = { ...extra, locale: 'zh' };
    current = relaySnapshot(
      { events: [{ id: 12, kind: 'executor_recovered', message: 'Recovered after unexpected executor exit' }] },
      { id: 'r1', status: 'PAUSED', summary: '' },
    );
    await rerender();
    const zhBanner = find((node) => node.props.className === 'guided-workbench__paused');
    expect(renderToStaticMarkup(zhBanner)).toContain(MESSAGES.zh.guided.workbench.executorRecoveredBanner);
    expect(renderToStaticMarkup(zhBanner)).toContain(MESSAGES.zh.guided.workbench.resumeRun);
  });

  test.each([true, false, undefined])('forwards config_is_default=%s to the brainstorm step as configIsDefault', async (config) => {
    atStage('blueprint');
    api.getWorkspaceInfo = vi.fn(async () => ({
      path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false,
      ...(config === undefined ? {} : { config_is_default: config }),
    }));
    await mount();
    await act(async () => {});
    expect(brainstorm().props.configIsDefault).toBe(config === true);
  });

  test.each([false, true])('Sign-Off reloads the candidate and binds its reviewed SHA to the workspace (linked %s)', async linked => {
    const run = { id: 'r1', status: 'READY_FOR_FINAL_GATE' };
    setup(snapshot(run), 'signoff');
    const workspace = { path: '/repo', generation: 7 };
    const sha = 'b'.repeat(40);
    const limit = { warn: 2, stop: 4 };
    const usage = { invocations: 1, model_minutes: 1, rework: 0, reported_cost_usd: 1 };
    const unattended: RunSnapshot['unattended'] = {
      actions: [], merge_sha: sha, unresolved: [], usage, coverage: { reported: 1, total: 1 },
      limits: { invocations: limit, model_minutes: limit, rework: limit, reported_cost_usd: limit },
      remaining: { invocations: 3, model_minutes: 3, rework: 4, reported_cost_usd: 3 },
    };
    const send = vi.fn<typeof fetch>() .mockResolvedValueOnce(Response.json({ ...current, unattended }))
      .mockResolvedValueOnce(Response.json({ run_id: 'r1', approval: null }))
      .mockResolvedValueOnce(Response.json({ run_id: 'r1', merged_commit: sha }));
    const wire = new BatonApiClient('', send);
    wire.mode = 'local';
    api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace: linked ? { ...workspace, generation: 8 } : workspace }));
    api.withRunWorkspace = wire.withRunWorkspace.bind(wire);
    if (linked) extra.runWorkspace = workspace;
    extra.liveSnapshot = { ...current, unattended: { ...unattended, merge_sha: 'a'.repeat(40) } };
    const render = await mount();
    const panel = () => find(isSignOffPanel).props as unknown as GuidedSignOffPanelProps;
    const query = () => new URL(panel().summary.reportUrl, 'http://localhost').searchParams;
    expect(query().get('lang') ?? 'en').toBe('en');
    const before = panel().lineageLoader;
    extra.liveSnapshot = { ...current, unattended };
    await render();
    expect(panel().lineageLoader).not.toBe(before);
    extra.locale = 'zh';
    await render();
    expect(query().get('lang')).toBe('zh');
    expect(query().get('expected_workspace')).toBe(JSON.stringify(workspace));
    const lineage = await panel().lineageLoader!('r1');
    expect(lineage.unattended?.merge_sha).toBe(sha);
    await panel().approvalLoader!('r1');
    await panel().finalizer!('r1', { action: 'approve', reviewed_merge_sha: sha });
    expect(send.mock.calls.map(([path]) => path)).toEqual(['', '/approval', '/finalize'].map(suffix =>
      `/api/runs/r1${suffix}?expected_workspace=${encodeURIComponent(JSON.stringify(workspace))}`));
    expect(JSON.parse(String(send.mock.calls[2][1]?.body))).toEqual({ action: 'approve', note: '', reviewed_merge_sha: sha });
    send.mockResolvedValueOnce(Response.json({ battle_report_markdown: '中文战报' }));
    await expect(panel().reportFetcher!('r1', 'zh')).resolves.toBe('中文战报');
    expect(send.mock.calls[3][0]).toBe(panel().summary.reportUrl);
  });

  test('Sign-Off reads code changes only through a client that can read them', async () => {
    setup(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }), 'signoff');
    await mount();
    expect(find(isSignOffPanel).props.diffLoader).toBeUndefined();
    unmountAll();

    setup(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }), 'signoff');
    const diff = { run_id: 'r1', base_sha: 'a', head_sha: 'b', totals: { files: 0, additions: 0, deletions: 0 },
      files: [], milestones: [] };
    api.getRunDiff = vi.fn(async () => diff);
    await mount();
    const loader = find(isSignOffPanel).props.diffLoader as
      (runId: string, file?: string) => Promise<unknown>;
    await expect(loader('r1')).resolves.toBe(diff);
    await expect(loader('r1', 'src/a.ts')).resolves.toBe(diff);
    expect(api.getRunDiff).toHaveBeenNthCalledWith(1, 'r1', undefined);
    expect(api.getRunDiff).toHaveBeenNthCalledWith(2, 'r1', 'src/a.ts');
  });

  test.each([
    ['with line notes', LINE_NOTES],
    ['without line notes', undefined],
  ])('a revision requested %s keeps the overall note apart and gives Blueprint both', async (_name, notes) => {
    setup(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }), 'signoff');
    const context: StopAndReplanResult = { ok: true, status: 'SUPERSEDED', run_id: 'r1',
      failed_tasks: [], last_errors: {}, current_sha: 'abc', run_summary: '' };
    api.stopAndReplan = vi.fn(async () => context);
    await mount();
    const panel = find(isSignOffPanel);
    const request = panel.props.onRequestRevision as SignOffRevisionHandler;
    await act(async () => {
      await expect(request({ runId: 'r1', prior_rfc: '# Original RFC', requested_changes: 'Add coverage',
        ...(notes ? { line_annotations: notes } : {}) })).resolves.toEqual(context);
    });
    expect(api.stopAndReplan).toHaveBeenCalledExactlyOnceWith('r1');
    const saved = stored.brainstorm as Record<string, unknown>;
    expect(saved.guided_revision).toBe(JSON.stringify({ run_id: 'r1', prior_rfc: '# Original RFC',
      requested_changes: 'Add coverage', ...(notes ? { line_annotations: notes } : {}) }));
    // The box can still hold a message for another plan. The server puts the request there once that plan is safe.
    expect(saved).not.toHaveProperty('guided_input');
  });

  test('says that a plan the server set aside is kept', async () => {
    setup(snapshot({ id: 'r1', status: 'RUNNING' }));
    await mount();
    const kept = () => Children.toArray(find((node) => String(node.props.className).includes('session-bar')).props.children as ReactNode)
      .includes(MESSAGES.en.guided.m3.session.keptDraft);
    expect(kept()).toBe(false);
    unmountAll();
    stored.kept_draft = stored.brainstorm;
    await mount();
    expect(kept()).toBe(true);
  });

  test('the page goes on with the run that a request in words has started', async () => {
    setup(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }), 'signoff');
    api.getRun = vi.fn(async (id: string) => snapshot({ id, status: 'RUNNING' })) as never;
    await mount();
    stored.active_run_id = 'r2';
    await act(async () => {
      (find(isSignOffPanel).props.onFinalized as GuidedSignOffPanelProps['onFinalized'])({ ok: true, run_id: 'r1', action: 'revise',
        status: 'SUPERSEDED', backup_tag: null, base_branch: 'main', base_head: null, revision_run_id: 'r2' });
    });
    expect(follow).toHaveBeenLastCalledWith('r2');
  });

  test('a stop the server refuses for this device leaves the run as it was', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    api.stopAndReplan = vi.fn().mockRejectedValue(new ApiError(403,
      'Starting runs from a paired device is disabled in Desktop Settings.', { code: 'REMOTE_LAUNCH_DISABLED' }));
    await mountAndConfirmStop();
    expect(find((node) => node.props.role === 'alert' && node.props.children === MESSAGES.en.guided.errors.remoteLaunchOff)).toBeTruthy();
    expect(elements(view).some((node) => node.props.children === 'Retry stop')).toBe(false);
    expect(stored.replan_pending).toEqual({ r1: null });
  });

  // The real sign-off hook runs inside the real workbench hook; only the DOM is left out, as everywhere here.
  test('a revision that fails before the stop is sent brings Sign-Off back with its line notes', async () => {
    setup(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }), 'signoff');
    const head = 'b'.repeat(40);
    const diff: RunDiffResponse = { run_id: 'r1', base_sha: 'a'.repeat(40), head_sha: head, milestones: [],
      totals: { files: 1, additions: 2, deletions: 0 },
      files: [{ path: 'src/app.ts', status: 'modified', binary: false, additions: 2, deletions: 0, priority: 4,
        reasons: [{ kind: 'routine' }], task_ids: [], milestone_ids: [], deferred: false, truncated: false,
        hunks: [{ old_start: 0, old_lines: 0, new_start: 1, new_lines: 2, header: '@@ -0,0 +1,2 @@', lines: [
          { type: 'add', old: null, new: 1, text: 'const a = 1;' }, { type: 'add', old: null, new: 2, text: 'const b = 2;' },
        ] }] }] };
    Object.assign(api, {
      getRunDiff: vi.fn(async () => diff),
      getLineageRun: vi.fn(async () => ({ run: { id: 'r1', status: 'READY_FOR_FINAL_GATE', parent_run_id: null,
        base_ref: 'main', start_sha: 'a'.repeat(40), result_sha: head }, events: [] })),
      stopAndReplan: vi.fn(),
    });
    let signOff: ReactNode = null;
    let signOffMounts = 0;
    function SignOff(props: GuidedSignOffPanelProps) {
      useEffect(() => { signOffMounts += 1; }, []);
      signOff = useGuidedSignOffView(props);
      return null;
    }
    // The page is mounted exactly while the workbench renders it, so leaving Sign-Off unmounts it.
    function Host() {
      view = useGuidedWorkbenchView({ locale: 'en', client: api, liveSnapshot: current, onFollowRun: follow,
        onResetSession: resetSpy });
      const panel = elements(view).find(isSignOffPanel);
      if (!panel) signOff = null;
      return panel ? createElement(SignOff, panel.props as unknown as GuidedSignOffPanelProps) : null;
    }
    await mountDom(createElement(Host));
    await act(async () => {});
    const signOffCopy = MESSAGES.en.guided.signOff;
    const viewer = () => elements(signOff).find((node) => node.type === SignoffDiffViewer) as
      ReactElement<SignoffDiffViewerProps> | undefined;
    const press = async (label: string) => {
      const node = elements(signOff).find((item) => item.type === Button && item.props.children === label);
      assert(node, `Expected button: ${label}`);
      await act(async () => { (node.props.onClick as () => void)(); });
    };
    expect(signOffMounts).toBe(1);
    expect(viewer()?.props.canAnnotate).toBe(true);
    await act(async () => {
      viewer()!.props.annotations.add({ path: 'src/app.ts', side: 'new', start: 1, end: 2,
        quote: '+const a = 1;\n+const b = 2;', text: 'Use one constant.' });
    });
    await act(async () => {
      viewer()!.props.annotations.add({ path: 'src/app.ts', side: 'new', start: 2, end: 2,
        quote: '+const b = 2;', text: '这一行要保留。' });
    });
    const notes = viewer()!.props.annotations.annotations;
    expect(notes.map(({ text }) => text)).toEqual(['Use one constant.', '这一行要保留。']);
    expect(JSON.parse(window.localStorage.getItem(draftKey('/repo', 'r1'))!)).toEqual({ head_sha: head, annotations: notes });

    // stopAndReplan turns busy first, so Sign-Off leaves the screen while the session is read.
    const read = deferred<GuidedSession>();
    vi.mocked(api.getGuidedSession).mockReturnValueOnce(read.promise);
    await press(signOffCopy.revise);
    await press(signOffCopy.reviseSubmit);
    expect(elements(view).some(isSignOffPanel)).toBe(false);
    expect(signOff).toBeNull();

    await act(async () => { read.reject(new Error('session read failed')); });
    await act(async () => {});
    expect(api.stopAndReplan).not.toHaveBeenCalled();
    expect(find((node) => node.props.role === 'alert').props.children).toBe('session read failed');
    expect(signOffMounts).toBe(2);
    expect(viewer()?.props.canAnnotate).toBe(true);
    expect(viewer()?.props.annotations.annotations).toEqual(notes);
    const actions = elements(signOff).find((node) => node.props.className === 'guided-sign-off__actions');
    assert(actions, 'Expected the sign-off action bar');
    expect(renderToStaticMarkup(actions)).toContain(signOffCopy.diff.notesTitle(2));
    expect(JSON.parse(window.localStorage.getItem(draftKey('/repo', 'r1'))!).annotations).toEqual(notes);
  });

  describe('live output of the call a task or milestone runs', () => {
    const quiet: LiveOutputChunk = { call: null, running: false, available: false, offset: 0, text: '', eof: true, reset: false,
      capped: false };
    const liveOutputs = () => elements(view).filter((node) => node.type === LiveCallOutput) as
      unknown as ReactElement<LiveCallOutputProps>[];
    /** The live output inside the drawer panel that is in front; a hidden panel does not count. */
    const liveOutputIn = (panel: 'task' | 'node') => {
      const shown = shownPanel(panel);
      assert(shown, `Expected the ${panel} panel in front`);
      return elements(shown.props.children as ReactNode).find((node) => node.type === LiveCallOutput) as
        ReactElement<LiveCallOutputProps> | undefined;
    };
    const withLiveOutput = () => {
      const getRunLiveOutput = vi.fn<BatonApiClient['getRunLiveOutput']>().mockResolvedValue(quiet);
      api.getRunLiveOutput = getRunLiveOutput;
      return getRunLiveOutput;
    };

    test.each(['RUNNING', 'REVIEWING'])('the drawer of a task that is %s follows its current call', async (status) => {
      setup(plannedSnapshot(status));
      const getRunLiveOutput = withLiveOutput();
      await mount();
      expect(liveOutputs()).toEqual([]);

      await select({ kind: 'node', id: 'live-task-T2' }, 'task');
      const output = liveOutputIn('task');
      assert(output, 'Expected the live output in the task drawer');
      expect(liveOutputs()).toEqual([output]);
      expect(output.props).toMatchObject({ mode: 'target', enabled: true, locale: 'en' });
      // Mounting reads nothing here: the component under test is not rendered by this probe.
      expect(getRunLiveOutput).not.toHaveBeenCalled();
      await expect(output.props.load(12, true)).resolves.toBe(quiet);
      expect(getRunLiveOutput).toHaveBeenCalledExactlyOnceWith('r1', { target: 'T2', offset: 12, raw: true });
    });

    test.each(['PENDING', 'PASSED', 'GATE_CHECKING', 'FAILED'])('the drawer of a task that is %s has no live output', async (status) => {
      setup(plannedSnapshot(status));
      withLiveOutput();
      await mountSelected({ kind: 'node', id: 'live-task-T2' }, 'task');
      expect(find((node) => node.type === NodeDetailDrawer).props.taskId).toBe('T2');
      expect(liveOutputs()).toEqual([]);
    });

    test('the live output leaves the drawer when the task stops running and returns for its review', async () => {
      setup(plannedSnapshot('RUNNING'));
      withLiveOutput();
      const rerender = await mountSelected({ kind: 'node', id: 'live-task-T2' });
      const first = liveOutputIn('task');
      assert(first, 'Expected the live output while the task runs');

      current = plannedSnapshot('GATE_CHECKING');
      await rerender();
      expect(liveOutputs()).toEqual([]);
      current = plannedSnapshot('REVIEWING');
      await rerender();
      // The same task: the view keeps its identity, so only the status decides whether it is there.
      expect(liveOutputIn('task')?.key).toBe(first.key);
      current = plannedSnapshot('PASSED');
      await rerender();
      expect(liveOutputs()).toEqual([]);
    });

    test('each task gets its own view, and a task hidden behind a decision is not read', async () => {
      const decision: OpenDecision = { decision_id: 'task-1', decision_kind: 'task_scope_amendment', milestone_id: 'M1',
        task_id: 'T1', candidate_sha: 'task-sha' };
      setup({
        ...relaySnapshot({ tasks: [{ id: 'T1', milestone_id: 'M1', status: 'WAITING_HUMAN' },
          { id: 'T2', milestone_id: 'M1', status: 'RUNNING' }, { id: 'T3', milestone_id: 'M1', status: 'REVIEWING' }] },
        { id: 'r1', status: 'WAITING_HUMAN' }), approval_policy: { version: 1, preset: 'step_by_step',
          gates: ['task_scope_amendment', 'milestone_amendment', 'milestone_signoff', 'final_merge'] },
        open_decisions: [decision],
      } as RunSnapshot);
      const getRunLiveOutput = withLiveOutput();
      await mountSelected({ kind: 'node', id: 'live-task-T2' });
      // The decision stays in front; the task panel behind it is hidden, so its output is not read.
      expect(drawer().props.owner).toBe('decision');
      expect(shownPanel('task')).toBeUndefined();
      const hidden = liveOutputs();
      expect(hidden).toHaveLength(1);
      expect(hidden[0].props.enabled).toBe(false);

      await select({ kind: 'node', id: 'live-task-T3' });
      const other = liveOutputs();
      expect(other).toHaveLength(1);
      expect(other[0].key).not.toBe(hidden[0].key);
      await other[0].props.load(0, false);
      expect(getRunLiveOutput).toHaveBeenCalledExactlyOnceWith('r1', { target: 'T3', offset: 0, raw: false });
    });

    test('the drawer of a running milestone follows its current call; a milestone that is not running has none', async () => {
      setup(plannedSnapshot('PASSED'));
      const getRunLiveOutput = withLiveOutput();
      const rerender = await mountSelected({ kind: 'node', id: 'live-ms-M1' }, 'node');
      const output = liveOutputIn('node');
      assert(output, 'Expected the live output in the milestone drawer');
      expect(liveOutputs()).toEqual([output]);
      expect(output.props).toMatchObject({ mode: 'target', enabled: true, locale: 'en' });
      await output.props.load(40, false);
      expect(getRunLiveOutput).toHaveBeenCalledExactlyOnceWith('r1', { target: 'M1', offset: 40, raw: false });

      for (const status of ['PENDING', 'PASSED', 'FAILED']) {
        current = { ...plannedSnapshot('PASSED'), milestones: [{ id: 'M1', title: 'Core', status }] };
        await rerender();
        expect(find((node) => node.type === RelayNodePanel).props.node).toMatchObject({ id: 'live-ms-M1' });
        expect(liveOutputs()).toEqual([]);
      }
    });

    test('a client without live output leaves both drawers and the dock as they were', async () => {
      setup(plannedSnapshot('RUNNING'));
      expect(api.getRunLiveOutput).toBeUndefined();
      await mountSelected({ kind: 'node', id: 'live-task-T2' }, 'task');
      expect(liveOutputs()).toEqual([]);
      await select({ kind: 'node', id: 'live-ms-M1' }, 'node');
      expect(liveOutputs()).toEqual([]);
      expect(find((node) => node.type === BottomDock).props.loadLiveOutput).toBeUndefined();
    });

    test('the dock asks for the live output of one call of the shown run', async () => {
      setup(plannedSnapshot('RUNNING'));
      const getRunLiveOutput = withLiveOutput();
      await mount();
      const { loadLiveOutput } = find((node) => node.type === BottomDock).props as Pick<BottomDockProps, 'loadLiveOutput'>;
      assert(loadLiveOutput, 'Expected the dock to get the live loader');
      await expect(loadLiveOutput(412, 0, false)).resolves.toBe(quiet);
      await loadLiveOutput(412, 96, true);
      expect(getRunLiveOutput.mock.calls).toEqual([
        ['r1', { call: 412, offset: 0, raw: false }], ['r1', { call: 412, offset: 96, raw: true }],
      ]);
    });
  });

  describe('how much work an open decision holds up', () => {
    const blocking: Record<string, BlockedScope> = {
      'task-1': { in_milestone: 3, later_milestones: 2, later_tasks: 7 },
      'milestone-1': { in_milestone: 0, later_milestones: 1, later_tasks: 4 },
    };
    const task: OpenDecision = { decision_id: 'task-1', decision_kind: 'task_scope_amendment', milestone_id: 'M1',
      task_id: 'T1', candidate_sha: 'task-sha' };
    const milestone: OpenDecision = { ...task, decision_id: 'milestone-1', task_id: null, decision_kind: 'milestone_amendment' };
    const waiting = (open: OpenDecision, extra: Partial<RunSnapshot> = {}): RunSnapshot => ({
      ...relaySnapshot({ tasks: [{ id: 'T1', milestone_id: 'M1', status: open.task_id ? 'WAITING_HUMAN' : 'PASSED' }] },
        { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Choose' }),
      approval_policy: { version: 1, preset: 'step_by_step',
        gates: ['task_scope_amendment', 'milestone_amendment', 'milestone_signoff', 'final_merge'] },
      open_decisions: [open], ...extra,
    });

    test('the task decision and the run decision card get the counts of the snapshot', async () => {
      setup(waiting(task, { decision_blocking: blocking }));
      await mount();
      expect(shownPanel('decision')).toBeDefined();
      expect(find((node) => node.type === GuidedDecisionDrawer).props).toMatchObject({
        decisionId: 'task-1', decisionBlocking: blocking,
      });
      unmountAll();

      setup(waiting(milestone, { decision_blocking: blocking }));
      await mount();
      expect(shownPanel('decision')).toBeDefined();
      expect(find((node) => node.type === RunDecisionPanel).props).toMatchObject({
        decisionId: 'milestone-1', decisionBlocking: blocking,
      });
    });

    test('a snapshot without the counts shows both decisions as before', async () => {
      setup(waiting(task));
      await mount();
      const drawerProps = find((node) => node.type === GuidedDecisionDrawer).props;
      expect(drawerProps.decisionId).toBe('task-1');
      expect(drawerProps.decisionBlocking).toBeUndefined();
      unmountAll();

      setup(waiting(milestone));
      await mount();
      const panelProps = find((node) => node.type === RunDecisionPanel).props;
      expect(panelProps.decisionId).toBe('milestone-1');
      expect(panelProps.decisionBlocking).toBeUndefined();
    });
  });

  describe('archiving and unarchiving runs', () => {
    const pausedRun = (id = 'r1', archived_at: number | null = null) =>
      relaySnapshot({}, { id, status: 'PAUSED', archived_at });

    test.each([
      ['history', 'archive', 'success'], ['history', 'unarchive', 'failure'],
      ['generation', 'archive', 'failure'], ['workspace', 'unarchive', 'success'],
    ])('switching %s isolates the pending %s request (%s)', async (change, action, result) => {
      const archivedAt = action === 'archive' ? null : 5;
      setup(pausedRun('r1', archivedAt));
      const first = deferred<unknown>(), second = deferred<unknown>();
      const request = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
      const onToast = vi.fn(), onRunArchivedChange = vi.fn();
      api[action === 'archive' ? 'archiveRun' : 'unarchiveRun'] = request;
      const here = { path: '/repo', generation: 7 };
      useStore({ runWorkspace: here, onToast, onRunArchivedChange });
      const rerender = await mount();
      const switchTo = async (other: boolean) => {
        if (change === 'history') {
          const id = other ? OLD : 'r1';
          await selectHistory(id);
          current = pausedRun(id, archivedAt);
        } else {
          const there = change === 'generation' ? { ...here, generation: 8 } : { ...here, path: '/other' };
          extra = { ...extra, runWorkspace: other ? there : here };
        }
        await rerender();
      };
      const button = () => find(node => node.props[`data-${action}-run`] === current.run?.id);
      const click = () => act(async () => { (button().props.onClick as () => void)(); });
      await click();
      expect(button().props.disabled).toBe(true);
      await switchTo(true);
      expect(button().props.disabled).toBeFalsy();
      await click();
      await switchTo(false);
      expect(button().props.disabled).toBe(true);
      await click();
      expect(request).toHaveBeenCalledTimes(2);
      await switchTo(true);
      await act(async () => { if (result === 'success') first.resolve({}); else first.reject(new Error('Old failure')); });
      expect(button().props.disabled).toBe(true);
      expect(onToast).not.toHaveBeenCalled();
      expect(onRunArchivedChange).toHaveBeenCalledTimes(result === 'success' ? 1 : 0);
      await act(async () => second.resolve({}));
      expect(button().props.disabled).toBeFalsy();
      expect(onToast).toHaveBeenCalledOnce();
      expect(onRunArchivedChange).toHaveBeenCalledTimes(result === 'success' ? 2 : 1);
    });

    test.each([[null, false], [undefined, true]] as const)(
      'an archive timestamp of %s overrides history only when explicitly provided', async (archived_at, expected) => {
        setup(relaySnapshot({}, { id: 'r1', status: 'PAUSED', archived_at }));
        useStore({ recentRuns: [{ ...recentRuns[0], status: 'PAUSED', archived_at: 123 }] });
        await mount();
        expect(has(node => node.props['data-archived-banner'] === 'true')).toBe(expected);
        expect(has(node => node.props.className === 'guided-workbench__paused')).toBe(!expected);
      },
    );

    test('archiveable run shows Archive button and calls archiveRun with toast and refresh', async () => {
      setup(relaySnapshot({}, { id: 'r1', status: 'PAUSED' }));
      const archiveRun = vi.fn(async () => ({
        ok: true as const, run_id: 'r1', status: 'PAUSED', archived_at: 1797050123,
      }));
      const onToast = vi.fn();
      const onRunArchivedChange = vi.fn();
      api = { ...api, archiveRun } as unknown as BatonApiClient;
      extra = { onToast, onRunArchivedChange };

      await mount();
      const button = find((node) => node.type === 'button' && node.props['data-archive-run'] === 'r1');
      await act(async () => { (button.props.onClick as () => void)(); });

      expect(archiveRun).toHaveBeenCalledWith('r1');
      expect(onRunArchivedChange).toHaveBeenCalledTimes(1);
      expect(onToast).toHaveBeenCalledWith(MESSAGES.en.guided.inbox.archivedToast, 'ok');
      expect(follow).toHaveBeenCalledWith('r1');
    });

    test('sign-off shows the same single archived banner', async () => {
      setup(relaySnapshot({}, { id: 'r1', status: 'READY_FOR_FINAL_GATE', archived_at: 1797050123, archive_reason: 'External handoff' }), 'signoff');
      api.unarchiveRun = vi.fn();
      await mount();
      expect(find(isSignOffPanel).props.archived).toBe(true);
      const banners = elements(view).filter((node) => node.props['data-archived-banner'] === 'true');
      expect(banners).toHaveLength(1);
      const html = renderToStaticMarkup(banners[0]);
      expect(html).toContain('External handoff');
      expect(html).toContain('data-unarchive-run="r1"');
    });

    test('archived run shows read-only banner with Unarchive action and suppresses paused banner', async () => {
      setup(relaySnapshot({}, { id: 'r1', status: 'PAUSED', archived_at: 1797050123, archive_reason: 'External handoff' }));
      const unarchiveRun = vi.fn(async () => ({ ok: true as const, run_id: 'r1', status: 'PAUSED', archived_at: null, }));
      const onToast = vi.fn();
      const onRunArchivedChange = vi.fn();
      api = { ...api, archiveRun: vi.fn(), unarchiveRun } as unknown as BatonApiClient;
      extra = { onToast, onRunArchivedChange };

      await mount();
      const banner = find((node) => node.props['data-archived-banner'] === 'true');
      expect(banner.props.children).toBeTruthy();
      expect(elements(view).some((node) => node.props['data-archive-run'] === 'r1')).toBe(false);
      expect(elements(view).some((node) => node.props.className === 'guided-workbench__paused')).toBe(false);
      expect(overview().props.onStop).toBeUndefined();

      const unarchiveButton = find((node) => node.type === 'button' && node.props['data-unarchive-run'] === 'r1');
      await act(async () => { (unarchiveButton.props.onClick as () => void)(); });

      expect(unarchiveRun).toHaveBeenCalledWith('r1');
      expect(onRunArchivedChange).toHaveBeenCalledTimes(1);
      expect(onToast).toHaveBeenCalledWith(MESSAGES.en.guided.inbox.unarchivedToast, 'ok');
    });

    test.each(['archive', 'history', 'workspace'])('a stop confirmation cannot survive a change to %s', async (change) => {
      const paused = pausedRun();
      setup(paused);
      useStore({ runWorkspace: { path: '/repo', generation: 7 } });
      const rerender = await mount();
      const confirming = () => has(node => node.props['data-confirm-open'] === 'true');
      await act(async () => { (overview().props.onStop as () => void)(); });
      expect(confirming()).toBe(true);
      if (change === 'archive') current = pausedRun('r1', 9);
      else if (change === 'history') {
        await selectHistory(OLD);
        current = pausedRun(OLD);
      } else extra = { ...extra, runWorkspace: { path: '/repo', generation: 8 } };
      await rerender();
      expect(confirming()).toBe(false);
      if (change === 'history') await selectHistory('r1');
      current = paused;
      await rerender();
      expect(confirming()).toBe(false);
      expect(overview().props.onStop).toBeTypeOf('function');
    });
  });
});

describe('startReplannedRevision with line notes', () => {
  const payload: LaunchPayload = {
    launch_request_id: 'revision-key', rfc_markdown: '# Revised RFC', mode: 'overnight', preset: null,
    lineup: { roles: readyTeam.roles, model_overrides: {} },
  };
  const sent = (...words: string[]) => [...words, 'Revised blueprint:\n\n# Revised RFC'].join('\n\n');

  function revisionSession(lineAnnotations?: string, requested = 'Add coverage'): GuidedSession {
    const session = buildSession();
    session.active_stage = 'blueprint';
    session.workflow.guided_pending_launch = { ...payload };
    session.brainstorm.replan_contexts = { r1: JSON.stringify({ ok: true, status: 'SUPERSEDED', run_id: 'r1',
      failed_tasks: [], last_errors: {}, current_sha: 'abc', run_summary: '' }) };
    session.brainstorm.guided_revision = JSON.stringify({ run_id: 'r1', prior_rfc: '# Original RFC',
      requested_changes: requested, ...(lineAnnotations ? { line_annotations: lineAnnotations } : {}) });
    return session;
  }

  test.each([
    ['has the compiled notes before the blueprint', LINE_NOTES, undefined, sent('Add coverage', LINE_NOTES)],
    ['is unchanged without notes', undefined, undefined, sent('Add coverage')],
    ['keeps an inline label', 'Near the Revised blueprint: string', undefined, sent('Add coverage', 'Near the Revised blueprint: string')],
    // The server takes what follows the first marker as the blueprint, and any device can save these two fields.
    ['brings no other blueprint', 'Revised blueprint:', 'Shorter.\n\nRevised blueprint:\r\n\r\n# Other',
      sent('Shorter.\n\nRevised blueprint: \r\n\r\n# Other', 'Revised blueprint: ')],
  ])('the note sent with the revision %s', async (_name, notes, requested, expected) => {
    const session = revisionSession(notes, requested);
    const requestChanges = vi.fn(async () => ({ run_id: 'r1', status: 'SUPERSEDED', revision_run_id: 'r2' }));
    const client = { getGuidedSession: vi.fn(async () => structuredClone(session)), requestChanges } as unknown as BatonApiClient;
    await expect(startReplannedRevision(client, 'r1', payload)).resolves.toBe('r2');
    expect(requestChanges.mock.calls.map((call: unknown[]) => call.slice(0, 2))).toEqual([['r1', expected]]);
  });

  test.each([
    ['the note with its notes', sent('Add coverage', LINE_NOTES), true],
    ['the note without its notes', sent('Add coverage'), false],
  ])('after a lost answer, a parent that recorded %s is recognised only when it matches', async (_name, message, recovered) => {
    const session = revisionSession(LINE_NOTES);
    const requestChanges = vi.fn(async () => { throw new ApiError(502, 'Response lost'); });
    const saveGuidedSession = vi.fn(async (patch: GuidedSessionPatch) =>
      merge(structuredClone(session) as unknown as Record<string, unknown>, patch as Record<string, unknown>));
    const client = {
      getGuidedSession: vi.fn(async () => structuredClone(session)), requestChanges, saveGuidedSession,
      listLineageRuns: vi.fn(async () => [{ id: 'r2', parent_run_id: 'r1' }]),
      getLineageRun: vi.fn(async (id: string) => id === 'r2'
        ? { run: { id: 'r2', parent_run_id: 'r1' }, events: [] }
        : { run: { id: 'r1', parent_run_id: null }, events: [
          { kind: 'revision_requested', message, payload: { revision_run_id: 'r2' } },
        ] }),
    } as unknown as BatonApiClient;
    const result = startReplannedRevision(client, 'r1', payload);
    if (recovered) {
      await expect(result).resolves.toBe('r2');
      expect(saveGuidedSession).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ active_run_id: 'r2' }), undefined);
    } else {
      await expect(result).rejects.toThrow('Response lost');
      expect(saveGuidedSession).not.toHaveBeenCalled();
    }
  });
});

describe('entering Blueprint from a ready project', () => {
  const { mount } = createPhase31Harness();
  const { readiness, session, lineup: { firstUse } } = MESSAGES.en.guided.m3;
  const stage = expect.objectContaining({ active_stage: 'blueprint' });

  async function enter(action: 'auto' | 'accept' | 'manual' | 'folder' = 'auto') {
    const { api, client, profiles, workspace } = server();
    api.getWorkspaceInfo.mockResolvedValue({ ...workspaceInfo, branch: 'main', ...workspace });
    await api.saveGuidedSession({ workspace_path: action === 'folder' ? null : '/repo' });
    const first = action === 'accept' || action === 'manual';
    if (first) profiles.last_used = null;
    const receipt = deferred<void>();
    const save = api.saveGuidedSession.getMockImplementation()!;
    api.saveGuidedSession.mockClear().mockImplementationOnce(async patch => {
      await receipt.promise;
      return save(patch);
    });
    const container = await mount(client, 'en');
    if (first) await click(container, firstUse[action]);
    const toggle = () => act(async () => {
      container.find('button', node => node.className === 'readiness-capsule__pill')!.dispatchEvent(new Event('click', { bubbles: true }));
    });
    const step = () => container.find('*', node => node.className === 'guided-workbench__body')!.getAttribute('data-step');
    const writes = () => api.saveGuidedSession.mock.calls.map(([patch]) => patch);
    const fail = () => act(async () => receipt.reject(new Error('offline')));
    return { api, client, container, workspace, receipt, toggle, step, writes, fail };
  }

  test.each(['auto', 'folder'] as const)('a failed %s save is retried in place without a duplicate write', async action => {
    const { api, container, toggle, step, writes, fail } = await enter(action);
    api.saveGuidedSession.mockRejectedValueOnce(new Error('still offline'));
    await fail();
    for (const calls of [1, 2]) {
      expect([step(), drawer(container).open, writes().length]).toEqual(['setup', false, calls]);
      expect(container.textContent).not.toContain(readiness.checkingHint);
      expect(container.textContent).not.toContain(readiness.openSetup);
      await toggle();
      expect(drawer(container).open).toBe(true);
      await toggle();
      expect(writes()).toHaveLength(calls);
      await click(container, session.retrySave);
    }
    expect(step()).toBe('brainstorm');
    const folder = { workspace_path: '/repo' };
    expect(writes()).toEqual(action === 'folder' ? [folder, folder, folder, stage] : [stage, stage, stage]);
  });

  test.each([
    ['auto', false], ['auto', true], ['accept', false], ['accept', true], ['manual', false], ['manual', true],
  ] as const)('opening tools while %s saves joins the pending write (failure: %s)', async (action, fails) => {
    const { container, receipt, toggle, step, writes, fail } = await enter(action);
    for (let i = 0; i < 3; i++) await toggle();
    if (!fails && action !== 'manual') await click(container, MESSAGES.en.guided.setup.useLineup);
    expect([step(), writes()]).toEqual(['setup', [stage]]);
    if (fails) await fail();
    else await act(async () => receipt.resolve());
    if (fails || action === 'manual') {
      expect(drawer(container).open).toBe(true);
      await toggle();
      expect(container.textContent).not.toContain(readiness.openSetup);
      if (fails) await click(container, session.retrySave);
    }
    expect([step(), drawer(container).open, writes()]).toEqual(['brainstorm', false, fails ? [stage, stage] : [stage]]);
  });

  test.each(['closed again', 'still open', 'another path typed'])('tools opened while the folder saves hold the automatic step (%s)', async tools => {
    const { container, receipt, toggle, step, writes } = await enter('folder');
    const folder = { workspace_path: '/repo' };
    const path = () => propsOf(container.find('input', node => node.className === 'guided-setup__input')!);
    await toggle();
    if (tools === 'another path typed') {
      await act(async () => (path().onChange as (event: object) => void)({ target: { value: '/other' } }));
    }
    if (tools === 'closed again') await toggle();
    await act(async () => receipt.resolve());
    if (tools !== 'closed again') {
      expect([step(), drawer(container).open, writes()]).toEqual(['setup', true, [folder]]);
      await toggle();
    }
    if (tools === 'another path typed') {
      expect([step(), path().value, writes()]).toEqual(['setup', '/other', [folder]]);
      await toggle();
      await click(container, MESSAGES.en.guided.setup.resetPath);
      expect([step(), drawer(container).open, writes()]).toEqual(['setup', true, [folder]]);
      await toggle();
    }
    expect([step(), drawer(container).open, writes()]).toEqual(['brainstorm', false, [folder, stage]]);
  });

  test('a failed stage stays with its project when another folder is opened', async () => {
    const { api, client, container, workspace, toggle, step, fail } = await enter();
    const next = { path: '/next', generation: 4 };
    const info = { ...workspaceInfo, branch: 'main', ...next };
    const source = await api.getGuidedSession();
    client.browseWorkspace = vi.fn(async () => {
      api.getWorkspaceInfo.mockResolvedValue(info);
      api.getGuidedSession.mockResolvedValue({ ...source, workspace_path: next.path, workspace: next });
      return { cancelled: false, path: next.path, workspace: info };
    });
    await fail();
    api.saveGuidedSession.mockRejectedValueOnce(new Error('still offline'));
    await toggle();
    await click(container, MESSAGES.en.guided.setup.pickFolder);
    expect(client.browseWorkspace).not.toHaveBeenCalled();
    expect([step(), drawer(container).open]).toEqual(['setup', true]);
    await click(container, MESSAGES.en.guided.setup.pickFolder);
    expect(step()).toBe('brainstorm');
    expect(container.textContent).not.toContain(session.retrySave);
    const kept = [stage, workspace];
    expect(api.saveGuidedSession.mock.calls).toEqual([kept, kept, kept, [{ workspace_path: '/next' }, next], [stage, next]]);
  });

  test('a retry after a lost receipt asks for a reload, then enters from the saved stage', async () => {
    const { api, container, writes, step, fail } = await enter();
    await api.saveGuidedSession.getMockImplementation()!(writes()[0]);
    await fail();
    api.saveGuidedSession.mockRejectedValueOnce(new ApiError(409, 'Session updated elsewhere', { code: 'SESSION_CONFLICT' }));
    await click(container, session.retrySave);
    expect([step(), writes()]).toEqual(['setup', [stage, stage]]);
    expect(container.textContent).toContain(MESSAGES.en.guided.m3.launch.sessionConflict);
    await click(container, MESSAGES.en.guided.m3.brainstorm.reload);
    expect(container.textContent).not.toContain(MESSAGES.en.guided.m3.launch.sessionConflict);
    expect([step(), writes()]).toEqual(['brainstorm', [stage, stage]]);
  });

  test('reset drops the failed stage and enters with the fresh session', async () => {
    const { api, client, container, writes, step, fail } = await enter();
    await fail();
    client.resetGuidedSession = vi.fn(() => api.getGuidedSession());
    await click(container, session.reset);
    await click(container, session.confirmReset);
    expect([step(), writes()]).toEqual(['brainstorm', [stage, stage]]);
  });
});

describe('workbench and sign-off scroll containment CSS', () => {
  test('both stages, never the workbench root, are the container that moves the panel below the graph', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./GuidedWorkbench.css', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
    expect(css.match(/[^{}]*\{[^{}]*container: [^{}]*\}/g)?.map((rule) => rule.replace(/\/\*[\s\S]*?\*\//g, '').trim())).toEqual([
      '.guided-workbench__live,\n.guided-workbench__stage {\n  container: workbench / inline-size;\n}',
    ]);
    expect(css).toMatch(/@container workbench \(max-width: 899\.98px\) \{\n  \.guided-workbench__live-main \{/);
    expect(css).not.toMatch(/1099px|360px/);
  });

  test('clipping and scrollable containers establish position: relative for sr-only and hidden absolute children', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const workbenchCss = readFileSync(new URL('./GuidedWorkbench.css', import.meta.url), 'utf8');
    const diffCss = readFileSync(new URL('./SignoffDiffViewer.css', import.meta.url), 'utf8');
    const dockCss = readFileSync(new URL('./BottomDock.css', import.meta.url), 'utf8');

    const guidedApp = workbenchCss.match(/\.guided-app\s*\{[^}]*\}/)?.[0];
    const stage = workbenchCss.match(/\.guided-workbench__stage\s*\{[^}]*overflow-y:\s*auto[^}]*\}/)?.[0];
    const sessionBar = workbenchCss.match(/\.guided-workbench__session-bar\s*\{[^}]*\}/)?.[0];
    const diffCount = diffCss.match(/\.signoff-diff__count\s*\{[^}]*\}/)?.[0];
    const bottomDock = dockCss.match(/\.bottom-dock\s*\{[^}]*\}/)?.[0];

    for (const rule of [guidedApp, stage, sessionBar, diffCount, bottomDock]) {
      expect(rule).toBeTruthy();
      expect(rule).toContain('position: relative');
    }
  });
});
