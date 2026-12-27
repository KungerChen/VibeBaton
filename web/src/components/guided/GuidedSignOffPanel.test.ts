import { receiptCases } from './gateReceipt.testSupport';
import { act, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import {
  ApiError, BatonApiClient, type ArtifactText, type EvidenceCriterion, type FinalizeResult, type GateCommandResult,
  type HumanInterventions, type LineageRunSnapshot, type RollbackMode, type RunEvidenceResponse, type RunTranslationsResponse,
  type UnattendedChecklist,
} from '../../api/client';
import { collectElements, deferred, elements, mount as mountDom, propsOf, unmountAll, type MountOptions } from '../../testSupport/reactDom';
import {
  APPROVE_MAIN as approveMain, createSignOffHarness, defaultSignOffProps, makeSignOffLineage, makeSignOffSummary,
  SIGN_OFF_EN as en, SIGN_OFF_SHAS,
} from '../../testSupport/signOffFixtures';
import { MESSAGES } from '../../i18n/messages';
import { setExpressionStyle } from '../../lib/expressionStyle';
import { LIVE_EVENT_LIMIT } from '../../state/runStore';
import { parseHash } from '../../lib/hashRoute';
import { dispatchLanding, setLandingNavigator, setLandingNotifier } from '../../lib/locationLanding';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import {
  GuidedSignOffPanel,
  LANDING_IDS,
  buildFinalizePayload,
  landSignOffSection,
  loadSignOffLineage,
  signOffApprovalActivity,
  summarizeSignOff,
  verificationState,
  type GuidedSignOffPanelProps,
  type SignOffLineage,
} from './GuidedSignOffPanel';
import { EvidenceMatrix, criteriaChangeNote } from './EvidenceMatrix';
import { signOffDeliverablesFromSnapshot, signOffSummaryFromSnapshot } from './GuidedWorkbench';
import { SignOffOutcomeCard } from './SignOffOutcomeCard';
import { LineageTimeMachine, type LineageTimeMachineProps } from './LineageTimeMachine';
import type { GateReceipt, RunDiffFile, RunDiffResponse } from '../../api/client';
import { SignoffDiffViewer, type SignoffDiffViewerProps } from './SignoffDiffViewer';
import { summarizeRepairFailures } from './FailureRecoverySection';
import { V1_REPAIR_EVENTS } from '../../engine/repairEvents.fixture';
import { MAX_COMPILED_CHARS, compileLineAnnotations, draftKey, type LineAnnotation } from './signoffAnnotations';

const { A, B, C, M, LATER } = SIGN_OFF_SHAS;
const summary = makeSignOffSummary();
const lineage = makeSignOffLineage();
const mergedLineage: SignOffLineage = {
  ...lineage, status: 'COMPLETED', currentBaseSha: M, mergedSha: M, preMergeSha: B,
};
const gate: GateCommandResult = {
  command: 'npm test', passed: false, exit_code: 1, stdout: '', stderr: 'assertion failed', duration_sec: 0.2,
};

test('sign-off keeps approval attribution distinct across the full run history', () => {
  const activity = signOffApprovalActivity([
    { kind: 'approval_policy_updated', actor: 'engine' },
    { kind: 'human_decision', actor: 'human', payload_json: '{"decision":"approve","source":"human"}' },
    { kind: 'human_decision', actor: 'human', payload: { decision: 'reject' } },
    { kind: 'human_decision', actor: 'engine', payload: { decision: 'approve', source: 'policy_apply' } },
    { kind: 'auto_approved', actor: 'engine' },
    { kind: 'scope_deferred', actor: 'engine' },
    ...Array.from({ length: 210 }, () => ({ kind: 'task_started' })),
    { kind: 'scope_deferred_resolved', actor: 'engine' },
    { kind: 'final_gate_approved', actor: 'human' },
  ]);
  expect(activity).toEqual({ human_approvals: 2, policy_auto_handled: 3, scope_deferred: 1,
    scope_deferred_resolved: 1, auto_approved: 1, policy_updated: 1 });
  const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
    lineage: { ...lineage, approvalActivity: activity },
  })));
  expect(markup).toContain('data-approval-activity="run-42"');
  expect(markup).toContain('Human approval</dt><dd>2');
  expect(markup).toContain('Policy auto-handled</dt><dd>3');
});

function approval(reintegrated = false): FinalizeResult {
  return { ok: true, run_id: 'run-42', action: 'approve', status: 'COMPLETED', backup_tag: null,
    base_branch: 'main', base_head: M, merged_commit: M, changed_files: ['src/example.ts'],
    reintegrated, gates: reintegrated ? [{ ...gate, passed: true, exit_code: 0, stderr: '' }] : [] };
}

/** The answer of `getLineageRun`: run-42 waits for sign-off and revises run-parent. */
function lineageRun(id: string, more: Partial<LineageRunSnapshot> = {}): LineageRunSnapshot {
  return {
    run: id === 'run-42' ? { id, status: 'READY_FOR_FINAL_GATE', ...lineage.lineage }
      : { id, status: 'SUPERSEDED', parent_run_id: null, base_ref: 'main', start_sha: A, result_sha: B },
    events: [], milestones: [], tasks: [], quotas: [], telemetry: null, ...more,
  };
}

/** A rollback that reports `restoredTo`, or the target each mode really has. */
function rollbackTo(restoredTo?: string, baseHead = A) {
  return vi.fn(async (runId: string, mode: RollbackMode) => ({ ok: true as const, run_id: runId, mode, status: 'PAUSED' as const,
    restored_to: restoredTo ?? (mode === 'abandon_all' ? A : B), base_branch: 'main', base_head: baseHead }));
}

function defaultProps(overrides: Partial<GuidedSignOffPanelProps> = {}): GuidedSignOffPanelProps {
  return defaultSignOffProps(
    {
      summary, lineage,
      finalizer: vi.fn(async () => approval()),
      rollbacker: rollbackTo(),
      priorRfc: '# Original RFC\nKeep this scope',
      onRequestRevision: vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const })),
    },
    overrides,
  );
}

const harness = createSignOffHarness(defaultProps, () => machineElements());
const { findButton, button, click, html } = harness;
const currentView = () => harness.view;

async function mount(overrides: Partial<GuidedSignOffPanelProps> = {}, probeCard = false, setup?: MountOptions['setup']) {
  return harness.mountPanel(overrides, {
    setup,
    transformView: probeCard
      ? (rendered) => {
          const card = elements(rendered).find((item) => item.type === SignOffOutcomeCard);
          assert(isValidElement<Parameters<typeof SignOffOutcomeCard>[0]>(card));
          return SignOffOutcomeCard(card.props);
        }
      : undefined,
  });
}

function machine() {
  const node = elements(currentView()).find((item) => item.type === LineageTimeMachine);
  assert(isValidElement<LineageTimeMachineProps>(node), 'Expected LineageTimeMachine');
  return node.props;
}

// Inspect the actual rail buttons and preview actions rendered by the selected panel.
function machineElements() {
  return elements(LineageTimeMachine(machine()));
}

function targetButton(key: string) {
  const node = machineElements().find((item) => item.type === 'button' && item.props['data-target'] === key);
  assert(node, `Expected time machine target ${key}`);
  return node;
}

async function selectMode(mode: RollbackMode) {
  const node = machineElements().find((item) => item.type === 'button' && item.props['data-mode'] === mode);
  assert(node, `Expected time machine mode ${mode}`);
  expect(node.props.disabled).toBe(false);
  await act(async () => { (node.props.onClick as () => void)(); });
}

function reviseBox() {
  const node = elements(currentView()).find((item) => item.type === Textarea);
  assert(node, 'Expected the revise box');
  return node;
}

async function typeNote(value: string) {
  await act(async () => { (reviseBox().props.onChange as (event: unknown) => void)({ currentTarget: { value } }); });
}

function barHtml() {
  const node = elements(currentView()).find((item) => item.props.className === 'guided-sign-off__bar');
  assert(node, 'Expected the action bar');
  return renderToStaticMarkup(node);
}

function confirmationHtml() {
  const group = machineElements().find((node) => node.props.role === 'group' && node.props['aria-label'] === en.m3.rollback.confirm);
  assert(group, 'Expected rollback confirmation');
  return renderToStaticMarkup(group);
}

function matrix() {
  const node = elements(currentView()).find((item) => item.type === EvidenceMatrix);
  assert(node, 'Expected EvidenceMatrix');
  return node;
}

/** Answer the evidence request of the matrix with these criteria. */
async function loadEvidence(criteria: EvidenceCriterion[], more: Partial<RunEvidenceResponse> = {}) {
  await act(async () => {
    (matrix().props.onEvidenceLoaded as (value: RunEvidenceResponse) => void)({
      run_id: 'run-42', rfc_available: true, run_level_receipts: [], criteria,
      summary: { criteria: criteria.length, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 0 }, ...more,
    });
  });
}

afterEach(() => {
  dispatchLanding({ view: 'none' }, { local: true, onLab: false });
  setLandingNavigator();
  setLandingNotifier();
  unmountAll();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('unattended sign-off', () => {
  test.each(receiptCases)('%s receipt', (_, receipts, state) => {
    expect(verificationState(receipts)).toBe(state);
  });
  const t = MESSAGES.en.unattended;
  const limit = { warn: 3, stop: 5 };
  const limits = { invocations: limit, model_minutes: limit, reported_cost_usd: limit, rework: limit };
  const usage = { invocations: 2, model_minutes: 1, reported_cost_usd: 0.75, rework: 1 };
  const retry: UnattendedChecklist['actions'][number] = {
    run_id: 'run-parent', node_id: 'M1-T1', kind: 'retry_with_scope', reason: 'Missing tests', cost_usd: null,
    added_paths: ['tests/a', 'tests/b'], model_changes: [{ from: 'small', to: 'large' }],
    flags: [
      { sha: A, kind: 'test_modified', path: 'tests/a', tags: ['assertion_removed', 'skip_added'] },
      { sha: B, kind: 'test_modified', path: 'tests/a' },
      { sha: B, kind: 'test_deleted', path: 'tests/b' },
      { sha: B, kind: 'verify_cmd', path: 'plan.json' },
      { sha: B, kind: 'config', path: '.baton/baton.toml' },
      { sha: B, kind: 'out_of_scope', path: 'other.py' },
    ],
  };
  const unattended: UnattendedChecklist = {
    merge_sha: M, usage, limits, remaining: usage, coverage: { reported: 1, total: 2 }, unresolved: ['Check output'],
    actions: [retry, { ...retry, run_id: 'run-42', node_id: 'M2', kind: 'milestone_amendment', reason: 'Split task',
      flags: [], added_paths: [], model_changes: [], cost_usd: 0 }],
  };

  test('mounts chain evidence and excludes the chain in the originating workspace without approving', async () => {
    const workspace = { path: '/original', generation: 7 };
    const client = new BatonApiClient();
    const scoped = client.withRunWorkspace(workspace);
    vi.spyOn(client, 'withRunWorkspace').mockReturnValue(scoped);
    vi.spyOn(scoped, 'getLineageRun').mockImplementation(async id =>
      lineageRun(id, { unattended: id === 'run-42' ? unattended : undefined }));
    scoped.markOutlier = vi.fn(async () => ({
      before: limits, after: { ...limits, rework: { warn: 9, stop: null } },
    }));
    const finalizer = vi.fn();
    const { container } = await mountDom(createElement(GuidedSignOffPanel, defaultProps({
      lineage: undefined, lineageLoader: id => loadSignOffLineage(client, id, workspace), finalizer,
    })));
    const [panel] = container.querySelectorAll(`section[aria-label="${t.checklist}"]`);
    for (const text of [M, '1/2', '$0.7500', t.costHint, 'small → large', 'Missing tests', 'Check output',
      MESSAGES.en.approvalPolicy.eventLabels.auto_approved, 'Split task']) expect(panel.textContent).toContain(text);
    expect(panel.querySelectorAll('article').map(el => el.textContent)).toEqual([
      expect.stringContaining('Unknown'), expect.stringContaining('$0.0000'),
    ]);
    expect(panel.querySelectorAll('li').map(el => el.textContent)).toEqual(retry.added_paths.map(p => t.addedPaths + ' · ' + p));
    expect(panel.querySelectorAll('.guided-sign-off__error').map(el => el.textContent)).toEqual(
      retry.flags.map(f => [t[f.kind], f.path + ' @ ' + f.sha, ...f.tags?.map(tag => t[tag]) ?? []].join(' · ')));
    expect(panel.querySelectorAll('a')[0].getAttribute('href')).toBe(scoped.runReportUrl('run-parent'));
    const localized = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
      summary: { ...summary, reportUrl: '' }, locale: 'zh', lineage: await loadSignOffLineage(client, 'run-42', workspace),
    })));
    expect(localized).toContain('href="/api/runs/run-42/report?lang=zh"');
    expect(localized).toContain('/api/runs/run-parent/report?lang=zh&amp;expected_workspace=');
    const [exclude] = panel.querySelectorAll('button');
    expect(exclude.textContent).toBe(t.outlier);
    await act(async () => { exclude.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(scoped.markOutlier).toHaveBeenCalledExactlyOnceWith('run-42', workspace);
    expect(panel.textContent).toContain(t.change('Warn at 3 / Pause at 5', 'Warn at 9 / Reminder only'));
    expect(panel.querySelectorAll('button')).toHaveLength(0);
    expect(finalizer).not.toHaveBeenCalled();
  });

  test('requires a second manual approval for the integrated candidate and rejects an unrelated receipt', async () => {
    const next = deferred<SignOffLineage>();
    const lineageLoader = vi.fn().mockResolvedValueOnce({ ...lineage, unattended }).mockReturnValueOnce(next.promise);
    const finalizer = vi.fn().mockRejectedValueOnce(new ApiError(409, 'changed', { code: 'UNATTENDED_CHECKLIST_CHANGED' }))
      .mockResolvedValueOnce(approval());
    const onFinalized = vi.fn();
    await mount({ lineage: undefined, lineageLoader, finalizer, onFinalized });
    expect(findButton(t.outlier)).toBeUndefined();
    await click(approveMain);
    expect(finalizer).toHaveBeenCalledExactlyOnceWith('run-42', { action: 'approve', reviewed_merge_sha: M });
    expect(button(en.signOff.approve).props.disabled).toBe(true);
    await act(async () => next.resolve({ ...lineage, unattended: { ...unattended, merge_sha: LATER } }));
    expect(html()).toContain(t.UNATTENDED_CHECKLIST_CHANGED);
    expect(html()).toContain(LATER);
    expect(finalizer).toHaveBeenCalledTimes(1);
    await click(approveMain);
    expect(finalizer).toHaveBeenLastCalledWith('run-42', { action: 'approve', reviewed_merge_sha: LATER });
    expect(onFinalized).not.toHaveBeenCalled();
    expect(button(approveMain).props.disabled).toBe(true);
  });

  test('keeps a missing or rejected candidate locked and preserves manual approval with a fresh SHA', async () => {
    const finalizer = vi.fn().mockRejectedValueOnce(new ApiError(409, 'old', { code: 'UNATTENDED_CHECKLIST_CHANGED' }))
      .mockResolvedValueOnce(approval(true));
    const onFinalized = vi.fn();
    const candidate = (merge_sha: string | null) => ({ ...lineage, unattended: { ...unattended, merge_sha } });
    const rerender = await mount({ lineage: candidate(null), finalizer, onFinalized,
      approvalLoader: async run_id => ({ run_id, approval: null }) });
    expect(button(approveMain).props.disabled).toBe(true);
    await rerender({ lineage: candidate(C) });
    await click(approveMain);
    await rerender({ lineage: candidate(C) });
    expect(button(approveMain).props.disabled).toBe(true);
    await rerender({ lineage: candidate(M) });
    expect(finalizer).toHaveBeenCalledTimes(1);
    await click(approveMain);
    expect(finalizer).toHaveBeenLastCalledWith('run-42', { action: 'approve', reviewed_merge_sha: M, background: true });
    expect(onFinalized).toHaveBeenCalledExactlyOnceWith(approval(true));
  });
});

