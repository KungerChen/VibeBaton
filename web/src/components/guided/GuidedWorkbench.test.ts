import {
  act, Children, createElement, isValidElement, useEffect, useLayoutEffect, type ReactElement, type ReactNode, type RefObject,
} from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import {
  ApiError, BatonApiClient, RepairPlanChangedError, type ApiMode, type RepairSnapshot, type CliDriver, type GuidedSession, type GuidedSessionPatch,
  type OpenDecision, type RecommendedLineup, type RoleFallbackWarning, type RunHandoff, type RunHandoffsResponse,
  type RunDiffResponse, type RunSnapshot, type StopAndReplanResult, type UpdateRunApprovalPolicyResult, type WorkflowLineup,
  type BlockedScope, type CliScanEntry, type LiveOutputChunk, type NodeModelsResponse, type ReviewSeparationPreview, type WorkspaceInfo,
} from '../../api/client';
import { graphToFlow } from '../../engine/flowAdapter';
import { projectLiveRunCanvas, type LiveRunGraphView } from '../../engine/liveRunGraph';
import { MESSAGES } from '../../i18n/messages';
import { formatRoute, parseHash } from '../../lib/hashRoute';
import { dispatchLanding, registerLanding, setLandingNavigator, setLandingNotifier } from '../../lib/locationLanding';
import { clickNode, collectElements, deferred, elements, mount as mountDom, propsOf, unmountAll } from '../../testSupport/reactDom';
import type { LiveRunSnapshot, RunListItem } from '../../types/graph';
import { dispatchWorkspaceChanged, sameWorkspace, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import * as tools from '../settings/ProviderTools';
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
import type { BlueprintDraft, GuidedSessionState } from './useGuidedSession';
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

const FALLBACK_WARNING: RoleFallbackWarning = {
  code: 'role_fallback_only', role: 'tactical_planner', provider: 'claude_sub', fallback: 'codex_sub',
  reason: 'not_installed', login_cmd: 'claude auth login', api_key_env: null,
};

function snapshot(run: Record<string, unknown> | null, extra: Partial<LiveRunSnapshot> = {}): LiveRunSnapshot {
  return { run, milestones: [], tasks: [], events: [], quotas: [], ...extra };
}

test('walks setup -> brainstorm -> live -> signoff and stays on signoff', () => {
  expect(GUIDED_STEPS).toEqual(['setup', 'brainstorm', 'live', 'signoff']);
  expect(GUIDED_STEPS.map(nextStep)).toEqual(['brainstorm', 'live', 'signoff', 'signoff']);
});

test.each([
  [null, [undefined, null, '', 42]],
  ['signoff', ['READY_FOR_FINAL_GATE', 'COMPLETED', ' completed ']],
  ['live', ['PLANNING', 'RUNNING', 'WAITING_HUMAN', 'PAUSED', 'FAILED']],
] as const)('stepFromRun maps statuses to %s', (step, statuses) => {
  for (const status of statuses) expect(stepFromRun(status), String(status)).toBe(step);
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
    const stale = { ...attention, id: 3, message: 'Old question' };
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
    for (const driver of [{ auth_verified: false }, undefined, { keys_needed: [] }]) {
      expect(unverifiedProviderIds(readinessInput({ driver }))).toEqual(['codex']);
    }
    for (const input of [null, readinessInput({ ready: false }), readinessInput({ driver: { auth_verified: true } }),
      readinessInput({ driver: { keys_needed: ['DEEPSEEK_API_KEY'] } })]) {
      expect(unverifiedProviderIds(input)).toEqual([]);
    }
  });

  test('shows fallback warnings as a non-blocking notice after a launch', () => {
    const html = renderToStaticMarkup(createElement(LaunchWarningsNotice, { warnings: [FALLBACK_WARNING], locale: 'en' }));
    expect(html).toContain('role="status"');
    expect(html).toContain(MESSAGES.en.guided.m3.launch.fallbackTitle);
    expect(html).toContain('L1 Tactical Planner is using fallback OpenAI Codex because Claude Code is not ready.');
    expect(renderToStaticMarkup(createElement(LaunchWarningsNotice, { warnings: [], locale: 'en' }))).toBe('');
  });
});

function merge(base: Record<string, unknown>, patch: Record<string, unknown>): Record<string, unknown> {
  const record = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
  const result = { ...base };
  for (const [key, value] of Object.entries(patch)) {
    result[key] = record(value) && record(result[key]) ? merge(result[key], value) : value;
  }
  return result;
}

function buildSession(active_stage: GuidedSession['active_stage'] = 'build', active_run_id: string | null = 'r1'): GuidedSession {
  const lineup = { ready: true, roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {}, source: 'cli', notes_en: '', notes_zh: '' };
  return {
    schema_version: 1, active_stage, workspace_path: '/repo',
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '# Original RFC', selected_l0_model: null, has_online_draft: true },
    workflow: { mode: 'overnight', lineup: { roles: lineup.roles, model_overrides: {} }, preset: null,
      panel_enabled: false, launch_request_id: null, guided_selected_lineup: lineup },
    active_run_id, open_human_gate: null, open_drawer: null,
  };
}

const workspaceInfo = { path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false } satisfies WorkspaceInfo;
const codexDriver: CliDriver = {
  id: 'codex', name: 'Codex', tier: 'official', binary: 'codex', summary_en: '', summary_zh: '', prereq: [],
  install_cmd: [], login_cmd: [], official_url: '', command_template: [], version_cmd: [], provider_ids: ['codex'], env_keys: [],
};
const readyTeam: RecommendedLineup = {
  ready: true, roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {}, source: 'cli', notes_en: '', notes_zh: '',
};

const revisionPayload = (): LaunchPayload => ({
  launch_request_id: 'revision-key', rfc_markdown: '# Revised RFC', mode: 'overnight', preset: null,
  lineup: { roles: readyTeam.roles, model_overrides: {} },
});
const stopped = (run_summary = ''): StopAndReplanResult => ({
  ok: true, status: 'SUPERSEDED', run_id: 'r1', failed_tasks: [], last_errors: {}, current_sha: 'abc', run_summary,
});

/** What the wizard reports: the folder, one Codex tool and the team the scan recommends. */
function readinessInput({ ready = true, workspace, driver }: {
  ready?: boolean; workspace?: Partial<WorkspaceInfo>; driver?: Pick<CliScanEntry, 'auth_verified' | 'keys_needed'>;
} = {}): SetupReadinessInput {
  return {
    workspace: { ...workspaceInfo, ...workspace }, drivers: [codexDriver], scan: {
      drivers: [{ id: 'codex', status: ready ? 'ready' : 'missing', binary_path: null, version: null, prereq_missing: [],
        reason_en: '', reason_zh: '', ...driver }],
      http_api_keys_present: [], scanned_at: 1,
    }, recommended: ready ? readyTeam : { ready: false, roles: {}, source: 'cli', notes_en: '', notes_zh: '' },
  };
}

