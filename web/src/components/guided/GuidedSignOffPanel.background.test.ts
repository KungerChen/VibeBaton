/* Background final approval on the sign-off page: progress, refresh recovery and failure mapping. */
import { act, Children, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import {
  ApiError, type FinalizeAccepted, type FinalizeResult, type GateCommandResult, type RunApproval,
  type RunApprovalResponse, type RunEvidenceResponse,
} from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import { Button } from '../ui/button';
import {
  GuidedSignOffPanel, useGuidedSignOffView, type GuidedSignOffPanelProps, type SignOffLineage, type SignOffSummary,
} from './GuidedSignOffPanel';

const A = 'a'.repeat(40);
const B = 'b'.repeat(40);
const C = 'c'.repeat(40);
const M = 'd'.repeat(40);
const en = MESSAGES.en.guided;
const approveMain = en.signOff.approveInto('main');
const summary: SignOffSummary = {
  testsPassed: 1, testsTotal: 1, changedFiles: ['src/example.ts'], reportUrl: '/api/runs/run-42/report',
};
const lineage: SignOffLineage = {
  status: 'READY_FOR_FINAL_GATE',
  lineage: { parent_run_id: null, base_ref: 'main', start_sha: B, result_sha: C },
  rootStartSha: B, currentBaseSha: A, mergedSha: null, preMergeSha: null,
};
const passedGate: GateCommandResult = {
  command: 'npm test', passed: true, exit_code: 0, output_tail: 'all good', duration_sec: 1,
};

function accepted(runId = 'run-42', approvalId = 'a1'): FinalizeAccepted {
  return { ok: true, run_id: runId, action: 'approve', status: 'READY_FOR_FINAL_GATE',
    approval: { approval_id: approvalId, state: 'running', phase: 'integrating', started_at: 1, result_sha: C } };
}

function succeededResult(): FinalizeResult {
  return { ok: true, run_id: 'run-42', action: 'approve', status: 'COMPLETED', backup_tag: 'tag', base_branch: 'main',
    base_head: M, merged_commit: M, changed_files: ['src/example.ts'], reintegrated: true, gates: [passedGate] };
}

function response(approval: RunApproval | null, runId = 'run-42'): RunApprovalResponse {
  return { run_id: runId, approval };
}

const stashed = { stash_sha: '1'.repeat(40), files: ['notes.md'], message: 'local work' };
const dirty = en.m3.signOff.dirtyWorktree;

const running = (approvalId = 'a1', extra: Partial<Extract<RunApproval, { state: 'running' }>> = {}): RunApproval => ({
  approval_id: approvalId, state: 'running', started_at: 1, result_sha: C, phase: 'integrating', ...extra,
});

function elements(node: ReactNode): ReactElement<Record<string, unknown>>[] {
  return Children.toArray(node).flatMap((child) => isValidElement<Record<string, unknown>>(child)
    ? [child, ...elements(child.props.children as ReactNode)] : []);
}

let view: ReactNode;
let props: GuidedSignOffPanelProps;

function defaultProps(overrides: Partial<GuidedSignOffPanelProps>): GuidedSignOffPanelProps {
  return {
    runId: 'run-42', runStatus: 'READY_FOR_FINAL_GATE', summary, locale: 'en', lineage,
    onFinalized: vi.fn(), finalizer: vi.fn(async () => accepted()),
    lineageLoader: vi.fn(async () => lineage), approvalPollMs: 5,
    ...overrides,
  };
}

async function mountPanel(overrides: Partial<GuidedSignOffPanelProps> = {}) {
  props = defaultProps(overrides);
  function Probe() { view = useGuidedSignOffView(props); return null; }
  const { render } = await mount(createElement(Probe));
  return async (next: Partial<GuidedSignOffPanelProps>) => {
    props = { ...props, ...next };
    await render(createElement(Probe));
  };
}

function button(label: string) {
  const node = elements(view).find((item) => item.type === Button && item.props.children === label);
  assert(node, `Expected button: ${label}`);
  return node;
}

async function click(label: string) {
  const node = button(label);
  expect(node.props.disabled).not.toBe(true);
  await act(async () => { (node.props.onClick as () => void)(); });
}

/** Let pending reads settle and a few short poll intervals pass. */
async function settle(ms = 30) {
  await act(async () => { await new Promise((done) => setTimeout(done, ms)); });
}

function html() { return renderToStaticMarkup(view); }
const inProgress = () => html().includes('guided-sign-off__progress');

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('background approval on the sign-off page', () => {
  const receipt = { ...passedGate, scope: 'final' as const, event_id: 1, target_id: 'run-42', output_tail: '', created_at: 1 };
  const old: RunEvidenceResponse = { run_id: 'run-42', rfc_available: true, run_level_receipts: [receipt],
    criteria: [{ index: 1, text: 'Inspect manually', state: 'not_linked', result: null, receipts: [], files: [] }],
    summary: { criteria: 1, passed: 0, failed: 0, files_only: 0, not_linked: 1, receipts: 1 } };

  test.each(['sync', 'background'])('a %s completion reads receipts before the run detail catches up, once', async mode => {
    let finishRead!: (answer: RunEvidenceResponse) => void;
    const evidenceLoader = vi.fn(async (run_id: string) => ({ ...old, run_id })).mockResolvedValueOnce(old)
      .mockImplementationOnce(() => new Promise(resolve => { finishRead = resolve; }));
    const result = succeededResult();
    const approvalLoader = vi.fn().mockResolvedValueOnce(response(null))
      .mockResolvedValue(response({ approval_id: 'a1', state: 'succeeded', result }));
    const props = defaultProps({ evidenceLoader, finalizer: vi.fn(async () => mode === 'background' ? accepted() : result),
      approvalLoader: mode === 'background' ? approvalLoader : undefined });
    const { container, render } = await mount(createElement(GuidedSignOffPanel, props));
    const approve = collectElements(container, el => el.tagName === 'BUTTON' && el.textContent === approveMain)[0];
    await act(async () => { (propsOf(approve).onClick as () => void)(); });
    expect(props.onFinalized).toHaveBeenCalledExactlyOnceWith(result);
    expect(evidenceLoader.mock.calls).toEqual([['run-42'], ['run-42']]);
    expect(container.textContent).toContain(en.evidence.loading);
    expect(container.textContent).not.toContain(old.criteria[0].text);
    await render(createElement(GuidedSignOffPanel, { ...props, runStatus: 'COMPLETED' }));
    await act(async () => { finishRead(old); });
    expect(container.textContent).toContain(old.criteria[0].text);
    expect(evidenceLoader).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain(en.m3.signOff.reintegrated);
    await render(createElement(GuidedSignOffPanel, { ...props, runId: 'other' }));
    expect(evidenceLoader).toHaveBeenLastCalledWith('other');
    expect(container.textContent).toContain(approveMain);
    // The original run was rolled back and resumed elsewhere while we viewed another run.
    approvalLoader.mockResolvedValue(response(null));
    await render(createElement(GuidedSignOffPanel, props));
    expect(container.textContent).toContain(approveMain);
    expect(container.textContent).not.toContain(en.m3.signOff.reintegrated);
    expect(evidenceLoader.mock.calls).toEqual([['run-42'], ['run-42'], ['other'], ['run-42']]);
  });

  test.each(['status', 'return'])('keeps the verdict and matrix pending together on %s change', async mode => {
    const evidenceLoader = vi.fn().mockResolvedValueOnce(old).mockReturnValue(new Promise(() => {}));
    const props = defaultProps({ evidenceLoader });
    const { container, render } = await mount(createElement(GuidedSignOffPanel, props));
    expect(container.textContent).toContain(old.criteria[0].text);
    if (mode === 'return') await render(createElement(GuidedSignOffPanel, { ...props, runId: 'other' }));
    await render(createElement(GuidedSignOffPanel, mode === 'return' ? props : { ...props, runStatus: 'COMPLETED' }));
    expect(evidenceLoader).toHaveBeenLastCalledWith('run-42');
    expect(container.textContent).toContain(en.evidence.loading);
    expect(container.textContent).not.toContain(old.criteria[0].text);
  });

  test.each(['sync', 'background', 'offline', 'empty', 'previous'])('checks new gate receipts without losing ticked criteria (%s)', async mode => {
    const failed = { ...receipt, event_id: 2, passed: false, exit_code: 1 };
    const evidenceLoader = vi.fn().mockResolvedValueOnce(old);
    if (mode === 'offline') evidenceLoader.mockRejectedValueOnce(new Error('offline'));
    evidenceLoader.mockResolvedValue({ ...old, run_level_receipts: [receipt, failed] });
    const details = { gates: mode === 'empty' ? [] : [failed] };
    const failure = response({ approval_id: 'a1', state: 'failed', code: 'GATE_FAILED', error: 'Failed', details });
    const approvalLoader = vi.fn().mockResolvedValue(failure);
    if (mode === 'background') approvalLoader.mockResolvedValueOnce(response(null));
    const finalizer = vi.fn().mockResolvedValue(accepted());
    if (mode !== 'background') finalizer.mockRejectedValue(new ApiError(409, 'Failed', { code: 'GATE_FAILED', ...details }));
    const { container } = await mount(createElement(GuidedSignOffPanel, defaultProps({
      priorRfc: '# Original', onRequestRevision: vi.fn(), evidenceLoader, finalizer,
      approvalLoader: mode === 'background' || mode === 'previous' ? approvalLoader : undefined,
    })));
    const tick = () => collectElements(container, el => el.getAttribute('aria-label') === en.evidence.tickRow(1))[0];
    const receipts = () => collectElements(container, el => el.getAttribute('data-field') === 'receipt').map(el => el.getAttribute('data-passed'));
    const press = (label: string) => act(async () => {
      const target = collectElements(container, el => el.tagName === 'BUTTON' && el.textContent === label)[0];
      (propsOf(target).onClick as () => void)();
    });
    await act(async () => { (propsOf(tick()).onChange as (e: unknown) => void)({ currentTarget: { checked: true } }); });
    if (mode !== 'previous') await press(approveMain);
    if (mode === 'offline') {
      expect(receipts()).toEqual([]);
      expect(container.textContent).toContain(en.evidence.failed);
      await press(en.evidence.retry);
    }
    const changed = mode !== 'empty' && mode !== 'previous';
    expect(evidenceLoader).toHaveBeenCalledTimes(mode === 'offline' ? 3 : changed ? 2 : 1);
    expect(receipts()).toEqual(changed ? ['true', 'false'] : ['true']);
    expect(propsOf(tick()).checked).toBe(true);
    expect(finalizer).toHaveBeenCalledTimes(mode === 'previous' ? 0 : 1);
  });

  test('approves in the background, shows progress, then the integrated result from a poll', async () => {
    let rerenderStatus = async () => {};
    const approvalLoader = vi.fn<(runId: string) => Promise<RunApprovalResponse>>()
      .mockResolvedValueOnce(response(null))
      .mockResolvedValueOnce(response(running('a1', {
        phase: 'gating',
        gate: { index: 1, total: 2, command: 'npm test', log_key: 'final-a1-1', timeout_sec: 60, started_at: 1, event_id: 9 },
      })))
      .mockResolvedValue(response({ approval_id: 'a1', state: 'succeeded', result: succeededResult() }));
    const finalizer = vi.fn(async () => accepted());
    const onBusyChange = vi.fn();
    const gateLogLoader = vi.fn(async () => ({
      run_id: 'run-42', log_key: 'final-a1-1', text: 'running', size: 7, truncated: false, finished: false, exit_code: null,
    }));
    const rerender = await mountPanel({ approvalLoader, finalizer, onBusyChange, gateLogLoader, approvalPollMs: 60_000 });
    rerenderStatus = () => rerender({ runStatus: 'COMPLETED' });

    await click(approveMain);
    expect(finalizer).toHaveBeenCalledWith('run-42', { action: 'approve', background: true });
    // Busy covers only the request; the first poll reports the running gate.
    expect(onBusyChange.mock.calls).toEqual([[true], [false]]);
    expect(inProgress()).toBe(true);
    expect(html()).toContain('Running check 1 of 2');
    expect(html()).toContain('npm test');
    expect(props.onFinalized).not.toHaveBeenCalled();
    await rerenderStatus();
    await settle();
    expect(props.onFinalized).toHaveBeenCalledWith(expect.objectContaining({ merged_commit: M }));
    expect(inProgress()).toBe(false);
    expect(html()).toContain(en.m3.signOff.reintegrated);
    expect(html()).toContain('npm test');
    expect(onBusyChange.mock.calls).toEqual([[true], [false]]);
  });

  test('keeps the actions disabled while the approval runs and shows the integrating line', async () => {
    const approvalLoader = vi.fn(async () => response(running()));
    await mountPanel({ approvalLoader });
    expect(inProgress()).toBe(true);
    expect(html()).toContain(en.m3.signOff.background.integrating);
    expect(html()).toContain(en.m3.signOff.background.keepWorktree);
    expect(button(en.signOff.working).props.disabled).toBe(true);
  });

  test('a failed gate from a poll renders the gate failure with its checks', async () => {
    const failedGate: GateCommandResult = { command: 'npm test', passed: false, exit_code: 1, output_tail: 'boom', duration_sec: 1 };
    const approvalLoader = vi.fn<(runId: string) => Promise<RunApprovalResponse>>()
      .mockResolvedValueOnce(response(null))
      .mockResolvedValue(response({ approval_id: 'a1', state: 'failed', code: 'GATE_FAILED', error: 'Gate failed',
        details: { gates: [failedGate] } }));
    await mountPanel({ approvalLoader });
    await click(approveMain);
    await settle();
    expect(inProgress()).toBe(false);
    expect(html()).toContain('data-outcome="gate_failed"');
    expect(html()).toContain('boom');
    expect(button(approveMain).props.disabled).toBe(false);
  });

  test('a refreshed approval exposes the remaining stash without replaying completion or restoration', async () => {
    const stashRestorer = vi.fn(async (sha: string) => ({ ok: true as const, restored: true as const, stash_sha: sha }));
    const approvalLoader = async () => response({
      approval_id: 'a1', state: 'succeeded', result: { ...succeededResult(), stashed },
    });
    await mountPanel({ approvalLoader, stashRestorer, runStatus: 'COMPLETED', lineage: { ...lineage, status: 'COMPLETED', mergedSha: M } });
    expect(html()).toContain(en.m3.signOff.merged);
    expect(html()).toContain(stashed.stash_sha);
    expect(props.onFinalized).not.toHaveBeenCalled();
    expect(stashRestorer).not.toHaveBeenCalled();
    await click(dirty.restoreStash);
    expect(stashRestorer).toHaveBeenCalledExactlyOnceWith(stashed.stash_sha);
    expect(html()).toContain(dirty.stashRestored);
    expect(html()).not.toContain(dirty.restoreStash);
  });

  test('a failed automatic restoration shows the stash and guidance independently of the gate failure', async () => {
    const details = {
      gates: [{ ...passedGate, passed: false, exit_code: 1 }], stashed,
      stash_restore_error: 'The checkout changed.', stash_restore_guidance: 'Inspect the original branch.',
    };
    const failed = response({ approval_id: 'a1', state: 'failed', code: 'GATE_FAILED', error: 'Gate failed', details });
    const stashRestorer = vi.fn();
    await mountPanel({ approvalLoader: async () => failed, stashRestorer });
    expect(html()).toContain('data-outcome="gate_failed"');
    expect(html()).toContain(details.stash_restore_error);
    expect(html()).toContain(details.stash_restore_guidance);
    expect(html()).toContain(stashed.stash_sha);
    expect(html()).not.toContain(dirty.restoreStash);
    expect(stashRestorer).not.toHaveBeenCalled();
  });

  test('a failed approval with successful automatic recovery never offers the old stash', async () => {
    const approvalLoader = async () => response({
      approval_id: 'a1', state: 'failed', code: 'GATE_FAILED', error: 'Gate failed', details: { gates: [], stashed },
    });
    await mountPanel({ approvalLoader });
    expect(html()).toContain('data-outcome="gate_failed"');
    expect(html()).not.toContain('stash-banner');
  });

  test('a blocked stash offers guidance only, including when the checkout changed after the page opened', async () => {
    const guidance = 'Review the checkout before restoring.';
    const approvalLoader = vi.fn().mockResolvedValueOnce(response(running())).mockResolvedValue(response({
      approval_id: 'a1', state: 'succeeded', result: { ...succeededResult(), stashed },
    }));
    const stashRestorer = vi.fn(async () => {
      throw new ApiError(409, 'Checkout moved', { code: 'STASH_CHECKOUT_CHANGED', guidance });
    });
    const rerender = await mountPanel({ approvalLoader, stashRestorer });
    await click(dirty.restoreStash);
    expect(html()).toContain(guidance);
    expect(html()).not.toContain(dirty.restoreStash);
    const blocked = { ...stashed, restore_allowed: false, restore_guidance: guidance };
    await rerender({ runId: 'run-other', approvalLoader: async () => response(null, 'run-other') });
    await rerender({ runId: 'run-42', runStatus: 'COMPLETED', approvalLoader: async () => response({
      approval_id: 'a1', state: 'succeeded', result: { ...succeededResult(), stashed: blocked },
    }) });
    expect(html()).toContain(guidance);
    expect(html()).toContain(stashed.stash_sha);
    expect(html()).not.toContain(dirty.restoreStash);
    expect(stashRestorer).toHaveBeenCalledOnce();
  });

  test('an interrupted approval read on open is explained and leaves approve available', async () => {
    const approvalLoader = vi.fn(async () => response({ approval_id: 'a1', state: 'interrupted', stashed: null }));
    await mountPanel({ approvalLoader });
    await settle();
    expect(html()).toContain('data-approval-state="interrupted"');
    expect(html()).toContain(en.m3.signOff.background.interrupted);
    expect(button(approveMain).props.disabled).toBe(false);
  });

  test('a failed first read is silent and changes nothing', async () => {
    const approvalLoader = vi.fn(async () => { throw new Error('offline'); });
    await mountPanel({ approvalLoader });
    await settle();
    expect(approvalLoader).toHaveBeenCalledTimes(1);
    expect(inProgress()).toBe(false);
    expect(html()).not.toContain('role="alert"');
    expect(button(approveMain).props.disabled).toBe(false);
  });

  test('without a loader the request and the reads stay as before', async () => {
    const finalizer = vi.fn(async () => succeededResult());
    await mountPanel({ finalizer, approvalLoader: undefined });
    await click(approveMain);
    expect(finalizer).toHaveBeenCalledWith('run-42', { action: 'approve' });
    expect(html()).toContain(en.m3.signOff.reintegrated);
  });

  test('a 200 answer to a background request is the synchronous success', async () => {
    const approvalLoader = vi.fn(async () => response(null));
    const finalizer = vi.fn(async () => succeededResult());
    await mountPanel({ approvalLoader, finalizer });
    await click(approveMain);
    expect(props.onFinalized).toHaveBeenCalledTimes(1);
    expect(inProgress()).toBe(false);
    expect(html()).toContain(en.m3.signOff.reintegrated);
  });

  test('switching runs or unmounting stops the polling', async () => {
    const approvalLoader = vi.fn(async (runId: string) => response(runId === 'run-42' ? running() : null, runId));
    const rerender = await mountPanel({ approvalLoader });
    await settle();
    expect(approvalLoader.mock.calls.filter(([id]) => id === 'run-42').length).toBeGreaterThan(1);
    await rerender({ runId: 'run-other' });
    const before = approvalLoader.mock.calls.filter(([id]) => id === 'run-42').length;
    await settle();
    expect(approvalLoader.mock.calls.filter(([id]) => id === 'run-42').length).toBe(before);
    unmountAll();
    const total = approvalLoader.mock.calls.length;
    await settle();
    expect(approvalLoader.mock.calls.length).toBe(total);
  });

  test('a newer approval id is followed and an older one is ignored', async () => {
    const approvalLoader = vi.fn<(runId: string) => Promise<RunApprovalResponse>>()
      .mockResolvedValueOnce(response(running('a2')))
      .mockResolvedValueOnce(response(running('a1', { phase: 'gating',
        gate: { index: 1, total: 1, command: 'old', log_key: 'final-a1-1', timeout_sec: 60, started_at: 1, event_id: 1 } })))
      .mockResolvedValueOnce(response(running('a3', { phase: 'gating',
        gate: { index: 1, total: 1, command: 'newest', log_key: 'final-a3-1', timeout_sec: 60, started_at: 1, event_id: 2 } })))
      .mockImplementation(() => new Promise(() => {}));
    await mountPanel({ approvalLoader });
    await settle();
    expect(html()).toContain('newest');
    expect(html()).not.toContain('>old<');
  });

  test('a status pushed during the approval reads again at once and success ends the progress view', async () => {
    let answer: RunApprovalResponse = response(running());
    const approvalLoader = vi.fn(async () => answer);
    const rerender = await mountPanel({ approvalLoader, approvalPollMs: 60_000 });
    await settle();
    expect(inProgress()).toBe(true);
    const calls = approvalLoader.mock.calls.length;
    answer = response({ approval_id: 'a1', state: 'succeeded', result: succeededResult() });
    await rerender({ runStatus: 'COMPLETED' });
    await settle();
    expect(approvalLoader.mock.calls.length).toBe(calls + 1);
    expect(inProgress()).toBe(false);
  });

  test('a synchronous GATE_EXECUTION_FAILED with gates shows the checks and why one could not run', async () => {
    const gates: GateCommandResult[] = [{ command: 'npm test', passed: false, exit_code: 127, duration_sec: 0,
      environment_error: 'npm was not found' }];
    const finalizer = vi.fn(async () => {
      throw new ApiError(409, 'Gate could not run', { code: 'GATE_EXECUTION_FAILED', gates });
    });
    await mountPanel({ finalizer });
    await click(approveMain);
    expect(html()).toContain('data-outcome="gate_failed"');
    expect(html()).toContain(en.m3.errors.GATE_EXECUTION_FAILED);
    expect(html()).toContain(en.m3.signOff.background.couldNotRun('npm was not found'));
  });
});