describe('sign-off summary', () => {
  test('preserves payload and verification wording without overstating test results', () => {
    expect(buildFinalizePayload('revise', '  add coverage  ')).toEqual({ action: 'revise', note: 'add coverage' });
    expect(buildFinalizePayload('approve', ' ')).toEqual({ action: 'approve' });
    expect(summarizeSignOff(summary, 'en').allPassed).toBe(true);
    expect(summarizeSignOff({ ...summary, testsPassed: 0, testsTotal: 0 }, 'en').allPassed).toBe(false);
    expect(summarizeSignOff({ ...summary, testsPassed: 9 }, 'zh').allPassed).toBe(false);
  });

  test('review separation waivers load from events and show node, round, model and actor in the summary', async () => {
    const waived = MESSAGES.en.signoff.reviewSeparation.waived;
    const getLineageRun = vi.fn(async (id: string) => lineageRun(id, {
      events: id === 'run-42' ? [
        { kind: 'review_separation_waived', actor: 'human', payload_json: JSON.stringify({
          node_id: 'M1-T1', round: 0, model_key: 'provider/model-a', actor: 'human',
        }) },
      ] : [],
    }));
    const loaded = await loadSignOffLineage({ getLineageRun }, 'run-42');
    expect(loaded.waivedAnnotations).toEqual([
      { node: 'M1-T1', round: 0, model: 'provider/model-a', actor: 'human' },
    ]);
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ lineage: loaded })));
    expect(markup).toContain(waived.title);
    expect(markup).toContain(waived.detail);
    expect(markup).toContain('M1-T1');
    expect(markup).toContain('Round');
    expect(markup).toContain('provider/model-a');
    expect(markup).toContain('human');
    expect(markup.indexOf('guided-sign-off__waivers')).toBeGreaterThan(markup.indexOf('id="signoff-kpis"'));
    expect(markup.indexOf('guided-sign-off__waivers')).toBeLessThan(markup.indexOf('id="signoff-proof-title"'));
    expect(markup).not.toContain('<dialog');
    const zh = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ lineage: loaded, locale: 'zh' })));
    expect(zh).toContain(MESSAGES.zh.signoff.reviewSeparation.waived.title);
    expect(zh).toContain('轮次');
    expect(zh).toContain('操作者');
    const plain = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps()));
    expect(plain).not.toContain(waived.title);
    expect(plain).not.toContain('guided-sign-off__waivers');
  });

  test('open review issues from the run events show on sign-off even without the diff viewer', () => {
    const repair = summarizeRepairFailures(V1_REPAIR_EVENTS as unknown as Record<string, unknown>[]);
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ summary, repair, locale: 'zh' })));
    expect(markup).toContain('data-field="repair-open-items"');
    expect(markup).toContain('未结问题：B001');
    expect(renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ summary }))))
      .not.toContain('repair-open-items');
  });

  test('the count is worded as tasks completed and never claims that verification checks passed', () => {
    // It counts tasks whose status is PASSED; whether any check ran for them is a different fact.
    for (const locale of ['en', 'zh'] as const) {
      const copy = MESSAGES[locale].guided.signOff;
      const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ locale, summary })));
      for (const text of [copy.kpiTests, copy.testsPassed, copy.testsSummary(9, 12)]) {
        expect(text).not.toMatch(/check|verif|检查|验证/i);
      }
      expect(markup).toContain(copy.kpiTests);
      expect(markup).toContain('>12/12</strong>');
      expect(markup).not.toContain(`12/12 · ${copy.testsPassed}`);
    }
    expect(summarizeSignOff(summary, 'en').tests).toBe('12/12 · All tasks completed');
    expect(summarizeSignOff({ ...summary, testsPassed: 9 }, 'zh').tests).toBe('9/12 个任务已完成');
  });

  test('renders the actual lineage, report link, files, deliverables and cost', () => {
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ summary: {
      ...summary, totalCostUsd: 0.425, workspacePath: '/repo',
      deliverables: [{ id: 'T1', title: 'Health check', status: 'PASSED', summary: 'Completed' }],
    }, initialReportMarkdown: '## Battle report' })));
    expect(markup).toContain('run-parent');
    expect(markup).toContain(`title="${A}"`);
    expect(markup).toContain(`title="${B}"`);
    expect(markup).toContain(`title="${C}"`);
    expect(markup).toContain('/api/runs/run-42/report');
    expect(markup).toContain('src/example.ts');
    expect(markup).toContain('Health check');
    expect(markup).toContain('$0.425');
    expect(markup).not.toContain('Battle report');
  });

  test('sanitizes unsafe summary.reportUrl schemes and falls back to the same-origin run report path', () => {
    for (const unsafeUrl of ['javascript:alert(1)', '  JavaScript:alert(1) ', 'data:text/html,xss', 'vbscript:msgbox(1)', '//evil.example/report', 'relative/report']) {
      const digest = summarizeSignOff({ ...summary, reportUrl: unsafeUrl }, 'en');
      expect(digest.reportUrl).toBe('');
      const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
        runId: 'run-42/a',
        summary: { ...summary, reportUrl: unsafeUrl },
      })));
      expect(markup).toContain('href="/api/runs/run-42%2Fa/report"');
      expect(markup).not.toContain('javascript:');
      expect(markup).not.toContain('vbscript:');
      expect(markup).not.toContain('//evil.example');
    }

    for (const safeUrl of ['/api/runs/run-42/report', 'https://studio.example.test/report', 'http://localhost:8765/report']) {
      expect(summarizeSignOff({ ...summary, reportUrl: safeUrl }, 'en').reportUrl).toBe(safeUrl);
      const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
        summary: { ...summary, reportUrl: safeUrl },
      })));
      expect(markup).toContain(`href="${safeUrl}"`);
    }
  });

  test('a total no call reported reads "Not reported", a real zero stays $0, and both name the coverage', () => {
    const notReported = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ summary: {
      ...summary, totalCostUsd: null, usage: { reported_calls: 0, total_calls: 4 },
    } })));
    expect(notReported).toContain(MESSAGES.en.inspector.billingNotReported);
    expect(notReported).toContain('0 of 4 calls reported usage');
    expect(notReported).not.toContain('$0.00');
    const zero = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ locale: 'zh', summary: {
      ...summary, totalCostUsd: 0, usage: { reported_calls: 2, total_calls: 2 },
    } })));
    expect(zero).toContain('$0.0000');
    expect(zero).toContain('2 次调用中 2 次上报了用量');
    expect(zero).not.toContain(MESSAGES.zh.inspector.billingNotReported);
  });

  test('deliverables drop mechanical merge logs and show real implementation summaries from events or evidence', async () => {
    const deliverables = signOffDeliverablesFromSnapshot({
      run: { id: 'run-42', status: 'READY_FOR_FINAL_GATE' },
      milestones: [{ id: 'M1', status: 'PASSED', review_json: JSON.stringify({ summary: 'Milestone verified: hello script works.' }) }],
      tasks: [
        { id: 'T1', milestone_id: 'M1', title: 'Hello script', status: 'PASSED' },
      ],
      events: [
        { id: 1, kind: 'role_invoked', task_id: 'T1', message: 'Invoking critical_executor (codex/gpt)' },
        { id: 2, kind: 'task_changes', task_id: 'T1', message: '1 file(s) changed on attempt 1' },
        { id: 3, kind: 'task_passed', task_id: 'T1', message: 'Task T1 merged into baton/run-42' },
      ],
      quotas: [],
    });
    expect(deliverables).toEqual([
      { id: 'T1', title: 'Hello script', status: 'PASSED', summary: 'Milestone verified: hello script works.' },
    ]);

    const fromPassed = signOffDeliverablesFromSnapshot({
      run: { id: 'run-43', status: 'READY_FOR_FINAL_GATE' },
      milestones: [{ id: 'M1', status: 'PASSED' }],
      tasks: [{ id: 'T1', milestone_id: 'M1', title: 'CLI', status: 'PASSED' }],
      events: [
        {
          id: 1, kind: 'task_passed', task_id: 'T1', message: 'Task T1 merged into baton/run-43',
          payload_json: JSON.stringify({ summary: 'Implemented hello.py greeting CLI with --name flag.' }),
        },
      ],
      quotas: [],
    });
    expect(fromPassed[0]?.summary).toBe('Implemented hello.py greeting CLI with --name flag.');

    await mount({
      summary: { ...summary, deliverables: [{ id: 'T1', title: 'Hello script', status: 'PASSED' }] },
      evidenceLoader: vi.fn(),
    });
    await loadEvidence([], { task_summaries: { T1: 'Created hello.py and added unit tests.' } });
    expect(html()).toContain('Created hello.py and added unit tests.');
  });
});

test('asks the model once for text the dictionary cannot translate and shows the result in Chinese', async () => {
  const translation = deferred<RunTranslationsResponse>();
  const translationLoader = vi.fn((_runId: string, _locale: string, _texts: string[]) => translation.promise);
  await mount({
    locale: 'zh',
    summary: { ...summary, deliverables: [{ id: 'T1', title: 'Write the greeting script', status: 'PASSED' }] },
    translationLoader,
  });
  expect(translationLoader).toHaveBeenCalledTimes(1);
  expect(translationLoader.mock.calls[0][2]).toContain('Write the greeting script');
  expect(html()).toContain('Write the greeting script');
  expect(html()).toContain('正在翻译');
  expect(html()).not.toMatch(/具体要求见原始记录|涉及/);

  await act(async () => {
    translation.resolve({ status: 'complete', translations: { 'Write the greeting script': '编写问候脚本' }, model: 'p:m', error: null });
  });
  expect(html()).toContain('编写问候脚本');
  expect(html()).not.toContain('正在翻译');
  expect(translationLoader).toHaveBeenCalledTimes(1);
});

function translated(translations: Record<string, string>): RunTranslationsResponse {
  return { status: 'complete', translations, model: 'p:m', error: null };
}

describe('sign-off translations', () => {
  const english = 'Write the greeting script';
  const chinese = '为采购部门增加对账记录的筛选入口';
  const titles = (...texts: string[]) => ({ ...summary,
    deliverables: texts.map((title, i) => ({ id: 'T' + i, title, status: 'PASSED' })) });
  const response = (text: string) => translated({ [text]: text === chinese ? 'Filter records' : '编写问候脚本' });

  test.each(['success', 'failure'])('a late %s cannot displace the active language', async result => {
    const old = deferred<RunTranslationsResponse>();
    const translationLoader = vi.fn(async (_id, locale) => locale === 'zh' ? old.promise : response(chinese));
    const rerender = await mount({ locale: 'zh', summary: titles(english, chinese), translationLoader });
    await rerender({ locale: 'en' });
    expect(html()).toContain('Filter records');
    await act(async () => result === 'success' ? old.resolve(response(english)) : old.reject(new Error('late')));
    expect(html()).toContain('Filter records');
    await rerender({ locale: 'zh' });
    expect(html()).toContain(result === 'success' ? '编写问候脚本' : '暂时无法翻译');
    expect(translationLoader).toHaveBeenCalledTimes(2);
  });

  test.each(['ready', 'pending'])('returning with a %s translation asks only for added text', async state => {
    const added = 'Use a different greeting on Fridays';
    const old = deferred<RunTranslationsResponse>();
    const translationLoader = vi.fn(async (_id, _locale, texts: string[]) =>
      texts.includes(added) ? translated({ [added]: '周五换用另一句问候语' })
        : texts[0] === english ? old.promise : response(chinese));
    const rerender = await mount({ locale: 'zh', summary: titles(english, chinese), translationLoader });
    if (state === 'ready') await act(async () => old.resolve(response(english)));
    await rerender({ locale: 'en' });
    await rerender({ locale: 'zh', summary: titles(english, chinese, added) });
    if (state === 'pending') await act(async () => old.resolve(response(english)));
    expect(translationLoader.mock.calls.map(call => call[2])).toEqual([[english], [chinese], [added]]);
    expect(html()).toContain('编写问候脚本');
    expect(html()).toContain('周五换用另一句问候语');
  });

  test('the same run id and source text from another loader use its own translation', async () => {
    const old = deferred<RunTranslationsResponse>();
    const rerender = await mount({ locale: 'zh', summary: titles(english), translationLoader: () => old.promise });
    await rerender({ translationLoader: async () => translated({ [english]: '当前项目的问候语' }) });
    await act(async () => old.resolve(response(english)));
    expect(html()).toContain('当前项目的问候语');
    expect(html()).not.toContain('编写问候脚本');
  });
});

test('asks the model once for plain explanations of the criteria and hands them to the evidence matrix', async () => {
  const criterionText = '`python hello.py` prints the greeting.';
  const translationLoader = vi.fn(async (_runId: string, _locale: string, texts: string[], mode?: 'plain') => ({
    status: 'complete', translations: mode === 'plain' ? { [texts[0]]: '确认问候脚本运行后会打印问候语。' } : {},
    model: 'p:m', error: null,
  }) as RunTranslationsResponse);
  await mount({ locale: 'zh', evidenceLoader: vi.fn(), translationLoader });
  const matrixProps = () => matrix().props as { plainLoading?: boolean; plainTexts?: ReadonlyMap<string, string> };
  expect(matrixProps().plainLoading).toBe(true);
  await loadEvidence([{ index: 1, text: criterionText, state: 'not_linked', result: null, receipts: [], files: [] }]);
  const plainCalls = translationLoader.mock.calls.filter((call) => call[3] === 'plain');
  expect(plainCalls).toHaveLength(1);
  expect(plainCalls[0][2]).toEqual([criterionText]);
  expect(matrixProps().plainLoading).toBe(false);
  expect(matrixProps().plainTexts?.get(criterionText)).toBe('确认问候脚本运行后会打印问候语。');
});

test.each(['late success', 'late failure', 'initial failure'])(
  'the latest plain explanation survives a language round trip after %s', async scenario => {
    const text = 'The saved spreadsheet groups the entries.';
    const old = deferred<RunTranslationsResponse>();
    const languages: string[] = [];
    const rerender = await mount({ locale: 'en', summary: { ...summary, deliverables: [] }, evidenceLoader: vi.fn(),
      translationLoader: async (_id, locale, _texts, mode) => {
        if (!mode) return translated({ [text]: '保存时按组排列。' });
        languages.push(locale);
        if (languages.length === 1) return old.promise;
        return translated({ [text]: locale === 'zh' ? '检查表内分组。' : 'Check the groups in the spreadsheet.' });
      },
    });
    const plain = () => (matrix().props.plainTexts as ReadonlyMap<string, string>)?.get(text);
    await loadEvidence([{ index: 1, text, state: 'not_linked', result: null, receipts: [], files: [] }]);
    if (scenario === 'initial failure') await act(async () => old.reject(new Error('initial')));
    await rerender({ locale: 'zh' });
    expect(plain()).toBe('检查表内分组。');
    await rerender({ locale: 'en' });
    expect(plain()).toBe('Check the groups in the spreadsheet.');
    if (scenario === 'late success') await act(async () => old.resolve(translated({ [text]: 'Old explanation' })));
    if (scenario === 'late failure') await act(async () => old.reject(new Error('late')));
    expect(plain()).toBe('Check the groups in the spreadsheet.');
    expect(languages).toEqual(['en', 'zh', 'en']);
  });

test('keeps the original text and says so when no model can translate', async () => {
  const translationLoader = vi.fn(async () => ({ status: 'unavailable', translations: {}, model: null, error: null }) as RunTranslationsResponse);
  await mount({
    locale: 'zh',
    summary: { ...summary, deliverables: [{ id: 'T1', title: 'Write the greeting script', status: 'PASSED' }] },
    translationLoader,
  });
  await act(async () => {});
  expect(html()).toContain('Write the greeting script');
  expect(html()).toContain('暂时无法翻译');
});

test('shows completed and pending work first and responds to all three device style preferences', async () => {
  await mount({ summary: { ...summary, deliverables: [
    { id: 'M1-T1', title: '[M1-T1] Add search', status: 'PASSED' },
    { id: 'M1-T2', title: '[M1-T2] Review layouts', status: 'PENDING' },
  ] }, evidenceLoader: vi.fn() });
  await loadEvidence([
    { index: 0, text: 'Keyboard navigation', state: 'files_only', result: null, receipts: [], files: ['web/key.ts'] },
  ]);
  function card() {
    const markup = html();
    const start = markup.indexOf('data-signoff-outcome-card="true"');
    const end = markup.indexOf('id="signoff-kpis"', start);
    expect(start).toBeGreaterThan(markup.indexOf('guided-sign-off__header'));
    expect(start).toBeLessThan(end);
    expect(end).toBeLessThan(markup.indexOf('class="guided-lineage-summary"'));
    return markup.slice(start, end);
  }
  const original = card();
  expect(original).toContain('What was completed and what remains');
  expect(original).toContain('href="#/settings/personalization"');
  expect(original).toContain('Add search');
  expect(original).toContain('Keyboard navigation');
  expect(original).toContain(en.signOff.bar.criteria(0, 0, 1));
  expect(original).toContain('An automated check still needs to run');
  expect(original).not.toContain('M1-T1');
  expect(original).toContain('<ul');

  await act(async () => setExpressionStyle({ tone: 'friendly', clarity: 'balanced', structure: 'compact' }));
  const compact = card();
  expect(compact).toContain('data-outcome-structure="compact"');
  expect(compact).toContain('key.ts');
  expect(compact).toContain('guided-sign-off__outcome-groups');
  expect(compact).toContain('<code>key.ts</code>');
  await act(async () => setExpressionStyle({ tone: 'strict', clarity: 'technical', structure: 'detailed' }));
  const details = card();
  expect(details).toContain('data-outcome-structure="detailed"');
  expect(details).toContain('[M1-T1] Add search');
  expect(details).toContain('web/key.ts');
  expect(details).not.toBe(original);
});

test('an environment error leaves the sign-off item unfinished and names the check that could not run', async () => {
  await mount({ evidenceLoader: vi.fn() });
  await loadEvidence([{
    index: 0, text: 'Keyboard navigation', state: 'receipt', result: 'environment_error', files: [],
    receipts: [{
      event_id: 1, scope: 'task', target_id: 'T1', command: 'npm test', exit_code: 127, passed: false,
      duration_sec: 0.1, output_tail: '', created_at: 1, environment_error: 'FileNotFoundError: missing shell',
    }],
  }]);
  expect(html()).toContain('Checks could not run');
  expect(html()).toContain('Incomplete or needs checking');
  expect(html()).not.toContain('No unfinished items recorded.');
});

