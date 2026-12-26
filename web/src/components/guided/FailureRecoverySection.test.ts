import { act, Children, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type {
  PostRunHandoffRequest, PostRunHandoffResult, RetryModelOption, RetryRunRequest, RunHandoffInfo, RunHandoffResponse,
} from '../../api/diagnosis';
import { MESSAGES } from '../../i18n/messages';
import { LAUNCH_NOW_SEC } from '../../testSupport/launch';
import { mount, unmountAll, type MountOptions } from '../../testSupport/reactDom';
import { ModelPicker, type ModelPickerProps } from '../ui/ModelPicker';
import { FailedRunDecisionPanel } from './ContextDrawer';
import { FailureDiagnosisSummary, type FailureDiagnosisClient } from './FailureDiagnosisSummary';
import {
  FailureRecoverySection, summarizeRepairFailures, type FailureRecoverySectionProps, type RepairFailureSummary,
} from './FailureRecoverySection';
import { LEGACY_REPAIR_EVENTS, V1_REPAIR_EVENTS } from '../../engine/repairEvents.fixture';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
const css = readFileSync(new URL('./FailureDiagnosis.css', import.meta.url), 'utf8');
const RUN = 'run-abc123';
const EN = MESSAGES.en.guided.relay.failureRecovery;
const ZH = MESSAGES.zh.guided.relay.failureRecovery;

const MODELS: RetryModelOption[] = [
  { provider: 'dsh_opencode', model: 'first', label: 'First', family: 'DeepSeek', efforts: ['low', 'high'], default_effort: 'high' },
  { provider: 'codex_sub', model: 'second', label: 'Second', family: 'GPT', efforts: ['medium', 'max'], default_effort: 'medium' },
  { provider: 'gemini_sub', model: 'third', label: 'Third', family: 'Gemini', efforts: [], default_effort: '' },
];

function worktree(extra: Partial<RunHandoffInfo> = {}): RunHandoffInfo {
  return {
    milestone_id: 'M1', branch_name: 'baton/run-abc123/m1', worktree_path: 'D:/repo/worktree', worktree_exists: true,
    baseline_sha: 'base', head_sha: 'base', ahead_commits: 0, dirty: false, dirty_files: [], valid_base: true,
    can_return: false, failed_task_ids: ['M1-T1'], pending_task_ids: [], ...extra,
  };
}

function response(handoff: RunHandoffInfo | null = worktree(), extra: Partial<RunHandoffResponse> = {}): RunHandoffResponse {
  return { run_id: RUN, handoff, failed_models: ['dsh_opencode:first@low'], retry_models: MODELS, ...extra };
}

function fakeClient(data = response()) {
  return {
    getRunDiagnosis: vi.fn(async () => { throw new Error('Diagnosis is outside the recovery flow'); }),
    startRunDiagnosis: vi.fn(async () => ({ diagnosis_id: 'd1', status: 'running' as const })),
    sendDiagnosisChat: vi.fn(async () => ({ reply: '', turn: 1, responding_model: '', facts_at: 1 })),
    getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
    retryRun: vi.fn(async (runId: string, _body?: RetryRunRequest) => ({ run_id: runId, status: 'RUNNING', retried_tasks: ['M1-T1'] })),
    getRunHandoff: vi.fn(async (runId: string) => ({ ...data, run_id: runId })),
    postRunHandoff: vi.fn(async (runId: string, body: PostRunHandoffRequest): Promise<PostRunHandoffResult> =>
      body.action === 'prepare' ? { run_id: runId, handoff: worktree() } : {
        run_id: runId, status: 'RUNNING', retried_tasks: [], milestone_id: 'M1', handoff_sha: 'head', daemon_pid: 42,
      }),
  } satisfies FailureDiagnosisClient;
}

type Tree = ReactElement<Record<string, unknown>>;

function elements(node: ReactNode): Tree[] {
  return Children.toArray(node).flatMap((child) => isValidElement<Record<string, unknown>>(child)
    ? [child, ...elements(child.props.children as ReactNode)] : []);
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function mountRecovery(
  client = fakeClient(),
  initial: Partial<FailureRecoverySectionProps> = {},
  setup?: MountOptions['setup'],
) {
  const diagnosis = { client, refreshKey: 1, onRetried: vi.fn() };
  let props: FailureRecoverySectionProps = { runId: RUN, locale: 'en', blocked: false, diagnosis, ...initial };
  let view: ReactNode = null;
  function Probe() { view = FailureRecoverySection(props); return null; }
  const { render: rerender } = await mount(createElement(Probe, { key: props.runId }), { setup });
  const render = async (next: Partial<FailureRecoverySectionProps> = {}) => {
    props = { ...props, ...next };
    await rerender(createElement(Probe, { key: props.runId }));
  };

  const find = (attribute: string, value: string) => elements(view).find((node) => node.props[attribute] === value);
  const get = (attribute: string, value: string) => {
    const node = find(attribute, value);
    assert(node, `Missing ${attribute}="${value}"`);
    return node;
  };
  const call = async (node: Tree, handler: string, currentTarget?: object) => {
    const callback = node.props[handler];
    assert(typeof callback === 'function', `Missing ${handler} handler`);
    await act(async () => { callback({ currentTarget }); });
  };
  const picker = () => elements(view).find((node) => node.type === ModelPicker) as unknown as ReactElement<ModelPickerProps> | undefined;
  return {
    diagnosis, render, find, get, call,
    html: () => renderToStaticMarkup(view),
    action: (value: string) => get('data-action', value),
    click: (action: string) => call(get('data-action', action), 'onClick'),
    field: (value: string) => get('data-field', value),
    change: (field: string, value: string) => call(get('data-field', field), 'onChange', { value }),
    modelValue: () => picker()?.props.value,
    modelOptions: () => picker()?.props.options ?? [],
    modelSortContext: () => picker()?.props.sortContext,
    async changeModel(value: string) {
      const node = picker();
      assert(node, 'Missing retry model picker');
      await act(async () => { (node.props.onChange as (next: string) => void)(value); });
    },
    takeover: () => get('data-takeover', 'true'),
    textarea: (label: string) => {
      const node = elements(view).find((item) => item.type === 'label' && Children.toArray(item.props.children as ReactNode).includes(label));
      const input = elements(node?.props.children as ReactNode).find((item) => item.type === 'textarea');
      assert(input, `Missing textarea for ${label}`);
      return input;
    },
    buttons: (label: string) => elements(view).filter((item) => item.type === 'button' && item.props.children === label),
  };
}

describe('failed run recovery', () => {
  test('mounts directly after the diagnosis and is inert without the handoff reader', async () => {
    const panelProps = { runId: RUN, detail: null, locale: 'en' as const, busy: false, onRetry: vi.fn(), onLater: vi.fn() };
    const panel = elements(FailedRunDecisionPanel(panelProps));
    const index = panel.findIndex((node) => node.type === FailureDiagnosisSummary);
    expect(index).toBeGreaterThan(-1);
    expect(panel[index + 1].type).toBe(FailureRecoverySection);
    const html = renderToStaticMarkup(createElement(FailedRunDecisionPanel, panelProps));
    expect(html.match(/data-primary="true"/g)).toHaveLength(1);
    expect(html).not.toContain('failure-recovery');

    const client = fakeClient();
    const view = await mountRecovery(client, {
      diagnosis: { client: { ...client, getRunHandoff: undefined }, refreshKey: 1, onRetried: vi.fn() },
    });
    expect(view.html()).toBe('');
    expect(client.getRunHandoff).not.toHaveBeenCalled();
  });

  test('marks failed models and links the default, options and disabled state of the effort select', async () => {
    const view = await mountRecovery(fakeClient(response(null)));
    await view.click('open_retry_with_model');
    expect(view.html()).toContain('data-confirm-open="retry_with_model"');
    expect(view.modelOptions().find((option) => option.id === 'dsh_opencode:first')?.label)
      .toBe(`First${EN.failedSuffix}`);
    expect(view.modelOptions().find((option) => option.id === 'codex_sub:second')?.label).toBe('Second');
    expect(view.html()).not.toContain('data-primary');
    expect(view.modelValue()).toBe('codex_sub:second');
    expect(view.field('retry-effort-select').props.value).toBe('medium');

    await view.changeModel('dsh_opencode:first');
    const effort = view.field('retry-effort-select');
    expect(effort.props.value).toBe('high');
    expect(elements(effort.props.children as ReactNode).map((option) => option.props.value)).toEqual(['low', 'high']);
    await view.changeModel('gemini_sub:third');
    expect(view.field('retry-effort-select').props.disabled).toBe(true);
    expect(view.html()).toContain('<option value="" selected="">-</option>');
  });

  test('passes active quota cooldowns to the retry model picker', async () => {
    const view = await mountRecovery(fakeClient(response(null)), {
      quotas: [{
        provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 60, consecutive_429s: 1,
        reset_at: null, quota_kind: 'unknown', rate_limit_summary: '',
      }],
      nowSec: LAUNCH_NOW_SEC,
    });
    await view.click('open_retry_with_model');
    const context = view.modelSortContext();
    expect(context?.readyProviders).toEqual(['dsh_opencode', 'codex_sub', 'gemini_sub']);
    expect(Array.from(context?.cooldownProviders ?? [])).toEqual(['codex_sub']);
  });

  test('retains the retry key after a rejected submission and starts a new confirmation after cancel', async () => {
    const client = fakeClient(response(null, { failed_models: MODELS.map((model) => `${model.provider}:${model.model}`) }));
    client.retryRun.mockRejectedValueOnce(new ApiError(400, 'Model is unavailable', { code: 'PROVIDER_NOT_READY' }));
    client.retryRun.mockRejectedValueOnce(new ApiError(409, 'Run changed', { code: 'RUN_NOT_FAILED' }));
    const view = await mountRecovery(client, { locale: 'zh', blocked: true });
    expect(view.action('open_retry_with_model').props.disabled).toBe(true);
    await view.render({ blocked: false });
    await view.click('open_retry_with_model');
    expect(view.modelValue()).toBe('dsh_opencode:first');
    await view.change('retry-effort-select', 'low');
    await view.call(view.textarea(ZH.modelNoteLabel), 'onChange', { value: '  Review the boundary.  ' });
    await view.click('submit_retry_with_model');
    const first = client.retryRun.mock.calls[0][1];
    expect(first).toEqual({
      retry_model: 'dsh_opencode:first@low', note: 'Review the boundary.', note_source: 'human', idempotency_key: expect.any(String),
    });
    expect(view.get('role', 'alert').props.children).toBe(ZH.errors.PROVIDER_NOT_READY);
    await view.click('submit_retry_with_model');
    expect(client.retryRun).toHaveBeenNthCalledWith(2, RUN, first);
    expect(view.get('role', 'alert').props.children).toBe(ZH.errors.RUN_NOT_FAILED);
    expect(view.diagnosis.onRetried).not.toHaveBeenCalled();

    await view.call(view.buttons(ZH.cancel)[0], 'onClick');
    await view.click('open_retry_with_model');
    await view.changeModel('gemini_sub:third');
    await view.click('submit_retry_with_model');
    expect(client.retryRun).toHaveBeenNthCalledWith(3, RUN, { retry_model: 'gemini_sub:third', idempotency_key: expect.any(String) });
    expect(client.retryRun.mock.calls[2][1]?.idempotency_key).not.toBe(first?.idempotency_key);
    expect(view.diagnosis.onRetried).toHaveBeenCalledOnce();
    expect(view.find('data-confirm-open', 'retry_with_model')).toBeUndefined();
  });

  test.each([
    { state: 'clean', handoff: worktree(), open: false, status: EN.status.awaitingCommit },
    { state: 'dirty', handoff: worktree({ dirty: true, dirty_files: ['a', 'b'], ahead_commits: 1 }), open: true, status: EN.status.dirty(2) },
    { state: 'ahead', handoff: worktree({ ahead_commits: 1, can_return: true }), open: true, status: EN.status.ahead(1) },
    { state: 'invalid base', handoff: worktree({ valid_base: false, dirty: true, ahead_commits: 1 }), open: true, status: EN.status.invalidBase },
  ])('shows the $state status with the corresponding initial details state', async ({ handoff, open, status }) => {
    const view = await mountRecovery(fakeClient(response(handoff, { retry_models: [] })));
    expect(view.takeover().props.open).toBe(open);
    expect(view.field('handoff-status').props.children).toBe(status);
    expect(view.action('handoff_return').props.disabled).toBe(!handoff.can_return);
    expect(view.html()).toContain('<summary>Manual takeover</summary>');
    expect(view.html()).not.toContain('data-primary');
  });

  test('prepares a missing worktree and renders the returned status', async () => {
    const missing = worktree({ worktree_exists: false });
    const client = fakeClient(response(missing));
    let resolvePrepare!: (result: PostRunHandoffResult) => void;
    const prepared = new Promise<PostRunHandoffResult>((resolve) => { resolvePrepare = resolve; });
    client.postRunHandoff.mockReturnValueOnce(prepared);
    const view = await mountRecovery(client);
    expect(view.takeover().props.open).toBe(true);
    expect(view.field('handoff-branch').props.children).toBe(missing.branch_name);
    expect(view.find('data-action', 'handoff_return')).toBeUndefined();
    await view.click('handoff_prepare');
    expect(client.postRunHandoff).toHaveBeenCalledWith(RUN, { action: 'prepare' });
    expect(view.action('handoff_prepare').props).toMatchObject({ disabled: true, children: EN.preparing });
    await act(async () => { resolvePrepare({ run_id: RUN, handoff: worktree() }); });
    expect(view.field('handoff-path').props.children).toBe(worktree().worktree_path);
    expect(view.action('handoff_return').props.disabled).toBe(true);
  });

  test('a denied path copy replaces a previous success and ignores a late success', async () => {
    let finish!: () => void;
    const writeText = vi.fn().mockResolvedValueOnce(undefined)
      .mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve; }))
      .mockRejectedValueOnce(new Error('Denied'));
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const view = await mountRecovery();
    const path = view.buttons(EN.copy)[0];
    await view.call(path, 'onClick');
    expect(view.buttons(EN.copied)).toHaveLength(1);
    await view.call(path, 'onClick');
    await view.call(path, 'onClick');
    await act(async () => finish());
    expect(view.buttons(EN.copied)).toHaveLength(0);
    expect(view.html()).toContain(MESSAGES.en.guided.pasteRfc.draftActions.clipboardUnavailable);
    expect(view.buttons(EN.copy)).toHaveLength(2);
  });

  test('copies the path and branch independently and hands back with the review note', async () => {
    const client = fakeClient(response(worktree({ ahead_commits: 2, can_return: true })));
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const view = await mountRecovery(client, { blocked: true });
    expect(view.action('handoff_return').props.disabled).toBe(true);
    await view.render({ blocked: false });
    await view.call(view.buttons(EN.copy)[0], 'onClick');
    expect(view.buttons(EN.copied)).toHaveLength(1);
    await view.call(view.buttons(EN.copy)[0], 'onClick');
    expect(view.buttons(EN.copied)).toHaveLength(2);
    expect(writeText.mock.calls).toEqual([[worktree().worktree_path], [worktree().branch_name]]);

    await view.call(view.textarea(EN.reviewNoteLabel), 'onChange', { value: '  Please review this change.  ' });
    await view.click('handoff_return');
    expect(client.postRunHandoff).toHaveBeenCalledWith(RUN, {
      action: 'return', note: 'Please review this change.', idempotency_key: expect.any(String),
    });
    expect(view.diagnosis.onRetried).toHaveBeenCalledOnce();
  });

  test.each(['WORKTREE_DIRTY', 'NO_HANDOFF_COMMIT', 'INVALID_HANDOFF_BASE', 'RUN_NOT_FAILED', 'RUN_BUSY'] as const)(
    'localizes %s and refreshes the handoff after rejection', async (code) => {
      const client = fakeClient(response(worktree({ ahead_commits: 1, can_return: true })));
      const view = await mountRecovery(client, { locale: 'zh' });
      client.postRunHandoff.mockRejectedValueOnce(new ApiError(409, 'Handoff rejected', { code }));
      client.getRunHandoff.mockResolvedValueOnce(code === 'RUN_NOT_FAILED' ? response(null, { retry_models: [] }) : response());
      await view.click('handoff_return');
      expect(view.get('role', 'alert').props.children).toBe(ZH.errors[code]);
      expect(client.getRunHandoff).toHaveBeenCalledTimes(2);
      if (code === 'RUN_NOT_FAILED') expect(view.find('data-action', 'handoff_return')).toBeUndefined();
      else expect(view.action('handoff_return').props.disabled).toBe(true);
      expect(view.diagnosis.onRetried).not.toHaveBeenCalled();
    },
  );

  test('reads on refresh-key and run changes with a window stub lacking listener methods', async () => {
    const client = fakeClient();
    const view = await mountRecovery(client, {}, ({ win }) => Object.assign(win, { addEventListener: undefined, removeEventListener: undefined }));
    await view.render({ diagnosis: { ...view.diagnosis, refreshKey: 2 } });
    await view.render({ runId: 'another-run' });
    expect(client.getRunHandoff.mock.calls).toEqual([[RUN], [RUN], ['another-run']]);
  });

  test('failed reads are retryable without submitting or losing a model note', async () => {
    const client = fakeClient(response(null));
    const offline = new ApiError(503, 'temporarily offline');
    client.getRunHandoff.mockRejectedValueOnce(offline);
    const view = await mountRecovery(client);
    expect(view.find('role', 'alert')).toBeDefined();
    await view.click('recovery_refresh');
    await view.click('open_retry_with_model');
    await view.call(view.textarea(EN.modelNoteLabel), 'onChange', { value: 'Keep this.' });

    client.getRunHandoff.mockRejectedValueOnce(offline);
    await view.render({ diagnosis: { ...view.diagnosis, refreshKey: 2 } });
    expect(view.action('submit_retry_with_model').props.disabled).toBe(true);
    await view.click('recovery_refresh');
    expect(view.find('role', 'alert')).toBeUndefined();
    expect(view.action('submit_retry_with_model').props.disabled).toBe(false);
    expect(view.textarea(EN.modelNoteLabel).props.value).toBe('Keep this.');
    expect(client.retryRun).not.toHaveBeenCalled();
    expect(client.postRunHandoff).not.toHaveBeenCalled();
  });

  test('focus refresh is silent, respects manual toggles, and opens for new local work', async () => {
    const target = new EventTarget();
    const addEventListener = vi.fn(target.addEventListener.bind(target));
    const removeEventListener = vi.fn(target.removeEventListener.bind(target));
    const focus = async () => { await act(async () => { target.dispatchEvent(new Event('focus')); }); };
    const client = fakeClient();
    const view = await mountRecovery(client, {}, ({ win }) => Object.assign(win, { addEventListener, removeEventListener }));
    const toggle = (open: boolean) => view.call(view.takeover(), 'onToggle', { open });
    expect(addEventListener).toHaveBeenCalledWith('focus', expect.any(Function));

    await toggle(true);
    await focus();
    expect(view.takeover().props.open).toBe(true);
    await toggle(false);
    const dirty = response(worktree({ dirty: true, dirty_files: ['a'] }));
    client.getRunHandoff.mockResolvedValueOnce(dirty);
    await focus();
    expect(view.takeover().props.open).toBe(true);
    await toggle(false);
    client.getRunHandoff.mockResolvedValueOnce(dirty);
    await view.click('handoff_refresh');
    expect(view.takeover().props.open).toBe(false);
    client.getRunHandoff.mockResolvedValueOnce(response(worktree({ ahead_commits: 1, can_return: true })));
    await focus();
    expect(view.takeover().props.open).toBe(true);
    expect(view.action('handoff_return').props.disabled).toBe(false);
    client.getRunHandoff.mockRejectedValueOnce(new Error('Temporary read failure'));
    await focus();
    expect(view.field('handoff-status').props.children).toBe(EN.status.ahead(1));
    expect(view.find('role', 'alert')).toBeUndefined();
    await toggle(false);
    const missing = response(worktree({ worktree_exists: false, ahead_commits: 0, can_return: false }));
    client.getRunHandoff.mockResolvedValueOnce(missing);
    await focus();
    expect(view.takeover().props.open).toBe(true);
    await toggle(false);
    client.getRunHandoff.mockResolvedValueOnce(missing);
    await focus();
    expect(view.takeover().props.open).toBe(false);
    expect(client.getRunHandoff).toHaveBeenCalledTimes(8);

    unmountAll();
    expect(removeEventListener).toHaveBeenCalledWith('focus', addEventListener.mock.calls[0][1]);
  });

  test.each([
    [new ApiError(400, 'note exceeds 4000 characters'), 'INVALID_INPUT'],
    [new ApiError(409, 'workspace changed', { code: 'WORKSPACE_CHANGED' }), 'WORKSPACE_CHANGED'],
    [new ApiError(409, 'limit reached', { code: 'RUN_LIMIT_REACHED' }), 'RUN_LIMIT_REACHED'],
    [new ApiError(409, 'unknown conflict', { code: 'UNKNOWN' }), 'UNCONFIRMED'],
    [new ApiError(503, 'server error'), 'UNCONFIRMED'],
    [new TypeError('network unavailable'), 'UNCONFIRMED'],
  ] as const)('reports %s as %s for handoff and retry', async (failure, code) => {
    const client = fakeClient(response(worktree({ ahead_commits: 1, can_return: true })));
    const view = await mountRecovery(client, { locale: 'zh' });
    client.postRunHandoff.mockRejectedValueOnce(failure);
    await view.click('handoff_return');
    expect(view.get('role', 'alert').props.children).toBe(ZH.errors[code]);

    const retry = await mountRecovery(client, { locale: 'zh' });
    await retry.click('open_retry_with_model');
    client.retryRun.mockRejectedValueOnce(code === 'INVALID_INPUT' ? new ApiError(400, 'invalid retry_model') : failure);
    await retry.click('submit_retry_with_model');
    expect(retry.get('role', 'alert').props.children).toBe(ZH.errors[code]);
  });
});