describe('GuidedWorkbench live interactions', () => {
  const localStudio = { local: true, onLab: false };
  const workspace = { path: '/repo', generation: 7 } as const;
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

  const localClient = (send: typeof fetch) => Object.assign(new BatonApiClient('', send), { mode: 'local' as const });
  const press = (node: ReactElement<Record<string, unknown>>) => act(async () => { (node.props.onClick as () => void)(); });
  const pressButton = (label: string) => press(find((node) => node.type === 'button' && node.props.children === label));

  async function mountAndConfirmStop(failure?: () => ApiError, details: { summary?: string } = {}) {
    if (failure) {
      setup(snapshot({ id: 'r1', status: 'FAILED', ...details }));
      api.stopAndReplan = vi.fn().mockRejectedValue(failure());
    }
    await mount();
    await act(async () => { (find((node) => node.type === GuidedFailedBanner).props.onStopAndReplan as () => void)(); });
    await press(find((node) => node.type === 'button' && node.props.className === 'guided-workbench__button guided-workbench__button--primary'));
  }

  async function mount(run?: LiveRunSnapshot | GuidedSession['active_stage'], props?: Partial<GuidedWorkbenchProps>,
    findTarget?: (selector: string) => Element | null) {
    if (run) setup(run);
    if (props) extra = { ...extra, ...props };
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
    return (next = current, changes?: Partial<GuidedWorkbenchProps>) => {
      current = next;
      if (changes) extra = { ...extra, ...changes };
      return render(createElement(Probe));
    };
  }

  function setup(run: LiveRunSnapshot | GuidedSession['active_stage'], stage: GuidedSession['active_stage'] = 'build'): void {
    if (typeof run === 'string') return setup(snapshot(run === 'signoff' ? { id: 'r1', status: 'READY_FOR_FINAL_GATE' } : null), run);
    vi.useFakeTimers();
    stored = buildSession(stage, run.run === null ? null : undefined);
    current = run;
    mode = undefined;
    extra = {};
    follow = vi.fn();
    resetSpy = vi.fn();
    api = {
      withRunWorkspace: vi.fn(() => api),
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

  function setupRevision() {
    setup(snapshot({ id: 'r1', status: 'SUPERSEDED' }), 'blueprint');
    stored.brainstorm.replan_contexts = { r1: JSON.stringify(stopped('Build failed')) };
  }

  /** The stop already answered, but the page closed before its context was saved. */
  function storeReturnedStop(status: 'FAILED' | 'SUPERSEDED' = 'FAILED') {
    setup(snapshot({ id: 'r1', status }), 'blueprint');
    const context = { ...stopped('failed'), last_errors: { T1: 'failed' } };
    stored.replan_pending = { r1: JSON.stringify({ run_id: 'r1', result: context }) };
    return context;
  }


  async function askReset() {
    await pressButton(MESSAGES.en.guided.m3.session.reset);
    return find((node) => node.type === 'button' && node.props.children === MESSAGES.en.guided.m3.session.confirmReset);
  }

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
    const wrongDock = vi.fn(() => 'done' as const);
    const dock = vi.fn(() => 'done' as const);
    const glossary = vi.fn(() => 'done' as const);
    const cleanup = [
      registerLanding('run.signoff.dock.relay', wrongDock),
      registerLanding('run.build.dock.relay', dock),
      registerLanding('overlay.glossary.term', glossary),
    ];
    try {
      const rerender = await mount(undefined, { onToast: toast, onRouteChange: replace, onRunLandingReady: ready });
      const state = { settingsBase: '#/run/r1/build' };
      Object.assign(window, { history: { state } });
      const requested = parseHash('#/run/r1/signoff?section=evidence&criterion=2&dock=relay&overlay=glossary&term=rfc');
      assert(requested.view === 'run');
      await rerender(current, { route: requested });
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
    const navigate = vi.fn();
    setLandingNavigator(navigate);
    const rerender = await mount(undefined, { onSelectRun: vi.fn() });

    await land('#/run/older/build?task=T2', rerender);
    expect(extra.onSelectRun).toHaveBeenCalledExactlyOnceWith('older');
    expect(navigate).not.toHaveBeenCalled();
    await rerender(relaySnapshot({ tasks }, { id: 'older', status: 'RUNNING' }));
    expect(find((node) => node.type === NodeDetailDrawer).props).toMatchObject({ runId: 'older', taskId: 'T2' });
    expect(api.saveGuidedSession).not.toHaveBeenCalled();

    navigate.mockClear();
    await land('#/run/r1/build?task=T1', rerender);
    expect(navigate).not.toHaveBeenCalled();
    await rerender(currentRun);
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
    api.getRecovery = vi.fn();
    api.withRunWorkspace = vi.fn(() => client);
    api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace }));
    const rerender = await mount(undefined, { onChangeRun: vi.fn() });
    const panel = find(node => node.type === FailedRunDecisionPanel);
    await act(async () => { (panel.props.onOpenRecovery as () => void)(); });
    const dialog = () => find(node => node.props.client === client && node.props.runId === 'r1' && !!node.props.onLater);
    const first = dialog();
    expect(api.withRunWorkspace).toHaveBeenCalledWith(workspace);
    await act(async () => { (first.props.onLater as () => void)(); });
    await land('#/run/r1/build?panel=failure', rerender);
    expect(dialog().type).toBe(first.type);
    await rerender(snapshot({ id: 'r2', status: 'RUNNING' }), { syncStatus: 'loading' });
    expect(dialog().key).toBe(first.key);
    expect(dialog().props.readingRun).toBe(true);
    await rerender(current, { runWorkspace: { ...workspace, generation: 8 } });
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
    const rerender = await mount(undefined, { onChangeRun: vi.fn() });
    const panel = () => find(node => node.type === FailedRunDecisionPanel);
    const open = () => act(async () => { (panel().props.onOpenRecovery as () => void)(); });
    await open();
    const dialog = find(node => node.type !== FailedRunDecisionPanel && node.props.runId === 'r1' && !!node.props.onLater);
    await rerender(failed(42));
    expect(has(node => node.type === dialog.type)).toBe(false);
    const markup = renderToStaticMarkup(createElement(FailedRunDecisionPanel,
      panel().props as unknown as Parameters<typeof FailedRunDecisionPanel>[0]));
    expect(markup).toContain('Gate timed out');
    expect(markup.match(/<button[^>]*aria-haspopup="dialog"[^>]*>/)?.[0]).toContain('disabled');
    await rerender(failed(null));
    expect(has(node => node.type === dialog.type)).toBe(false);
    await open();
    expect(has(node => node.type === dialog.type)).toBe(true);
    expect(extra.onChangeRun).not.toHaveBeenCalled();
  });

  test.each([true, false])('a failed run shows one banner with its own actions (recovery supported: %s)', async (supported) => {
    setup(snapshot({ id: 'r1', status: 'FAILED' }));
    if (supported) api.getRecovery = vi.fn();
    api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace: { ...workspace } }));
    const onChangeRun = vi.fn(async () => true);
    await mount(undefined, { onChangeRun });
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
    const summary = { setAttribute: vi.fn(), removeAttribute: vi.fn(), scrollIntoView: vi.fn() };
    const banner = { setAttribute: vi.fn(), removeAttribute: vi.fn(), scrollIntoView: vi.fn() };
    const targets: Record<string, unknown> = { '.failure-diagnosis': summary, '.guided-failed-banner': banner };
    const rerender = await mount(snapshot({ id: 'r1', status: 'FAILED' }), { onChangeRun: vi.fn() },
      selector => targets[selector] as Element ?? null);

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
    const rerender = await mount(snapshot({ id: 'r1', status: 'FAILED' }, { events }), { onChangeRun: vi.fn() });
    const failed = find((node) => node.type === FailedRunDecisionPanel).props.repair as ReturnType<typeof summarizeRepairFailures>;
    expect(failed).toEqual(summarizeRepairFailures(events));
    expect(failed.contract).toBe(1);
    expect(failed.nodes['task:T2']).toMatchObject({ unresolved: ['B001'], stopReason: 'budget_exhausted' });

    await rerender(snapshot({ id: 'r1', status: 'READY_FOR_FINAL_GATE' }, { events }));
    expect(find(isSignOffPanel).props.repair).toEqual(summarizeRepairFailures(events));
  });

  test('a legacy run hands a contract-less repair state, keeping the old retry form', async () => {
    const events = LEGACY_REPAIR_EVENTS as unknown as Record<string, unknown>[];
    await mount(snapshot({ id: 'r1', status: 'FAILED' }, { events }), { onChangeRun: vi.fn() });
    expect(find((node) => node.type === FailedRunDecisionPanel).props.repair).toEqual({ contract: null, nodes: {} });
  });

  const progress = (from: number, to: number) => Array.from({ length: to - from + 1 },
    (_, index) => ({ id: from + index, kind: 'progress' }));

  test('a full window reads the repair history only while a failure, the recovery dialog or sign-off shows it', async () => {
    const at = (status: string, last: number) => snapshot({ id: 'r1', status }, { events: progress(last - 199, last) });
    const head = [{ id: 1, kind: 'run_created', payload_json: '{"repair_contract":1}' },
      { id: 2, kind: 'repair_stopped', task_id: 'A', milestone_id: 'M1',
        payload_json: '{"reason":"budget_exhausted","repairs_used":2,"repair_limit":2,"unresolved":["B001"]}' }];
    const known = { contract: 1, nodes: {
      'task:A': { unresolved: ['B001'], repairsUsed: 2, repairLimit: 2, stopReason: 'budget_exhausted' } } };
    setup(at('RUNNING', 300));
    api.getRecovery = vi.fn();
    api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace: { ...workspace } }));
    const read = vi.mocked(api.getRun).mockImplementation(async () => ({ ...current, events: [...head, ...current.events] }));
    const rerender = await mount(undefined, { onChangeRun: vi.fn() });
    const show = async (status: string, last: number) => { await rerender(at(status, last)); };
    const repair = () => find((node) => 'repair' in node.props).props.repair;
    await show('RUNNING', 301);
    expect(read).not.toHaveBeenCalled();

    // Without run_created the live window cannot tell the contract, so nothing falls back to the legacy batch retry.
    // A failed read keeps the retry closed until the next event reads again; a late older answer is dropped.
    read.mockRejectedValueOnce(new Error('offline'));
    await show('FAILED', 301);
    expect(repair()).toBeNull();
    const late = deferred<RunSnapshot>();
    read.mockReturnValueOnce(late.promise);
    await show('FAILED', 302);
    await show('FAILED', 303);
    await act(async () => { late.resolve(at('FAILED', 302)); });
    expect(repair()).toEqual(known);
    expect(read.mock.calls).toEqual([['r1'], ['r1'], ['r1']]);

    // The same run ID behind another client is another run.
    const other = vi.fn(() => new Promise<RunSnapshot>(() => {}));
    await rerender(current, { runClient: { ...api, getRun: other } as unknown as BatonApiClient });
    expect(repair()).toBeNull();
    expect(other).toHaveBeenCalledOnce();
    await rerender(current, { runClient: api });

    // An open dialog keeps reading once the run moves on; after it closes nothing does.
    await act(async () => { (find((node) => node.type === FailedRunDecisionPanel).props.onOpenRecovery as () => void)(); });
    read.mockClear();
    await show('RUNNING', 304);
    expect(repair()).toEqual(known);
    await act(async () => { (find((node) => 'readingRun' in node.props).props.onLater as () => void)(); });
    await show('RUNNING', 305);
    expect(read).toHaveBeenCalledOnce();

    // Sign-Off stays mounted behind the Build it looks back on.
    await show('READY_FOR_FINAL_GATE', 306);
    const build = elements(view).filter((node) => node.props.className === 'guided-workbench__step-button')[1];
    await act(async () => { (build.props.onClick as () => void)(); });
    await show('READY_FOR_FINAL_GATE', 307);
    expect(find(isSignOffPanel).props.repair).toEqual(known);
    expect(read).toHaveBeenCalledTimes(3);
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
    const context = { ...stopped('Build failed'), failed_tasks: [{ id: 'T1', title: 'Check' }, { id: 'T2', title: '' }],
      last_errors: { T1: 'Tests failed\n  at line 4' } };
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
    setupRevision();
    const toast = vi.fn();
    const payload: LaunchPayload = {
      ...revisionPayload(),
      criterion_bindings: [{ criterion_index: 1, criterion_text: 'The revised check passes.',
        gate_commands: ['npm test'], source: 'human_edited' }],
    };
    stored.workflow.guided_pending_launch = { ...payload, ...(gates ? { approval_policy: gates } : {}), unattended };
    // The parent's team is the server's to keep. One taken for this revision has to be sent.
    if (fromLab) stored.workflow.lineup.remembered = false;
    const lineup = fromLab ? payload.lineup : undefined;
    const warnings = hasWarnings ? { warnings: [FALLBACK_WARNING] } : {};
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValue(Response.json({
      run_id: 'r1', status: 'SUPERSEDED', revision_run_id: 'r2', ...warnings,
    }));
    const wireClient = localClient(fetchImpl);
    const requestChanges = vi.spyOn(wireClient, 'requestChanges');
    api.requestChanges = wireClient.requestChanges.bind(wireClient);

    await mount(undefined, { onToast: toast });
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
    setup('blueprint');
    const toast = vi.fn();
    const payload: LaunchPayload = { launch_request_id: 'k', rfc_markdown: '# RFC', mode: 'overnight',
      preset: null, lineup: { roles: readyTeam.roles, model_overrides: {} } };
    const unattended = { confirmation: 'reviewed', use_recommended_limits: true, limits: { rework: { warn: 4, stop: 8 } } };
    stored.workflow.guided_pending_launch = JSON.stringify({ ...payload, unattended, approval_policy: ['final_merge'] });
    api.getGuidedSession = vi.fn(async () => ({ ...structuredClone(stored), workspace }));
    const send = vi.fn<typeof fetch>().mockResolvedValue(Response.json({ run_id: 'r2', recommendation_not_saved: warn }));
    const wire = localClient(send);
    api.withRunWorkspace = wire.withRunWorkspace.bind(wire);
    await mount(undefined, { onToast: toast });
    const result = await (brainstorm().props.api as GuidedBrainstormApi).startRun(payload);
    expect(result.run_id).toBe('r2');
    expect(toast).toHaveBeenCalledTimes(warn ? 1 : 0);
    if (warn) expect(toast).toHaveBeenCalledWith(MESSAGES.en.unattended.notSaved, 'err');
    expect(send.mock.calls[0][0]).toBe(`/api/runs/start?expected_workspace=${encodeURIComponent(JSON.stringify(workspace))}`);
    expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toEqual({ ...payload, unattended, approval_policy: ['final_merge'] });
  });

  test('a new launch previews its repair path in the loaded workspace and passes a 409 change back unchanged', async () => {
    setup('blueprint');
    const source = { path: '/repo', generation: 3 };
    api.getGuidedSession = vi.fn(async () => ({ ...structuredClone(stored), workspace: source }));
    const lineup: WorkflowLineup = { roles: { critical_executor: 'codex' }, model_overrides: { critical_executor: 'gpt-x@medium' } };
    const shown: RepairSnapshot = { version: 1, workspace: source, allow_repair_effort_step_up: true,
      lineup_digest: 'l', scenes_digest: 's', plans: {} };
    const changed = { ...shown, version: 2 };
    const fetchImpl = vi.fn<typeof fetch>() .mockResolvedValueOnce(Response.json({ repair_snapshot: shown }))
      .mockResolvedValueOnce(Response.json({ code: 'REPAIR_PLAN_CHANGED', error: 'changed', repair_snapshot: changed },
        { status: 409 }));
    const wire = localClient(fetchImpl);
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
    setupRevision();
    const payload = { ...revisionPayload(), allow_repair_effort_step_up: true,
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
    await mountAndConfirmStop(() => new ApiError(409, 'old run', { code: 'RUN_SUPERSEDED' }), { summary: 'failed' });
    expect(elements(view).some((node) => node.type === GuidedFailedBanner || node.type === GuidedDecisionDrawer)).toBe(false);
    await pressButton('Go to current run');
    expect(follow).toHaveBeenLastCalledWith('r2');
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(stored.active_run_id).toBe('r2');
  });

  test.each([false, true])('Go to current run follows the server selection only in the same workspace (switched: %s)', async switched => {
    setup(snapshot({ id: 'r1', status: 'SUPERSEDED' }));
    api.getRun = vi.fn(async () => snapshot({ id: 'r2', status: 'RUNNING' }));
    await mount();
    const reading = deferred<GuidedSession>();
    if (switched) api.getGuidedSession = vi.fn(() => reading.promise);
    else stored.active_run_id = 'r2';
    await pressButton('Go to current run');
    if (switched) {
      unmountAll(); // A project change unmounts the workspace-keyed workbench.
      await act(async () => { reading.resolve({ ...structuredClone(stored), active_run_id: 'r2' }); });
      expect(follow).not.toHaveBeenCalledWith('r2');
    } else {
      expect(api.getRun).toHaveBeenCalledWith('r2');
      expect(follow).toHaveBeenLastCalledWith('r2');
    }
    expect(api.saveGuidedSession).not.toHaveBeenCalled();
  });

  test('unmounting while stopAndReplan is awaiting does not follow the old run or save session', async () => {
    setup(snapshot({ id: 'r1', status: 'FAILED', summary: 'Build failed' }));
    const stop = deferred<StopAndReplanResult>();
    const context = { ...stopped('Build failed'), failed_tasks: [{ id: 'T1', title: 'Check' }],
      last_errors: { T1: 'Tests failed' } };
    api.stopAndReplan = vi.fn(() => stop.promise);
    await mountAndConfirmStop();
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
    setup(paused, stage);
    mode = 'local';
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
    await rerender(current, { liveSnapshot: { ...paused, unattended } });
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
    await rerender(current, { runWorkspace: { ...workspace, generation: 9 } });
    await act(async () => saving.resolve(unattended));
    expect(follow).toHaveBeenCalledTimes(1);
    await rerender(current, { liveSnapshot: { ...paused, unattended, telemetry: null } });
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
    await pressButton(label);
    expect(marked()).toBe(true);
    const notice = find(node => node.props['data-confirm-open'] === 'true');
    expect(renderToStaticMarkup(notice)).toContain('uncommitted changes in the takeover worktree');
  });

  test('a workspace switch during Resume does not follow the old workspace run', async () => {
    useStore(snapshot({ id: 'r1', status: 'PAUSED' }), { controlsBusy: true });
    const resuming = deferred<unknown>();
    api.controlRun = vi.fn(() => resuming.promise) as unknown as BatonApiClient['controlRun'];
    const rerender = await mount();
    const resume = () => find((node) => node.type === 'button' && node.props.children === MESSAGES.en.guided.workbench.resumeRun);
    expect(resume().props.disabled).toBe(true); // The overview already sent a request.
    await rerender(current, { controlsBusy: false });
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
    await mountAndConfirmStop(() => new ApiError(409, 'still settling', { code: 'STOP_PENDING' }));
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
    const context = storeReturnedStop();
    mode = 'local';
    const getRolesConfig = vi.fn(async () => ({ roles: {}, providers: {} }));
    Object.assign(api, { getRolesConfig });
    api.getRun = vi.fn(async () => current);
    api.stopAndReplan = vi.fn();
    await mount();
    expect(find((node) => node.type === 'section' && node.props['data-step'] === 'live')).toBeTruthy();
    expect(api.stopAndReplan).not.toHaveBeenCalled();
    expect(stored.replan_pending).toEqual({ r1: JSON.stringify({ run_id: 'r1', result: context }) });
    getRolesConfig.mockClear();
    current = snapshot({ id: 'r1', status: 'SUPERSEDED' });
    await act(async () => { vi.advanceTimersByTime(1500); });
    expect(find((node) => node.type === 'section' && node.props['data-step'] === 'brainstorm')).toBeTruthy();
    expect(getRolesConfig.mock.calls).toEqual([['defaults']]);
    expect(stored.replan_pending).toEqual({ r1: null });
    expect(replanContextFromSession(stored)).toEqual(context);
  });

  test('does not overwrite a newer active run when the previous stop finishes', async () => {
    storeReturnedStop();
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
    storeReturnedStop('SUPERSEDED');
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
    await mount(snapshot({ id: 'r1', status: 'RUNNING' }));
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
    api.getGuidedSession = vi.fn(async () => ({ ...buildSession(), workspace }));
    api.resetGuidedSession = vi.fn(async () => structuredClone(buildSession()));
    await mount();
    await press(await askReset());
    expect(api.resetGuidedSession).toHaveBeenCalledExactlyOnceWith(workspace);
    expect(resetSpy).toHaveBeenCalledTimes(1);
  });

  test('guards session writes in effects, selectRelay, and onReady while resetSession is in flight', async () => {
    setup(relaySnapshot());
    const pendingReset = deferred<GuidedSession>();
    api.resetGuidedSession = vi.fn(() => pendingReset.promise);
    const rerender = await mount();
    vi.mocked(api.saveGuidedSession).mockClear();

    const confirm = await askReset();

    let resetDone: Promise<unknown> | undefined;
    await act(async () => { resetDone = (confirm.props.onClick as () => unknown)() as Promise<unknown>; });
    expect(api.resetGuidedSession).toHaveBeenCalledTimes(1);

    // Trigger selectRelay while reset is in flight: must not throw 'Session is not ready to save'.
    await expect(select({ kind: 'node', id: 'live-task-T1' })).resolves.toBeUndefined();

    // Trigger live WAITING_HUMAN and READY_FOR_FINAL_GATE effects while reset is in flight.
    current = waitingOn(undefined, 'Approve?');
    await expect(rerender()).resolves.toBeUndefined();

    current = relaySnapshot({}, { id: 'r1', status: 'READY_FOR_FINAL_GATE' });
    await expect(rerender()).resolves.toBeUndefined();

    expect(api.saveGuidedSession).not.toHaveBeenCalled();

    const freshSession = buildSession('setup', null);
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
  const team: WorkflowLineup = { roles: readyTeam.roles, model_overrides: {} };
  const check = (lineup = team) => (brainstorm().props.checkReadiness as (team: WorkflowLineup) => Promise<boolean>)(lineup);
  function expectWizard(step: string, open: boolean, autoContinue = false) {
    expect(shownStep()).toBe(step);
    expect(sheet().props.open).toBe(open);
    expect(wizard()).toBeTruthy();
    expect(wizard().props.autoContinue).toBe(autoContinue);
  }
  const sharedLaunchResult = () => {
    expect(capsule().props.launchResult).toBeDefined();
    if (shownStep() === 'brainstorm') expect(brainstorm().props.launchResult).toBe(capsule().props.launchResult);
    return capsule().props.launchResult;
  };

  /** The wizard reports what it read; `recheck` stands in for reading the folder and scanning again. */
  const scanned = (input: SetupReadinessInput, recheck = vi.fn<SetupReadinessReport['recheck']>(async () => input)) => async () => {
    (wizard().props.onReadiness as (value: SetupReadinessReport) => void)({ input, checking: false, recheck });
    return input;
  };
  const report = async (...args: Parameters<typeof scanned>) => await act(scanned(...args));

  test('the rail marks the stage of the restored run among its three numbered steps', async () => {
    await mount(snapshot({ id: 'r1', status: 'RUNNING' }));
    const rail = find((node) => node.type === 'ol');
    const steps = elements(rail.props.children as ReactNode).filter((node) => node.type === 'li');
    // Children.toArray prefixes each key with ".$".
    expect(steps.map((step) => String(step.key).replace(/^\.\$/, ''))).toEqual(['brainstorm', 'live', 'signoff']);
    expect(steps.map((step) => step.props['aria-current'])).toEqual([undefined, 'step', undefined]);
  });

  test('a new session that is ready goes straight to Blueprint through the saved stage, without showing the wizard', async () => {
    await mount('setup');
    expectWizard('setup', false);
    expect(find((node) => node.props.role === 'status' && node.props.children === readinessCopy.checkingHint)).toBeTruthy();
    await report(readinessInput());
    expectWizard('setup', false, true);
    // autoContinue runs the wizard's own Continue, which hands its team to onReady.
    await act(async () => { (wizard().props.onReady as (team: RecommendedLineup) => void)(readyTeam); });
    expect(stored.active_stage).toBe('blueprint');
    expectWizard('brainstorm', false);
  });

  test('a retried first load that cannot read the profiles keeps waiting for the first-use consent', async () => {
    await mount('setup');
    for (const [state, shown] of [['failed', 'failed'], ['first', 'first'], ['failed', 'first'], ['configured', 'configured']]) {
      await act(async () => { (wizard().props.onFirstUseRead as (value: string) => void)(state); });
      expect(wizard().props.firstUse).toBe(shown);
    }
  });

  test.each(['saving the stage', 'restoring a draft'])('a session conflict while %s stops the wizard until the session is reloaded', async (writing) => {
    setup('setup');
    api.getGuidedSession = vi.fn(async () => ({ ...structuredClone(stored), revision: 3, workspace }));
    vi.mocked(api.saveGuidedSession).mockRejectedValueOnce(new ApiError(409, 'Session updated elsewhere', { code: 'SESSION_CONFLICT' }));
    await mount(undefined, { draftRecovery: new Map([['/repo', { guided_input: 'Unsent notes' }]]) });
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
    expectWizard('setup', false);
    expect([shows(sessionConflict), shows(readinessCopy.checkingHint), shows(readinessCopy.openSetup)]).toEqual([true, false, false]);

    await report(readinessInput(), vi.fn(async () => null));
    await act(async () => { (capsule().props.onRefresh as () => void)(); });
    expect(capsule().props.failed).toBe(true);
    await pressButton(MESSAGES.en.guided.m3.brainstorm.reload);
    expect(capsule().props.failed).toBe(false);
    expect(api.getGuidedSession).toHaveBeenCalledTimes(2);
    expect([shows(sessionConflict), shows(readinessCopy.checkingHint)]).toEqual([false, true]);
    expect(shows(MESSAGES.en.guided.m3.session.unsavedDraft)).toBe(true);
    await report(readinessInput());
    expect(wizard().props.autoContinue).toBe(true);
    await ready();
    expect([stored.active_stage, shownStep()]).toEqual(['blueprint', 'brainstorm']);
  });

  test('shows launch warnings on the live build after a successful launch', async () => {
    const rerender = await mount('blueprint', { onSelectRun: vi.fn() });
    await act(async () => {
      (brainstorm().props.onLaunched as (id: string, warnings?: readonly RoleFallbackWarning[]) => void)('r1', [FALLBACK_WARNING]);
    });
    expect(body().props['data-step']).toBe('live');
    const notice = find((node) => node.type === LaunchWarningsNotice);
    expect(notice.props.warnings).toEqual([FALLBACK_WARNING]);
    const html = renderToStaticMarkup(createElement(LaunchWarningsNotice,
      notice.props as Parameters<typeof LaunchWarningsNotice>[0]));
    expect(html).toContain('role="status"');
    expect(html).toContain(MESSAGES.en.guided.m3.launch.fallbackTitle);
    expect(html).toContain('L1 Tactical Planner is using fallback OpenAI Codex because Claude Code is not ready.');

    await land('#/run/older/build', rerender);
    expect(elements(view).some((node) => node.type === LaunchWarningsNotice)).toBe(false);
  });

  test('a session left on setup with something missing opens the wizard and names the reason on the capsule', async () => {
    await mount('setup');
    await report(readinessInput({ ready: false }));
    expectWizard('setup', true);
    expect(capsule().props.readiness).toEqual({ state: 'blocked', reasons: [{ code: 'no_team' }] });
    expect(sharedLaunchResult()).toMatchObject({ state: 'blocked', pendingCount: 1 });
    expect(stored.active_stage).toBe('setup');
  });

  test('turning red during Build never moves the stage back; the wizard opens only when asked', async () => {
    await mount(snapshot({ id: 'r1', status: 'RUNNING' }));
    await report(readinessInput({ workspace: { has_commits: false } }));
    expect(capsule().props.readiness).toEqual({ state: 'blocked', reasons: [{ code: 'no_commits' }] });
    expectWizard('live', false);
    await act(async () => { (capsule().props.onToggle as () => void)(); });
    expectWizard('live', true);
    // Continue inside the wizard during a run only closes it.
    await act(async () => { (wizard().props.onReady as (team: RecommendedLineup) => void)(readyTeam); vi.advanceTimersByTime(500); });
    expectWizard('live', false);
    expect(stored.active_stage).toBe('build');
    expect(api.saveGuidedSession).not.toHaveBeenCalled();
  });

  test('Blueprint with something missing opens the wizard on entry and blocks the launch with a linked reason', async () => {
    await mount('blueprint');
    expectWizard('brainstorm', false);
    expect(brainstorm().props.launchBlock).toBeNull();
    await report(readinessInput({ workspace: { is_git_repo: false, branch: null, has_commits: false } }));
    expectWizard('brainstorm', true);
    expect(brainstorm().props.launchBlock).toBe(readinessCopy.noGit);
    expect(sharedLaunchResult()).toMatchObject({ state: 'blocked', pendingCount: 1 });
    await pressButton(readinessCopy.hide);
    expectWizard('brainstorm', false);
    await act(async () => { (brainstorm().props.onOpenSetup as () => void)(); });
    expectWizard('brainstorm', true);
    await report(readinessInput());
    expect(brainstorm().props.launchBlock).toBeNull();
    expect(stored.active_stage).toBe('blueprint');
  });

  test('checks again on a manual refresh and right before a launch; only a blocked or failed check stops it', async () => {
    await mount('blueprint');
    // Like the real wizard, a successful recheck applies the fresh scan and reports it before resolving.
    const recheck = vi.fn<SetupReadinessReport['recheck']>(async () => null);
    recheck.mockImplementation(scanned(readinessInput(), recheck));
    await report(readinessInput(), recheck);
    expect(sharedLaunchResult()).toMatchObject({ state: 'ready', pendingCount: 0 });
    recheck.mockImplementationOnce(scanned(readinessInput({ ready: false }), recheck));
    expect(await act(() => check())).toBe(false);
    expect(recheck).toHaveBeenCalledOnce();
    expect(capsule().props.readiness).toEqual({ state: 'blocked', reasons: [{ code: 'no_team' }] });
    expect(sharedLaunchResult()).toMatchObject({ state: 'blocked', pendingCount: 1 });
    expect(await act(() => check())).toBe(true);
    expect(capsule().props.readiness).toEqual({ state: 'ready', reasons: [] });
    expect(sharedLaunchResult()).toMatchObject({ state: 'ready', pendingCount: 0 });
    // A tool the launched team uses is not ready: partly ready does not stop it; the server checks the team.
    expect(await act(() => check({ ...team, roles: { brainstorm_and_final_gate: 'claude_sub' } }))).toBe(true);
    recheck.mockResolvedValueOnce(null);
    expect(await act(() => check())).toBe(false);
    expect(capsule().props.failed).toBe(true);
    await report(readinessInput(), recheck);
    expect(brainstorm().props.launchBlock).toBe(readinessCopy.checkFailed);
    expect(sharedLaunchResult()).toMatchObject({ state: 'blocked', pendingCount: 1 });
    await act(async () => { (capsule().props.onRefresh as () => void)(); });
    expect(recheck).toHaveBeenCalledTimes(5);
    expect(capsule().props.failed).toBe(false);
    expect(sharedLaunchResult()).toMatchObject({ state: 'ready', pendingCount: 0 });
    const late = deferred<SetupReadinessInput>();
    recheck.mockReturnValueOnce(late.promise).mockResolvedValueOnce(null);
    await act(async () => {
      const stale = check();
      await check();
      late.resolve(readinessInput());
      expect(await stale).toBe(false);
    });
    await act(async () => { await (wizard().props.retryCheck as () => Promise<unknown>)(); });
    expect(capsule().props.failed).toBe(false);
    expect(sharedLaunchResult()).toMatchObject({ state: 'ready', pendingCount: 0 });
  });

  test.each(['held', 'released', 'changed', 'replaced'])('a full recheck while the workspace lock is %s', async phase => {
    const lockGuidedSessionRef: NonNullable<GuidedWorkbenchProps['lockGuidedSessionRef']> = { current: null };
    const rerender = await mount('blueprint', { lockGuidedSessionRef });
    const late = deferred<null>();
    await report(readinessInput(), vi.fn(() => late.promise));
    const result = check();
    const lock = await act(async () => lockGuidedSessionRef.current!());
    if (phase === 'changed') await act(async () => {
      (wizard().props.onWorkspaceChanged as (w: WorkspaceInfo) => void)({ ...workspaceInfo, path: '/beta' });
    });
    if (phase === 'released') await act(async () => lock.release());
    if (phase === 'replaced') await rerender(current, { apiMode: 'local' });
    await act(async () => { late.resolve(null); expect(await result).toBe(false); });
    if (phase !== 'released') await act(async () => lock.release());
    const same = phase === 'held' || phase === 'released';
    expect(capsule().props.failed).toBe(same);
    expect(Boolean(wizard().props.retryCheck)).toBe(same);
  });

  test.each([
    ['a retry inside the wizard', undefined, 1],
    ['a newer check of the workbench', null, 2],
  ] as const)('a check overtaken by %s neither reports a failure nor reloads the tools', async (_newer, answer, checks) => {
    const rerender = await mount('blueprint', { defaultsVersion: 0, providersVersion: 0 });
    const late = deferred<SetupReadinessInput | null | undefined>();
    const newest = deferred<SetupReadinessInput>();
    const recheck = vi.fn<SetupReadinessReport['recheck']>().mockReturnValueOnce(late.promise).mockReturnValueOnce(newest.promise);
    await report({ ...readinessInput(), workspace: null, scan: null, recommended: null }, recheck);
    expect(capsule().props.failed).toBe(true);
    await act(async () => { (capsule().props.onRefresh as () => void)(); });
    await rerender(current, { providersVersion: checks - 1 });
    // Whichever retry is newest fills in the first load and reports it.
    await report(readinessInput(), recheck);
    await act(async () => { newest.resolve(readinessInput()); });
    await act(async () => { late.resolve(answer); });
    expect(recheck).toHaveBeenCalledTimes(checks);
    expect(capsule().props.failed).toBe(false);
    expect([brainstorm().props.launchBlock, brainstorm().props.defaultsVersion]).toEqual([null, 0]);

    // A launch still needs an answer of its own.
    recheck.mockReset().mockResolvedValueOnce(undefined);
    expect(await act(() => check())).toBe(false);
    expect(capsule().props.failed).toBe(false);
  });

  test('a changed team is checked against the tools the last scan found', async () => {
    await mount('blueprint');
    await report(readinessInput());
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
    await mount(where === 'a run' ? snapshot({ id: 'r1', status: 'RUNNING' }) : where);
    await report(readinessInput({ ready: where !== 'setup' }));
    expect(wizard().props.continueLabel).toBe(label);
    expect([readinessCopy.done, MESSAGES.zh.guided.m3.readiness.done]).toEqual(['Done', '完成']);
  });

  test('the capsule sits in the row of "Start a new session" and names the folder; Blueprint has no workspace bar', async () => {
    await mount('blueprint');
    await report(readinessInput());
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
  const AUTH_EXPIRED: OpenDecision = {
    decision_id: 'auth-run', decision_kind: 'general', milestone_id: null, task_id: null, candidate_sha: null,
    reason: 'auth_expired', provider: 'codex_sub', login_cmd: 'codex login', api_key_env: null,
  };
  /** A pending task or a run-level decision can own the drawer. */
  function waitingOn(decision?: OpenDecision, human_prompt = 'Keep it?'): RunSnapshot {
    const tasks = [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'WAITING_HUMAN' }];
    const run = relaySnapshot(!decision || decision.task_id ? { tasks } : {}, { id: 'r1', status: 'WAITING_HUMAN', human_prompt });
    return decision ? { ...run, open_decisions: [decision] } : run;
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
  async function mountAt(id: string, owner?: string) {
    const rerender = await mount();
    await select({ kind: 'node', id }, owner);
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
    const rerender = await mount(relaySnapshot());
    for (const id of ['live-task-T2', 'live-ms-M1']) {
      await rerender(relaySnapshot());
      await select({ kind: 'node', id });
      expect(drawer().props.owner).not.toBe('overview');
      await rerender(relaySnapshot({ milestones: [], tasks: [] }));
      expect(drawer().props.owner).toBe('overview');
      expect(find((node) => node.type === RunOverviewPanel)).toBeTruthy();
    }
  });

  test('a pending decision owns the drawer and names its task; once answered the selection is back', async () => {
    await mount(waitingOn());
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

  test.each([
    ['claude_sub', 'claude auth login', 'Claude Code login has expired: run <code>claude auth login</code> in a terminal, then continue'],
    ['my_custom_cli', null, 'my_custom_cli login has expired: sign in again, then continue'],
  ])('an auth-expired decision of %s shows its sign-in notice in the build banner', async (provider, login_cmd, notice) => {
    await mount(waitingOn({ ...AUTH_EXPIRED, milestone_id: 'M1', task_id: 'T1', provider, login_cmd }, 'Sign in again'));

    const banner = find((node) => node.props['data-auth-expired'] === 'true');
    expect(banner.props.role).toBe('status');
    expect(renderToStaticMarkup(createElement('div', null, banner))).toContain(notice);
  });

  test.each([
    ['en', 'The gate command npm test could not start (FileNotFoundError: missing shell). Fix the cause, then continue.'],
    ['zh', '门禁命令 npm test 启动失败（FileNotFoundError: missing shell），请排除故障，再选「批准」。'],
  ] as const)('a gate environment error decision names its command and reason in the banner (%s)', async (locale, notice) => {
    const environment: OpenDecision = {
      decision_id: 'env-task', decision_kind: 'general', milestone_id: 'M1', task_id: 'T1', candidate_sha: null,
      reason: 'gate_environment_error', command: 'npm test', environment_error: 'FileNotFoundError: missing shell',
    };
    await mount(waitingOn(environment, 'The gate could not start'), { locale });

    const banner = find((node) => node.props['data-gate-environment-error'] === 'true');
    expect(banner.props.role).toBe('status');
    const html = renderToStaticMarkup(createElement('div', null, banner));
    expect(html).toContain(notice);
    expect(html).toContain('npm test');
    expect(html).toContain('FileNotFoundError: missing shell');
    expect(html).not.toContain('data-auth-expired');
  });

  test('a run-level auth-expired decision repeats the localized sign-in copy inside its card', async () => {
    await mount(waitingOn(AUTH_EXPIRED, 'Sign in again'), { locale: 'zh' });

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
    await mount({
      ...relaySnapshot({
        tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'WAITING_HUMAN' }],
        events: [{ id: 9, kind: 'waiting_human_decision', task_id: 'T1', message: 'Blocked', payload_json: JSON.stringify({
          decision_id: 'blocked', options: ['reassign_reviewer', 'redo', 'abort'] }) }],
      }, { id: 'r1', status: 'WAITING_HUMAN' }),
      open_decisions: [blocked],
    } as RunSnapshot);
    const form = find((node) => node.type === GuidedDecisionDrawer).props as unknown as GuidedDecisionDrawerProps;
    expect(form.options.map(({ id }) => id)).toEqual(['redo', 'abort']);
  });

  test('a run-level approve refused as still not signed in uses the localized refusal', async () => {
    setup(waitingOn({ ...AUTH_EXPIRED, milestone_id: 'M1' }, 'Sign in again'));
    api.resolveRun = vi.fn<BatonApiClient['resolveRun']>().mockRejectedValue(new ApiError(409, 'Still not ready', {
      code: 'PROVIDER_STILL_NOT_READY', provider: 'codex_sub', reason: 'not_authenticated',
      login_cmd: 'codex login', api_key_env: null,
    }));
    await mount();

    const decide = find((node) => node.type === RunDecisionPanel).props.onDecide as RunDecisionPanelProps['onDecide'];
    await expect(decide('r1', 'approve', '', {
      decision_id: 'auth-run', expected_policy_version: 0, idempotency_key: 'auth-key',
    })).rejects.toThrow(MESSAGES.en.guided.decision.authExpired.stillNotReady);
  });

  test('task and milestone landings keep the pending decision and reveal the selection after resolution', async () => {
    const rerender = await mount(waitingOn());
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

  const task: OpenDecision = { decision_id: 'task-1', decision_kind: 'task_scope_amendment', milestone_id: 'M1',
    task_id: 'T1', candidate_sha: 'task-sha' };
  const milestone: OpenDecision = { ...task, decision_id: 'milestone-1', task_id: null, decision_kind: 'milestone_amendment' };
  const stepByStep: RunSnapshot['approval_policy'] = { version: 1, preset: 'step_by_step',
    gates: ['task_scope_amendment', 'milestone_amendment', 'milestone_signoff', 'final_merge'] };
  function stepByStepRun(open_decisions: OpenDecision[], otherTasks: LiveRunSnapshot['tasks'] = [], human_prompt?: string): RunSnapshot {
    const status = open_decisions.some(decision => decision.task_id) ? 'WAITING_HUMAN' : 'PASSED';
    const tasks = [{ id: 'T1', milestone_id: 'M1', status }, ...otherTasks];
    const run = { id: 'r1', status: 'WAITING_HUMAN', ...(human_prompt && { human_prompt }) };
    return { ...relaySnapshot({ tasks }, run), approval_policy: stepByStep, open_decisions };
  }

  test('pins B and hides all decision actions when only A remains', async () => {
    const a = { ...task, decision_id: 'A' };
    const b = { ...milestone, decision_id: 'B' };
    const run = relaySnapshot({ tasks: [{ id: 'T1', milestone_id: 'M1', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN' });
    const initial: RunSnapshot = { ...run, open_decisions: [a, b] };
    setup(initial);
    const notify = vi.fn();
    setLandingNotifier(notify);
    const rerender = await mount(undefined, { runWorkspace: { path: '/repo', generation: 1, workspace_key: 'abc' } });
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
    const initial = stepByStepRun([task, milestone]);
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
    await rerender(fresh);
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
    await rerender({ ...current });
    expect(read).toHaveBeenCalledOnce();

    read.mockRejectedValueOnce(new Error('offline'));
    await rerender(relaySnapshot({ events: [{ id: 6, kind: 'task_started', task_id: 'T2' }] }));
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
    await rerender(relaySnapshot({ events: [{ id: 6, kind: 'task_started', task_id: 'T2' }] }, { id: 'r1', status: 'PAUSED' }));
    expect(read).toHaveBeenCalledTimes(4);
    expect(relay().props.handoffs).toEqual(second);
    expect(retryButton()).toBeUndefined();
    await act(async () => { late.resolve({ run_id: 'r1', handoffs: [] }); });
    expect(relay().props.handoffs).toEqual(second);
  });

  test('handoffs are kept through plain progress and read again for anything else', async () => {
    const [done, running] = relaySnapshot().tasks;
    const passed = { id: 5, kind: 'task_passed', task_id: 'T1' };
    setup(relaySnapshot({ events: [passed] }));
    const read = vi.fn(async (): Promise<RunHandoffsResponse> => ({ run_id: 'r1', handoffs: [relayHandoff('planner>task:T1', true)] }));
    api.getRunHandoffs = read;
    const rerender = await mount();
    const reads = async (events: Record<string, unknown>[], more: Partial<LiveRunSnapshot> = {}, status = 'RUNNING') => {
      read.mockClear();
      await rerender(relaySnapshot({ events, ...more }, { id: 'r1', status }));
      return read.mock.calls.length;
    };
    expect(await reads([passed, ...progress(6, 7), { id: 8, kind: 'gate_started' }])).toBe(0);
    // The window may start at the last event already covered, but not after it.
    expect(await reads(progress(8, 207))).toBe(0);
    expect(await reads(progress(208, 407))).toBe(1);
    for (const [index, kind] of ['gate_receipt', 'role_invoked', 'role_completed', 'an_unknown_event'].entries()) {
      const id = 408 + index * 2;
      expect(await reads([...progress(400, id - 1), { id, kind }, ...progress(id + 1, id + 1)]), kind).toBe(1);
    }
    // Task rows can move without an event of their own; the next progress picks that up. A new status always reads.
    const moved = { tasks: [done, { ...running, last_error: 'timed out' }] };
    expect(await reads(progress(410, 416), moved)).toBe(1);
    expect(await reads(progress(410, 416), moved, 'FAILED')).toBe(1);
    expect(await reads(progress(410, 416), moved)).toBe(1);

    // A failed or unfinished read covers nothing.
    read.mockRejectedValueOnce(new Error('offline'));
    expect(await reads([...progress(410, 416), { id: 417, kind: 'task_started' }], moved)).toBe(1);
    read.mockReturnValueOnce(new Promise(() => {}));
    expect(await reads(progress(410, 418), moved)).toBe(1);
    expect(await reads(progress(410, 419), moved)).toBe(1);
    expect(await reads(progress(410, 420), moved)).toBe(0);

    // The same run ID behind another client neither reuses nor shows these records.
    const other = vi.fn(() => new Promise<RunHandoffsResponse>(() => {}));
    await rerender(current, { runClient: { ...api, getRunHandoffs: other } as unknown as BatonApiClient });
    expect(other).toHaveBeenCalledOnce();
    expect(relay().props.handoffs).toBeNull();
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
  function setupNodeModels(run: LiveRunSnapshot = plannedSnapshot(), overrides: Partial<NodeModelsResponse> = {}) {
    setup(run);
    const read = vi.fn(async (_runId: string) => nodeModelsOf(overrides));
    api.getNodeModels = read;
    return read;
  }
  const modelEditor = () => elements(view).find((node) => node.type === NodeModelEditor) as
    ReactElement<NodeModelEditorProps> | undefined;

  test('节点预检绑定当前运行的工作区并把结果传回编辑器', async () => {
    setupNodeModels();
    mode = 'local';
    extra.runWorkspace = workspace;
    const preview = { policy: 'strict' as const, active: true, conflicts: [], alternatives: {}, disabled_reasons: {} };
    api.previewNodeModels = vi.fn(async () => preview);
    await mountAt('live-task-T2');
    const changes = modelEditor()!.props.current;
    await act(async () => { await modelEditor()!.props.onRequestPreview!(changes); });
    expect(api.previewNodeModels).toHaveBeenCalledWith('r1', changes, workspace);
    expect(modelEditor()!.props.reviewSeparationPreview).toEqual(preview);
  });

  test('the task drawer and the milestone panel carry the model editor; marked nodes are the ones chosen by hand', async () => {
    const read = setupNodeModels();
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
    setupNodeModels(plannedSnapshot('RUNNING'));
    await mountAt('live-task-T2');
    expect(modelEditor()?.props.editable).toBe(false);
    for (const status of ['PASSED', 'FAILED', 'SKIPPED']) {
      unmountAll();
      setupNodeModels(relaySnapshot({ milestones: [{ id: 'M1', title: 'Core', status }] }));
      await mountAt('live-ms-M1');
      expect(modelEditor()?.props.editable, status).toBe(false);
    }
    unmountAll();
    setupNodeModels(plannedSnapshot(), { editable: false });
    await mountAt('live-task-T2');
    expect(modelEditor()?.props.editable).toBe(false);
  });

  test('a save shows the answer and reads again; NODE_NOT_EDITABLE reads again and the editor turns read-only', async () => {
    const read = setupNodeModels();
    const saved = nodeModelsOf({ tasks: [nodeModelsOf().tasks[0],
      { ...nodeModelsOf().tasks[1], execute_model: 'claude_sub:claude-opus-5-5@high' }] });
    const put = vi.fn<BatonApiClient['putNodeModel']>().mockResolvedValueOnce(saved);
    api.putNodeModel = put;
    await mountAt('live-task-T2');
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
    await rerender({ ...current, events: [...current.events, { id: 7, kind: 'milestone_fix_round', milestone_id: 'M1' }] });
    expect(card('live-ms-M1')).toMatchObject({ provider: 'codex_sub', model: 'repair@high' });
    await rerender({ ...plannedSnapshot('RUNNING'), events: [...current.events,
      { id: 8, kind: 'role_invoked', task_id: 'T2', message: 'Invoking bulk_worker (codex_sub/actual)' },
      { id: 9, kind: 'role_invoked', task_id: 'T2', message: 'Invoking micro_orchestrator (codex_sub/check)' },
      { id: 10, kind: 'role_invoked', milestone_id: 'M1', message: 'Invoking milestone_reviewer (codex_sub/audit)' },
    ] });
    expect(card('live-task-T2')).toMatchObject({ model: 'actual', reviewer_model: 'check' });
    expect(card('live-ms-M1')?.model).toBe('audit');
    read.mockResolvedValueOnce(defaults);
    await rerender({ ...planned, events: [allocated, { id: 11, kind: 'node_model_updated', task_id: 'T2' }] });
    expect(card('live-task-T2')).toMatchObject({ provider: 'codex_sub', model: 'gpt-6.3-astra@medium+fast' });
    expect(card('live-task-T2')?.reviewer_model).toBeUndefined();
    expect(card('live-ms-M1')?.model).toBeUndefined();
  });

  test.each(['live-task-T2', 'live-ms-M1'])('archive immediately locks %s models and restore reloads them', async id => {
    const paused = (archived_at: number | null) => plannedSnapshot('PENDING', { id: 'r1', status: 'PAUSED', archived_at });
    const read = setupNodeModels(paused(null));
    const rerender = await mountAt(id);
    expect(modelEditor()?.props.editable).toBe(true);
    const archived = deferred<NodeModelsResponse>();
    read.mockReturnValueOnce(archived.promise);
    await rerender(paused(42));
    expect(modelEditor()?.props.editable).toBe(false);
    await act(async () => { archived.resolve(nodeModelsOf({ editable: false })); });
    await rerender();
    expect(read).toHaveBeenCalledTimes(2);
    await rerender(paused(null));
    expect(read).toHaveBeenCalledTimes(3);
    expect(modelEditor()?.props.editable).toBe(true);
  });

  test('a node_model_updated event and a status change read the choices again', async () => {
    const read = setupNodeModels();
    const rerender = await mount();
    const updated = { id: 7, kind: 'node_model_updated', task_id: 'T2' };
    await rerender({ ...plannedSnapshot(), events: [...plannedSnapshot().events, { id: 6, kind: 'task_started', task_id: 'T2' }] });
    expect(read).toHaveBeenCalledOnce();
    await rerender({ ...plannedSnapshot(), events: [...plannedSnapshot().events, updated] });
    expect(read).toHaveBeenCalledTimes(2);
    const paused = plannedSnapshot('PENDING', { id: 'r1', status: 'PAUSED' });
    await rerender({ ...paused, events: [...paused.events, updated] });
    expect(read).toHaveBeenCalledTimes(3);
  });

  test('without the call, or when it fails, there is no editor and no mark, and the canvas works as before', async () => {
    setup(plannedSnapshot());
    await mountAt('live-task-T2', 'task');
    expect(find((node) => node.type === NodeDetailDrawer).props.taskId).toBe('T2');
    expect(modelEditor()).toBeUndefined();
    expect(relay().props.manualModels).toBeUndefined();

    unmountAll();
    setup(plannedSnapshot());
    api.getNodeModels = vi.fn(async () => { throw new ApiError(500, 'boom'); });
    await mountAt('live-ms-M1');
    expect(find((node) => node.type === RelayNodePanel).props.node).toMatchObject({ id: 'live-ms-M1' });
    expect(modelEditor()).toBeUndefined();
    expect(relay().props.manualModels).toBeUndefined();
  });

  function setupPlanDecision(human_prompt = 'The plan is ready: 1 milestones, 2 tasks.', decision: OpenDecision = {
    decision_id: 'plan-1', decision_kind: 'plan_signoff', milestone_id: null, task_id: null, candidate_sha: null,
  }) {
    const run = plannedSnapshot('PENDING', { id: 'r1', status: 'WAITING_HUMAN', human_prompt });
    setupNodeModels({ ...run, open_decisions: [decision] } as RunSnapshot);
  }

  /** A drawer panel the owner puts in front; DrawerPanel hides every panel that is not the owner. */
  const shownPanel = (panel: string) => elements(view).find((node) => typeof node.type === 'function'
    && node.type.name === 'DrawerPanel' && node.props.panel === panel && node.props.owner === panel);

  test('a run waiting on plan_signoff answers it in the run decision card', async () => {
    setupPlanDecision();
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
    await rerender(current, { route: undefined });

    // The task's own back button also returns to the card, which then approves the plan.
    await select({ kind: 'node', id: 'live-task-T2' }, 'task');
    await act(async () => { (find((node) => node.type === NodeDetailDrawer).props.onBack as () => void)(); });
    expect(drawer().props.owner).toBe('decision');
    const decide = find((node) => node.type === RunDecisionPanel).props.onDecide as RunDecisionPanelProps['onDecide'];
    const options = { decision_id: 'plan-1', expected_policy_version: 0, idempotency_key: 'plan-key' };
    await act(async () => { expect(await decide('r1', 'approve', '', options)).toBe(true); });
    expect(api.resolveRun).toHaveBeenCalledExactlyOnceWith('r1', { decision: 'approve', note: '', ...options });
    expect(drawer().props.owner).toBe('overview');
  });

  test('while plan_signoff waits, the task panel back button names the decision card; otherwise it keeps its label', async () => {
    setupPlanDecision();
    await mountAt('live-task-T2', 'task');
    expect(find((node) => node.type === NodeDetailDrawer).props.backLabel)
      .toBe(MESSAGES.en.guided.decision.planSignoff.back);

    unmountAll();
    setupNodeModels();
    await mountAt('live-task-T2', 'task');
    expect(find((node) => node.type === NodeDetailDrawer).props.backLabel).toBeUndefined();
  });

  test('any other run decision keeps the drawer while a node is selected', async () => {
    setupPlanDecision('Change the plan?', {
      decision_id: 'amend-1', decision_kind: 'milestone_amendment', milestone_id: 'M1', task_id: null, candidate_sha: null,
    });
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
  async function viewOldTask(rerender: (next: LiveRunSnapshot) => Promise<void>) {
    await select(null);
    await viewOld();
    await rerender(plannedSnapshot('PENDING', { id: OLD, status: 'RUNNING' }));
    await select({ kind: 'node', id: 'live-task-T2' });
  }
  function useStore(run?: LiveRunSnapshot | GuidedSession['active_stage'], more: Partial<GuidedWorkbenchProps> = {}) {
    if (run) setup(run);
    const store = { onSelectRun: vi.fn(), onChangeRun: vi.fn(async () => true) };
    extra = { recentRuns, syncStatus: 'synced', controlsBusy: false, ...store, ...more };
    return store;
  }
  async function mountRuns(run = relaySnapshot(), more: Partial<GuidedWorkbenchProps> = {}) {
    const store = useStore(run, more);
    return { store, rerender: await mount() };
  }

  test('乱序返回的节点预览以最后一次请求为准，切换节点或运行后丢弃迟到结果', async () => {
    useStore(plannedSnapshot(), { runWorkspace: { ...workspace } });
    mode = 'local';
    api.getNodeModels = vi.fn(async (runId: string) => nodeModelsOf({ run_id: runId }));
    const answers: ReturnType<typeof deferred<ReviewSeparationPreview>>[] = [];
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
    const rerender = await mountAt('live-task-T2');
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
    await viewOldTask(rerender);
    await answer(6);
    expect(shown()).toBeNull();
    request();
    expect(api.previewNodeModels).toHaveBeenLastCalledWith(OLD, expect.anything(), { path: '/repo', generation: 7 });
    await answer(7);
    expect(shown()).toEqual(preview('7'));
  });

  test('a model save answered after another run is shown leaves that run\'s models alone', async () => {
    useStore(plannedSnapshot());
    const older = nodeModelsOf({ run_id: OLD });
    api.getNodeModels = vi.fn(async (runId: string) => runId === OLD ? older : nodeModelsOf());
    const answer = deferred<NodeModelsResponse>();
    api.putNodeModel = vi.fn(() => answer.promise);
    const rerender = await mountAt('live-task-T2');
    const chosen = 'claude_sub:claude-opus-5-5@high';
    const saving = modelEditor()!.props.onSave({ node_kind: 'task', target_id: 'T2', execute_model: chosen, review_model: null });
    await viewOldTask(rerender);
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
    const { store: building } = await mountRuns();
    expect(overview().props.history).toBeTruthy();
    expect(topHistory()).toBeUndefined();
    expect(building.onSelectRun).not.toHaveBeenCalled();
    unmountAll();

    // Sign-Off has no drawer: the parent run stays reachable from the top row.
    const signing = useStore('signoff');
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
    const drafting = useStore('blueprint');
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
    await mount('blueprint');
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

    setup('signoff');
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
      const { store } = await mountRuns();
      expect(action()).toMatchObject({ label: dockCopy.enterSignOff, disabledReason: dockCopy.signOffNotReady, primary: false });
      vi.mocked(api.saveGuidedSession).mockClear();
      await press();
      await act(async () => { vi.advanceTimersByTime(400); });
      expect(api.saveGuidedSession).not.toHaveBeenCalled();
      expect(store.onChangeRun).not.toHaveBeenCalled();
      expect(primaries()).toHaveLength(1);
    });

    test('resumes a paused run; a click on it after the run moved on does nothing', async () => {
      useStore(relaySnapshot({}, { id: 'r1', status: 'PAUSED' }));
      const controlRun = vi.fn(async () => ({}));
      Object.assign(api, { controlRun });
      const rerender = await mount();
      const paused = action();
      expect(paused).toMatchObject({ label: MESSAGES.en.guided.workbench.resumeRun, primary: false });
      expect(paused!.disabledReason).toBeUndefined();
      expect(primaries()).toHaveLength(1);
      await press();
      expect(controlRun.mock.calls).toEqual([['r1', 'resume']]);

      await rerender(current, { syncStatus: 'loading' });
      expect(action()?.disabledReason).toBe(dockCopy.actionBusy);
      await rerender(relaySnapshot(), { syncStatus: 'synced' });
      await press(paused);
      expect(controlRun).toHaveBeenCalledOnce();
    });

    test.each([true, false])('a failed run opens recovery or retries (recovery supported: %s)', async (supported) => {
      const store = useStore(relaySnapshot({}, { id: 'r1', status: 'FAILED' }));
      if (supported) api.getRecovery = vi.fn();
      api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace: { ...workspace } }));
      await mount();
      expect(action()).toMatchObject({ primary: false,
        label: supported ? recoveryCopy.en.title : MESSAGES.en.guided.m3.failed.retry });
      expect(primaries()).toHaveLength(1);
      await press();
      expect(store.onChangeRun.mock.calls).toEqual(supported ? [] : [['r1', 'retry']]);
      expect(has((node) => node.props.runId === 'r1' && node.props.workspacePath === '/repo')).toBe(supported);
    });

    test('is the main button when the page has no other: a failed run launched without a saved session', async () => {
      const store = useStore(relaySnapshot({}, { id: 'r1', status: 'FAILED' }));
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
      await mountRuns(relaySnapshot({}, { id: 'r1', status: 'READY_FOR_FINAL_GATE' }));
      expect(action()).toBeNull();
      expect(primaries()).toHaveLength(1);
    });

    test('is absent for archived and stopping runs, and when nothing can retry', async () => {
      const { rerender } = await mountRuns(relaySnapshot({}, { id: 'r1', status: 'PAUSED', archived_at: 5 }));
      expect(action()).toBeNull();
      await rerender(relaySnapshot({}, { id: 'r1', status: 'FAILED' }), { onChangeRun: undefined });
      expect(action()).toBeNull();

      await rerender(relaySnapshot({}, { id: 'r1', status: 'PAUSED' }));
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
      const { rerender } = await mountRuns();
      await viewOld();
      await rerender(relaySnapshot({}, { id: OLD, status: 'PAUSED' }));
      expect(find((node) => node.type === BottomDock).props.runId).toBe(OLD);
      expect(action()).toBeNull();
    });
  });

  const at = (stage: 'build' | 'signoff') => ({ view: 'run', runId: OLD, stage }) as const;
  async function pausedHistory() {
    const onRouteChange = vi.fn();
    const rows = recentRuns.map(row => row.id === OLD ? { ...row, status: 'PAUSED' } : row);
    const runs = await mountRuns(relaySnapshot(), { route: at('signoff'), recentRuns: rows, onRouteChange });
    return { onRouteChange, ...runs };
  }

  test('a paused run linked at Sign-Off keeps that stage and the dock reads that run', async () => {
    const { store, rerender, onRouteChange } = await pausedHistory();
    expect(store.onSelectRun).toHaveBeenCalledWith(OLD);

    await rerender(snapshot({ id: OLD, status: 'PAUSED' }));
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
    const { rerender, onRouteChange } = await pausedHistory();
    await rerender(snapshot({ id: OLD, status: 'PAUSED' }));
    const stages = () => elements(view).filter((node) => node.props.className === 'guided-workbench__step-button');
    const looking = () => elements(view).find((node) => node.props['data-look-back'] !== undefined);
    await act(async () => { (stages()[1].props.onClick as () => void)(); });
    expect(onRouteChange).toHaveBeenLastCalledWith(at('build'), expect.anything());
    // The address now says Build and the status only says paused; the page still knows where it came from.
    await rerender(current, { route: at('build') });
    expect(body().props['data-step']).toBe('live');
    expect(stages()[2].props.disabled).toBe(false);
    const back = looking();
    assert(back, 'Expected the way back to Sign-Off');
    await press(elements(back.props.children as ReactNode).find((node) => node.type === 'button')!);
    expect(onRouteChange).toHaveBeenLastCalledWith(at('signoff'), { replace: false });
    await rerender(current, { route: at('signoff') });
    expect(body().props['data-step']).toBe('signoff');
    expect(looking()).toBeUndefined();
  });

  test('the main button goes to what the run needs: nothing while it works, the repair once it failed, even on another run', async () => {
    const { rerender } = await mountRuns(relaySnapshot(), { onSelectRun: vi.fn() });
    const primaries = () => elements(view).filter((node) => node.props['data-primary'] === 'true' || node.props.primary === true
      || (node.props.action as { primary?: boolean } | undefined)?.primary === true);
    expect(primaries()).toEqual([]);
    await select({ kind: 'node', id: 'live-task-T1' });
    expect(primaries()).toEqual([]);
    await select(null);

    // The run history lists the newest first; its failure can be decided although the session follows another run.
    await rerender(current, { recentRuns: [...recentRuns].sort((a) => a.id === OLD ? -1 : 1) });
    await viewOld();
    await rerender(relaySnapshot({}, { id: OLD, status: 'FAILED', finished_at: 9 }));
    expect(primaries().map((node) => node.type)).toEqual([FailedRunDecisionPanel]);
  });

  test('viewing an older run says so and shows the way back, writes nothing and is not moved by another run', async () => {
    const { store, rerender } = await mountRuns();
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

    await rerender(snapshot({ id: OLD, status: 'COMPLETED' }));
    expect(body().props['data-step']).toBe('signoff');
    expect(find(isSignOffPanel).props.runId).toBe(OLD);
    expect(find((node) => node.type === BottomDock).props.runId).toBe(OLD);
    const rail = find((node) => node.type === 'ol');
    expect(elements(rail.props.children as ReactNode).filter((node) => node.type === 'li')
      .map((step) => step.props['aria-current'])).toEqual([undefined, undefined, 'step']);

    // Another run with a pending decision sends a snapshot: nothing of it appears here.
    await rerender(relaySnapshot({ tasks: [{ id: 'T9', milestone_id: 'M1', title: 'Other', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN', human_prompt: 'Other run asks' }));
    expect(has((node) => node.type === GuidedDecisionDrawer || node.type === RunDecisionPanel
      || isSignOffPanel(node) || node.type === RunOverviewPanel)).toBe(false);
    expect(find((node) => node.props['data-viewing-run'] === OLD)).toBeTruthy();
    expect(find((node) => node.props.children === relayCopy.loadingRun('abc123'))).toBeTruthy();

    // A failed read offers a retry of the same run.
    await rerender(current, { syncStatus: 'error' });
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
    const { store, rerender } = await mountRuns();
    await viewOld();
    const older = relaySnapshot({ tasks: [{ id: 'T4', milestone_id: 'M1', title: 'Old task', status: 'WAITING_HUMAN' }] },
      { id: OLD, status: 'WAITING_HUMAN', human_prompt: 'Keep it?' });
    await rerender(older);
    expect(drawer().props.owner).toBe('decision');
    expect(has((node) => node.type === GuidedFailedBanner)).toBe(false);

    await rerender(relaySnapshot({ tasks: [{ id: 'T9', milestone_id: 'M1', title: 'Other', status: 'WAITING_HUMAN' }] },
      { id: 'r1', status: 'WAITING_HUMAN' }));
    expect(has((node) => node.type === GuidedDecisionDrawer)).toBe(false);
    await rerender(older);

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
    const { store, rerender } = await mountRuns();
    await viewOld();
    await rerender(relaySnapshot({ events: [{ id: 8, kind: 'human_attention_required', milestone_id: 'M1', message: 'Plan needs a change',
      payload_json: JSON.stringify({ category: 'waiting_human' }) }] }, { id: OLD, status: 'WAITING_HUMAN', human_prompt: 'Change the plan?' }));
    expect(drawer().props.owner).toBe('decision');
    const panel = find((node) => node.type === RunDecisionPanel);
    expect(panel.props).toMatchObject({ runId: OLD, question: 'Change the plan?', milestoneId: 'M1' });
    const html = renderToStaticMarkup(createElement(RunDecisionPanel, panel.props as unknown as Parameters<typeof RunDecisionPanel>[0]));
    expect(html).toContain(relayCopy.approveRun);
    expect(html).toContain(relayCopy.rejectRun);
    expect(html).toContain(relayCopy.runDecisionMilestone('M1'));

    await rerender(relaySnapshot({}, { id: 'r1', status: 'WAITING_HUMAN' }));
    expect(has((node) => node.type === RunDecisionPanel)).toBe(false);
    await rerender(relaySnapshot({ events: [{ id: 8, kind: 'human_attention_required', milestone_id: 'M1',
      payload_json: JSON.stringify({ category: 'waiting_human' }) }] }, { id: OLD, status: 'WAITING_HUMAN', human_prompt: 'Change the plan?' }));
    const decide = find((node) => node.type === RunDecisionPanel).props.onDecide as
      (runId: string, action: 'approve' | 'reject', note: string) => Promise<boolean>;
    await act(async () => { await decide(OLD, 'reject', 'Too risky'); });
    expect(store.onChangeRun).toHaveBeenCalledWith(OLD, 'reject', 'Too risky');
    expect(drawer().props.owner).toBe('overview');
  });

  test('run controls in the overview name the shown run; stop goes through the existing confirmation', async () => {
    const { store, rerender } = await mountRuns(relaySnapshot(), { controlsBusy: true });
    const controls = overview().props.controls as { busy: boolean; synced: boolean; changeRun(runId: string, action: 'pause'): void };
    expect(controls).toMatchObject({ busy: true, synced: true });
    controls.changeRun('r1', 'pause');
    expect(store.onChangeRun).toHaveBeenCalledWith('r1', 'pause');
    expect(overview().props.onStop).toBeUndefined();

    await rerender(relaySnapshot({}, { id: 'r1', status: 'FAILED' }));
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
    const { store, rerender } = await mountRuns();
    // A passed task's error from an earlier attempt is not part of the failure.
    await rerender(relaySnapshot({ tasks: [
      { id: 'T1', milestone_id: 'M1', title: 'Recovered', status: 'PASSED', last_error: 'Old timeout' },
      { id: 'T2', milestone_id: 'M1', title: 'Broken', status: 'FAILED', last_error: 'Gate timed out' },
    ] }, { id: 'r1', status: 'FAILED', summary: 'Milestone M3 failed.', updated_at: 50 }));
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
    await rerender(relaySnapshot({}, { id: 'r1', status: 'FAILED', summary: 'Milestone M4 failed.', updated_at: 90 }));
    expect(drawer().props.owner).toBe('decision');
  });

  test('a latest run launched elsewhere asks too when it fails, without the session stop', async () => {
    // A run started over MCP is the newest run but not the session's run.
    const { store, rerender } = await mountRuns(relaySnapshot(), { recentRuns: [...recentRuns].reverse() });
    await viewOld();
    await rerender(relaySnapshot({}, { id: OLD, status: 'FAILED', summary: 'Milestone M3 failed.' }));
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
    const { store, rerender } = await mountRuns(relaySnapshot(), { recentRuns: [...recentRuns].reverse() });
    await viewOld();
    await rerender(relaySnapshot({ events: [{ id: 41, kind: 'failure_diagnosis_completed' }] },
      { id: OLD, status: 'FAILED', summary: 'Milestone M3 failed.' }));
    const panel = find((node) => node.type === FailedRunDecisionPanel);
    const binding = panel.props.diagnosis as FailureDiagnosisBinding;
    expect(binding).toMatchObject({ client: api, refreshKey: 41 });
    expect(panel.props.onStopAndReplan).toBeUndefined();
    await act(async () => { binding.onRetried(); });
    expect(store.onSelectRun).toHaveBeenLastCalledWith(OLD);
    expect(store.onChangeRun).not.toHaveBeenCalled();
  });

  test('diagnosis events of the same failure keep the failed-run panel mounted and a decision left for later', async () => {
    const { rerender } = await mountRuns();
    const failed = (updated_at: number, finished_at: number, events: Record<string, unknown>[] = []) =>
      relaySnapshot({ events }, { id: 'r1', status: 'FAILED', summary: 'Milestone M1 failed.', updated_at, finished_at });
    await rerender(failed(50, 50));
    const key = find((node) => node.type === FailedRunDecisionPanel).key;
    // Every logged event moves the run's updated_at; a chat turn must not remount the panel and close its dialog.
    await rerender(failed(61, 50, [{ id: 42, kind: 'failure_chat_turn' }]));
    const panel = find((node) => node.type === FailedRunDecisionPanel);
    expect(panel.key).toBe(key);
    expect((panel.props.diagnosis as FailureDiagnosisBinding).refreshKey).toBe(42);
    // "Later" holds through the diagnosis events of the same failure...
    await act(async () => { (panel.props.onLater as () => void)(); });
    await rerender(failed(70, 50, [{ id: 43, kind: 'failure_diagnosis_completed' }]));
    expect(has((node) => node.type === FailedRunDecisionPanel)).toBe(false);
    // ...and a new failure after a retry asks again.
    await rerender(failed(90, 88, [{ id: 60, kind: 'run_failed' }]));
    expect(find((node) => node.type === FailedRunDecisionPanel).key).not.toBe(key);
  });

  test('an older run that failed offers no stop and none of the current run\'s banners', async () => {
    const { rerender } = await mountRuns();
    await viewOld();
    await rerender(relaySnapshot({}, { id: OLD, status: 'FAILED', summary: 'Old failure' }));
    expect(overview().props.onStop).toBeUndefined();
    expect(has((node) => node.type === GuidedFailedBanner)).toBe(false);
    expect(has((node) => node.type === FailedRunDecisionPanel)).toBe(false);
    await rerender(relaySnapshot({}, { id: OLD, status: 'PAUSED' }));
    expect(has((node) => node.props.className === 'guided-workbench__paused')).toBe(false);
    expect(overview().props.snapshot).toBe(current);
  });

  test('an unexpectedly exited executor shows a dedicated recovery banner with the Resume action in EN and ZH', async () => {
    const { rerender } = await mountRuns(relaySnapshot({}, { id: 'r1', status: 'PAUSED', summary: 'Recovered after unexpected executor exit' }));
    const enBanner = find((node) => node.props.className === 'guided-workbench__paused');
    expect(renderToStaticMarkup(enBanner)).toContain(MESSAGES.en.guided.workbench.executorRecoveredBanner);
    expect(renderToStaticMarkup(enBanner)).toContain(MESSAGES.en.guided.workbench.resumeRun);

    // Also recognizes the latest executor_recovered event even if summary was customized, in Chinese.
    await rerender(relaySnapshot(
      { events: [{ id: 12, kind: 'executor_recovered', message: 'Recovered after unexpected executor exit' }] },
      { id: 'r1', status: 'PAUSED', summary: '' },
    ), { locale: 'zh' });
    const zhBanner = find((node) => node.props.className === 'guided-workbench__paused');
    expect(renderToStaticMarkup(zhBanner)).toContain(MESSAGES.zh.guided.workbench.executorRecoveredBanner);
    expect(renderToStaticMarkup(zhBanner)).toContain(MESSAGES.zh.guided.workbench.resumeRun);
  });

  test.each([true, false, undefined])('forwards config_is_default=%s to the brainstorm step as configIsDefault', async (config) => {
    setup('blueprint');
    api.getWorkspaceInfo = vi.fn(async () => ({ ...workspaceInfo, ...(config !== undefined && { config_is_default: config }) }));
    await mount();
    await act(async () => {});
    expect(brainstorm().props.configIsDefault).toBe(config === true);
  });

  test.each([
    ['/beta', 7, false], ['/repo', 8, false], ['/repo', 7, true], ['/repo', undefined, true],
  ] as const)('a late answer about %s at generation %s reaches the editor of /repo at 7: %s', async (path, generation, accepted) => {
    setup('blueprint');
    api.getGuidedSession = vi.fn(async () => ({ ...structuredClone(stored), workspace: { ...workspace } }));
    const own: WorkspaceInfo = { ...workspaceInfo, generation: 7, config_is_default: true };
    const late = deferred<WorkspaceInfo>();
    api.getWorkspaceInfo = vi.fn(async () => own).mockReturnValueOnce(late.promise);
    const rerender = await mount();
    await act(async () => late.resolve({ ...own, path, generation }));
    expect(brainstorm().props).toMatchObject({ projectPath: '/repo', configIsDefault: accepted });
    await rerender(current, { defaultsVersion: 1 });
    expect(brainstorm().props).toMatchObject({ projectPath: '/repo', configIsDefault: true });
    expect(api.getWorkspaceInfo).toHaveBeenCalledTimes(2);
  });

  test.each([false, true])('Sign-Off reloads the candidate and binds its reviewed SHA to the workspace (linked %s)', async linked => {
    setup('signoff');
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
    const wire = localClient(send);
    api.getGuidedSession = vi.fn(async () => ({ ...stored, workspace: linked ? { ...workspace, generation: 8 } : workspace }));
    api.withRunWorkspace = wire.withRunWorkspace.bind(wire);
    if (linked) extra.runWorkspace = workspace;
    extra.liveSnapshot = { ...current, unattended: { ...unattended, merge_sha: 'a'.repeat(40) } };
    const render = await mount();
    const panel = () => find(isSignOffPanel).props as unknown as GuidedSignOffPanelProps;
    const query = () => new URL(panel().summary.reportUrl, 'http://localhost').searchParams;
    expect(query().get('lang') ?? 'en').toBe('en');
    const before = panel().lineageLoader;
    await render(current, { liveSnapshot: { ...current, unattended } });
    expect(panel().lineageLoader).not.toBe(before);
    await render(current, { locale: 'zh' });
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

  test('Sign-Off reads code changes and evidence only through a client that can read them', async () => {
    setup('signoff');
    await mount();
    expect(find(isSignOffPanel).props.diffLoader).toBeUndefined();
    expect(find(isSignOffPanel).props.evidenceLoader).toBeUndefined();
    unmountAll();

    setup('signoff');
    const diff = { run_id: 'r1', base_sha: 'a', head_sha: 'b', totals: { files: 0, additions: 0, deletions: 0 },
      files: [], milestones: [] };
    api.getRunDiff = vi.fn(async () => diff);
    const evidence = vi.fn(async function (this: unknown, _runId: string) { return this; });
    Object.assign(api, { getRunEvidence: evidence });
    await mount();
    // The call keeps its client: the real one reads its own address and token.
    await expect((find(isSignOffPanel).props.evidenceLoader as typeof evidence)('r1')).resolves.toBe(api);
    expect(evidence).toHaveBeenCalledExactlyOnceWith('r1');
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
    setup('signoff');
    const context = stopped();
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
    await mount(snapshot({ id: 'r1', status: 'RUNNING' }));
    const kept = () => Children.toArray(find((node) => String(node.props.className).includes('session-bar')).props.children as ReactNode)
      .includes(MESSAGES.en.guided.m3.session.keptDraft);
    expect(kept()).toBe(false);
    unmountAll();
    stored.kept_draft = stored.brainstorm;
    await mount();
    expect(kept()).toBe(true);
  });

  test('the page goes on with the run that a request in words has started', async () => {
    setup('signoff');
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
    await mountAndConfirmStop(() => new ApiError(403,
      'Starting runs from a paired device is disabled in Desktop Settings.', { code: 'REMOTE_LAUNCH_DISABLED' }));
    expect(find((node) => node.props.role === 'alert' && node.props.children === MESSAGES.en.guided.errors.remoteLaunchOff)).toBeTruthy();
    expect(elements(view).some((node) => node.props.children === 'Retry stop')).toBe(false);
    expect(stored.replan_pending).toEqual({ r1: null });
  });

  // The real sign-off hook runs inside the real workbench hook; only the DOM is left out, as everywhere here.
  test('a revision that fails before the stop is sent brings Sign-Off back with its line notes', async () => {
    setup('signoff');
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
    async function mountOutput(run: LiveRunSnapshot, id?: string, owner?: string) {
      setup(run);
      const getRunLiveOutput = vi.fn<BatonApiClient['getRunLiveOutput']>().mockResolvedValue(quiet);
      api.getRunLiveOutput = getRunLiveOutput;
      return { getRunLiveOutput, rerender: id ? await mountAt(id, owner) : await mount() };
    }

    test.each(['RUNNING', 'REVIEWING'])('the drawer of a task that is %s follows its current call', async (status) => {
      const { getRunLiveOutput } = await mountOutput(plannedSnapshot(status));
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
      await mountOutput(plannedSnapshot(status), 'live-task-T2', 'task');
      expect(find((node) => node.type === NodeDetailDrawer).props.taskId).toBe('T2');
      expect(liveOutputs()).toEqual([]);
    });

    test('the live output leaves the drawer when the task stops running and returns for its review', async () => {
      const { rerender } = await mountOutput(plannedSnapshot('RUNNING'), 'live-task-T2');
      const first = liveOutputIn('task');
      assert(first, 'Expected the live output while the task runs');

      await rerender(plannedSnapshot('GATE_CHECKING'));
      expect(liveOutputs()).toEqual([]);
      await rerender(plannedSnapshot('REVIEWING'));
      // The same task: the view keeps its identity, so only the status decides whether it is there.
      expect(liveOutputIn('task')?.key).toBe(first.key);
      await rerender(plannedSnapshot('PASSED'));
      expect(liveOutputs()).toEqual([]);
    });

    test('each task gets its own view, and a task hidden behind a decision is not read', async () => {
      const { getRunLiveOutput } = await mountOutput(stepByStepRun([task], [
        { id: 'T2', milestone_id: 'M1', status: 'RUNNING' }, { id: 'T3', milestone_id: 'M1', status: 'REVIEWING' },
      ]), 'live-task-T2');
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
      const { getRunLiveOutput, rerender } = await mountOutput(plannedSnapshot('PASSED'), 'live-ms-M1', 'node');
      const output = liveOutputIn('node');
      assert(output, 'Expected the live output in the milestone drawer');
      expect(liveOutputs()).toEqual([output]);
      expect(output.props).toMatchObject({ mode: 'target', enabled: true, locale: 'en' });
      await output.props.load(40, false);
      expect(getRunLiveOutput).toHaveBeenCalledExactlyOnceWith('r1', { target: 'M1', offset: 40, raw: false });

      for (const status of ['PENDING', 'PASSED', 'FAILED']) {
        await rerender({ ...plannedSnapshot('PASSED'), milestones: [{ id: 'M1', title: 'Core', status }] });
        expect(find((node) => node.type === RelayNodePanel).props.node).toMatchObject({ id: 'live-ms-M1' });
        expect(liveOutputs()).toEqual([]);
      }
    });

    test('a client without live output leaves both drawers and the dock as they were', async () => {
      setup(plannedSnapshot('RUNNING'));
      expect(api.getRunLiveOutput).toBeUndefined();
      await mountAt('live-task-T2', 'task');
      expect(liveOutputs()).toEqual([]);
      await select({ kind: 'node', id: 'live-ms-M1' }, 'node');
      expect(liveOutputs()).toEqual([]);
      expect(find((node) => node.type === BottomDock).props.loadLiveOutput).toBeUndefined();
    });

    test('the dock asks for the live output of one call of the shown run', async () => {
      const { getRunLiveOutput } = await mountOutput(plannedSnapshot('RUNNING'));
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
    const waiting = (open: OpenDecision, extra: Partial<RunSnapshot> = {}): RunSnapshot =>
      ({ ...stepByStepRun([open], [], 'Choose'), ...extra });

    test.each([blocking, undefined])('the task decision and the run decision card get the counts of the snapshot, or none (%o)', async (counts) => {
      for (const [open, card] of [[task, GuidedDecisionDrawer], [milestone, RunDecisionPanel]] as const) {
        await mount(waiting(open, counts && { decision_blocking: counts }));
        expect(shownPanel('decision')).toBeDefined();
        const { props } = find((node) => node.type === card);
        expect(props.decisionId).toBe(open.decision_id);
        expect(props.decisionBlocking).toEqual(counts);
        unmountAll();
      }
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
      useStore(undefined, { runWorkspace: here, onToast, onRunArchivedChange });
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
        await mountRuns(relaySnapshot({}, { id: 'r1', status: 'PAUSED', archived_at }), {
          recentRuns: [{ ...recentRuns[0], status: 'PAUSED', archived_at: 123 }],
        });
        expect(has(node => node.props['data-archived-banner'] === 'true')).toBe(expected);
        expect(has(node => node.props.className === 'guided-workbench__paused')).toBe(!expected);
      },
    );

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

    test.each([null, 1797050123])('a run archived at %s offers the opposite action, with toast and refresh', async (archived_at) => {
      const archived = archived_at !== null;
      setup(relaySnapshot({}, { id: 'r1', status: 'PAUSED', archived_at, archive_reason: archived ? 'External handoff' : null }));
      const archiveRun = vi.fn(async () => ({})), unarchiveRun = vi.fn(async () => ({}));
      const onToast = vi.fn();
      const onRunArchivedChange = vi.fn();
      api = { ...api, archiveRun, unarchiveRun } as unknown as BatonApiClient;
      extra = { onToast, onRunArchivedChange };

      await mount();
      expect(has((node) => node.props['data-archived-banner'] === 'true' && Boolean(node.props.children))).toBe(archived);
      expect(has((node) => node.props['data-archive-run'] === 'r1')).toBe(!archived);
      expect(has((node) => node.props.className === 'guided-workbench__paused')).toBe(!archived);
      if (archived) expect(overview().props.onStop).toBeUndefined();
      await press(find((node) => node.type === 'button' && node.props[archived ? 'data-unarchive-run' : 'data-archive-run'] === 'r1'));

      expect(archived ? unarchiveRun : archiveRun).toHaveBeenCalledExactlyOnceWith('r1');
      expect(archived ? archiveRun : unarchiveRun).not.toHaveBeenCalled();
      expect(onRunArchivedChange).toHaveBeenCalledTimes(1);
      expect(onToast).toHaveBeenCalledWith(MESSAGES.en.guided.inbox[archived ? 'unarchivedToast' : 'archivedToast'], 'ok');
      expect(follow).toHaveBeenCalledWith('r1');
    });

    test.each(['archive', 'history', 'workspace'])('a stop confirmation cannot survive a change to %s', async (change) => {
      const paused = pausedRun();
      const { rerender } = await mountRuns(paused, { runWorkspace: { path: '/repo', generation: 7 } });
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
      await rerender(paused);
      expect(confirming()).toBe(false);
      expect(overview().props.onStop).toBeTypeOf('function');
    });
  });
});

describe('the workbench opened by a project switch owns its session', () => {
  const { mount, renderWorkbench } = createPhase31Harness();
  afterEach(() => { vi.useRealTimers(); });
  const alpha = { path: '/repo', generation: 5 };
  const beta = { path: '/beta', generation: 4 };
  const path = [{ workspace_path: '/beta' }, beta, 0];
  const returnPath = [{ workspace_path: '/repo' }, alpha, 2];
  const copy = MESSAGES.en.guided;
  const input = 'guided-brainstorm__input';

  /** Two projects without a saved path, behind a server that checks the identity and revision of every write. */
  async function projects(stage: GuidedSession['active_stage'], git = true, locale: 'zh' | 'en' = 'en') {
    const { api, client, workspace, fetch, profiles } = server({ restored: true });
    const repo = { ...await api.getWorkspaceInfo(), is_git_repo: git };
    const { workspace: _source, ...base } = await api.getGuidedSession();
    const stored = new Map<string, GuidedSession>([['/repo', { ...base, revision: 2, workspace_path: null }],
      ['/beta', { ...base, revision: 0, workspace_path: null, active_stage: stage, brainstorm: { ...base.brainstorm, guided_input: 'Saved Beta' } }]]);
    const select = (next: WorkspaceIdentity) => ({ ...repo, ...Object.assign(workspace, next) });
    api.getWorkspaceInfo.mockImplementation(async () => ({ ...repo, ...workspace }));
    api.getGuidedSession.mockImplementation(async () => structuredClone({ ...stored.get(workspace.path)!, workspace }));
    const save = client.saveGuidedSession = vi.fn<BatonApiClient['saveGuidedSession']>(async (patch, expected, revision) => {
      const before = stored.get(workspace.path)!;
      if (!sameWorkspace(expected ?? null, workspace)) throw new ApiError(409, 'Moved', { code: 'WORKSPACE_CHANGED' });
      if (revision !== undefined && revision !== before.revision) throw new ApiError(409, 'Stale', { code: 'SESSION_CONFLICT' });
      const saved = { ...merge({ ...before }, patch as Record<string, unknown>), revision: before.revision! + 1 } as unknown as GuidedSession;
      stored.set(workspace.path, saved);
      return structuredClone(saved);
    });
    const container = await mount(client, locale);
    const field = (name: string) => propsOf(container.find('*', (el) => propsOf(el)['aria-label'] === name
      || el.className.split(' ').includes(name))!) as { value: string; onChange(event: object): void };
    const type = (name: string, value: string) => act(async () => field(name).onChange({ target: { value }, currentTarget: { value } }));
    const write = async (text: string) => {
      await type(input, text);
      await act(async () => { await vi.advanceTimersByTimeAsync(400); });
    };
    const switchTo = (next: WorkspaceIdentity) => act(async () => {
      select(next);
      dispatchWorkspaceChanged(next);
    });
    return { api, client, container, stored, save, select, field, type, write, fetch, profiles, switchTo };
  }

  async function localProjects() {
    const fixture = await projects('setup');
    const { client, container } = fixture;
    Object.assign(window, { location: { hostname: 'localhost' } });
    const recent = () => container.find('*', el => el.className === 'recent-path');
    expect(recent()).toBeUndefined();
    client.health = { trusted_local: true, remote_auth: { is_remote: true } };
    await renderWorkbench(client, 'en');
    expect(recent()).toBeUndefined();
    client.health = { trusted_local: true };
    Object.assign(window, { location: { hostname: 'localhost.example.com' } });
    await renderWorkbench(client, 'en');
    expect(recent()).toBeUndefined();
    Object.assign(window, { location: { hostname: 'localhost.' } });
    await renderWorkbench(client, 'en');
    const disconnect = () => renderWorkbench(client, 'en', undefined, undefined, { reconnecting: true });
    expect(recent()?.textContent).toContain('/repo');
    return { ...fixture, recent, disconnect };
  }

  test.each([
    ['offline', null, null],
    ['init', { trusted_local: false }, null],
    ['init', {}, null],
    ['quota', { trusted_local: true, is_remote: true }, null],
    ['quota', { trusted_local: true, auth_required: true }, null],
    ['quota', { trusted_local: false }, [0, 1]],
    ['quota', { trusted_local: false }, [1, 0]],
    ['init', { trusted_local: false }, [0, 1]],
    ['init', { trusted_local: false }, [1, 0]],
    ...(['503', 'network', 'abort', 'abort-delivered'] as const).flatMap(failure =>
      [[0, 1], [1, 0]].map(order => [failure, { trusted_local: false }, order] as const)),
  ] as const)('only a trusted local window remembers confirmed folders across switches: %s %j %j', async (loss, health, order) => {
    const { client, select, fetch, field, recent, disconnect } = await localProjects();
    for (const next of [beta, { path: '/repo', generation: 5 }, { ...beta, generation: 6 }]) {
      select(next);
      if (loss === 'init') await disconnect();
      await act(async () => {
        dispatchWorkspaceChanged(next);
        if (loss !== 'offline' && loss !== 'init') await disconnect();
      });
      if (loss !== 'offline') expect(recent()).toBeUndefined();
      await renderWorkbench(client, 'en');
    }
    const buttons = collectElements(recent()!, el => el.tagName === 'BUTTON');
    expect(buttons.map(el => propsOf(el).title)).toEqual(['/repo']);
    await act(async () => { buttons[0].dispatchEvent(new Event('click', { bubbles: true })); });
    expect(field(copy.setup.currentFolder).value).toBe('/repo');
    if (loss === 'offline') await disconnect();
    else {
      const denied = loss === 'quota' || loss === 'init' ? 1 : 0;
      const cancel = new AbortController();
      const check = (init: boolean) => init ? client.init() : BatonApiClient.prototype.refreshQuotas.call(client, cancel.signal);
      const answers = [deferred<Response>(), deferred<Response>()];
      if (order) fetch.mockReturnValueOnce(answers[0].promise);
      fetch.mockReturnValueOnce(answers[1].promise);
      const pending = [order && check(loss !== 'init'), check(loss === 'init')];
      for (const index of order ?? [1]) {
        await act(async () => {
          const reply = answers[index];
          if (index === 1 && loss.startsWith('abort')) cancel.abort();
          if (index === 1 && (loss === 'abort' || loss === 'network')) reply.reject(cancel.signal.reason ?? new TypeError('offline'));
          else if (index === 1 && loss === '503') reply.resolve(new Response(null, { status: 503 }));
          else reply.resolve(Response.json({ status: 'ok', ...(index === denied ? health : { trusted_local: true }) }));
          await pending[index];
        });
        if (index === denied) expect(recent()).toBeUndefined();
      }
      expect(client.health).toEqual({ status: 'ok', ...health });
    }
    expect(field(copy.setup.currentFolder).value).toBe('/beta');
    expect(recent()).toBeUndefined();
    client.health = { trusted_local: true };
    await renderWorkbench(client, 'en');
    expect(recent()?.textContent).not.toContain('/repo');
  });

  async function pendingPath(condition: string, locale: 'zh' | 'en' = 'en') {
    const project = await projects('setup', true, locale);
    const { api, profiles, save, switchTo } = project;
    if (condition === 'first') profiles.last_used = null;
    if (condition === 'missing') {
      const { scan, recommended } = readinessInput({ ready: false });
      api.scanCliRegistry.mockResolvedValueOnce({ scan: scan!, lineup: recommended! });
    }
    if (condition === 'failed') api.scanCliRegistry.mockRejectedValueOnce(new Error('scan failed'));
    if (condition === 'pending') api.scanCliRegistry.mockReturnValueOnce(deferred<never>().promise);
    const receipt = deferred<GuidedSession>();
    save.mockReturnValueOnce(receipt.promise);
    await switchTo(beta);
    return { ...project, receipt };
  }

  test.each(['first', 'missing', 'failed', 'pending', 'ready'].flatMap(condition =>
    (['en', 'zh'] as const).map(locale => ({ condition, locale }))))('target path retry ($condition, $locale)', async ({ condition, locale }) => {
    const { api, container, save, receipt } = await pendingPath(condition, locale);
    const { readiness, session } = MESSAGES[locale].guided.m3;
    const saving = locale === 'zh' ? '正在保存项目路径…' : 'Saving project path…';
    expect(drawer(container).open).toBe(false);
    expect(container.textContent).toContain(saving);
    expect(container.textContent).not.toContain(readiness.checkingHint);
    save.mockRejectedValueOnce(new Error('still offline'));
    await act(async () => receipt.reject(new Error('offline')));
    for (const [index, message] of ['offline', 'still offline'].entries()) {
      expect(save).toHaveBeenCalledTimes(index + 1);
      expect(drawer(container).open).toBe(false);
      expect(container.textContent).toContain(message);
      expect(container.textContent).not.toContain(saving);
      expect(container.textContent).not.toContain(readiness.checkingHint);
      await click(container, session.retrySave);
    }
    expect(drawer(container).open).toBe(!['pending', 'ready'].includes(condition));
    expect(container.textContent).not.toContain(saving);
    expect(save.mock.calls).toEqual(condition === 'ready'
      ? [path, path, path, [expect.objectContaining({ active_stage: 'blueprint' }), beta, 1]] : [path, path, path]);
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
  });

  test.each(['open', 'closed', 'switched'])('late target path receipt with tools %s', async intent => {
    const { container, receipt, stored, switchTo, save } = await pendingPath('first');
    if (intent === 'switched') await switchTo(alpha);
    else {
      await click(container, copy.m3.readiness.openSetup);
      if (intent === 'closed') await toggleTools(container);
    }
    await act(async () => receipt.resolve({ ...stored.get('/beta')!, workspace_path: '/beta', revision: 1 }));
    expect(drawer(container).open).toBe(intent === 'open');
    expect(container.textContent).not.toContain('Saving project path…');
    expect(save.mock.calls).toEqual(intent === 'switched' ? [path, returnPath] : [path]);
  });

  test.each([
    ['browse', 'answer', 'blueprint', true], ['select', 'refresh', 'blueprint', true], ['create', 'answer', 'blueprint', true],
    ['browse', 'refresh', 'setup', true], ['select', 'answer', 'setup', true], ['browse', 'answer', 'setup', false],
  ] as const)('%s: the %s arrives first, %s stage, Git ready: %s', async (action, first, stage, git) => {
    const { api, client, container, stored, save, select, field, type, write } = await projects(stage, git);
    const answer = deferred<WorkspaceInfo & WorkspaceIdentity>();
    client.selectWorkspace = client.createWorkspace = () => answer.promise;
    client.browseWorkspace = async () => ({ cancelled: false, path: '/beta', workspace: await answer.promise });
    if (action !== 'browse') await type(copy.setup.currentFolder, '/beta');
    await click(container, { browse: copy.setup.pickFolder, select: copy.setup.applyPath, create: MESSAGES.en.unattended.create }[action]);
    expect(save).not.toHaveBeenCalled(); // Opening Studio is no switch: the missing path stays missing.
    const selected = select(beta);
    if (first === 'refresh') await act(async () => dispatchWorkspaceChanged(beta));
    await act(async () => answer.resolve(selected));
    expect(save.mock.calls[0]).toEqual(path);
    expect(api.scanCliRegistry.mock.calls.filter(([folder]) => folder === '/beta')).toHaveLength(1);
    if (!git) return expect(save).toHaveBeenCalledOnce();
    vi.useFakeTimers();
    expect(field(input).value).toBe('Saved Beta');
    await write('First words');
    const writes = save.mock.calls.length;
    const alpha = { path: '/repo', generation: 5 };
    for (const next of [alpha, { ...beta, generation: 6 }]) {
      select(next);
      await act(async () => dispatchWorkspaceChanged(next));
    }
    expect(field(input).value).toBe('First words');
    // Each project got its path once, and every write carried the revision confirmed by the one before.
    expect(save.mock.calls.filter(([patch]) => patch.workspace_path)).toEqual([path, [{ workspace_path: '/repo' }, alpha, 2]]);
    expect(save.mock.calls.map((call) => call[2])).toEqual([...Array(writes).keys(), 2]);
    expect(stored.get('/repo')?.brainstorm.guided_input).toBeUndefined();
  });

  test.each([beta, { path: '/repo', generation: 5 }])('after another window opens %o this editor still works but saves only once reopened', async (moved) => {
    const { client, container, stored, save, select, field, write } = await projects('blueprint');
    const drafts = () => [...stored.values()].map(({ brainstorm }) => brainstorm.guided_input);
    vi.useFakeTimers();
    select(moved);
    await renderWorkbench(client, 'en', undefined, undefined, { defaultsVersion: 1 });
    expect(container.textContent).not.toContain(copy.m3.brainstorm.stale);
    await write('Kept words');
    expect(save.mock.calls.map((call) => call.slice(1))).toEqual([[{ path: '/repo', generation: 3 }, 2]]);
    expect(container.textContent).toContain('Moved');
    expect(field(input).value).toBe('Kept words');
    const back = { path: '/repo', generation: 6 };
    select(back);
    await write('More words'); // The server is back, but this session still belongs to the earlier opening.
    expect(drafts()).toEqual([undefined, 'Saved Beta']);
    await act(async () => dispatchWorkspaceChanged(back));
    await write('Saved words');
    expect(save.mock.lastCall?.[1]).toEqual(back);
    expect(drafts()).toEqual(['Saved words', 'Saved Beta']);
  });

  test('a failed edit keeps confirmed folders but opening one still waits for the draft', async () => {
    const { client, container, recent, write, select, save, stored } = await localProjects();
    select(beta);
    await act(async () => dispatchWorkspaceChanged(beta));
    const failure = new Error('Draft not saved');
    save.mockRejectedValueOnce(failure).mockRejectedValueOnce(failure);
    vi.useFakeTimers();
    await write('PENDING-B');
    expect(recent()?.textContent).toContain('/repo');
    const open = client.selectWorkspace = vi.fn(async () => select({ path: '/repo', generation: 5 }));
    await act(async () => { recent()!.find('button', () => true)!.dispatchEvent(new Event('click', { bubbles: true })); });
    await click(container, copy.setup.applyPath);
    expect(open).not.toHaveBeenCalled();
    expect(stored.get('/beta')?.brainstorm.guided_input).toBe('Saved Beta');
    await click(container, copy.setup.applyPath);
    expect(open).toHaveBeenCalledExactlyOnceWith('/repo');
    expect(stored.get('/beta')?.brainstorm.guided_input).toBe('PENDING-B');
  });

  test.each(['getWorkspaceInfo', 'getCliRegistry', 'conflict', 'unversioned', 'stale', 'elsewhere'] as const)(
    'a failed switch (%s) drops inherited folders on retry', async read => {
    const { api, client, container, select, recent, disconnect, save, stored } = await localProjects();
    const info = select(beta);
    const failed = read === 'getWorkspaceInfo' || read === 'getCliRegistry';
    if (read === 'conflict') save.mockRejectedValueOnce(new ApiError(409, 'Stale', { code: 'SESSION_CONFLICT' }));
    else if (failed) api[read].mockRejectedValueOnce(new Error('Setup failed'));
    else {
      stored.get(beta.path)!.workspace_path = beta.path;
      const identity = read === 'elsewhere' ? { path: '/other' } : { generation: read === 'stale' ? 8 : undefined };
      api.getWorkspaceInfo.mockResolvedValueOnce({ ...info, ...identity, has_commits: false });
    }
    if (read === 'getCliRegistry') await disconnect();
    await act(async () => dispatchWorkspaceChanged(beta));
    if (read === 'conflict' || failed) expect(container.textContent).toContain(read === 'conflict' ? copy.m3.launch.sessionConflict : 'Setup failed');
    else expect(recent()).toBeUndefined();
    if (read === 'conflict') {
      expect(save.mock.calls).toEqual([path]);
      const reload = deferred();
      const readSession = api.getGuidedSession.getMockImplementation()!;
      api.getGuidedSession.mockImplementationOnce(() => reload.promise.then(readSession));
      await click(container, copy.m3.brainstorm.reload);
      await act(async () => reload.resolve());
    } else await act(async () => {
      container.find('button', node => node.className === 'readiness-capsule__refresh')!.dispatchEvent(new Event('click', { bubbles: true }));
    });
    await renderWorkbench(client, 'en');
    if (read === 'conflict') expect(save.mock.calls.filter(([patch]) => patch.workspace_path)).toEqual([path, path]);
    expect(recent()?.textContent).toContain('/beta');
    expect(recent()?.textContent).not.toContain('/repo');
  });

  test.each(['offline', 'conflict'])('a target path that cannot be saved (%s) is shown and never resent by itself', async (reason) => {
    const { container, save, select } = await projects('blueprint');
    save.mockRejectedValueOnce(reason === 'offline' ? new Error('Disk is offline')
      : new ApiError(409, 'Stale', { code: 'SESSION_CONFLICT' }));
    select(beta);
    await act(async () => dispatchWorkspaceChanged(beta));
    expect(save.mock.calls).toEqual([path]);
    expect(container.textContent).toContain(reason === 'offline' ? 'Disk is offline' : copy.m3.launch.sessionConflict);
    if (reason === 'conflict') return;
    await clickNode(container.find('button', el => el.textContent === copy.m3.session.retrySave)!);
    expect(save.mock.calls).toEqual([path, path]);
    expect(container.textContent).not.toContain('Disk is offline');
  });
});

describe('startReplannedRevision with line notes', () => {
  const payload = revisionPayload();
  const sent = (...words: string[]) => [...words, 'Revised blueprint:\n\n# Revised RFC'].join('\n\n');

  function revisionSession(lineAnnotations?: string, requested = 'Add coverage'): GuidedSession {
    const session = buildSession('blueprint');
    session.workflow.guided_pending_launch = { ...payload };
    session.brainstorm.replan_contexts = { r1: JSON.stringify(stopped()) };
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

const toggleTools = (container: Parameters<typeof drawer>[0]) => act(async () => {
  container.find('button', node => node.className === 'readiness-capsule__pill')!.dispatchEvent(new Event('click', { bubbles: true }));
});

describe('entering Blueprint from a ready project', () => {
  const { mount, renderWorkbench } = createPhase31Harness();
  const control = (container: Awaited<ReturnType<typeof mount>>, name: string) =>
    container.find('button', node => node.className === 'readiness-capsule__' + name)!;
  test('demo keeps a failed check retryable across parent renders', async () => {
    const { api, client } = server();
    for (const read of [api.getGuidedSession, api.getWorkspaceInfo]) read.mockRejectedValue(new Error('offline'));
    const args = [client, 'en', undefined, undefined, { apiMode: 'demo' }] as const;
    const container = await mount(...args);
    for (const rerender of [false, true]) {
      if (rerender) await renderWorkbench(...args);
      expect(container.find('div', el => el.className.split(' ').includes('readiness-capsule'))!.textContent).toContain(readiness.checkFailed);
      expect(propsOf(control(container, 'refresh')).disabled).toBe(false);
    }
    await clickNode(control(container, 'refresh'));
    expect(api.getWorkspaceInfo).toHaveBeenCalledTimes(2);
  });

  const { readiness, session, lineup: { firstUse } } = MESSAGES.en.guided.m3;
  const stage = expect.objectContaining({ active_stage: 'blueprint' });
  const folder = { workspace_path: '/repo' };
  const remount = (workspace: WorkspaceIdentity) => act(async () => dispatchWorkspaceChanged(Object.assign(workspace, { generation: 4 })));

  async function enter(action: 'auto' | 'slow' | 'accept' | 'manual' | 'folder' | 'pending' = 'auto', focusOnly = false, order = '', remote = false) {
    const { api, client, profiles, workspace } = server({ draft: order.startsWith('manual') });
    client.remoteAuthInfo = { enabled: true, is_remote: remote, allow_remote_finalize: false, allow_remote_launch: false };
    api.getWorkspaceInfo.mockImplementation(async () => ({ ...workspaceInfo, ...workspace }));
    if (order.endsWith('initial')) api.getWorkspaceInfo.mockResolvedValueOnce(workspaceInfo);
    const save = api.saveGuidedSession.getMockImplementation()!;
    const saved = await save({ workspace_path: action === 'folder' ? null : '/repo', ...(action === 'slow' && { revision: 2 }) });
    if (order.includes('gap')) client.getGuidedSession = async () => saved;
    const first = action === 'accept' || action === 'manual';
    if (first || focusOnly || action === 'pending') profiles.last_used = null;
    const accepted = deferred<typeof profiles>();
    if (order) api.saveLastUsedLineup.mockReturnValueOnce(accepted.promise);
    const receipt = deferred<void>();
    const scan = api.scanCliRegistry.getMockImplementation()!;
    if (action === 'slow') api.scanCliRegistry.mockImplementationOnce(() => receipt.promise.then(() => scan('/repo')));
    else if (action !== 'pending') api.saveGuidedSession.mockImplementationOnce(patch => receipt.promise.then(() => save(patch)));
    const recovery = new Map<string, BlueprintDraft>();
    const lockGuidedSessionRef: NonNullable<GuidedWorkbenchProps['lockGuidedSessionRef']> = { current: null };
    const onBlueprintPending = vi.fn();
    const container = await mount(client, 'en', undefined, undefined, { draftRecovery: recovery, lockGuidedSessionRef, onBlueprintPending });
    if (first) await click(container, firstUse[action]);
    expect(container.textContent).not.toContain('Saving project path…');
    const toggle = (name = 'pill') => clickNode(control(container, name));
    const step = () => container.find('*', node => node.className === 'guided-workbench__body')!.getAttribute('data-step');
    const writes = () => api.saveGuidedSession.mock.calls.map(([patch]) => patch);
    const fail = () => act(async () => receipt.reject(new Error('offline')));
    const refresh = (providersVersion = 1, host = client) => renderWorkbench(host, 'en', undefined, undefined,
      { providersVersion, lockGuidedSessionRef, draftRecovery: recovery });
    return { api, client, container, onBlueprintPending, workspace, receipt, toggle, step, writes, fail, recovery, profiles, save, scan, lockGuidedSessionRef, refresh, accepted };
  }

  test.each(['GET', 'POST', 'empty', 'pending'])('a stage receipt waits for the latest check (%s)', async phase => {
    const { api, workspace, container, receipt, toggle, step, writes } = await enter();
    const info = { ...workspaceInfo, branch: 'main', ...workspace };
    const pending = deferred<typeof info>();
    if (phase === 'pending') api.getWorkspaceInfo.mockReturnValueOnce(pending.promise);
    else if (phase === 'empty') api.getWorkspaceInfo.mockResolvedValueOnce({ ...info, has_commits: false });
    else (phase === 'GET' ? api.getWorkspaceInfo : api.scanCliRegistry).mockRejectedValueOnce(new Error('offline'));
    await toggle('refresh');
    if (drawer(container).open) await toggle();
    await act(async () => receipt.resolve());
    expect([step(), writes()]).toEqual(['setup', [stage]]);
    if (phase === 'pending') await act(async () => pending.resolve(info));
    else await toggle('refresh');
    expect([step(), writes()]).toEqual(['brainstorm', [stage]]);
  });

  test('a conflict reload with unreadable profiles still requires first consent', async () => {
    const { api, container, recovery, refresh, step, writes } = await enter('pending');
    recovery.set('/repo', { guided_input: 'Unsent notes' });
    await refresh(0);
    api.saveGuidedSession.mockRejectedValueOnce(new ApiError(409, 'Stale', { code: 'SESSION_CONFLICT' }));
    await click(container, session.restoreDraft);
    api.getLineupProfiles.mockRejectedValueOnce(new Error('offline'));
    await click(container, MESSAGES.en.guided.m3.brainstorm.reload);
    expect([step(), writes()]).toEqual(['setup', [{ brainstorm: { guided_input: 'Unsent notes' } }]]);
    expect(container.textContent).toContain(firstUse.title);
  });

  test.each(['first', 'configured', 'reset', 'failed reset'])('a previous check failed before %s', async target => {
    const { api, client, container, refresh, step } = await enter('pending');
    api.getWorkspaceInfo.mockRejectedValueOnce(new Error('offline'));
    await refresh();
    const failed = () => Boolean(container.find('*', el => el.getAttribute('data-failed') === 'true'));
    expect(failed()).toBe(true);
    if (target.endsWith('reset')) {
      client.resetGuidedSession = target === 'reset' ? api.getGuidedSession : async () => { throw new Error('offline'); };
      for (const label of [session.reset, session.confirmReset]) await click(container, label);
      if (target === 'failed reset') return expect(failed()).toBe(true);
    } else {
      const next = server();
      if (target === 'first') next.profiles.last_used = null;
      await refresh(1, next.client);
    }
    expect(failed()).toBe(false);
    if (target !== 'configured') await click(container, firstUse.accept);
    expect(step()).toBe('brainstorm');
  });

  test.each([
    'early', 'late', 'legacy', 'initial', 'manual legacy', 'manual initial', 'other', 'stale', 'combined', 'generation', 'reset', 'failed reset',
    'gap same', 'manual gap same', 'gap stale', 'manual gap stale',
  ])('pending acceptance: %s', async order => {
    const manual = order.startsWith('manual');
    const { api, client, profiles, workspace, container, lockGuidedSessionRef, refresh, step, writes, receipt, fail, accepted } =
      await enter('pending', false, order);
    const gap = order.includes('gap');
    if (gap) {
      api.getWorkspaceInfo.mockResolvedValueOnce(workspaceInfo);
      await refresh(-1);
      expect(api.scanCliRegistry).toHaveBeenCalledTimes(2);
    }
    if (!manual) await click(container, firstUse.accept);
    if (order.endsWith('reset')) {
      client.resetGuidedSession = () => receipt.promise.then(() => api.getGuidedSession.mock.results[0].value);
      for (const label of [session.reset, session.confirmReset]) await click(container, label);
      expect(api.getGuidedSession).toHaveBeenCalledOnce();
      await (order === 'reset' ? act(async () => receipt.resolve()) : fail());
    } else {
      const { lineup, scan } = await api.scanCliRegistry.mock.results[0].value;
      const changed = { scan, lineup: { ...lineup, roles: { ...lineup.roles, tactical_planner: 'codex_sub' }, model_overrides: {} } };
      api.scanCliRegistry.mockResolvedValue(changed).mockImplementationOnce(() => receipt.promise.then(() => changed));
      const combined = order === 'combined';
      const invalid = order === 'other' ? { path: '/other' } : order.endsWith('stale') ? { generation: 4 } : null;
      if (invalid || order.endsWith('legacy')) api.getWorkspaceInfo.mockResolvedValueOnce({ ...workspaceInfo, ...invalid });
      if (!combined && !manual && !gap) await refresh();
      const lock = await act(async () => {
        if (manual) await click(container, firstUse.manual);
        return lockGuidedSessionRef.current!();
      });
      if (manual || gap) await refresh();
      await act(lock.flush);
      if (order !== 'generation') await act(async () => accepted.resolve(profiles));
      if (combined || order === 'early') await act(async () => {
        lock.release();
        if (combined) await refresh();
      });
      const saved = gap ? [folder] : [];
      if (gap) expect(api.saveGuidedSession).toHaveBeenCalledExactlyOnceWith(folder);
      expect(writes()).toEqual(saved);
      if (combined) {
        await fail();
        expect(writes()).toEqual([]);
        await refresh(2);
      } else await act(async () => receipt.resolve());
      if (!combined && order !== 'early') {
        expect(writes()).toEqual(saved);
        if (order === 'generation') await remount(workspace);
        await act(async () => lock.release());
      }
      expect(api.saveLastUsedLineup).toHaveBeenCalledTimes(manual ? 0 : 1);
      if (invalid) return expect([step(), writes(), api.scanCliRegistry.mock.calls.length]).toEqual(['setup', saved, gap ? 2 : 1]);
      if (order !== 'generation') {
        expect([step(), writes()]).toEqual(['brainstorm', [...saved, stage]]);
        if (manual) return expect(container.find('details', el => el.className === 'guided-launch-bar__drawer')?.open).toBe(true);
        const { roles, model_overrides } = api.saveLastUsedLineup.mock.calls[0][0];
        const selected = JSON.parse(String(writes().at(-1)?.workflow?.guided_selected_lineup));
        return expect([selected.roles, selected.model_overrides]).toEqual([roles, model_overrides]);
      }
    }
    await act(async () => order === 'failed reset' ? accepted.reject(new Error('late')) : accepted.resolve(profiles));
    expect([step(), writes()]).toEqual(['setup', []]);
    expect(container.textContent).toContain(order === 'failed reset' ? 'offline' : firstUse.title);
    expect(container.textContent).not.toContain(firstUse.failed);
  });

  test.each(['auto-conflict', 'away-input', 'away-stage', 'remount-input', 'switch-stage', 'switch-input', 'remote', 'reset', 'reset409', 'resetFail', 'manual-save', 'remount', 'untouched', 'focus', 'retry', 'conflict', 'accept', 'offline', 'history', 'restore', 'restore-retry', 'accept-check', 'accept-git', 'accept-blocked', 'card-blocked', 'card-git'])('slow checks with a warm draft: %s', async action => {
    const renders = vi.spyOn(tools, 'ProviderTools');
    vi.useFakeTimers();
    try {
      const accept = action.startsWith('accept');
      const direct = action.startsWith('card-');
      const { api, client, container, onBlueprintPending, receipt, step, writes, recovery, toggle, profiles, workspace, save, scan } = await enter('slow', accept || action === 'focus', '', action === 'remote');
      const canLeave = () => window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
      const expectGuard = (pending = true) =>
        expect.soft([canLeave(), onBlueprintPending.mock.lastCall]).toStrictEqual([!pending, [pending]]);
      const field = () => container.find('textarea', el => !!propsOf(el)['data-warm-draft']);
      expect(field()).toBeUndefined();
      await act(async () => { await vi.advanceTimersByTimeAsync(700); });
      const value = 'One\nTwo';
      const input = { brainstorm: { guided_input: value } };
      const untouched = action === 'untouched' || action === 'remote';
      const draft = field() && propsOf(field()!);
      expect([draft && { value: draft.value }, writes()]).toEqual([action === 'remote' ? undefined : { value: '' }, []]);
      if (action === 'manual-save') field()!.dispatchEvent(new Event('compositionstart', { bubbles: true }));
      if (action === 'focus') await act(async () => (draft!.onFocus as () => void)());
      else if (!untouched) await act(async () => {
        (draft!.onChange as (e: object) => void)({ target: { value } });
        expect.soft(onBlueprintPending).toHaveBeenLastCalledWith(true);
      });
      const edit = async (text: string) => {
        const before = renders.mock.calls.length;
        await act(async () => (propsOf(field()!).onChange as (e: object) => void)({ target: { value: text } }));
        expect(propsOf(field()!).value).toBe(text);
        expect(renders).toHaveBeenCalledTimes(before);
        return before;
      };
      const scanning = action === 'retry' ? await edit('One') : 0;
      expect.soft(canLeave()).toBe(untouched || action === 'focus');
      await act(async () => receipt.resolve());
      if (action === 'manual-save') field()!.dispatchEvent(new Event('compositionend', { bubbles: true }));
      if (action === 'retry') {
        const result = await scan('/repo');
        api.scanCliRegistry.mockResolvedValueOnce({ ...result, scan: { ...result.scan, drivers: [] }, lineup: { ...result.lineup, ready: true } });
        expect(renders.mock.calls.length).toBeGreaterThan(scanning);
        for (let i = 0; i < 2; i++) await toggle();
        expect(drawer(container).open).toBe(false);
        const ready = await edit('One more');
        expect(renders.mock.lastCall?.[0].readyCount).toBe(1);
        await renderWorkbench(client, 'en', undefined, undefined, { draftRecovery: recovery, providersVersion: 1 });
        expect(renders.mock.calls.length).toBeGreaterThan(ready);
        expect(renders.mock.lastCall?.[0].readyCount).toBe(0);
        await edit(value);
      }
      if (!untouched) {
        expect([step(), drawer(container).open, writes()]).toEqual(['setup', false, []]);
        if (action === 'focus') {
          await click(container, readiness.openSetup);
          return expect(drawer(container).open).toBe(true);
        }
        const pending = deferred<GuidedSession>();
        if (accept || direct || action === 'manual-save') {
          if (accept) api.saveLastUsedLineup.mockImplementationOnce(() => pending.promise.then(() => profiles));
          else api.saveGuidedSession.mockReturnValueOnce(pending.promise);
          if (!direct) await toggle();
          await click(container, direct ? 'Open Blueprint' : accept ? firstUse.accept : MESSAGES.en.guided.setup.useLineup);
          if (!direct) await toggle();
          expect(propsOf(field()!)).toMatchObject({ readOnly: true, value });
          await act(async () => (propsOf(field()!).onChange as (e: object) => void)({ target: { value: 'late' } }));
          const noGit = action.endsWith('-git');
          const blocked = action.endsWith('-blocked');
          if (noGit || blocked || action === 'accept-check') {
            if (noGit) api.getWorkspaceInfo.mockResolvedValueOnce({ ...workspaceInfo, ...workspace, branch: 'main', has_commits: false });
            if (blocked) {
              const result = await scan('/repo');
              api.scanCliRegistry.mockResolvedValueOnce({ ...result, lineup: { ...result.lineup, ready: false } });
            }
            await renderWorkbench(client, 'en', undefined, undefined, { draftRecovery: recovery, providersVersion: 1 });
            expect(api.scanCliRegistry).toHaveBeenCalledTimes(2);
            if (accept) expect.soft(propsOf(field()!).readOnly).toBe(true);
          }
          await act(async () => pending.resolve(accept ? await api.getGuidedSession() : await save(writes()[0])));
          if (blocked || noGit) {
            expect.soft(propsOf(field()!)).toMatchObject({ readOnly: false, value });
            expect([step(), writes()]).toEqual(['setup', [input]]);
            if (!direct) await click(container, readiness.openSetup);
            await renderWorkbench(client, 'en', undefined, undefined, { draftRecovery: recovery, providersVersion: 2 });
            expect(writes()).toHaveLength(1);
            await click(container, direct ? 'Open Blueprint' : MESSAGES.en.guided.setup.useLineup);
          }
          expect(writes()).toEqual([input, stage]);
          expect(step()).toBe('brainstorm');
          return expect(canLeave()).toBe(true);
        }
        const offline = new ApiError(503, 'Offline');
        const stale = new ApiError(409, 'Stale', { code: 'SESSION_CONFLICT' });
        if (['reset409', 'resetFail', 'history', 'offline', 'away-input', 'remount-input'].includes(action)) {
          api.saveGuidedSession.mockReturnValueOnce(pending.promise);
          await act(async () => { await vi.advanceTimersByTimeAsync(400); });
          expect(api.saveGuidedSession).toHaveBeenCalledWith(input, workspace, 2);
          expect(canLeave()).toBe(false);
        }
        if (action.startsWith('reset')) {
          const reset = deferred<GuidedSession>();
          client.resetGuidedSession = vi.fn(() => reset.promise);
          for (const label of [session.reset, session.confirmReset]) await click(container, label);
          expect(canLeave()).toBe(false);
          if (action !== 'reset') await act(async () => pending.reject(stale));
          expect(recovery.has('/repo')).toBe(false);
          if (action === 'resetFail') {
            await act(async () => reset.reject(offline));
            expect(onBlueprintPending).toHaveBeenLastCalledWith(true);
            return expect(recovery.get('/repo')).toEqual({ guided_input: value });
          }
          await act(async () => reset.resolve(await api.getGuidedSession()));
          expect(recovery.has('/repo')).toBe(false);
          return expect(canLeave()).toBe(true);
        }
        if (action === 'history') {
          await renderWorkbench(client, 'en', undefined, undefined, { draftRecovery: recovery, onBlueprintPending, route: { view: 'run', runId: 'old', stage: 'build' } });
          expect(step()).toBe('live');
          await act(async () => pending.reject(stale));
          expect.soft(canLeave()).toBe(false);
          await act(async () => dispatchWorkspaceChanged(Object.assign(workspace, { path: '/beta', generation: 4 })));
          expect(onBlueprintPending).toHaveBeenLastCalledWith(true);
          return expect([canLeave(), recovery.get('/repo')]).toEqual([false, { guided_input: value }]);
        }
        const entering = action === 'switch-stage';
        if (action.endsWith('-input') && action !== 'switch-input') await act(async () => pending.reject(stale));
        else if (action !== 'offline' && action !== 'switch-input') {
          const saving = api.saveGuidedSession.mockImplementationOnce(save);
          if (entering) saving.mockReturnValueOnce(pending.promise);
          else saving.mockRejectedValueOnce(action === 'retry' ? offline : stale);
          await click(container, 'Open Blueprint');
          expect(writes()).toEqual([input, stage]);
        }
        if (action.startsWith('switch-') || action.startsWith('away-') || action === 'remount-input') {
          recovery.set('/model-only', { selected_l0_model: null });
          if (!entering && action !== 'remount-input') {
            await renderWorkbench(client, 'en', undefined, undefined, { active: false, draftRecovery: recovery, onBlueprintPending });
            const beta = deferred<Awaited<ReturnType<typeof api.getGuidedSession>>>();
            api.getGuidedSession.mockImplementationOnce(() => {
              expectGuard();
              return beta.promise;
            });
            await act(async () => dispatchWorkspaceChanged(Object.assign(workspace, { path: '/beta', generation: 4 })));
            expectGuard();
            await act(async () => beta.resolve({ ...await api.getGuidedSession(), active_stage: 'blueprint', workspace_path: '/beta' }));
            expectGuard();
            await renderWorkbench(client, 'en', undefined, undefined, { draftRecovery: recovery, onBlueprintPending });
            expectGuard();
          }
          await save({ active_stage: 'blueprint', revision: 4, brainstorm: { guided_input: 'Other window' } });
          await act(async () => dispatchWorkspaceChanged({ ...Object.assign(workspace, { path: '/repo', generation: 5 }) }));
          if (entering) await act(async () => pending.reject(stale));
          expect([canLeave(), recovery.get('/repo')]).toEqual([false, { guided_input: value }]);
          expect(writes()).toHaveLength(action.endsWith('-stage') ? 2 : action === 'switch-input' ? 0 : 1);
          expect((await api.getGuidedSession()).brainstorm.guided_input).toBe('Other window');
          await click(container, session.restoreDraft);
          expect(api.saveGuidedSession).toHaveBeenLastCalledWith(input, workspace, 4);
          return expectGuard(false);
        }
        const again = action === 'restore-retry' || action === 'auto-conflict';
        const checked = deferred<void>();
        if (action !== 'retry' && action !== 'offline') {
          expect(recovery.get('/repo')).toEqual({ guided_input: value });
          await save({ brainstorm: { guided_input: 'Other window' } });
          const reload = deferred<Awaited<ReturnType<typeof api.getGuidedSession>>>();
          if (again) {
            api.getGuidedSession.mockReturnValueOnce(reload.promise);
            api.scanCliRegistry.mockImplementationOnce(() => checked.promise.then(() => scan('/repo')));
          }
          if (action === 'remount') await remount(workspace);
          else await click(container, MESSAGES.en.guided.m3.brainstorm.reload);
          if (again) {
            expect.soft(canLeave()).toBe(false);
            await act(async () => reload.resolve(await api.getGuidedSession()));
          }
          expect.soft(canLeave()).toBe(false);
          expect((await api.getGuidedSession()).brainstorm.guided_input).toBe('Other window');
          if (action.startsWith('restore')) api.saveGuidedSession.mockReturnValueOnce(pending.promise);
          await click(container, session.restoreDraft);
        }
        if (action === 'auto-conflict') {
          expect((await api.getGuidedSession()).brainstorm.guided_input).toBe(value);
          expect(propsOf(field()!)).toMatchObject({ value, readOnly: false });
          await save({ revision: 5, brainstorm: { guided_input: 'Newer window' } });
          api.saveGuidedSession.mockRejectedValueOnce(stale);
          await act(async () => checked.resolve());
          expect(writes()).toEqual([input, stage, input, stage]);
        } else if (action.startsWith('restore') || action === 'offline') {
          if (again) expect.soft(propsOf(field()!)).toMatchObject({ value, readOnly: true });
          expect.soft(canLeave()).toBe(false);
          await act(async () => pending.reject(offline));
          if (again) expect.soft(propsOf(field()!)).toMatchObject({ value, readOnly: true });
          expect(canLeave()).toBe(false);
          const notice = container.find('div', el => el.className === 'guided-workbench__notice' && el.textContent.includes(session.retrySave));
          if (again) api.saveGuidedSession.mockRejectedValueOnce(stale);
          await click(notice!, session.retrySave);
        } else if (action === 'retry') {
          expect(propsOf(field()!).readOnly).toBe(true);
          await click(container, session.retrySave);
        }
        if (again) {
          expect.soft([canLeave(), recovery.get('/repo')]).toEqual([false, input.brainstorm]);
          await click(container, MESSAGES.en.guided.m3.brainstorm.reload);
          expect((await api.getGuidedSession()).brainstorm.guided_input).toBe(action === 'auto-conflict' ? 'Newer window' : 'Other window');
          await click(container, session.restoreDraft);
        }
        expect(canLeave()).toBe(true);
        if (action === 'offline') return;
        expect(propsOf(container.find('textarea', el => el.className.includes('guided-brainstorm__input'))!).value).toBe(value);
      } else expect(writes()).toEqual([stage]);
      expect([step(), field()]).toStrictEqual(['brainstorm', undefined]);
      expect(api.scanCliRegistry).toHaveBeenCalledTimes(['restore-retry', 'auto-conflict'].includes(action) ? 3 : ['conflict', 'restore', 'remount', 'retry'].includes(action) ? 2 : 1);
    } finally {
      renders.mockRestore();
      vi.useRealTimers();
    }
  });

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

  test.each(['closed again', 'still open', 'another path typed', 'stage path'])('tools opened during a save hold the automatic step (%s)', async tools => {
    const savingStage = tools === 'stage path';
    const { api, container, receipt, toggle, step, writes, workspace } = await enter(savingStage ? 'auto' : 'folder');
    const held = savingStage ? [stage] : [folder];
    const path = () => propsOf(container.find('input', node => node.className === 'guided-setup__input')!);
    await toggle();
    const typed = savingStage || tools === 'another path typed';
    if (typed) {
      await act(async () => (path().onChange as (event: object) => void)({ target: { value: '/other' } }));
    }
    const closed = savingStage || tools === 'closed again';
    if (closed) await toggle();
    await act(async () => receipt.resolve());
    if (!closed) {
      expect([step(), drawer(container).open, writes()]).toEqual(['setup', true, held]);
      await toggle();
    }
    if (typed) {
      expect([step(), path().value, writes()]).toEqual(['setup', '/other', held]);
      await toggle('refresh');
      expect(api.scanCliRegistry).toHaveBeenLastCalledWith('/repo', true, expect.any(AbortSignal), workspace);
      expect([step(), path().value, writes()]).toEqual(['setup', '/other', held]);
      await toggle();
      await click(container, MESSAGES.en.guided.setup.resetPath);
      expect([step(), drawer(container).open, writes()]).toEqual(['setup', true, held]);
      await toggle();
    }
    expect([step(), drawer(container).open, writes()]).toEqual(['brainstorm', false, savingStage ? [stage] : [folder, stage]]);
  });

  test.each(['first', 'configured'])('a legacy folder reopens with its own consent (%s)', async next => {
    const { api, client, profiles } = server();
    api.getLineupProfiles.mockResolvedValueOnce({ profiles: [], last_used: null });
    client.getGuidedSession = async () => ({ ...await api.getGuidedSession(), workspace: undefined });
    const container = await mount(client, 'en');
    if (next === 'first') profiles.last_used = null;
    const info = { ...workspaceInfo, branch: 'main', path: '/next' };
    api.getWorkspaceInfo.mockResolvedValue(info);
    client.browseWorkspace = async () => ({ cancelled: false, path: info.path, workspace: info });
    await click(container, MESSAGES.en.guided.setup.pickFolder);
    expect(api.getGuidedSession).toHaveBeenCalledTimes(2);
    expect(api.getLineupProfiles.mock.invocationCallOrder[1]).toBeLessThan(api.scanCliRegistry.mock.invocationCallOrder[1]);
    expect(api.scanCliRegistry.mock.calls).toEqual([
      ['/repo', false, expect.any(AbortSignal)], ['/next', false, expect.any(AbortSignal)],
    ]);
    expect(api.scanCliRegistry.mock.calls.map(args => args[2]?.aborted)).toEqual([true, false]);
    if (next === 'first') await click(container, firstUse.accept);
    expect(api.saveGuidedSession.mock.calls.map(([patch]) => patch)).toEqual([{ workspace_path: '/next' }, stage]);
  });

  test.each([null, '/next'])('a failed stage stays with its project when opening another (saved path %s)', async path => {
    const { api, client, container, workspace, toggle, step, fail } = await enter();
    const next = { path: '/next', generation: 4 };
    const info = { ...workspaceInfo, ...next };
    const destination = server().api;
    await destination.saveGuidedSession({ workspace_path: path });
    client.browseWorkspace = vi.fn(async () => {
      api.getWorkspaceInfo.mockResolvedValue(info);
      api.getGuidedSession.mockImplementation(async () => ({ ...await destination.getGuidedSession(), workspace: next }));
      api.saveGuidedSession.mockImplementation(destination.saveGuidedSession);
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
    const remember = path === null ? [[{ workspace_path: '/next' }, next]] : [];
    expect(api.saveGuidedSession.mock.calls).toEqual([kept, kept, kept, ...remember, [stage, next]]);
  });

  test.each(['check', 'retry'])('reset drops the failed %s and enters with the fresh session', async phase => {
    const { api, client, container, writes, step, fail, toggle, workspace } = await enter();
    await fail();
    const failed = () => container.textContent.includes(readiness.checkFailed);
    api.getWorkspaceInfo.mockRejectedValueOnce(new Error('offline'));
    await toggle('refresh');
    expect(failed()).toBe(true);
    if (phase === 'retry') api.getWorkspaceInfo.mockRejectedValue(new Error('offline'));
    client.resetGuidedSession = api.getGuidedSession;
    for (const label of [session.reset, session.confirmReset]) await click(container, label);
    api.getWorkspaceInfo.mockResolvedValue({ ...workspaceInfo, ...workspace });
    expect(failed()).toBe(phase === 'retry');
    if (phase === 'retry') {
      await toggle('refresh');
      expect(failed()).toBe(false);
      if (drawer(container).open) await toggle();
    }
    expect([step(), writes()]).toEqual(['brainstorm', [stage, stage]]);
  });

  test.each(['reload', 'reset'])('%s after a failed stage enters from the server session', async action => {
    const { api, client, container, writes, step, fail, save } = await enter();
    if (action === 'reload') await save(writes()[0]);
    await fail();
    if (action === 'reset') {
      client.resetGuidedSession = vi.fn(() => api.getGuidedSession());
      for (const label of [session.reset, session.confirmReset]) await click(container, label);
    } else {
      api.saveGuidedSession.mockRejectedValueOnce(new ApiError(409, 'Session updated elsewhere', { code: 'SESSION_CONFLICT' }));
      await click(container, session.retrySave);
      expect([step(), writes()]).toEqual(['setup', [stage, stage]]);
      expect(container.textContent).toContain(MESSAGES.en.guided.m3.launch.sessionConflict);
      await click(container, MESSAGES.en.guided.m3.brainstorm.reload);
      expect(container.textContent).not.toContain(MESSAGES.en.guided.m3.launch.sessionConflict);
    }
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