describe('human interventions', () => {
  const interventions: HumanInterventions = {
    total: 5, required_signoffs: 1,
    by_category: { decision: 3, failure_action: 0, run_control: 2, outcome: 0, policy: 0, scope_extension: 0 },
  };

  /** The interventions note's own text, so a category is checked where it would be written. */
  function interventionNote(markup: string): string {
    const match = /guided-sign-off__kpi-note">([^<]*)<\/span>/.exec(markup);
    assert(match, 'Expected the interventions note');
    return match[1];
  }

  test('names the non-zero categories in a fixed order, the sign-off count and what the count leaves out', () => {
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
      lineage: { ...lineage, human_interventions: interventions },
    })));
    expect(markup.match(/class="guided-sign-off__kpi"/g)).toHaveLength(4);
    expect(markup).toContain(MESSAGES.en.guided.signOff.kpiHumanInterventions);
    expect(markup).toContain('guided-sign-off__kpi-value">5</strong>');
    expect(interventionNote(markup)).toBe('decisions 3 · run control 2; plus 1 required sign-off. '
      + 'Excludes files edited or Git commands run outside Studio');
    for (const zero of [MESSAGES.en.guided.signOff.interventionFailureAction,
      MESSAGES.en.guided.signOff.interventionOutcome, MESSAGES.en.guided.signOff.interventionPolicy,
      MESSAGES.en.guided.signOff.interventionScopeExtension]) {
      expect(interventionNote(markup)).not.toContain(zero);
    }
  });

  test('a zero total keeps the cell, says no intervention was needed and shows the exclusion', () => {
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
      lineage: { ...lineage, human_interventions: {
        total: 0, required_signoffs: 0,
        by_category: { decision: 0, failure_action: 0, run_control: 0, outcome: 0, policy: 0, scope_extension: 0 },
      } },
    })));
    expect(markup).toContain(MESSAGES.en.guided.signOff.kpiHumanInterventions);
    expect(markup).toContain('guided-sign-off__kpi-value">0</strong>');
    expect(interventionNote(markup)).toBe('fully unattended. Excludes files edited or Git commands run outside Studio');
    for (const label of [MESSAGES.en.guided.signOff.interventionDecision,
      MESSAGES.en.guided.signOff.interventionFailureAction, MESSAGES.en.guided.signOff.interventionRunControl,
      MESSAGES.en.guided.signOff.interventionOutcome, MESSAGES.en.guided.signOff.interventionPolicy,
      MESSAGES.en.guided.signOff.interventionScopeExtension]) {
      expect(interventionNote(markup)).not.toContain(label);
    }
  });

  test('a snapshot without the counts hides the cell and leaves the approval activity unchanged', () => {
    const activity = signOffApprovalActivity([
      { kind: 'approval_policy_updated', actor: 'engine' },
      { kind: 'human_decision', actor: 'human', payload: { decision: 'approve', source: 'human' } },
      { kind: 'auto_approved', actor: 'engine' },
      { kind: 'scope_deferred', actor: 'engine' },
      { kind: 'final_gate_approved', actor: 'human' },
    ]);
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
      lineage: { ...lineage, approvalActivity: activity },
    })));
    expect(markup.match(/class="guided-sign-off__kpi"/g)).toHaveLength(3);
    expect(markup).not.toContain(MESSAGES.en.guided.signOff.kpiHumanInterventions);
    expect(markup).not.toContain(MESSAGES.en.guided.signOff.interventionExcludesNote);
    expect(markup).toContain('data-approval-activity="run-42"');
    expect(markup).toContain('Human approval</dt><dd>2');
    expect(markup).toContain('Policy auto-handled</dt><dd>2');
    expect(markup).toContain('guided-sign-off__kpi-value">12/12</strong>');
  });

  test('renders the same counts and categories in Chinese', () => {
    const copy = MESSAGES.zh.guided.signOff;
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
      locale: 'zh', lineage: { ...lineage, human_interventions: interventions },
    })));
    expect(markup).toContain(copy.kpiHumanInterventions);
    expect(markup).toContain('guided-sign-off__kpi-value">5</strong>');
    expect(interventionNote(markup))
      .toBe('决策 3 · 运行控制 2；另有验收 1 次。' + copy.interventionExcludesNote);
    expect(copy.interventionExcludesNote).toBe('不含在 Studio 外手动改文件或操作 Git');
  });

  test('says a zero-total run needed no intervention in Chinese and keeps the sign-off apart', () => {
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
      locale: 'zh', lineage: { ...lineage, human_interventions: {
        total: 0, required_signoffs: 1,
        by_category: { decision: 0, failure_action: 0, run_control: 0, outcome: 0, policy: 0, scope_extension: 0 },
      } },
    })));
    expect(interventionNote(markup)).toBe('全程无人值守；另有验收 1 次。不含在 Studio 外手动改文件或操作 Git');
  });
});

function outcomeBlock() {
  const node = elements(currentView()).find((item) => typeof item.props['data-outcome'] === 'string');
  assert(node, 'Expected the merge result');
  return node;
}

/** The rendered verification result (a child component, so read from the markup), or null when absent. */
function verificationBlock(): { state: string; markup: string } | null {
  const match = /<section class="guided-sign-off__verification" data-verification="([a-z_]+)"[\s\S]*?<\/section>/.exec(html());
  return match ? { state: match[1], markup: match[0] } : null;
}

describe('verification result', () => {
  test('has four states, and an empty or missing gate list is never "passed"', () => {
    const passing = { ...gate, passed: true, exit_code: 0, stderr: '' };
    expect(verificationState(undefined)).toBe('not_returned');
    expect(verificationState(null)).toBe('not_returned');
    expect(verificationState({ gates: [] })).toBe('not_returned');
    expect(verificationState([])).toBe('not_configured');
    expect(verificationState([passing, passing])).toBe('passed');
    expect(verificationState([passing, gate])).toBe('failed');
    expect(verificationState([{ ...passing, exit_code: 1 }])).toBe('failed');
    expect(verificationState([{ passed: true }])).toBe('unconfirmed');
    expect(verificationState([{ command: 'npm test' }])).toBe('unconfirmed');
  });

  test('a re-integration that returned no gates shows "No gate records" in a neutral block, apart from the merge', async () => {
    await mount({ finalizer: vi.fn(async () => ({ ...approval(true), gates: [] })) });
    await click(approveMain);
    expect(en.m3.signOff.noGates).toBe('No gate records');
    expect(MESSAGES.zh.guided.m3.signOff.noGates).toBe('无门禁记录');
    const verification = verificationBlock();
    assert(verification, 'Expected a verification result');
    expect(verification.state).toBe('not_configured');
    expect(verification.markup).toContain(en.m3.signOff.noGates);
    expect(html()).not.toContain('data-verification="passed"');
    // Only "passed" (green) and "failed" (red) are coloured; the other two keep the neutral base style.
    // The frontend dependencies omit @types/node, so type only the Node API used here.
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const signOffCss = readFileSync(new URL('./GuidedSignOffPanel.css', import.meta.url), 'utf8');
    expect(signOffCss).toMatch(/\[data-verification='passed'\]\s*\{[^}]*color: var\(--status-passed\)/);
    expect(signOffCss).not.toMatch(/not_configured|not_returned/);
    expect(verification.markup).not.toContain(en.m3.signOff.verificationPassed);
    // The merge result says only what happened to the branch.
    const merge = renderToStaticMarkup(outcomeBlock());
    expect(merge).toContain(en.m3.signOff.reintegrated);
    expect(merge).not.toContain(en.m3.signOff.noGates);
    expect(en.m3.signOff.reintegrated).not.toMatch(/check/i);
    expect(MESSAGES.zh.guided.m3.signOff.reintegrated).not.toContain('检查');
  });

  test.each([
    ['passed', [{ ...gate, passed: true, exit_code: 0, stderr: '' }], en.m3.signOff.verificationPassed],
    ['failed', [gate], en.m3.signOff.verificationFailed],
    ['not_returned', undefined, en.m3.signOff.verificationNotReturned],
  ] as const)('a re-integration with %s gates shows that verification result', async (state, gates, label) => {
    await mount({ finalizer: vi.fn(async () => ({ ...approval(true), gates: gates as GateCommandResult[] | undefined })) });
    await click(approveMain);
    const verification = verificationBlock();
    assert(verification, 'Expected a verification result');
    expect(verification.state).toBe(state);
    expect(verification.markup).toContain(`${en.m3.signOff.verification}: ${label}`);
    expect(outcomeBlock().props['data-outcome']).toBe('reintegrated');
  });

  test('a plain merge ran no checks at merge time and shows no verification result', async () => {
    await mount();
    await click(approveMain);
    expect(outcomeBlock().props['data-outcome']).toBe('merged');
    expect(verificationBlock()).toBeNull();
  });
});

describe('merge outcomes', () => {
  test.each([false, true])('approval renders the %s reintegration state', async (reintegrated) => {
    const finalize = vi.fn(async () => approval(reintegrated));
    const finalized = vi.fn();
    await mount({ finalizer: finalize, onFinalized: finalized });
    await click(approveMain);
    expect(finalize).toHaveBeenCalledExactlyOnceWith('run-42', { action: 'approve' });
    expect(finalized).toHaveBeenCalledExactlyOnceWith(approval(reintegrated));
    expect(html()).toContain(`data-outcome="${reintegrated ? 'reintegrated' : 'merged'}"`);
    expect(html()).toContain(reintegrated ? en.m3.signOff.reintegrated : en.m3.signOff.merged);
    expect(html()).toContain(M);
    if (reintegrated) expect(html()).toContain('npm test');
  });

  test('integration conflicts list files and the reported base without announcing a merge', async () => {
    const finalizer = vi.fn(async () => { throw new ApiError(409, 'conflict', {
      code: 'INTEGRATION_CONFLICT', conflicts: ['src/conflict.ts'], base_head: LATER,
    }); });
    const finalized = vi.fn();
    await mount({ finalizer, onFinalized: finalized });
    await click(approveMain);
    expect(html()).toContain('data-outcome="conflict"');
    expect(html()).toContain('Nothing was merged.');
    expect(html()).toContain('src/conflict.ts');
    expect(html()).toContain(LATER);
    expect(html()).toContain(en.m3.drift.conflict);
    expect(finalized).not.toHaveBeenCalled();
  });

  test('gate failure lists the failed command and output and does not announce a merge', async () => {
    const finalizer = vi.fn(async () => { throw new ApiError(409, 'gate failed', { code: 'GATE_FAILED', gates: [gate] }); });
    const finalized = vi.fn();
    await mount({ finalizer, onFinalized: finalized });
    await click(approveMain);
    expect(html()).toContain('data-outcome="gate_failed"');
    expect(html()).toContain(en.m3.signOff.gateFailed);
    expect(html()).toContain('npm test');
    expect(html()).toContain('assertion failed');
    expect(html()).toContain(en.m3.drift.gateFailed);
    expect(finalized).not.toHaveBeenCalled();
    // "Not merged" and "Failed" are two separate results.
    expect(renderToStaticMarkup(outcomeBlock())).not.toContain('npm test');
    expect(verificationBlock()?.state).toBe('failed');
    expect(en.m3.signOff.gateFailed).not.toMatch(/check/i);
  });

  test('a base-moved 409 stays retryable and does not masquerade as superseded', async () => {
    await mount({ finalizer: vi.fn(async () => { throw new ApiError(409, 'moved', { code: 'BASE_MOVED' }); }) });
    await click(approveMain);
    expect(html()).toContain(en.m3.errors.BASE_MOVED);
    expect(button(approveMain).props.disabled).toBe(false);
    expect(html()).not.toContain(en.m3.errors.RUN_SUPERSEDED);
  });

  test('a malformed successful response makes the run read-only instead of retrying an ambiguous merge', async () => {
    const finalizer = vi.fn(async () => ({ ...approval(), merged_commit: undefined }));
    await mount({ finalizer });
    await click(approveMain);
    expect(html()).toContain('Refresh the run before retrying');
    expect(button(approveMain).props.disabled).toBe(true);
  });

  test('does not claim checks passed when a reintegration response omits its gates', async () => {
    await mount({ finalizer: vi.fn(async () => ({ ...approval(true), gates: undefined })) });
    await click(approveMain);
    expect(html()).toContain('response did not include check results');
    expect(html()).toContain('data-verification="not_returned"');
    expect(html()).not.toContain('data-verification="passed"');
  });

  test('an old run response cannot finalize the newly selected run', async () => {
    const pending = deferred<FinalizeResult>();
    const finalizer = vi.fn(() => pending.promise);
    const finalized = vi.fn();
    const rerender = await mount({ finalizer, onFinalized: finalized });
    await click(approveMain);
    await rerender({ runId: 'run-new' });
    await act(async () => { pending.resolve(approval()); await pending.promise; });
    expect(finalized).not.toHaveBeenCalled();
    expect(html()).not.toContain('data-outcome="merged"');
    expect(html()).toContain('run-new');
  });

  test('returning to a run whose approval is still running keeps it working and cannot send a second approval', async () => {
    const pendingOld = deferred<FinalizeResult>();
    const pendingNew = deferred<FinalizeResult>();
    const finalizer = vi.fn((id: string) => id === 'run-42' ? pendingOld.promise : pendingNew.promise);
    const rerender = await mount({ finalizer });
    await click(approveMain);
    await rerender({ runId: 'run-new' });
    await click(approveMain);
    expect(finalizer).toHaveBeenCalledTimes(2);
    await rerender({ runId: 'run-42' });
    expect(findButton(approveMain)).toBeUndefined();
    const working = button(en.signOff.working);
    expect(working.props.disabled).toBe(true);
    await act(async () => { (working.props.onClick as () => void)(); });
    expect(finalizer).toHaveBeenCalledTimes(2);
    await act(async () => { pendingOld.resolve(approval()); await pendingOld.promise; });
    await act(async () => { pendingNew.resolve({ ...approval(), run_id: 'run-new' }); await pendingNew.promise; });
  });
});