describe('repair facts from events', () => {
  const stoppedBeforeDispatch = [
    { kind: 'run_created', payload: { repair_contract: 1 } },
    { kind: 'review_issues_updated', task_id: 'T1', payload: { persistent: ['B001'] } },
    ...['plan', 'result'].map(phase => ({
      kind: 'repair_routing', task_id: 'T1', milestone_id: 'M1',
      payload: {
        phase, status: phase === 'plan' ? 'stop' : 'stopped', reason: 'no_eligible_upgrade',
        round: 2, repairs_used: 1, repair_limit: 2, valid_rejects: 2,
      },
    })),
  ];

  test('a planned repair is not spent and an explicit retry resets the stop but keeps open issues', () => {
    const plan = summarizeRepairFailures(stoppedBeforeDispatch.slice(0, -1));
    expect(plan.nodes['task:T1']).toMatchObject({ repairsUsed: 1, repairLimit: 2, stopReason: null });
    const retry = summarizeRepairFailures([
      ...stoppedBeforeDispatch, { kind: 'failure_retried', payload: { task_ids: ['T1'] } },
    ]);
    expect(retry.nodes['task:T1']).toEqual({ unresolved: ['B001'], repairsUsed: null, repairLimit: null, stopReason: null });
  });

  test.each([
    ['en', 'Repair rounds used: 1/2', 'Stopped: no eligible upgrade target'],
    ['zh', '返修轮次：已用 1/2', '已停止：没有合资格的升档目标'],
  ] as const)('shows the actual budget and routing stop before hand-back (%s)', async (locale, rounds, reason) => {
    const repair = summarizeRepairFailures(stoppedBeforeDispatch);
    const client = fakeClient(response(worktree({ failed_task_ids: ['T1'] })));
    const view = await mountRecovery(client, { repair, locale });
    expect(view.html()).toContain(rounds);
    expect(view.html()).toContain(reason);
    expect(view.html()).toContain('B001');
  });

  test('routing results update actual usage and accept only filtered stop codes for milestones', () => {
    const result = (status: string) => ({
      kind: 'repair_routing', milestone_id: 'M1',
      payload: { phase: 'result', status, reason: 'untrusted text', round: 3, repairs_used: 2, repair_limit: 3 },
    });
    const summary = summarizeRepairFailures([result('ok')]);
    expect(summary.nodes['milestone:M1']).toMatchObject({ repairsUsed: 2, repairLimit: 3, stopReason: null });
    expect(summarizeRepairFailures([result('stopped')]).nodes['milestone:M1'].stopReason).toBe('unknown');
  });

  test('only a confirmed legacy dispatch can supply a missing usage count, once per round', () => {
    const route = (payload: Record<string, unknown>) => ({ kind: 'repair_routing', task_id: 'T1', payload });
    const sent = { phase: 'result', status: 'dispatched', actual_target: { role: 'bulk_worker' }, round: 1 };
    const usage = (...events: ReturnType<typeof route>[]) => summarizeRepairFailures(events).nodes['task:T1'].repairsUsed;
    expect(usage(route(sent), route(sent))).toBe(1);
    expect(usage(route({ ...sent, repairs_used: 0 }))).toBe(0);
    for (const change of [
      { phase: 'plan' }, { status: 'stopped' }, { status: 'cancelled' }, { actual_target: undefined },
      { actual_target: {} }, { actual_target: [] }, { repairs_used: null }, { round: -1 },
    ]) {
      expect(usage(route({ ...sent, ...change }))).toBeNull();
    }
  });

  test('reads open issues, rounds and the stop of each node from the golden run', () => {
    const summary = summarizeRepairFailures(V1_REPAIR_EVENTS as unknown as Record<string, unknown>[]);
    expect(summary.contract).toBe(1);
    expect(summary.nodes['task:T2']).toEqual({ unresolved: ['B001'], repairsUsed: 2, repairLimit: 2, stopReason: 'budget_exhausted' });
    expect(summary.nodes['task:T1']).toEqual({ unresolved: [], repairsUsed: 1, repairLimit: 2, stopReason: null });
  });

  test('a legacy run has no contract and no repair facts', () => {
    expect(summarizeRepairFailures(LEGACY_REPAIR_EVENTS as unknown as Record<string, unknown>[]))
      .toEqual({ contract: null, nodes: {} });
  });

  test('an explicit retry of one task resets its rounds and stop, keeps its issues and leaves the sibling alone', () => {
    const stop = (task: string) => ({
      kind: 'repair_stopped', task_id: task, milestone_id: 'M1',
      payload: { reason: 'budget_exhausted', repairs_used: 2, repair_limit: 2, unresolved: ['B001'] },
    });
    const summary = summarizeRepairFailures([
      { kind: 'run_created', payload_json: '{"repair_contract":1}' }, stop('A'), stop('B'),
      { kind: 'failure_retried', payload: { task_ids: ['A'] } },
    ]);
    expect(summary.nodes['task:A']).toEqual({ unresolved: ['B001'], repairsUsed: null, repairLimit: null, stopReason: null });
    expect(summary.nodes['task:B']).toEqual({ unresolved: ['B001'], repairsUsed: 2, repairLimit: 2, stopReason: 'budget_exhausted' });
  });

  test('a hand-back that reopens a milestone clears its stop as a retry does', () => {
    const summary = summarizeRepairFailures([
      { kind: 'run_created', payload: { repair_contract: 1 } },
      { kind: 'repair_stopped', milestone_id: 'M1', payload: { reason: 'budget_exhausted', unresolved: ['B004'] } },
      { kind: 'failure_retried', payload: { task_ids: [], milestone_ids: ['M1'], mode: 'handoff' } },
    ]);
    expect(summary.nodes['milestone:M1']).toEqual({ unresolved: ['B004'], repairsUsed: null, repairLimit: null, stopReason: null });
  });

  test('keeps only well-formed IDs and reason codes', () => {
    const summary = summarizeRepairFailures([
      { kind: 'review_issues_updated', task_id: 'A', payload: { new_finding: ['B001', '<img src=x>', 7, 'x'.repeat(40)] } },
      { kind: 'repair_stopped', task_id: 'A', payload: { reason: 'Run rm -rf / now' } },
      { kind: 'review_issues_updated', task_id: 'C', payload_json: '{not json' },
    ]);
    expect(summary.nodes['task:A']).toMatchObject({ unresolved: ['B001'], stopReason: 'unknown' });
    expect(summary.nodes['task:C']).toEqual({ unresolved: [], repairsUsed: null, repairLimit: null, stopReason: null });
  });
});