describe('the bar at the bottom of the page', () => {
  const bar = en.signOff.bar;
  const receipt = (passed: boolean): GateReceipt => ({
    event_id: 1, created_at: 1, scope: 'milestone', target_id: 'M1', command: 'npm test', exit_code: passed ? 0 : 1,
    passed, output_tail: '', duration_sec: 1,
  } as GateReceipt);
  const passing: EvidenceCriterion = { index: 1, text: 'Tests pass.', state: 'receipt', result: 'passed', receipts: [receipt(true)], files: [] };
  const failing: EvidenceCriterion = { index: 2, text: 'Types pass.', state: 'receipt', result: 'failed', receipts: [receipt(false)], files: [] };
  const manual: EvidenceCriterion = { index: 3, text: 'A person reads it.', state: 'not_linked', result: null, receipts: [], files: [] };

  async function mountWithEvidence(criteria: EvidenceCriterion[], runReceipts: GateReceipt[] = [],
    overrides: Partial<GuidedSignOffPanelProps> = {}) {
    const rerender = await mount({ evidenceLoader: vi.fn(), ...overrides });
    const matrix = elements(currentView()).find((item) => item.type === EvidenceMatrix);
    assert(matrix);
    await act(async () => {
      (matrix.props.onEvidenceLoaded as (evidence: unknown) => void)({
        run_id: 'run-42', rfc_available: true, run_level_receipts: runReceipts, criteria,
        summary: { criteria: criteria.length, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 0 },
      });
    });
    return rerender;
  }
  const jump = (label: string) => {
    const node = elements(currentView()).find((item) => item.type === 'button' && item.props.children === label);
    assert(node, `Expected the jump ${label}`);
    return node;
  };

  test('is the last thing on the page and names what is open and what approving does', async () => {
    await mountWithEvidence([passing, manual]);
    expect(html().endsWith(`${barHtml()}</section>`)).toBe(true);
    expect(barHtml()).toContain(bar.pending(1));
    expect(barHtml()).toContain(bar.noGateFailed);
    expect(barHtml()).toContain(bar.impact(1, 'main'));
  });

  test('says everything passed only when every criterion has a passing receipt', async () => {
    await mountWithEvidence([passing]);
    expect(barHtml()).toContain(bar.allPassed(1));
    await mountWithEvidence([passing, manual]);
    expect(barHtml()).not.toContain(bar.allPassed(2));
  });

  test('a failed criterion or a failed run-level gate is named and never reads as no failure', async () => {
    await mountWithEvidence([passing, failing]);
    expect(barHtml()).toContain(bar.failed(1));
    expect(barHtml()).not.toContain(bar.noGateFailed);
    await mountWithEvidence([passing], [receipt(false)]);
    expect(barHtml()).toContain(bar.gateFailed);
    expect(barHtml()).not.toContain(bar.noGateFailed);
  });

  test('without any receipt it does not claim that no gate failed', async () => {
    await mountWithEvidence([manual]);
    expect(barHtml()).not.toContain(bar.noGateFailed);
  });

  test('the failed-gate link opens the folded run-level receipts', async () => {
    await mountWithEvidence([passing], [receipt(false)]);
    const fold = { tagName: 'DETAILS', open: false, setAttribute: vi.fn(), removeAttribute: vi.fn(), scrollIntoView: vi.fn(),
      focus: vi.fn(), tabIndex: 0 };
    vi.stubGlobal('document', { querySelectorAll: () => [fold] });
    await act(async () => { (jump(bar.gateFailed).props.onClick as () => void)(); });
    expect(fold.open).toBe(true);
    expect(fold.focus).toHaveBeenCalledOnce();
  });

  test('the open-criteria link highlights every open row and focuses the first', async () => {
    await mountWithEvidence([passing, manual, { ...manual, index: 4 }]);
    const rows = [3, 4].map(() => ({
      setAttribute: vi.fn(), removeAttribute: vi.fn(), scrollIntoView: vi.fn(), focus: vi.fn(), tabIndex: 0,
    }));
    const querySelectorAll = vi.fn(() => rows);
    vi.stubGlobal('document', { querySelectorAll });
    await act(async () => { (jump(bar.pending(2)).props.onClick as () => void)(); });
    expect(querySelectorAll).toHaveBeenCalledWith(expect.stringContaining('#signoff-evidence'));
    for (const row of rows) expect(row.setAttribute).toHaveBeenCalledWith('data-location-highlight', 'true');
    expect(rows[0].scrollIntoView).toHaveBeenLastCalledWith({ block: 'center' });
    expect(rows[0].focus).toHaveBeenCalledOnce();
    expect(rows[1].focus).not.toHaveBeenCalled();
  });

  test('a blocked approval replaces the readiness text and makes stash and merge the only primary action', async () => {
    const finalizer = vi.fn(async () => { throw new ApiError(409, 'dirty', { code: 'DIRTY_WORKTREE', dirty_files: ['notes.md'] }); });
    await mountWithEvidence([passing], [], { finalizer });
    await click(approveMain);
    expect(barHtml()).toContain('data-outcome="dirty_worktree"');
    expect(barHtml()).not.toContain(bar.impact(1, 'main'));
    expect(html().match(/data-primary="true"/g)).toHaveLength(1);
    expect(button(en.m3.signOff.dirtyWorktree.stashAndMerge).props.primary).toBe(true);
    expect(button(approveMain).props.disabled).toBe(false);
  });

  test('after the merge the actions give way to the way back', async () => {
    await mount({ lineage: undefined, runStatus: 'COMPLETED', lineageLoader: vi.fn(async () => mergedLineage) });
    expect(barHtml()).toContain(en.m3.signOff.merged);
    expect(findButton(approveMain)).toBeUndefined();
    expect(findButton(en.signOff.revise)).toBeUndefined();
    const details = { tagName: 'DETAILS', open: false, setAttribute: vi.fn(), removeAttribute: vi.fn(), scrollIntoView: vi.fn() };
    vi.stubGlobal('document', { getElementById: (id: string) => id === 'signoff-lineage' ? details : null });
    await click(bar.undo);
    expect(details.open).toBe(true);
    expect(details.scrollIntoView).toHaveBeenCalled();
  });

  test('says why approval is not available for an archived run and for a run in another state', async () => {
    const onConfirmBinding = vi.fn();
    const rerender = await mountWithEvidence([manual], [], { archived: true, onConfirmBinding });
    expect(barHtml()).toContain(bar.archived);
    expect(matrix().props.onConfirmBinding).toBeUndefined();
    await rerender({ archived: false, runStatus: 'PAUSED' });
    expect(matrix().props.onConfirmBinding).toBe(onConfirmBinding);
    expect(barHtml()).toContain(bar.notReady(MESSAGES.en.inspector.runStatuses.PAUSED).replaceAll('"', '&quot;'));
  });

  test('the run id shows once, inside the technical details', () => {
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps()));
    expect(markup.match(/>run-42</g)).toHaveLength(1);
    expect(markup.indexOf('>run-42<')).toBeGreaterThan(markup.indexOf('<details class="guided-sign-off__technical"'));
    expect(markup.split(`>${A.slice(0, 7)}<`)).toHaveLength(2);
  });
});

describe('revision and lifecycle', () => {
  test('passes the original RFC and requested changes to the host Step 2 transition', async () => {
    let step = 'signoff';
    const transition = vi.fn(async () => { step = 'brainstorm'; return { run_id: 'run-42', status: 'SUPERSEDED' as const }; });
    const finalize = vi.fn(async () => approval());
    await mount({ onRequestRevision: transition, finalizer: finalize });
    await click(en.signOff.revise);
    await typeNote('  Add coverage  ');
    await click(en.signOff.reviseSubmit);
    expect(transition).toHaveBeenCalledExactlyOnceWith({ runId: 'run-42', prior_rfc: '# Original RFC\nKeep this scope',
      requested_changes: 'Add coverage' });
    expect(step).toBe('brainstorm');
    expect(finalize).not.toHaveBeenCalled();
    expect(html()).toContain(en.m3.errors.RUN_SUPERSEDED);
    expect(button(approveMain).props.disabled).toBe(true);
  });

  test('the open revise box explains the outcome, submits under its own label and can be cancelled', async () => {
    const transition = vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const }));
    await mount({ onRequestRevision: transition });
    expect(html()).not.toContain(en.signOff.reviseHint);
    await click(en.signOff.revise);
    expect(html()).toContain(en.signOff.reviseHint);
    expect(findButton(en.signOff.revise)).toBeUndefined();
    expect(button(en.signOff.reviseSubmit).props.disabled).toBe(true);
    await click(en.m3.rollback.cancel);
    expect(elements(currentView()).some((node) => node.type === Textarea)).toBe(false);
    expect(html()).not.toContain(en.signOff.reviseHint);
    expect(button(en.signOff.revise).props.disabled).toBe(false);
    expect(transition).not.toHaveBeenCalled();
  });

  test('the approve button names the base branch', async () => {
    await mount();
    expect(button(approveMain).props.disabled).toBe(false);
    expect(findButton(en.signOff.approve)).toBeUndefined();
  });

  test('the approve button falls back to the plain label when no base branch is recorded', async () => {
    await mount({ lineage: { ...lineage, lineage: { ...lineage.lineage, base_ref: null } } });
    expect(findButton(approveMain)).toBeUndefined();
    expect(button(en.signOff.approve)).toBeDefined();
  });

  test('does not start a child run or claim navigation without a host revision transition and prior RFC', async () => {
    await mount({ onRequestRevision: undefined, priorRfc: undefined });
    expect(button(en.signOff.revise).props.disabled).toBe(true);
    expect(html()).toContain('This session has no blueprint draft, so changes cannot be requested.');
  });

  test.each(['RUN_SUPERSEDED', 'RUN_STALE'])('a %s 409 disables every sign-off mutation', async (code) => {
    const finalizer = vi.fn(async () => { throw new ApiError(409, 'changed', { code }); });
    await mount({ finalizer });
    await click(approveMain);
    expect(button(approveMain).props.disabled).toBe(true);
    expect(button(en.signOff.revise).props.disabled).toBe(true);
    expect(targetButton('base').props.disabled).toBe(true);
    expect(targetButton('run:run-parent').props.disabled).toBe(true);
    expect(html()).toContain(code === 'RUN_STALE' ? en.m3.errors.RUN_STALE : en.m3.errors.RUN_SUPERSEDED);
  });

  test('SUPERSEDED and explicitly stale runs are read-only immediately', async () => {
    const rerender = await mount({ runStatus: 'SUPERSEDED' });
    expect(button(approveMain).props.disabled).toBe(true);
    expect(targetButton('base').props.disabled).toBe(true);
    await rerender({ runStatus: 'READY_FOR_FINAL_GATE', stale: true });
    expect(button(en.signOff.revise).props.disabled).toBe(true);
    expect(html()).toContain(en.m3.errors.RUN_STALE);
  });
});

describe('rollback', () => {
  test('only a run with a parent offers revision rollback; root still offers abandon', async () => {
    const rootLineage = { ...lineage, lineage: { ...lineage.lineage, parent_run_id: null, start_sha: A } };
    await mount({ lineage: rootLineage });
    expect(machineElements().some((node) => node.props['data-mode'] === 'revert_revision')).toBe(false);
    expect(targetButton('base').props.disabled).toBe(false);
  });

  test.each([
    ['revert_revision', B],
    ['abandon_all', A],
  ] as const)('%s requires an explicit confirmation naming its full target SHA', async (mode, target) => {
    const rollbacker = rollbackTo(target);
    const finalized = vi.fn();
    await mount({ rollbacker, onFinalized: finalized });
    await selectMode(mode);
    expect(rollbacker).not.toHaveBeenCalled();
    expect(confirmationHtml()).toContain(target);
    expect(confirmationHtml()).toContain(en.timeMachine.afterRollback);
    await click(en.m3.rollback.confirm);
    expect(rollbacker).toHaveBeenCalledExactlyOnceWith('run-42', mode);
    expect(finalized).toHaveBeenCalledWith(expect.objectContaining({ action: 'rollback', restored_to: target }));
    expect(html()).toContain(`${en.m3.rollback.restored}:`);
  });

  test('a missing target disables abandon instead of confirming a guessed SHA', async () => {
    await mount({ lineage: { ...lineage, rootStartSha: null } });
    expect(targetButton('base').props.disabled).toBe(true);
    expect(targetButton('run:run-parent').props.disabled).toBe(false);
  });

  test('merged undo is offered only with reported matching HEAD and confirms the pre-merge SHA', async () => {
    const rollbacker = rollbackTo(B, B);
    await mount({ runStatus: 'COMPLETED', lineage: mergedLineage, rollbacker });
    await selectMode('undo');
    expect(confirmationHtml()).toContain(B);
    expect(rollbacker).not.toHaveBeenCalled();
    await click(en.m3.rollback.confirm);
    expect(rollbacker).toHaveBeenCalledExactlyOnceWith('run-42', 'undo');
    expect(html()).toContain(`title="${C}"`);
    expect(html()).not.toContain('data-merged="true"');
  });

  test('undo after approval clears the merge outcome while retaining the run result SHA', async () => {
    const rollbacker = rollbackTo(B, B);
    await mount({ rollbacker, lineageLoader: vi.fn(async () => mergedLineage) });
    await click(approveMain);
    expect(html()).toContain('data-outcome="merged"');
    await selectMode('undo');
    await click(en.m3.rollback.confirm);
    expect(html()).not.toContain('data-outcome="merged"');
    expect(html()).not.toContain('data-merged="true"');
    expect(html()).toContain(`title="${C}"`);
  });

  test('a legacy merged run uses its guarded finalize rollback after SHA confirmation', async () => {
    const legacy = { ...mergedLineage, lineage: { parent_run_id: null, base_ref: null, start_sha: null, result_sha: null } };
    const finalizer = vi.fn(async (): Promise<FinalizeResult> => ({ ok: true, run_id: 'run-42', action: 'rollback',
      status: 'PAUSED', backup_tag: 'baton-backup/run-42', restored_to: B, base_branch: 'main', base_head: B }));
    const rollbacker = vi.fn();
    await mount({ runStatus: 'COMPLETED', lineage: legacy, finalizer, rollbacker });
    await selectMode('undo');
    expect(confirmationHtml()).toContain(B);
    await click(en.m3.rollback.confirm);
    expect(finalizer).toHaveBeenCalledExactlyOnceWith('run-42', { action: 'rollback' });
    expect(rollbacker).not.toHaveBeenCalled();
  });

  test('an unknown HEAD uses the server guard; a known advanced HEAD shows guidance', async () => {
    const rerender = await mount({ runStatus: 'COMPLETED', lineage: { ...mergedLineage, currentBaseSha: null } });
    expect(targetButton('pre_merge').props.disabled).not.toBe(true);
    await selectMode('undo');
    expect(confirmationHtml()).toContain(en.m3.rollback.serverChecksHead);
    await rerender({ lineage: { ...mergedLineage, currentBaseSha: LATER,
      guidance: 'Review the later commits before reverting.', revertCommand: 'git revert -m 1 <merge-commit>' } });
    expect(targetButton('pre_merge').props.disabled).toBe(true);
    expect(html()).toContain('Review the later commits before reverting.');
    expect(html()).toContain('git revert -m 1 &lt;merge-commit&gt;');
  });

  test('a HEAD race returns backend guidance, closes confirmation and copies only its command template', async () => {
    const message = 'Review git log B..M; use git revert for the run. For a merge commit, use git revert -m 1 <merge-commit>; preserve later commits.';
    const rollbacker = vi.fn(async () => { throw new ApiError(409, 'advanced', { code: 'MERGE_NOT_HEAD',
      merged_commit: M, base_head: LATER, guidance: message }); });
    const writeText = vi.fn(async () => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    await mount({ runStatus: 'COMPLETED', lineage: mergedLineage, rollbacker });
    await selectMode('undo');
    await click(en.m3.rollback.confirm);
    expect(targetButton('pre_merge').props.disabled).toBe(true);
    expect(findButton(en.m3.rollback.confirm)).toBeUndefined();
    expect(html()).toContain('preserve later commits.');
    await click('Copy command template');
    expect(writeText).toHaveBeenCalledExactlyOnceWith('git revert -m 1 <merge-commit>');
  });

  test('a response targeting a different SHA is treated as stale rather than reported as confirmed', async () => {
    const finalized = vi.fn();
    const rollbacker = rollbackTo(LATER);
    await mount({ rollbacker, onFinalized: finalized });
    await selectMode('abandon_all');
    await click(en.m3.rollback.confirm);
    expect(finalized).not.toHaveBeenCalled();
    expect(html()).toContain('did not match the confirmed target');
    expect(button(approveMain).props.disabled).toBe(true);
  });

  test('cancel leaves the run unchanged, and double submission starts only one rollback', async () => {
    const pending = deferred<{ ok: true; run_id: string; mode: RollbackMode; status: 'PAUSED'; restored_to: string;
      base_branch: string; base_head: string }>();
    const rollbacker = vi.fn(() => pending.promise);
    await mount({ rollbacker });
    await selectMode('abandon_all');
    await click(en.m3.rollback.cancel);
    expect(rollbacker).not.toHaveBeenCalled();
    await selectMode('abandon_all');
    const confirm = button(en.m3.rollback.confirm);
    await act(async () => {
      (confirm.props.onClick as () => void)();
      (confirm.props.onClick as () => void)();
    });
    expect(rollbacker).toHaveBeenCalledTimes(1);
    await act(async () => { pending.resolve({ ok: true, run_id: 'run-42', mode: 'abandon_all', status: 'PAUSED',
      restored_to: A, base_branch: 'main', base_head: A }); await pending.promise; });
  });

  test('a changed target invalidates an already displayed confirmation', async () => {
    const rollbacker = vi.fn();
    const rerender = await mount({ rollbacker });
    await selectMode('abandon_all');
    expect(confirmationHtml()).toContain(A);
    await rerender({ lineage: { ...lineage, rootStartSha: LATER } });
    expect(findButton(en.m3.rollback.confirm)).toBeUndefined();
    expect(machine().canConfirm).toBe(false);
    expect(rollbacker).not.toHaveBeenCalled();
  });

  test('rechecks the server target and result after confirmation before sending rollback', async () => {
    const rollbacker = vi.fn();
    const lineageLoader = vi.fn(async () => ({ ...lineage, rootStartSha: LATER }));
    await mount({ rollbacker, lineageLoader });
    await selectMode('abandon_all');
    expect(confirmationHtml()).toContain(A);
    await click(en.m3.rollback.confirm);
    expect(lineageLoader).toHaveBeenCalledExactlyOnceWith('run-42');
    expect(rollbacker).not.toHaveBeenCalled();
    expect(button(approveMain).props.disabled).toBe(true);
    expect(html()).toContain('changed after confirmation');
  });
});

describe('lineage time machine', () => {
  async function select(key: string) {
    const { targets, onSelect } = machine();
    const target = targets.find((item) => item.key === key);
    assert(target?.selectable, `Expected selectable target ${key}`);
    await act(async () => onSelect(target));
  }

  async function confirm() {
    const { canConfirm, onConfirm } = machine();
    expect(canConfirm).toBe(true);
    await act(async () => onConfirm());
  }

  test('reverts to the parent and caches both snapshots by run ID while they load and after they resolve', async () => {
    const getLineageRun = vi.fn(async (id: string) => lineageRun(id));
    const parentRfc = deferred<ArtifactText>();
    const rfcLoader = vi.fn(async (id: string) => id === 'run-parent' ? parentRfc.promise
      : { text: '# Child', truncated: false, bytes: 7 });
    await mount({ lineage: undefined, childRunIds: ['run-child'], rfcLoader,
      lineageLoader: (id) => loadSignOffLineage({ getLineageRun }, id) });
    expect(getLineageRun.mock.calls).toEqual([['run-42'], ['run-parent']]);
    expect(machine().targets.map((target) => target.key)).toEqual(['base', 'run:run-parent', 'run:run-42', 'run:run-child']);

    await select('run:run-parent');
    expect(machine().rfc?.target).toEqual({ state: 'loading' });
    expect(machine().preview).toMatchObject({ branch: 'baton/runs/run-42', fromSha: C, toSha: B });
    await act(async () => machine().onCancel());
    await select('run:run-parent');
    expect(rfcLoader.mock.calls).toEqual([['run-42'], ['run-parent']]);
    await act(async () => parentRfc.resolve({ text: '# Parent', truncated: false, bytes: 8 }));
    await act(async () => machine().onCancel());
    await select('run:run-parent');
    expect(rfcLoader).toHaveBeenCalledTimes(2);
    expect(html()).toContain('# Parent');
    expect(html()).toContain('# Child');
    expect(harness.props.rollbacker).not.toHaveBeenCalled();

    await confirm();
    expect(harness.props.rollbacker).toHaveBeenCalledExactlyOnceWith('run-42', 'revert_revision');
    expect(harness.props.onFinalized).toHaveBeenCalledWith(expect.objectContaining({ restored_to: B }));
  });

  test('abandons all revisions to the original base with a single confirmation', async () => {
    const rfcLoader = vi.fn();
    await mount({ rfcLoader });
    await select('base');
    expect(machine().preview).toMatchObject({ toSha: A, dropped: ['run-parent', 'run-42'], kept: [] });
    expect(rfcLoader).not.toHaveBeenCalled();
    expect(harness.props.rollbacker).not.toHaveBeenCalled();
    await confirm();
    expect(harness.props.rollbacker).toHaveBeenCalledExactlyOnceWith('run-42', 'abandon_all');
    expect(harness.props.onFinalized).toHaveBeenCalledWith(expect.objectContaining({ restored_to: A }));
  });

  test('undoes a merge to the pre-merge head and keeps the run result', async () => {
    await mount({ runStatus: 'COMPLETED', lineage: { ...mergedLineage, currentBaseSha: null } });
    await select('pre_merge');
    expect(machine().serverChecksHead).toBe(true);
    expect(machine().preview).toMatchObject({ branch: 'main', fromSha: M, toSha: B, kept: ['run-42'] });
    expect(harness.props.rollbacker).not.toHaveBeenCalled();
    await confirm();
    expect(harness.props.rollbacker).toHaveBeenCalledExactlyOnceWith('run-42', 'undo');
    expect(machine().summary.lineage.result_sha).toBe(C);
    expect(machine().summary.mergedSha).toBeNull();
  });

  test('replaces the three legacy buttons and shows the disabled pre-merge target after a HEAD race', async () => {
    const rollbacker = vi.fn(async () => { throw new ApiError(409, 'advanced', {
      code: 'MERGE_NOT_HEAD', base_head: LATER, guidance: 'Review the newer commits before reverting.',
    }); });
    const rerender = await mount({ rollbacker });
    expect(findButton(en.m3.rollback.revertRevision)).toBeUndefined();
    expect(findButton(en.m3.rollback.abandonAll)).toBeUndefined();
    await rerender({ runStatus: 'COMPLETED', lineage: mergedLineage });
    expect(findButton(en.m3.rollback.undo)).toBeUndefined();
    await select('pre_merge');
    expect(machineElements().filter((node) => node.type === Button && node.props.children === en.m3.rollback.confirm)).toHaveLength(1);
    await confirm();
    expect(machine().preview).toBeNull();
    expect(machine().targets.find((target) => target.key === 'pre_merge')).toMatchObject({
      selectable: false, reason: 'base_moved',
    });
    expect(html()).toContain('Review the newer commits before reverting.');
  });

  test('rejects stale lineage on confirmation before sending a rollback', async () => {
    const lineageLoader = vi.fn(async () => ({ ...lineage, lineage: { ...lineage.lineage, result_sha: LATER } }));
    await mount({ lineageLoader });
    await select('run:run-parent');
    await confirm();
    expect(lineageLoader).toHaveBeenCalledExactlyOnceWith('run-42');
    expect(harness.props.rollbacker).not.toHaveBeenCalled();
    expect(machine().preview).toBeNull();
    expect(html()).toContain('changed after confirmation');
  });
});

describe('lineage loading', () => {
  test('loads ancestors and uses the root start for abandon rather than the parent result', async () => {
    vi.spyOn(BatonApiClient.prototype, 'init').mockResolvedValue('local');
    const getRun = vi.spyOn(BatonApiClient.prototype, 'getLineageRun').mockImplementation(async (id) => lineageRun(id));
    await mount({ lineage: undefined, lineageLoader: undefined });
    expect(getRun).toHaveBeenCalledTimes(2);
    expect(html()).toContain(`title="${A}"`);
    await selectMode('abandon_all');
    expect(confirmationHtml()).toContain(A);
  });

  test('a malformed chain disables SHA-dependent actions and shows a read error', async () => {
    vi.spyOn(BatonApiClient.prototype, 'init').mockResolvedValue('local');
    vi.spyOn(BatonApiClient.prototype, 'getLineageRun').mockResolvedValue({
      run: { id: 'run-42', status: 'READY_FOR_FINAL_GATE', ...lineage.lineage, parent_run_id: 'run-42' },
      events: [], milestones: [], tasks: [], quotas: [],
    } as never);
    await mount({ lineage: undefined, lineageLoader: undefined });
    expect(html()).toContain('Could not load run lineage');
    expect(button(en.signOff.approve).props.disabled).toBe(true);
    expect(targetButton('base').props.disabled).toBe(true);
  });
});

describe('rework from the evidence matrix', () => {
  const rows: EvidenceCriterion[] = [
    { index: 1, text: 'The check command passes.', state: 'not_linked', result: null, receipts: [], files: [] },
    { index: 3, text: 'A person reads it.', state: 'files_only', result: null, receipts: [], files: ['notes.md'] },
  ];
  const evidenceLoader = () => vi.fn(async () => ({
    run_id: 'run-42', rfc_available: true, criteria: [], run_level_receipts: [],
    summary: { criteria: 0, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 0 },
  }));
  test('ticking rows opens the change note prefilled with exactly their numbers and texts', async () => {
    await mount({ evidenceLoader: evidenceLoader() });
    expect(matrix().props.onRequestChanges).toBeTypeOf('function');
    await act(async () => {
      (matrix().props.onRequestChanges as (value: EvidenceCriterion[]) => void)(rows);
    });
    expect(reviseBox().props.value).toBe(criteriaChangeNote(rows, en.evidence.changeNoteHeader));
  });

  test('an existing note is kept and the ticked rows are appended after a blank line', async () => {
    await mount({ evidenceLoader: evidenceLoader() });
    await click(en.signOff.revise);
    await typeNote('Keep the tone.');
    await act(async () => {
      (matrix().props.onRequestChanges as (value: EvidenceCriterion[]) => void)(rows);
    });
    expect(reviseBox().props.value)
      .toBe(`Keep the tone.\n\n${criteriaChangeNote(rows, en.evidence.changeNoteHeader)}`);
  });

  test('forwards binding confirmation and task opening to the evidence matrix', async () => {
    const onConfirmBinding = vi.fn();
    const onOpenTask = vi.fn();
    await mount({ evidenceLoader: evidenceLoader(), onConfirmBinding, onOpenTask });
    expect(matrix().props.onConfirmBinding).toBe(onConfirmBinding);
    expect(matrix().props.onOpenTask).toBe(onOpenTask);
  });
});

describe('page structure and detail panel', () => {
  const full: Partial<GuidedSignOffPanelProps> = {
    lineage: { ...lineage, approvalActivity: { human_approvals: 1 } },
    summary: { ...summary, deliverables: [{ id: 'T1', title: 'Health check', status: 'PASSED', summary: 'Raw **record**' }] },
    evidenceLoader: () => new Promise(() => {}),
    reportFetcher: async (id) => `Report of ${id}`,
  };
  async function mountPage(overrides: Partial<GuidedSignOffPanelProps> = {}) {
    const page = await mountDom(createElement(GuidedSignOffPanel, defaultProps({ ...full, ...overrides })));
    const press = (target: ReturnType<typeof page.container.querySelectorAll>[number]) =>
      act(async () => { target.dispatchEvent(new Event('click', { bubbles: true })); });
    const open = (id: string) => press(page.container.querySelectorAll(`[data-detail="${id}"]`)[0].find('button')!);
    return { ...page, press, open, dialogs: () => page.container.querySelectorAll('dialog') };
  }

  test.each(['en', 'zh'] as const)('names the verdict, evidence and changes in that order in %s', async (locale) => {
    const copy = MESSAGES[locale].guided.signOff;
    const { container } = await mountPage({ locale });
    const sections = container.querySelectorAll('section.guided-sign-off__section');
    expect(sections.map((section) => container.find('h3', (el) => el.getAttribute('id') === section.getAttribute('aria-labelledby'))
      ?.textContent)).toEqual([copy.sectionVerdict, copy.sectionEvidence, copy.sectionChanges]);
    const landings = ['signoff-lineage', 'signoff-kpis', 'signoff-approvals', 'signoff-evidence', 'signoff-files'];
    const placed = sections.map((section) => section.findAll('*').map((el) => el.getAttribute('id') ?? '')
      .filter((id) => landings.includes(id)));
    // The run's lineage is reference material: it follows the three sections, folded with the technical details.
    expect(placed).toEqual([landings.slice(1, 2), landings.slice(2, 4), landings.slice(4)]);
    expect(container.querySelectorAll('details.guided-sign-off__technical').map((el) => el.getAttribute('id'))).toEqual(['signoff-lineage']);
    expect(container.querySelectorAll('[data-primary="true"]')).toHaveLength(1);
  });

  test.each([
    ['report', '.markdown-view', 'Report of run-42'],
    ['deliverables', '.guided-sign-off__deliverable-list', MESSAGES.en.inspector.runStatuses.PASSED],
    ['originals', '.guided-sign-off__originals', 'record'],
  ])('renders the %s only while its panel is open', async (id, body, text) => {
    const { container, press, open, dialogs } = await mountPage();
    expect(dialogs()).toHaveLength(0);
    expect(container.querySelectorAll(body)).toHaveLength(0);
    await open(id);
    expect(dialogs()).toHaveLength(1);
    expect(dialogs()[0].textContent).toContain(text);
    await press(dialogs()[0].querySelectorAll('.sheet__close')[0]);
    expect(dialogs()).toHaveLength(0);
    expect(container.querySelectorAll(body)).toHaveLength(0);
  });

  test('switching runs closes the panel for good and never shows the previous report', async () => {
    const next = deferred<string>();
    const reportFetcher = (id: string) => id === 'run-new' ? next.promise : Promise.resolve(`Report of ${id}`);
    const { container, render, open, dialogs } = await mountPage({ reportFetcher });
    const show = (runId: string) => render(createElement(GuidedSignOffPanel, defaultProps({ ...full, reportFetcher, runId })));
    await open('report');
    await show('run-new');
    expect(dialogs()).toHaveLength(0);
    expect(container.textContent).toContain(en.signOff.battleReportLoading);
    expect(container.querySelectorAll('[data-detail="report"]')[0].find('button')?.hasAttribute('disabled')).toBe(true);
    await act(async () => next.resolve('Report of run-new'));
    await open('report');
    expect(dialogs()[0].textContent).toContain('Report of run-new');
    await show('run-42');
    expect(dialogs()).toHaveLength(0);
  });

  test('a report that cannot be read says so on the page and keeps the link', async () => {
    const { container } = await mountPage({ reportFetcher: async () => { throw new Error('offline'); } });
    const row = container.querySelectorAll('[data-detail="report"]')[0];
    expect(row.textContent).toContain(en.signOff.battleReportFailed);
    expect(row.find('button')?.hasAttribute('disabled')).toBe(true);
    expect(container.find('a', (el) => el.textContent === en.signOff.battleReport)).toBeDefined();
  });

  test.each([true, false])('the open report only offers the requested language (offline: %s)', async (offline) => {
    const pending = deferred<string>();
    const reportFetcher = vi.fn().mockResolvedValueOnce('English report').mockReturnValueOnce(pending.promise);
    const writeText = vi.fn();
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const { open, dialogs, render, press, container } = await mountPage({ reportFetcher });
    await open('report');
    await render(createElement(GuidedSignOffPanel, defaultProps({ ...full, reportFetcher, locale: 'zh' })));
    const labels = MESSAGES.zh.guided.signOff;
    const dialog = () => dialogs()[0];
    expect(dialog().textContent).toContain(labels.battleReportLoading);
    expect(dialog().textContent).not.toContain('English report');
    expect(dialog().textContent).not.toContain(labels.copyReport);
    await act(async () => offline ? pending.reject(Error('offline')) : pending.resolve('中文战报'));
    if (offline) {
      expect(dialog().textContent).toContain(labels.battleReportFailed);
      expect(dialog().textContent).not.toContain(labels.copyReport);
      expect(container.querySelectorAll('[data-detail="report"]')[0].find('button')?.hasAttribute('disabled')).toBe(true);
    } else {
      await press(dialog().find('button', el => el.textContent === labels.copyReport)!);
      expect(writeText).toHaveBeenCalledExactlyOnceWith('中文战报');
    }
  });

  test.each(['completed', 'failed', 'late'])('refreshes the report once after a gate result (%s)', async mode => {
    const first = deferred<string>();
    const fresh = deferred<string>();
    if (mode !== 'late') first.resolve('Before approval');
    const reportFetcher = vi.fn().mockReturnValueOnce(first.promise).mockReturnValue(fresh.promise);
    const finalizer = vi.fn().mockResolvedValue(approval(true));
    if (mode === 'failed') finalizer.mockRejectedValue(new ApiError(409, 'Failed', { code: 'GATE_FAILED', gates: [gate] }));
    const { press, container, render, dialogs, open } = await mountPage({ reportFetcher, finalizer });
    await press(container.find('button', el => el.textContent === approveMain)!);
    expect(finalizer).toHaveBeenCalledOnce();
    expect(container.textContent).toContain(en.signOff.battleReportLoading);
    expect(container.querySelectorAll('[data-detail="report"]')[0].find('button')?.hasAttribute('disabled')).toBe(true);
    const runStatus = mode === 'failed' ? 'READY_FOR_FINAL_GATE' : 'COMPLETED';
    await render(createElement(GuidedSignOffPanel, defaultProps({ ...full, finalizer, reportFetcher, runStatus })));
    await act(async () => fresh.resolve('After approval'));
    await open('report');
    await act(async () => first.resolve('Before approval'));
    expect(dialogs()[0].textContent).toContain('After approval');
    expect(reportFetcher.mock.calls).toEqual([['run-42', 'en'], ['run-42', 'en']]);
  });

  test('the panel copies the report and says so', async () => {
    const writeText = vi.fn(async () => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const { press, open, dialogs } = await mountPage();
    await open('report');
    await press(dialogs()[0].find('button', (el) => el.textContent === en.signOff.copyReport)!);
    expect(writeText).toHaveBeenCalledExactlyOnceWith('Report of run-42');
    expect(dialogs()[0].textContent).toContain(en.signOff.copiedReport);
    writeText.mockRejectedValueOnce(new Error('Denied'));
    await press(dialogs()[0].find('button', (el) => el.textContent === en.signOff.copiedReport)!);
    expect(dialogs()[0].textContent).not.toContain(en.signOff.copiedReport);
    expect(dialogs()[0].textContent).toContain(en.pasteRfc.draftActions.clipboardUnavailable);
  });

  test('an earlier clipboard write cannot confirm a later run’s report', async () => {
    const pending = deferred<void>();
    vi.stubGlobal('navigator', { clipboard: { writeText: () => pending.promise } });
    const { press, open, dialogs, render } = await mountPage();
    await open('report');
    await press(dialogs()[0].find('button', (el) => el.textContent === en.signOff.copyReport)!);
    await render(createElement(GuidedSignOffPanel, defaultProps({ ...full, runId: 'run-90' })));
    await open('report');
    await act(async () => pending.resolve());
    expect(dialogs()[0].textContent).toContain('Report of run-90');
    expect(dialogs()[0].textContent).not.toContain(en.signOff.copiedReport);
  });
});

describe('inline battle report', () => {
  test('a parent re-render with a new fetcher identity does not reload the report', async () => {
    const first = vi.fn(async () => '# Report');
    const rerender = await mount({ reportFetcher: first });
    expect(first).toHaveBeenCalledTimes(1);
    const second = vi.fn(async () => '# Report');
    await rerender({ reportFetcher: second });
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).not.toHaveBeenCalled();
    expect(html()).not.toContain(en.signOff.battleReportLoading);
  });

  test('a locale change still reloads the report', async () => {
    const fetcher = vi.fn(async () => '# Report');
    const rerender = await mount({ reportFetcher: fetcher });
    await rerender({ locale: 'zh' });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(fetcher).toHaveBeenLastCalledWith('run-42', 'zh');
  });

  test('keeps onBusyChange(true) across overlapping run switches until the latest operation finishes, and clears busy + timers on unmount', async () => {
    const opRun1 = deferred<FinalizeResult>();
    const opRun2 = deferred<FinalizeResult>();
    const finalizer = vi.fn<NonNullable<GuidedSignOffPanelProps['finalizer']>>()
      .mockImplementationOnce(() => opRun1.promise)
      .mockImplementationOnce(() => opRun2.promise);
    const onBusyChange = vi.fn<(busy: boolean) => void>();

    const rerender = await mount({
      runId: 'run-1',
      finalizer,
      onBusyChange,
      lineage: { ...lineage, status: 'READY_FOR_FINAL_GATE' },
    });

    await click(approveMain);
    expect(onBusyChange).toHaveBeenLastCalledWith(true);

    // Switch to run-2 while run-1's approve is still in flight, then start run-2's approve.
    await rerender({
      runId: 'run-2',
      lineage: { ...lineage, status: 'READY_FOR_FINAL_GATE' },
    });
    await click(approveMain);
    expect(finalizer).toHaveBeenCalledTimes(2);

    // Finishing run-1 first must NOT emit a premature onBusyChange(false) while run-2 is still active.
    onBusyChange.mockClear();
    await act(async () => {
      opRun1.resolve({ ...approval(), run_id: 'run-1' });
    });
    expect(onBusyChange).not.toHaveBeenCalledWith(false);

    // Unmounting while run-2 is still in flight emits onBusyChange(false) once and clears copy timers.
    const clearTimeoutSpy = vi.spyOn(globalThis, 'clearTimeout');
    unmountAll();
    expect(onBusyChange).toHaveBeenCalledExactlyOnceWith(false);
    expect(clearTimeoutSpy).toHaveBeenCalled();

    // Late completion of run-2 after unmount does not emit a duplicate onBusyChange(false).
    onBusyChange.mockClear();
    await act(async () => {
      opRun2.resolve({ ...approval(), run_id: 'run-2' });
    });
    expect(onBusyChange).not.toHaveBeenCalled();
  });

  test('keeps onBusyChange(true) until both overlapping operations settle even when the later run finishes first', async () => {
    const opRunA = deferred<FinalizeResult>();
    const opRunB = deferred<FinalizeResult>();
    const finalizer = vi.fn<NonNullable<GuidedSignOffPanelProps['finalizer']>>()
      .mockImplementationOnce(() => opRunA.promise)
      .mockImplementationOnce(() => opRunB.promise);
    const onBusyChange = vi.fn<(busy: boolean) => void>();

    const rerender = await mount({
      runId: 'run-A',
      finalizer,
      onBusyChange,
      lineage: { ...lineage, status: 'READY_FOR_FINAL_GATE' },
    });

    await click(approveMain);
    expect(onBusyChange).toHaveBeenLastCalledWith(true);

    // Switch to run-B while run-A's approve is still in flight, then start run-B's approve.
    await rerender({
      runId: 'run-B',
      lineage: { ...lineage, status: 'READY_FOR_FINAL_GATE' },
    });
    await click(approveMain);
    expect(finalizer).toHaveBeenCalledTimes(2);

    // Finishing run-B first must NOT emit onBusyChange(false) while run-A is still in flight.
    onBusyChange.mockClear();
    await act(async () => {
      opRunB.resolve({ ...approval(), run_id: 'run-B' });
    });
    expect(onBusyChange).not.toHaveBeenCalledWith(false);

    // Once run-A also finishes, onBusyChange(false) is emitted once.
    await act(async () => {
      opRunA.resolve({ ...approval(), run_id: 'run-A' });
    });
    expect(onBusyChange).toHaveBeenCalledExactlyOnceWith(false);
  });
});

test.each([[27, 0], [0, 30], [27, 15], [1, 0], [1, 1], [5, 5]])('previews four per group and toggles %i completed / %i pending', async (done, pending) => {
  const deliverables = Array.from({ length: done + pending }, (_, i) => ({
    id: String(i), title: 'Update task ' + i, status: i < done ? 'PASSED' : 'PENDING',
  }));
  await mount({ summary: { ...summary, deliverables } }, true);
  const counts = () => [...html().matchAll(/<section class="guided-sign-off__outcome-group"[^>]*>([\s\S]*?)<\/section>/g)]
    .map(match => (match[1].match(/<li\b/g) ?? []).length);
  const toggle = () => elements(currentView()).find(n => n.type === 'button' && 'aria-expanded' in n.props);
  const preview = [Math.min(4, done), Math.min(4, pending)];
  expect(counts()).toEqual(preview);
  if (Math.max(done, pending) <= 4) { expect(toggle()).toBeUndefined(); return; }
  expect(toggle()?.props['aria-expanded']).toBe(false);
  await act(async () => { (toggle()!.props.onClick as () => void)(); });
  expect(counts()).toEqual([done, pending]);
  expect(toggle()?.props['aria-expanded']).toBe(true);
  await act(async () => { (toggle()!.props.onClick as () => void)(); });
  expect(counts()).toEqual(preview);
});

test.each(['READY_FOR_FINAL_GATE', 'COMPLETED', 'PAUSED', 'SUPERSEDED'])('localizes status %s in both languages', status => {
  for (const locale of ['zh', 'en'] as const) {
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({ locale, runStatus: status, lineage: { ...lineage, status } })));
    const visible = markup.match(/class="guided-lineage-summary__status"[^>]*>([^<]*)</)?.[1];
    expect(visible).toBe(MESSAGES[locale].inspector.runStatuses[status]);
    expect(visible).not.toBe(status);
  }
});