describe('targeted retry and hand-back on repair-contract runs', () => {
  const REPAIR: RepairFailureSummary = {
    contract: 1,
    nodes: {
      'task:A': { unresolved: ['B001', 'B002'], repairsUsed: 2, repairLimit: 2, stopReason: 'budget_exhausted' },
      'task:B': { unresolved: ['B003'], repairsUsed: 2, repairLimit: 2, stopReason: 'no_effective_increment' },
    },
  };
  const twoFailed = (extra: Partial<RunHandoffInfo> = {}) => response(worktree({ failed_task_ids: ['A', 'B'], ...extra }));
  const checkbox = (view: Awaited<ReturnType<typeof mountRecovery>>, task: string) => {
    const node = elements(view.find('data-field', 'failed-tasks')?.props.children as ReactNode)
      .find((item) => item.props['data-field'] === 'retry-task' && item.props.value === task);
    assert(node, `Missing checkbox for ${task}`);
    return node;
  };

  test('lists each failed task with open issues, rounds, stop reason and next steps before any action', async () => {
    const view = await mountRecovery(fakeClient(twoFailed()), { repair: REPAIR, locale: 'zh' });
    const html = view.html();
    expect(html).toContain('未结问题：B001、B002');
    expect(html).toContain('返修轮次：已用 2/2');
    expect(html).toContain('已停止：返修轮次已用完');
    expect(html).toContain('已停止：返修没有带来任何改动');
    expect(html).toContain('可以改选模型后重试、人工修复后交还，或停止并重新规划。');
    expect(html.match(/data-primary="true"/g)).toBeNull();
  });

  test('defaults to every failed task, retries only the ticked one and names the model and the kept tasks (AC20, AC30)', async () => {
    const client = fakeClient(twoFailed());
    const view = await mountRecovery(client, { repair: REPAIR });
    await view.click('open_retry_with_model');
    expect(checkbox(view, 'A').props.checked).toBe(true);
    expect(checkbox(view, 'B').props.checked).toBe(true);
    expect(view.action('submit_retry_with_model').props.children).toBe('Retry 2 selected tasks');
    expect(view.html()).toContain('A, B each start a new cycle, all on OpenAI Codex / Second @medium.');

    await view.call(checkbox(view, 'B'), 'onChange', { checked: false });
    expect(view.action('submit_retry_with_model').props.children).toBe('Retry only A');
    const scope = view.html();
    expect(scope).toContain('Only A starts a new cycle, on OpenAI Codex / Second @medium.');
    expect(scope).toContain('B stay failed with their model and counts.');
    client.retryRun.mockRejectedValueOnce(new ApiError(409, 'busy', { code: 'RUN_BUSY' }));
    await view.click('submit_retry_with_model');
    await view.click('submit_retry_with_model');
    const [first, again] = client.retryRun.mock.calls.map(([, body]) => body);
    expect(first).toEqual({ retry_model: 'codex_sub:second@medium', retry_task_ids: ['A'], idempotency_key: expect.any(String) });
    // The same request resubmitted keeps its key, so the server cannot start it twice.
    expect(again).toEqual(first);
  });

  test('a changed target or model is a new request with a new key', async () => {
    const client = fakeClient(twoFailed());
    client.retryRun.mockRejectedValue(new ApiError(409, 'busy', { code: 'RUN_BUSY' }));
    const view = await mountRecovery(client, { repair: REPAIR });
    await view.click('open_retry_with_model');
    await view.call(checkbox(view, 'B'), 'onChange', { checked: false });
    await view.click('submit_retry_with_model');
    await view.call(checkbox(view, 'A'), 'onChange', { checked: false });
    await view.call(checkbox(view, 'B'), 'onChange', { checked: true });
    await view.click('submit_retry_with_model');
    await view.changeModel('dsh_opencode:first');
    await view.click('submit_retry_with_model');
    const bodies = client.retryRun.mock.calls.map(([, body]) => body!);
    expect(bodies.map((body) => [body.retry_task_ids, body.retry_model])).toEqual([
      [['A'], 'codex_sub:second@medium'], [['B'], 'codex_sub:second@medium'], [['B'], 'dsh_opencode:first@high'],
    ]);
    expect(new Set(bodies.map((body) => body.idempotency_key)).size).toBe(3);
  });

  test('cannot submit an empty selection', async () => {
    const client = fakeClient(twoFailed());
    const view = await mountRecovery(client, { repair: REPAIR });
    await view.click('open_retry_with_model');
    await view.call(checkbox(view, 'A'), 'onChange', { checked: false });
    await view.call(checkbox(view, 'B'), 'onChange', { checked: false });
    expect(view.action('submit_retry_with_model').props.disabled).toBe(true);
    expect(view.html()).toContain('Select at least one task.');
    await view.call(view.action('submit_retry_with_model'), 'onClick');
    expect(client.retryRun).not.toHaveBeenCalled();
  });

  test.each([
    ['no repair facts', undefined],
    ['a legacy run', { contract: null, nodes: {} }],
  ] as const)('%s keeps the retry of every failure and the plain hand-back', async (_label, repair) => {
    const client = fakeClient(twoFailed({ ahead_commits: 1, can_return: true }));
    const view = await mountRecovery(client, { repair });
    expect(view.find('data-field', 'failed-tasks')).toBeUndefined();
    expect(view.find('data-field', 'handoff-rerun')).toBeUndefined();
    await view.click('open_retry_with_model');
    expect(view.action('submit_retry_with_model').props.children).toBe(EN.submitRetry);
    await view.click('submit_retry_with_model');
    expect(client.retryRun.mock.calls[0][1]).not.toHaveProperty('retry_task_ids');
    await view.click('handoff_return');
    expect(client.postRunHandoff.mock.calls[0][1]).not.toHaveProperty('rerun_failed_tasks');
  });

  test.each([
    ['auto', undefined, 'Tasks the commit touches are verified on it; a task without tests is reimplemented.'],
    ['verify', false, 'Verification still runs.'],
    ['rerun', true, 'Reimplemented from your commit, then verified: A, B'],
  ] as const)('the %s hand-back choice says what happens to each task and sends rerun_failed_tasks=%s (AC31)', async (option, flag, hint) => {
    const client = fakeClient(twoFailed({ ahead_commits: 1, can_return: true }));
    const view = await mountRecovery(client, { repair: REPAIR });
    expect(view.html()).toContain('Failed now: A, B');
    await view.call(view.field(`handoff-rerun-${option}`), 'onChange');
    expect(view.field('handoff-rerun-hint').props.children).toContain(hint);
    await view.click('handoff_return');
    const body = client.postRunHandoff.mock.calls[0][1];
    if (flag === undefined) expect(body).not.toHaveProperty('rerun_failed_tasks');
    else expect(body.rerun_failed_tasks).toBe(flag);
    expect(view.diagnosis.onRetried).toHaveBeenCalledOnce();
  });

  test('waits while the repair state is still being read and forwards it from the failed-run drawer', async () => {
    const client = fakeClient(twoFailed());
    const view = await mountRecovery(client, { repair: null });
    expect(view.html()).toBe('');
    const diagnosis = { client, refreshKey: 1, onRetried: vi.fn() };
    const panel = elements(FailedRunDecisionPanel({
      runId: RUN, detail: null, locale: 'en', busy: false, onRetry: vi.fn(), onLater: vi.fn(), diagnosis, repair: REPAIR,
    }));
    expect(panel.find((node) => node.type === FailureRecoverySection)?.props.repair).toBe(REPAIR);
  });

  test('a summary from real v1 events turns on the task list, per-task retry and the hand-back choice', async () => {
    const repair = summarizeRepairFailures(V1_REPAIR_EVENTS as unknown as Record<string, unknown>[]);
    const client = fakeClient(response(worktree({ failed_task_ids: ['T1', 'T2'], ahead_commits: 1, can_return: true })));
    const view = await mountRecovery(client, { repair });
    expect(view.html()).toContain('data-field="failed-tasks"');
    view.field('handoff-rerun-verify');
    view.field('handoff-rerun-rerun');
    await view.click('open_retry_with_model');
    await view.call(checkbox(view, 'T1'), 'onChange', { checked: false });
    await view.click('submit_retry_with_model');
    expect(client.retryRun.mock.calls[0][1]).toMatchObject({ retry_task_ids: ['T2'] });
  });

  test('a different hand-back choice after a rejection is a new request', async () => {
    const client = fakeClient(twoFailed({ ahead_commits: 1, can_return: true }));
    client.postRunHandoff.mockRejectedValue(new ApiError(409, 'busy', { code: 'RUN_BUSY' }));
    const view = await mountRecovery(client, { repair: REPAIR });
    await view.call(view.field('handoff-rerun-verify'), 'onChange');
    await view.click('handoff_return');
    await view.click('handoff_return');
    await view.call(view.field('handoff-rerun-rerun'), 'onChange');
    await view.click('handoff_return');
    await view.call(view.field('handoff-rerun-verify'), 'onChange');
    await view.render({ diagnosis: { ...view.diagnosis, refreshKey: 2 } });
    await view.click('handoff_return');
    await view.call(view.textarea(EN.reviewNoteLabel), 'onChange', { value: 'Review A' });
    await view.click('handoff_return');
    await view.render({ runId: 'another-run' });
    await view.call(view.field('handoff-rerun-verify'), 'onChange');
    await view.click('handoff_return');
    const keys = client.postRunHandoff.mock.calls.map(([, body]) => body.idempotency_key);
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[0]);
    expect(keys[3]).toBe(keys[0]);
    expect(keys[4]).not.toBe(keys[0]);
    expect(keys[5]).not.toBe(keys[0]);
    expect(client.postRunHandoff.mock.calls[5][1].note).toBeUndefined();
  });
});