test.each(['en', 'zh'] as const)('an actual approval shows localized pass and fail labels in %s', async locale => {
  const copy = MESSAGES[locale].guided;
  await mount({ locale, finalizer: vi.fn(async () => ({
    ...approval(true), gates: [{ ...gate, passed: true, exit_code: 0 }, gate],
  })) });
  await click(copy.signOff.approveInto('main'));
  const markup = verificationBlock()?.markup;
  expect(markup).toContain(copy.m3.signOff.verificationPassed + ' (0)');
  expect(markup).toContain(copy.m3.signOff.verificationFailed + ' (1)');
  expect(markup).not.toMatch(/\b(?:PASS|FAIL)\b/);
});

test('on 409 DIRTY_WORKTREE shows dirty files, copyable command, and one-click stash & merge', async () => {
  const dirtyCopy = en.m3.signOff.dirtyWorktree;
  const finalizer = vi.fn<NonNullable<GuidedSignOffPanelProps['finalizer']>>()
    .mockRejectedValueOnce(new ApiError(409, 'Commit or stash uncommitted changes first: .baton/baton.toml, notes.md', {
      code: 'DIRTY_WORKTREE',
      dirty_files: ['.baton/baton.toml', 'notes.md'],
      dirty_entries: [
        { path: '.baton/baton.toml', status: 'modified' },
        { path: 'notes.md', status: 'untracked' },
      ],
    }))
    .mockResolvedValueOnce(approval());

  await mount({ finalizer });
  await click(approveMain);

  const markup = html();
  expect(markup).toContain('data-outcome="dirty_worktree"');
  expect(markup).toContain(dirtyCopy.title);
  expect(markup).toContain('.baton/baton.toml');
  expect(markup).toContain('notes.md');
  expect(markup).toContain(dirtyCopy.modifiedTag);
  expect(markup).toContain(dirtyCopy.untrackedTag);
  expect(markup).toContain(dirtyCopy.batonConfigTag);
  expect(markup).toContain('git stash push -u');
  vi.stubGlobal('navigator', {});
  await click(dirtyCopy.copyCommand);
  expect(html()).toContain(en.pasteRfc.draftActions.clipboardUnavailable);

  await click(dirtyCopy.stashAndMerge);
  expect(finalizer).toHaveBeenNthCalledWith(2, 'run-42', { action: 'approve', stash_dirty: true });
  expect(html()).toContain('data-outcome="merged"');
});

test('when approval returns stashed info, offers one-click restore and confirms restoration', async () => {
  const dirtyCopy = en.m3.signOff.dirtyWorktree;
  const stashSha = '1234567890abcdef1234567890abcdef12345678';
  const finalizer = vi.fn<NonNullable<GuidedSignOffPanelProps['finalizer']>>(async () => ({
    ...approval(),
    stashed: { stash_sha: stashSha, message: 'vibebaton-approve-run-42', files: ['notes.md'] },
  }));
  const stashRestorer = vi.fn(async (sha: string) => ({ ok: true as const, restored: true as const, stash_sha: sha }));

  await mount({ finalizer, stashRestorer });
  await click(approveMain);

  expect(html()).toContain(dirtyCopy.stashedNotice(1));
  await click(dirtyCopy.restoreStash);
  expect(stashRestorer).toHaveBeenCalledWith(stashSha);
  expect(html()).toContain(dirtyCopy.stashRestored);
});