test('recovery styles use tokens and the 4px spacing grid', () => {
  expect(css).not.toMatch(/--status-passed|green|emerald|lime|success|animation|@keyframes|gradient|\p{Extended_Pictographic}/iu);
  const rules = [...css.matchAll(/^\.failure-recovery[^{]*\{([^}]*)\}/gm)];
  expect(rules.length).toBeGreaterThan(0);
  for (const [rule, declarations] of rules) {
    expect(rule).not.toMatch(/--fs-badge|#[\da-f]{3,8}\b|font-size\s*:\s*\d*\.?\d+px/i);
    for (const [, value] of declarations.matchAll(/^\s*(?:(?:[\w-]+-)?gap|(?:[\w-]+-)?margin[\w-]*|padding[\w-]*|inset[\w-]*|(?:min-|max-)?height):\s*([^;]+);/gm)) {
      for (const length of value.trim().split(/\s+/)) {
        if (length === '0') continue;
        const unit = /^(-?\d*\.?\d+)(px|rem)$/.exec(length);
        assert(unit, `Invalid spacing value ${length}`);
        const gridSteps = Number(unit[1]) / (unit[2] === 'px' ? 4 : 0.25);
        expect(Number.isInteger(gridSteps), length).toBe(true);
      }
    }
  }
});