describe('route landings', () => {
  const landingReady = { loading: false, approvals: true, evidence: true, evidenceLoading: false };

  function watchLandings() {
    const navigate = vi.fn();
    const note = vi.fn();
    setLandingNavigator(navigate);
    setLandingNotifier(note);
    return { navigate, note };
  }

  type LandingTarget = {
    attributes: Map<string, string>;
    setAttribute(name: string, value: string): void;
    removeAttribute(name: string): void;
    scrollIntoView(): void;
  };

  function landingTargetElement(): LandingTarget {
    const attributes = new Map<string, string>();
    return {
      attributes,
      setAttribute: (name: string, value: string) => { attributes.set(name, value); },
      removeAttribute: (name: string) => { attributes.delete(name); },
      scrollIntoView: vi.fn(),
    };
  }

  function landingTestDocument(
    sections: Record<string, LandingTarget>,
    rows: Record<number, LandingTarget> = {},
  ): Document {
    return {
      getElementById: (sectionId: string) => sections[sectionId] ?? null,
      querySelector: (selector: string) => {
        const match = /^\[data-criterion="(\d+)"\]$/.exec(selector);
        return match ? rows[Number(match[1])] ?? null : null;
      },
    } as unknown as Document;
  }

  test('exports one landing id per Sign-Off section and criterion', () => {
    expect([...LANDING_IDS]).toEqual([
      'run.signoff.kpis',
      'run.signoff.approvals',
      'run.signoff.evidence',
      'run.signoff.files',
      'run.signoff.lineage',
      'run.signoff.criterion',
    ]);
  });

  test('renders the five stable section ids, and only the sections the run actually shows', () => {
    const markup = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps({
      lineage: { ...lineage, approvalActivity: { human_approvals: 1 } },
      evidenceLoader: vi.fn(),
    })));
    for (const id of ['signoff-lineage', 'signoff-kpis', 'signoff-approvals', 'signoff-evidence', 'signoff-files']) {
      expect(markup).toContain(`id="${id}"`);
    }
    const bare = renderToStaticMarkup(createElement(GuidedSignOffPanel, defaultProps()));
    expect(bare).toContain('id="signoff-lineage"');
    expect(bare).not.toContain('id="signoff-approvals"');
    expect(bare).not.toContain('id="signoff-evidence"');
  });

  test('waits for the run detail, then scrolls to and highlights the requested section', async () => {
    const pending = deferred<SignOffLineage>();
    await mount({ lineage: undefined, lineageLoader: () => pending.promise });
    const { navigate, note } = watchLandings();
    const section = landingTargetElement();
    vi.stubGlobal('document', landingTestDocument({ 'signoff-lineage': section }));

    const route = parseHash('#/run/run-42/signoff?section=lineage');
    dispatchLanding(route, { local: true, onLab: false });
    expect(note).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
    expect(section.attributes.has('data-location-highlight')).toBe(false);

    await act(async () => { pending.resolve(lineage); });

    expect(section.attributes.get('data-location-highlight')).toBe('true');
    expect(note).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('reports a section the run did not render as section_missing', async () => {
    await mount();
    const { navigate, note } = watchLandings();

    const route = parseHash('#/run/run-42/signoff?section=approvals');
    dispatchLanding(route, { local: true, onLab: false });

    expect(note).toHaveBeenCalledExactlyOnceWith({
      route, locationId: 'run.signoff.approvals', reason: 'section_missing',
    });
    expect(navigate).toHaveBeenCalledOnce();
  });

  test("a landing for another run stays pending until that run's panel mounts", async () => {
    const rerender = await mount();
    const { navigate, note } = watchLandings();
    const approvals = landingTargetElement();
    vi.stubGlobal('document', landingTestDocument({ 'signoff-approvals': approvals }));

    const route = parseHash('#/run/run-other/signoff?section=approvals');
    dispatchLanding(route, { local: true, onLab: false });
    // The mounted panel belongs to run-42, so run-other's request must not be decided by it.
    expect(note).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
    expect(approvals.attributes.has('data-location-highlight')).toBe(false);

    await rerender({
      runId: 'run-other',
      lineage: { ...lineage, status: 'READY_FOR_FINAL_GATE', approvalActivity: { human_approvals: 1 } },
    });

    expect(approvals.attributes.get('data-location-highlight')).toBe('true');
    expect(note).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledOnce();
    expect(navigate.mock.calls[0][0]).toEqual({ view: 'run', runId: 'run-other', stage: 'signoff' });
  });

  test('a criterion row is highlighted; a missing row stays on the matrix with item_missing', () => {
    const matrix = landingTargetElement();
    const row = landingTargetElement();
    const doc = landingTestDocument({ 'signoff-evidence': matrix }, { 2: row });
    const reason = vi.fn();

    expect(landSignOffSection(doc, 'run.signoff.criterion', { criterion: '2' }, landingReady, reason)).toBe('done');
    expect(row.attributes.get('data-location-highlight')).toBe('true');
    expect(reason).not.toHaveBeenCalled();

    expect(landSignOffSection(doc, 'run.signoff.criterion', { criterion: '9' }, landingReady, reason))
      .toBe('unavailable');
    expect(reason).toHaveBeenCalledExactlyOnceWith('item_missing');
    expect(matrix.attributes.get('data-location-highlight')).toBe('true');

    // The row is already in the matrix: run history still loading must not delay reaching it.
    const earlyRow = landingTargetElement();
    expect(landSignOffSection(landingTestDocument({ 'signoff-evidence': matrix }, { 2: earlyRow }),
      'run.signoff.criterion', { criterion: '2' }, { ...landingReady, loading: true }, reason)).toBe('done');
    expect(earlyRow.attributes.get('data-location-highlight')).toBe('true');
  });

  test('a loaded matrix resolves a missing criterion while run history is still loading', async () => {
    const pendingLineage = new Promise<SignOffLineage>(() => {});
    await mount({ lineage: undefined, lineageLoader: () => pendingLineage, evidenceLoader: vi.fn() });
    await loadEvidence([{ index: 1, text: 'Only criterion', state: 'not_linked', result: null, receipts: [], files: [] }]);
    const matrix = landingTargetElement();
    vi.stubGlobal('document', landingTestDocument({ 'signoff-evidence': matrix }));
    const { navigate, note } = watchLandings();

    const route = parseHash('#/run/run-42/signoff?section=evidence&criterion=9');
    dispatchLanding(route, { local: true, onLab: false });
    // The evidence is ready; a missing row must report item_missing without waiting for lineage.
    expect(note).toHaveBeenCalledExactlyOnceWith({
      route, locationId: 'run.signoff.criterion', reason: 'item_missing',
    });
    expect(matrix.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledOnce();
    expect(navigate.mock.calls[0][0]).toEqual({ view: 'run', runId: 'run-42', stage: 'signoff' });
  });

  test('only waits for data that is still loading; absent sections and matrices are missing', () => {
    const reason = vi.fn();
    expect(landSignOffSection(null, 'run.signoff.lineage', {}, { ...landingReady, loading: true }, reason))
      .toBe('pending');
    expect(landSignOffSection(null, 'run.signoff.criterion', { criterion: '1' },
      { ...landingReady, evidenceLoading: true }, reason)).toBe('pending');
    expect(landSignOffSection(null, 'run.signoff.approvals', {}, { ...landingReady, approvals: false }, reason))
      .toBe('unavailable');
    expect(reason).toHaveBeenLastCalledWith('section_missing');
    expect(landSignOffSection(null, 'run.signoff.evidence', {}, { ...landingReady, evidence: false }, reason))
      .toBe('unavailable');
    expect(landSignOffSection(null, 'run.signoff.criterion', { criterion: '1' },
      { ...landingReady, evidence: false }, reason)).toBe('unavailable');
    expect(landSignOffSection(null, 'run.signoff.kpis', {}, landingReady, reason)).toBe('unavailable');
    expect(reason).toHaveBeenCalledTimes(4);
  });

  test('highlights a rendered section', () => {
    const kpis = landingTargetElement();
    const reason = vi.fn();
    expect(landSignOffSection(landingTestDocument({ 'signoff-kpis': kpis }), 'run.signoff.kpis', {}, landingReady, reason))
      .toBe('done');
    expect(kpis.attributes.get('data-location-highlight')).toBe('true');
    expect(reason).not.toHaveBeenCalled();
  });
});

describe('code changes and line notes', () => {
  const diffCopy = en.signOff.diff;
  const HEAD = C;
  const ONLY_NOTES = 'Apply the line annotations below.';

  function diffFile(path: string, overrides: Partial<RunDiffFile> = {}): RunDiffFile {
    return {
      path, status: 'modified', binary: false, additions: 1, deletions: 1, priority: 4, reasons: [{ kind: 'routine' }],
      task_ids: [], milestone_ids: [], deferred: false, truncated: false, ...overrides,
      hunks: overrides.hunks === undefined ? [{ old_start: 1, old_lines: 1, new_start: 1, new_lines: 1, header: '@@ -1 +1 @@',
        lines: [{ type: 'del', old: 1, new: null, text: `old ${path}` }, { type: 'add', old: null, new: 1, text: `new ${path}` }] }]
        : overrides.hunks,
    };
  }

  function runDiff(files: RunDiffFile[] = [diffFile('src/example.ts'), diffFile('src/other.ts'), diffFile('src/third.ts')],
    runId = 'run-42'): RunDiffResponse {
    return { run_id: runId, base_sha: B, head_sha: HEAD, files, milestones: [],
      totals: { files: files.length, additions: files.length, deletions: files.length } };
  }

  function lineNote(overrides: Partial<LineAnnotation> = {}): LineAnnotation {
    return { id: 'n1', path: 'src/example.ts', side: 'new', start: 1, end: 1, text: 'Rename this.', quote: '+new src/example.ts',
      ...overrides };
  }

  const TWO_NOTES = [
    lineNote({ id: 'b', path: 'src/other.ts', text: 'Keep the old name here.', quote: '+new src/other.ts' }),
    lineNote({ id: 'a', side: 'old', quote: '-old src/example.ts', text: '这一行不要删。' }),
  ];

  function draftStorage(notes: readonly LineAnnotation[] = [], runId = 'run-42') {
    const data = new Map<string, string>(notes.length
      ? [[draftKey('', runId), JSON.stringify({ head_sha: HEAD, annotations: notes })]] : []);
    return {
      data,
      getItem: vi.fn((key: string) => data.get(key) ?? null),
      setItem: vi.fn((key: string, value: string) => { data.set(key, value); }),
      removeItem: vi.fn((key: string) => { data.delete(key); }),
    };
  }

  /** Whether anything read or wrote a line-note draft; other settings may use the same storage. */
  function draftTouched(storage: ReturnType<typeof draftStorage>) {
    return [...storage.getItem.mock.calls, ...storage.setItem.mock.calls, ...storage.removeItem.mock.calls]
      .some(([key]) => key.startsWith('vibebaton.signoff.'));
  }

  /** Like `mount`, with the given storage; without one the window has no localStorage at all. */
  function mountWith(overrides: Partial<GuidedSignOffPanelProps>, storage?: ReturnType<typeof draftStorage>) {
    unmountAll();
    return mount(overrides, false, ({ win }) => { Object.assign(win, { localStorage: storage }); });
  }

  function viewer() {
    return elements(currentView()).find((node) => node.type === SignoffDiffViewer) as
      ReactElement<SignoffDiffViewerProps> | undefined;
  }

  function filesSection() {
    const node = elements(currentView()).find((item) => item.props.className === 'guided-sign-off__files');
    assert(node, 'Expected the changed files section');
    return renderToStaticMarkup(node);
  }

  const actionsHtml = barHtml;

  const PLAIN_LIST = '<ul class="guided-sign-off__file-list"><li class="guided-sign-off__file"><code data-term-skip="true">'
    + 'src/example.ts</code></li></ul>';

  test.each([2, LIVE_EVENT_LIMIT])('counts all task changes with %i intervening events', async gap => {
    const changed = (...paths: string[]) => ({ kind: 'task_changes', payload: { changed_files: paths } });
    const events = [changed('early.ts', 'both.ts'), ...Array(gap).fill({ kind: 'note' }), changed('both.ts', 'last.ts')];
    const live = signOffSummaryFromSnapshot(lineageRun('run-42', { events: events.slice(-LIVE_EVENT_LIMIT) }));
    await mountWith({ summary: live, evidenceLoader: vi.fn() });
    expect(filesSection().includes('early.ts')).toBe(gap < LIVE_EVENT_LIMIT);
    const file_tasks = { 'early.ts': ['A'], 'both.ts': ['A', 'B'], 'last.ts': ['B'] };
    await loadEvidence([], { file_tasks });
    expect(filesSection().match(/[^>]+\.ts(?=<\/code>)/g)).toEqual(Object.keys(file_tasks));
    expect(html()).toContain(en.m3.signOff.outcome.fileCount(3));
    expect(html()).toContain(`${en.signOff.kpiFiles}</span><strong class="guided-sign-off__kpi-value">3</strong>`);
    expect(actionsHtml()).toContain(en.signOff.bar.impact(3, 'main'));
  });

  test('full paths supplement legacy events only for the current evidence source', async () => {
    const rerender = await mountWith({ evidenceLoader: vi.fn(), diffLoader: async () => runDiff([]) });
    await loadEvidence([], { file_tasks: { 'early.ts': ['A'] } });
    expect(html()).toContain(en.m3.signOff.outcome.fileCount(2));
    expect(filesSection()).toContain(`${en.signOff.changedFiles} (0)`);
    expect(actionsHtml()).toContain(en.signOff.bar.impact(0, 'main'));
    await rerender({ evidenceLoader: vi.fn() });
    expect(html()).toContain(en.m3.signOff.outcome.fileCount(1));
    await loadEvidence([], { run_id: 'other', file_tasks: { 'late.ts': ['B'] } });
    expect(html()).toContain(en.m3.signOff.outcome.fileCount(1));
  });

  test.each(['pending', 'failure', 'success', 'late-resolve', 'late-reject'] as const)(
    'switching evidence source for the same run does not leak previous source files (%s)', async (scenario) => {
      const fromSource = (name: string): RunEvidenceResponse => ({
        run_id: 'run-42',
        rfc_available: true,
        criteria: [{ index: 1, text: `${name} criterion`, state: 'files_only', result: null, receipts: [], files: [`${name}.ts`] }],
        run_level_receipts: [],
        file_tasks: { [`${name}.ts`]: ['T1'] },
        summary: { criteria: 1, passed: 0, failed: 0, files_only: 1, not_linked: 0, receipts: 0 },
      });
      const first = deferred<RunEvidenceResponse>();
      const second = deferred<RunEvidenceResponse>();
      const loaderA = vi.fn(async () => (scenario === 'late-resolve' || scenario === 'late-reject' ? first.promise : fromSource('Alpha')));
      const loaderB = vi.fn(async () => second.promise);
      const show = (name: string, loader: () => Promise<RunEvidenceResponse>) => createElement(
        GuidedSignOffPanel,
        defaultProps({
          evidenceLoader: loader,
          summary: { ...summary, workspacePath: name, changedFiles: [`${name}-latest.ts`] },
        }),
      );

      const { container, render } = await mountDom(show('Alpha', loaderA));
      await render(show('Beta', loaderB));
      if (scenario === 'failure') await act(async () => { second.reject(new Error('offline')); });
      if (scenario === 'success' || scenario === 'late-resolve' || scenario === 'late-reject') {
        await act(async () => { second.resolve(fromSource('Beta')); });
      }
      if (scenario === 'late-resolve') await act(async () => { first.resolve(fromSource('Alpha')); });
      if (scenario === 'late-reject') await act(async () => { first.reject(new Error('stale')); });

      const files = container.querySelectorAll('.guided-sign-off__files')[0]?.textContent ?? '';
      expect(loaderA).toHaveBeenCalledTimes(1);
      expect(loaderB).toHaveBeenCalledTimes(1);
      expect(files).not.toContain('Alpha.ts');
      expect(files).toContain('Beta-latest.ts');
      expect(container.textContent).not.toContain('Alpha.ts');
      expect(container.textContent).not.toContain('Alpha criterion');
      if (scenario === 'success' || scenario === 'late-resolve' || scenario === 'late-reject') {
        expect(container.textContent).toContain('Beta.ts');
      }
    });

  test('without a diff loader the files section is the plain list and no draft is read', async () => {
    const storage = draftStorage(TWO_NOTES);
    await mountWith({}, storage);
    expect(filesSection()).toBe('<div class="guided-sign-off__files"><details id="signoff-files"><summary><h3 class="guided-sign-off__files-title">'
      + `${en.signOff.changedFiles} (1)</h3></summary>${PLAIN_LIST}</details></div>`);
    expect(viewer()).toBeUndefined();
    expect(actionsHtml()).not.toContain(diffCopy.notesTitle(2));
    expect(draftTouched(storage)).toBe(false);
    // The sign-off tests that pass no loader run with no localStorage at all.
    await mountWith({});
    expect(filesSection()).toContain(PLAIN_LIST);
  });

  test('while the diff loads, and when the demo has none, the files section stays exactly as without a loader', async () => {
    await mountWith({});
    const plain = filesSection();
    const loading = deferred<RunDiffResponse>();
    const loader = vi.fn(() => loading.promise);
    const storage = draftStorage(TWO_NOTES);
    await mountWith({ diffLoader: loader }, storage);
    expect(loader).toHaveBeenCalledExactlyOnceWith('run-42');
    expect(filesSection()).toBe(plain);
    expect(viewer()).toBeUndefined();
    expect(draftTouched(storage)).toBe(false);

    await act(async () => {
      loading.reject(new ApiError(409, 'Not in the demo', { code: 'DIFF_UNAVAILABLE', reason: 'demo' }));
    });
    expect(filesSection()).toBe(plain);
    expect(draftTouched(storage)).toBe(false);
  });

  test.each(['legacy_run', 'no_result', 'commits_missing'] as const)(
    'an unavailable diff (%s) names its reason above the full list', async (reason) => {
      await mountWith({ diffLoader: vi.fn(async () => {
        throw new ApiError(409, 'Code changes are unavailable', { code: 'DIFF_UNAVAILABLE', reason });
      }) });
      const section = filesSection();
      expect(section).toContain(diffCopy.unavailable[reason]);
      expect(section.indexOf(diffCopy.unavailable[reason])).toBeLessThan(section.indexOf(PLAIN_LIST));
      expect(section).not.toContain(diffCopy.loadError);
      expect(viewer()).toBeUndefined();
    });

  test.each([
    ['a network failure', new Error('offline')],
    ['a server error', new ApiError(500, 'Git failed', { code: 'GIT_ERROR' })],
    ['an unknown reason', new ApiError(409, 'Unavailable', { code: 'DIFF_UNAVAILABLE', reason: 'something_new' })],
  ])('%s shows the general load error above the full list', async (_name, failure) => {
    await mountWith({ diffLoader: vi.fn(async () => { throw failure; }) });
    const section = filesSection();
    expect(section).toContain(diffCopy.loadError);
    expect(section.indexOf(diffCopy.loadError)).toBeLessThan(section.indexOf(PLAIN_LIST));
  });

  /** The retry button inside the files section, if there is one. */
  function diffRetry() {
    const section = elements(currentView()).find((item) => item.props.className === 'guided-sign-off__files');
    assert(section, 'Expected the changed files section');
    return elements(section).find((node) => node.type === Button && node.props.children === diffCopy.retry);
  }

  test.each([
    ['a network failure', new Error('offline')],
    ['a server error', new ApiError(500, 'Git failed', { code: 'GIT_ERROR' })],
  ])('after %s a plain retry button beside the general note loads the diff again', async (_name, failure) => {
    const again = deferred<RunDiffResponse>();
    const loader = vi.fn<(runId: string, file?: string) => Promise<RunDiffResponse>>()
      .mockRejectedValueOnce(failure).mockReturnValueOnce(again.promise);
    await mountWith({ diffLoader: loader }, draftStorage());
    const retry = diffRetry();
    assert(retry, 'Expected a retry button');
    expect(retry.props.primary).toBeUndefined();
    expect(filesSection()).toMatch(new RegExp(`data-diff-notice="true">${diffCopy.loadError} <button[^>]*>${diffCopy.retry}</button></p>`));

    await act(async () => { (retry.props.onClick as () => void)(); });
    expect(loader).toHaveBeenCalledTimes(2);
    expect(loader).toHaveBeenLastCalledWith('run-42');
    // While the second read runs, the section is the plain list again, without the note or a second button.
    expect(filesSection()).not.toContain(diffCopy.loadError);
    expect(diffRetry()).toBeUndefined();
    await act(async () => { again.resolve(runDiff()); });
    expect(viewer()).toBeDefined();
  });

  test('a retry that fails again offers the retry again', async () => {
    const loader = vi.fn(async (): Promise<RunDiffResponse> => { throw new Error('offline'); });
    await mountWith({ diffLoader: loader }, draftStorage());
    await act(async () => { (diffRetry()!.props.onClick as () => void)(); });
    expect(loader).toHaveBeenCalledTimes(2);
    expect(filesSection()).toContain(diffCopy.loadError);
    expect(diffRetry()).toBeDefined();
  });

  test.each(['legacy_run', 'no_result', 'commits_missing', 'something_new', 'demo'])(
    'an unavailable diff (%s) offers no retry', async (reason) => {
      await mountWith({ diffLoader: vi.fn(async () => {
        throw new ApiError(409, 'Code changes are unavailable', { code: 'DIFF_UNAVAILABLE', reason });
      }) });
      expect(diffRetry()).toBeUndefined();
      expect(filesSection()).not.toContain(diffCopy.retry);
    });

  test('a new diffLoader function on every render still reads the run once', async () => {
    const read = vi.fn(async (_runId: string, file?: string) => file ? runDiff([diffFile(file)]) : runDiff());
    const rerender = await mountWith({ diffLoader: (id, file) => read(id, file) }, draftStorage());
    for (let index = 0; index < 3; index += 1) await rerender({ diffLoader: (id, file) => read(id, file) });
    expect(read).toHaveBeenCalledExactlyOnceWith('run-42', undefined);
    expect(viewer()).toBeDefined();
  });

  test('a loaded diff replaces the list with the viewer; the heading counts its files and the KPI stays', async () => {
    const diff = runDiff();
    const loader = vi.fn(async (_runId: string, file?: string) => file ? runDiff([diffFile(file)]) : diff);
    await mountWith({ diffLoader: loader }, draftStorage());
    const node = viewer();
    assert(node, 'Expected the diff viewer');
    expect(node.props).toMatchObject({ diff, locale: 'en', canAnnotate: true });
    const section = filesSection();
    expect(section).toContain(`${en.signOff.changedFiles} (3)</h3>`);
    expect(section).not.toContain('guided-sign-off__file-list');
    expect(html()).toContain(`${en.signOff.kpiFiles}</span><strong class="guided-sign-off__kpi-value">1</strong>`);
    await expect(node.props.loadFile('src/other.ts')).resolves.toMatchObject({ files: [{ path: 'src/other.ts' }] });
    expect(loader).toHaveBeenLastCalledWith('run-42', 'src/other.ts');
  });

  test('an empty diff says the run made no code changes', async () => {
    await mountWith({ diffLoader: vi.fn(async () => runDiff([])) }, draftStorage());
    const section = filesSection();
    expect(section).toContain(diffCopy.noChanges);
    expect(section).toContain(`${en.signOff.changedFiles} (0)</h3>`);
    expect(section).not.toContain('guided-sign-off__file-list');
  });

  test('reverting a revision refreshes the same run at its restored commit and clears the old files', async () => {
    const loader = vi.fn().mockResolvedValueOnce(runDiff([diffFile('before-c.ts')]))
      .mockResolvedValueOnce({ ...runDiff([]), head_sha: B });
    await mountWith({ diffLoader: loader });
    expect(filesSection()).toContain('before-c.ts');
    await selectMode('revert_revision');
    await click(en.m3.rollback.confirm);
    expect(html()).toContain(en.m3.rollback.restored);
    expect(loader.mock.calls).toEqual([['run-42'], ['run-42']]);
    expect(viewer()?.props.diff.head_sha).toBe(B);
    expect(filesSection()).toContain(diffCopy.noChanges);
    expect(filesSection()).not.toContain('before-c.ts');
  });

  test('a late diff for the old result never replaces the new result of the same run', async () => {
    const old = deferred<RunDiffResponse>();
    const loader = vi.fn().mockReturnValueOnce(old.promise).mockResolvedValueOnce({ ...runDiff([]), head_sha: B });
    const rerender = await mountWith({ diffLoader: loader });
    await rerender({ lineage: { ...lineage, lineage: { ...lineage.lineage, result_sha: B } } });
    await act(async () => { old.resolve(runDiff([diffFile('old.ts')])); });
    expect(viewer()?.props.diff.head_sha).toBe(B);
    expect(filesSection()).not.toContain('old.ts');
  });

  test('a response for a different result commit cannot open the editor or load drafts', async () => {
    const storage = draftStorage(TWO_NOTES);
    await mountWith({ diffLoader: async () => ({ ...runDiff(), head_sha: LATER }) }, storage);
    expect(viewer()).toBeUndefined();
    expect(diffRetry()).toBeDefined();
    expect(draftTouched(storage)).toBe(false);
  });

  test('switching runs reloads the diff and never shows the other run\'s diff, failure or notes', async () => {
    const first = deferred<RunDiffResponse>();
    const second = deferred<RunDiffResponse>();
    const third = deferred<RunDiffResponse>();
    const loader = vi.fn<(runId: string, file?: string) => Promise<RunDiffResponse>>()
      .mockReturnValue(new Promise<RunDiffResponse>(() => {}))
      .mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise).mockReturnValueOnce(third.promise);
    const storage = draftStorage(TWO_NOTES);
    const rerender = await mountWith({ diffLoader: loader }, storage);
    await rerender({ runId: 'run-new' });
    expect(loader).toHaveBeenNthCalledWith(2, 'run-new');
    // The old run's answer arrives late: it must not show on the new run.
    await act(async () => { first.resolve(runDiff()); });
    expect(viewer()).toBeUndefined();
    expect(filesSection()).toContain(PLAIN_LIST);
    expect(draftTouched(storage)).toBe(false);
    await act(async () => {
      second.reject(new ApiError(409, 'Old run', { code: 'DIFF_UNAVAILABLE', reason: 'legacy_run' }));
    });
    expect(filesSection()).toContain(diffCopy.unavailable.legacy_run);

    await rerender({ runId: 'run-42' });
    expect(loader).toHaveBeenNthCalledWith(3, 'run-42');
    expect(filesSection()).not.toContain(diffCopy.unavailable.legacy_run);
    expect(filesSection()).toContain(PLAIN_LIST);
    expect(viewer()).toBeUndefined();
    await act(async () => { third.resolve(runDiff()); });
    expect(viewer()?.props.annotations.annotations.map(({ id }) => id)).toEqual(['b', 'a']);

    // A diff of the new run that loaded earlier is not carried over either.
    await rerender({ runId: 'run-new' });
    expect(viewer()).toBeUndefined();
  });

  test('notes need the right to revise and a loaded diff; only then is the draft read', async () => {
    const loading = deferred<RunDiffResponse>();
    const storage = draftStorage(TWO_NOTES);
    await mountWith({ diffLoader: () => loading.promise }, storage);
    expect(draftTouched(storage)).toBe(false);
    await act(async () => { loading.resolve(runDiff()); });
    expect(storage.getItem).toHaveBeenCalledWith(draftKey('', 'run-42'));
    expect(viewer()?.props.canAnnotate).toBe(true);
    expect(viewer()?.props.annotations.annotations).toEqual(TWO_NOTES);

    for (const overrides of [
      { priorRfc: undefined },
      { onRequestRevision: undefined },
      { runStatus: 'COMPLETED', lineage: mergedLineage },
      { stale: true },
    ] satisfies Partial<GuidedSignOffPanelProps>[]) {
      const readOnly = draftStorage(TWO_NOTES);
      await mountWith({ diffLoader: vi.fn(async () => runDiff()), ...overrides }, readOnly);
      expect(viewer()?.props.canAnnotate).toBe(false);
      expect(draftTouched(readOnly)).toBe(false);
      expect(actionsHtml()).not.toContain(diffCopy.notesTitle(2));
      expect(actionsHtml()).not.toContain(diffCopy.notesApproveHint);
    }
  });

  test('the action bar counts the notes and the open revise box says they go along', async () => {
    await mountWith({ diffLoader: vi.fn(async () => runDiff()) }, draftStorage(TWO_NOTES));
    expect(actionsHtml()).toContain(diffCopy.notesTitle(2));
    expect(actionsHtml().indexOf(diffCopy.notesApproveHint)).toBeGreaterThan(actionsHtml().indexOf(diffCopy.notesTitle(2)));
    expect(html()).not.toContain(diffCopy.notesIncluded(2));
    await click(en.signOff.revise);
    expect(html()).toContain(diffCopy.notesIncluded(2));
    // The overall note is optional once there are line notes, so the box must not call it required.
    expect(html()).toContain(`placeholder="${diffCopy.noteOptional}"`);
    expect(html()).not.toContain(`placeholder="${en.signOff.reviseNote}"`);

    await mountWith({ diffLoader: vi.fn(async () => runDiff()) }, draftStorage());
    expect(actionsHtml()).not.toContain(diffCopy.notesTitle(0));
    expect(actionsHtml()).not.toContain(diffCopy.notesApproveHint);
    await click(en.signOff.revise);
    expect(html()).not.toContain(diffCopy.notesIncluded(0));
    expect(html()).toContain(`placeholder="${en.signOff.reviseNote}"`);
  });

  test('two notes go to the host as line_annotations after the overall note; success clears the draft', async () => {
    const diff = runDiff();
    const storage = draftStorage(TWO_NOTES);
    const transition = vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const }));
    await mountWith({ diffLoader: vi.fn(async () => diff), onRequestRevision: transition }, storage);
    await click(en.signOff.revise);
    await typeNote('  Add coverage  ');
    await click(en.signOff.reviseSubmit);
    const compiled = compileLineAnnotations(TWO_NOTES, diff.files.map((file) => file.path));
    expect(compiled.startsWith('## Line annotations\n\n### Note on src/example.ts:1 (old)')).toBe(true);
    expect(transition).toHaveBeenCalledExactlyOnceWith({ runId: 'run-42', prior_rfc: '# Original RFC\nKeep this scope',
      requested_changes: 'Add coverage', line_annotations: compiled });
    expect(storage.data.has(draftKey('', 'run-42'))).toBe(false);
    expect(viewer()?.props.annotations.annotations).toEqual([]);
    expect(html()).toContain(en.m3.errors.RUN_SUPERSEDED);
  });

  test('a paired device that may not start runs sends the request as it is written', async () => {
    const diff = runDiff();
    const transition = vi.fn();
    const result = { ok: true, run_id: 'run-42', action: 'revise', status: 'SUPERSEDED', revision_run_id: 'run-43' };
    const finalizer = vi.fn(async () => result)
      .mockRejectedValueOnce(new ApiError(409, 'Confirm the current phase limits', { code: 'UNATTENDED_PREVIEW_CHANGED' }));
    const onFinalized = vi.fn();
    const client = { remoteAuthInfo: { enabled: true, is_remote: true, allow_remote_finalize: false, allow_remote_launch: false } };
    await mountWith({ client, diffLoader: vi.fn(async () => diff), onRequestRevision: transition, finalizer, onFinalized,
      priorRfc: null } as never, draftStorage(TWO_NOTES));
    await click(en.signOff.revise);
    expect(html()).not.toContain(en.signOff.reviseHint);
    await typeNote('Add coverage');
    await click(en.signOff.revise);
    expect(html()).toContain('Request changes on the computer.');
    await click(en.signOff.revise);
    expect(finalizer).toHaveBeenCalledTimes(2);
    expect(finalizer).toHaveBeenLastCalledWith('run-42', { action: 'revise',
      note: `Add coverage\n\n${compileLineAnnotations(TWO_NOTES, diff.files.map((file) => file.path))}`.trim() });
    expect(transition).not.toHaveBeenCalled();
    expect(onFinalized).toHaveBeenCalledExactlyOnceWith(result);
  });

  test('a failed request keeps the draft and the notes for another try', async () => {
    const storage = draftStorage(TWO_NOTES);
    const transition = vi.fn(async (): Promise<{ run_id: string; status: 'SUPERSEDED' }> => {
      throw new Error('session write failed');
    });
    await mountWith({ diffLoader: vi.fn(async () => runDiff()), onRequestRevision: transition }, storage);
    await click(en.signOff.revise);
    await click(en.signOff.reviseSubmit);
    expect(transition).toHaveBeenCalledOnce();
    expect(html()).toContain('session write failed');
    expect(storage.data.has(draftKey('', 'run-42'))).toBe(true);
    expect(viewer()?.props.annotations.annotations).toEqual(TWO_NOTES);
    expect(button(en.signOff.reviseSubmit).props.disabled).toBe(false);
    expect(actionsHtml()).toContain(diffCopy.notesTitle(2));
  });

  test('with notes and no overall note the request reads the fixed English sentence', async () => {
    const diff = runDiff();
    const transition = vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const }));
    await mountWith({ diffLoader: vi.fn(async () => diff), onRequestRevision: transition }, draftStorage(TWO_NOTES));
    await click(en.signOff.revise);
    await typeNote('   ');
    expect(button(en.signOff.reviseSubmit).props.disabled).toBe(false);
    await click(en.signOff.reviseSubmit);
    expect(transition).toHaveBeenCalledExactlyOnceWith({ runId: 'run-42', prior_rfc: '# Original RFC\nKeep this scope',
      requested_changes: ONLY_NOTES, line_annotations: compileLineAnnotations(TWO_NOTES, diff.files.map((file) => file.path)) });
  });

  test('without notes a loaded diff adds no key to the request', async () => {
    const transition = vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const }));
    await mountWith({ diffLoader: vi.fn(async () => runDiff()), onRequestRevision: transition }, draftStorage());
    await click(en.signOff.revise);
    expect(button(en.signOff.reviseSubmit).props.disabled).toBe(true);
    await typeNote('Add coverage');
    await click(en.signOff.reviseSubmit);
    expect(transition).toHaveBeenCalledExactlyOnceWith({ runId: 'run-42', prior_rfc: '# Original RFC\nKeep this scope',
      requested_changes: 'Add coverage' });
    expect(Object.keys((transition.mock.calls[0] as unknown[])[0] as object)).not.toContain('line_annotations');
  });

  test('notes that compile past the limit disable the submit and say why', async () => {
    const notes = Array.from({ length: 25 }, (_, index) => lineNote({ id: `n${index}`, text: 'y'.repeat(1900) }));
    const diff = runDiff();
    expect(compileLineAnnotations(notes, diff.files.map((file) => file.path)).length).toBeGreaterThan(MAX_COMPILED_CHARS);
    const transition = vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const }));
    await mountWith({ diffLoader: vi.fn(async () => diff), onRequestRevision: transition }, draftStorage(notes));
    await click(en.signOff.revise);
    await typeNote('Add coverage');
    const submit = button(en.signOff.reviseSubmit);
    expect(submit.props.disabled).toBe(true);
    expect(actionsHtml()).toContain(diffCopy.limitCompiled(MAX_COMPILED_CHARS));
    await act(async () => { (submit.props.onClick as () => void)(); });
    expect(transition).not.toHaveBeenCalled();
  });

  test('waiting for sign-off with the viewer and notes shown, the page still has one primary button', async () => {
    await mountWith({ diffLoader: vi.fn(async () => runDiff()) }, draftStorage(TWO_NOTES));
    expect(viewer()).toBeDefined();
    const markup = html();
    expect(markup).toContain('data-diff-file="src/example.ts"');
    expect(markup.match(/data-primary="true"/g)).toHaveLength(1);
    await click(en.signOff.revise);
    expect(html().match(/data-primary="true"/g)).toHaveLength(1);
  });

  test('blocks revision submit when unsaved line-note edits exist until discarded', async () => {
    const transition = vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const }));
    await mountWith({ diffLoader: vi.fn(async () => runDiff()), onRequestRevision: transition }, draftStorage(TWO_NOTES));
    viewer()!.props.annotations.writeEdit({ id: 'a', path: 'src/example.ts', side: 'old', start: 1, end: 1, quote: '-old', text: 'unsaved edit' });
    await click(en.signOff.revise);
    await click(en.signOff.reviseSubmit);
    expect(transition).not.toHaveBeenCalled();
    expect(actionsHtml()).toContain('Unsaved line-note edits exist');
    await click('Discard unsaved edits');
    await click(en.signOff.reviseSubmit);
    expect(transition).toHaveBeenCalledOnce();
  });

  test('clears unsavedEditsBlock when switching runId or opening revise from EvidenceMatrix', async () => {
    const transition = vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const }));
    const criterion: EvidenceCriterion = {
      index: 1, text: 'Check output', state: 'not_linked', result: null, receipts: [], files: [],
    };
    const rerender = await mountWith(
      { diffLoader: vi.fn(async () => runDiff()), evidenceLoader: vi.fn(), onRequestRevision: transition },
      draftStorage(TWO_NOTES),
    );
    viewer()!.props.annotations.writeEdit({
      id: 'a', path: 'src/example.ts', side: 'old', start: 1, end: 1, quote: '-old', text: 'unsaved edit',
    });
    await click(en.signOff.revise);
    await click(en.signOff.reviseSubmit);
    expect(actionsHtml()).toContain('Unsaved line-note edits exist');

    await click(en.m3.rollback.cancel);
    await act(async () => {
      (matrix().props.onRequestChanges as (rows: EvidenceCriterion[]) => void)([criterion]);
    });
    expect(actionsHtml()).not.toContain('Unsaved line-note edits exist');

    await click(en.signOff.reviseSubmit);
    expect(actionsHtml()).toContain('Unsaved line-note edits exist');

    await rerender({ runId: 'run-other' });
    await act(async () => {
      (matrix().props.onRequestChanges as (rows: EvidenceCriterion[]) => void)([criterion]);
    });
    expect(actionsHtml()).not.toContain('Unsaved line-note edits exist');
  });

  test('revise box ignores Escape during IME composition and closes on plain Escape', async () => {
    await mountWith({ diffLoader: vi.fn(async () => runDiff()) }, draftStorage());
    await click(en.signOff.revise);
    const findReviseBox = () => elements(currentView()).find((item) => item.props.className === 'guided-sign-off__revise');
    expect(findReviseBox()).toBeDefined();

    const composingPrevent = vi.fn();
    await act(async () => {
      (findReviseBox()!.props.onKeyDown as (event: object) => void)({
        key: 'Escape', keyCode: 27, nativeEvent: { isComposing: true }, preventDefault: composingPrevent,
      });
    });
    expect(findReviseBox()).toBeDefined();
    expect(composingPrevent).not.toHaveBeenCalled();

    const key229Prevent = vi.fn();
    await act(async () => {
      (findReviseBox()!.props.onKeyDown as (event: object) => void)({
        key: 'Escape', keyCode: 229, nativeEvent: { isComposing: false }, preventDefault: key229Prevent,
      });
    });
    expect(findReviseBox()).toBeDefined();
    expect(key229Prevent).not.toHaveBeenCalled();

    const plainPrevent = vi.fn();
    await act(async () => {
      (findReviseBox()!.props.onKeyDown as (event: object) => void)({
        key: 'Escape', keyCode: 27, nativeEvent: { isComposing: false }, preventDefault: plainPrevent,
      });
    });
    expect(findReviseBox()).toBeUndefined();
    expect(plainPrevent).toHaveBeenCalledOnce();
  });

  test('discarding unsaved edits closes the open NoteEditor inside SignoffDiffViewer and clears selection', async () => {
    const transition = vi.fn(async () => ({ run_id: 'run-42', status: 'SUPERSEDED' as const }));
    const storage = draftStorage(TWO_NOTES);
    const { container } = await mountDom(createElement(GuidedSignOffPanel, defaultProps({
      diffLoader: vi.fn(async () => runDiff()),
      onRequestRevision: transition,
    })), {
      setup: ({ win }) => { Object.assign(win, { localStorage: storage }); },
    });
    await act(async () => {});

    const byAction = (name: string) => collectElements(container, (el) => el.attributes['data-action'] === name)[0];
    const toggle = byAction('toggle');
    assert(toggle, 'Expected file toggle button');
    await act(async () => { (propsOf(toggle).onClick as () => void)(); });

    const lineBtn = collectElements(container, (el) =>
      el.tagName === 'BUTTON' && el.attributes['data-line-side'] === 'new' && el.attributes['data-line-number'] === '1')[0];
    assert(lineBtn, 'Expected diff line button');
    await act(async () => { (propsOf(lineBtn).onClick as (event: object) => void)({ shiftKey: false }); });

    const editorField = () => collectElements(container, (el) =>
      el.tagName === 'TEXTAREA' && (el.attributes.class ?? '').includes('signoff-diff__editor-field'))[0];
    assert(editorField(), 'Expected NoteEditor textarea to be open');
    await act(async () => { (propsOf(editorField()!).onChange as (event: object) => void)({ currentTarget: { value: 'unsaved draft' } }); });

    const findBtn = (label: string) => collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
    await act(async () => { (propsOf(findBtn(en.signOff.revise)!).onClick as () => void)(); });
    await act(async () => { (propsOf(findBtn(en.signOff.reviseSubmit)!).onClick as () => void)(); });
    expect(transition).not.toHaveBeenCalled();

    const discardBtn = byAction('discard-unsaved-edits');
    assert(discardBtn, 'Expected discard-unsaved-edits button');
    await act(async () => { (propsOf(discardBtn).onClick as () => void)(); });

    expect(editorField()).toBeUndefined();
    expect(collectElements(container, (el) => el.attributes['data-selected'] === 'true')).toHaveLength(0);
    expect(byAction('discard-unsaved-edits')).toBeUndefined();
    await act(async () => { (propsOf(findBtn(en.signOff.reviseSubmit)!).onClick as () => void)(); });
    expect(transition).toHaveBeenCalledOnce();
  });
});

test('sign-off ApprovalActivity loads scope deferrals through passed BatonApiClient', async () => {
  const getBriefingRun = vi.fn(async () => ({
    run_id: 'run-42',
    scope_deferrals: [{
      deferral_id: 'def-1', milestone_id: 'M1', source_task_id: 'M1-T1',
      criterion_refs: ['AC01'], items: [{ missing_behavior: 'Deferred item' }],
      resolved_event_id: null, gate_receipt_event_id: null,
    }],
  }));
  const apiClient = { getBriefingRun, getRunHandoffs: vi.fn(async () => ({ run_id: 'run-42', receipts: [] })) };
  const { container } = await mountDom(createElement(GuidedSignOffPanel, defaultProps({
    client: apiClient as never,
    lineage: { ...lineage, approvalActivity: { scope_deferred: 1, open_scope_deferrals: 1 } },
  })));
  await act(async () => {});
  expect(getBriefingRun).toHaveBeenCalledWith('run-42');
  expect(container.textContent).toContain('Deferred item');
});
