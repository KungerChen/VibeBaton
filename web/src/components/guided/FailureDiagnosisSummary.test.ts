import { act, Children, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type {
  DiagnosisFacts, DiagnosisRecommendedAction, RetryRunRequest, RunDiagnosisEntry, RunDiagnosisResponse,
} from '../../api/diagnosis';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { mount, unmountAll } from '../../testSupport/reactDom';
import { FailedRunDecisionPanel } from './ContextDrawer';
import { FailureDiagnosisSummary, type FailureDiagnosisBinding, type FailureDiagnosisSummaryProps } from './FailureDiagnosisSummary';

// Vitest stubs `.css?raw` as an empty string, so the sheet is read from disk.
const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
const diagnosisCss = readFileSync(new URL('./FailureDiagnosis.css', import.meta.url), 'utf8');

type Tree = ReactElement<Record<string, unknown>>;

function elements(node: ReactNode): Tree[] {
  return Children.toArray(node).flatMap((child) => isValidElement<Record<string, unknown>>(child)
    ? [child, ...elements(child.props.children as ReactNode)] : []);
}

/** The dialog is lazy, so its element is known by the props only it takes. */
const isDiagnosisDialog = (node: Tree) => 'onRediagnose' in node.props && 'returnFocusTo' in node.props;

function facts(exitCodes: number[] = [1, 1, 1], hasSession = false): DiagnosisFacts {
  return {
    run: { status: 'FAILED', mode: 'overnight', summary: 'Milestone M1 failed.', created_at: 1, finished_at: 2, has_guided_session: hasSession },
    milestones: [{ milestone_id: 'M1', status: 'FAILED' }],
    tasks: [{ task_id: 'M1-T02', status: 'FAILED' }],
    failed_tasks: [{
      task_id: 'M1-T02', allowed_paths: ['src/vibebaton/web_server.py'], verify_cmd: 'python -m unittest tests.test_web_server',
      attempts: 3,
      executions: [1043.5, 729.6, 476.6].map((duration_sec) => ({ model: 'codex_sub:gpt-6.2-sol@max', duration_sec, cost_usd: null })),
      gate_receipts: exitCodes.map((exit_code) => ({ exit_code, duration_sec: 30, output_tail: 'FAILED (failures=2)' })),
      last_error: 'Gate failed.', out_of_scope_tests: ['tests/test_web_server.py'],
    }],
    gate_timeout_sec: 1800,
    failure_epoch: 0,
  };
}

const SCOPE: DiagnosisRecommendedAction = {
  kind: 'retry_with_scope', task_id: 'M1-T02', add_paths: ['tests/test_web_server.py'], note: 'Update the pinned key set.',
};
const TIMEOUT: DiagnosisRecommendedAction = { kind: 'retry_with_gate_timeout', task_id: 'M1-T02', gate_timeout_sec: 3600, note: null };

function entry(extra: Partial<RunDiagnosisEntry> = {}): RunDiagnosisEntry {
  return {
    diagnosis_id: 'd1', trigger: 'auto', status: 'completed', category: 'deterministic', recommended_action: SCOPE,
    heterogeneous: true, superseded: false, target: 'agy_sub:gemini-4-carbon@medium', created_at: 3,
    root_cause: 'tests/test_web_server.py pins the response keys.', ...extra,
  };
}

function response(current: RunDiagnosisEntry | null, extra: Partial<RunDiagnosisResponse> = {}): RunDiagnosisResponse {
  return {
    facts: facts(), signals: { timed_out: false, exec_error: false, out_of_scope_tests: ['tests/test_web_server.py'], repeated_gate_failure: true },
    diagnoses: current ? [current] : [], current_id: current?.diagnosis_id ?? null,
    report_markdown: '## Cause\n\nThe key set is pinned.', chat: [], ...extra,
  };
}

function fakeClient(data: RunDiagnosisResponse | Error) {
  return {
    getRunDiagnosis: vi.fn(async () => { if (data instanceof Error) throw data; return data; }),
    startRunDiagnosis: vi.fn(async () => ({ diagnosis_id: 'd2', status: 'running' as const })),
    sendDiagnosisChat: vi.fn(async () => ({ reply: 'It pins six keys.', turn: 1, responding_model: 'agy_sub:g@medium', facts_at: 9 })),
    retryRun: vi.fn(async (runId: string, _body?: RetryRunRequest) => ({ run_id: runId, status: 'RUNNING', retried_tasks: ['M1-T02'] })),
    getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
  };
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function mountSummary(
  props: Partial<FailureDiagnosisSummaryProps> & { data?: RunDiagnosisResponse | Error; locale?: Locale },
  storage?: Pick<Storage, 'getItem'>,
) {
  const client = fakeClient(props.data ?? response(entry()));
  const binding: FailureDiagnosisBinding = { client, refreshKey: 1, onRetried: vi.fn() };
  const handlers = { onRetry: vi.fn(), onStopAndReplan: vi.fn(), onLater: vi.fn() };
  const full: FailureDiagnosisSummaryProps = {
    runId: 'run-abc123', shortId: 'abc123', locale: props.locale ?? 'en', blocked: false, primary: true, binding, ...handlers, ...props,
  };
  let view: ReactNode = null;
  function Probe() { view = FailureDiagnosisSummary(full); return null; }
  const { render } = await mount(createElement(Probe), {
    setup: ({ win }) => { if (storage) Object.assign(win, { localStorage: storage }); },
  });
  const tree = () => elements(view);
  const button = (action: string) => {
    const found = tree().find((node) => node.type === 'button' && node.props['data-action'] === action);
    assert(found, `No ${action} button`);
    return found;
  };
  return {
    client, binding, handlers, tree, button, refresh: () => render(createElement(Probe)),
    actions: () => tree().filter((node) => node.props['data-action']).map((node) => node.props['data-action']),
    primaries: () => tree().filter((node) => node.props['data-primary'] === 'true'),
    text: () => tree().flatMap((node) => Children.toArray(node.props.children as ReactNode)
      .filter((child) => typeof child === 'string')).join('\n'),
    click: async (node: Tree) => { await act(async () => { (node.props.onClick as () => void)(); }); },
  };
}

describe('drawer summary', () => {
  test.each([
    [[], '无'], [[null], '未记录'], [[0], '0秒'], [[0.003], '3毫秒'], [[0.0004], '<1毫秒'],
    [[5.1, null], '5.1秒 + 未记录'], [[null, 0], '0秒 + 未记录'],
  ] as const)('model time reflects only recorded durations in %j', async (durations, expected) => {
    const pack = facts();
    pack.failed_tasks[0].executions = durations.map(duration_sec => ({ model: 'local:stub', duration_sec, cost_usd: null }));
    const view = await mountSummary({ data: response(null, { facts: pack }), locale: 'zh' });
    expect(view.tree().find(node => node.props['data-field'] === 'elapsed')?.props.children).toBe(expected);
  });

  test.each([
    ['zh', 'transient', TIMEOUT, 124, '37分30秒'],
    ['en', 'deterministic', SCOPE, 1, '37m 30s'],
  ] as const)('the %s summary shows facts for the suggested task, even when another failed first', async (
    locale, category, action, exit, time,
  ) => {
    const pack = facts([exit]);
    const target = pack.failed_tasks[0];
    pack.failed_tasks.unshift({ ...target, task_id: 'M1-T01', attempts: 1, executions: [],
      gate_receipts: [{ ...target.gate_receipts[0], exit_code: 2 }] });
    const data = response(entry({ category, recommended_action: action }), { facts: pack });
    const view = await mountSummary({ data, locale });
    expect(view.actions()[0]).toBe(action.kind);
    expect(view.text()).toContain(target.task_id);
    expect(view.text()).toContain(MESSAGES[locale].guided.m3.diagnosis.moreTasks(1));
    const field = (name: string) => view.tree().find(node => node.props['data-field'] === name)?.props.children;
    expect([field('attempts'), field('elapsed'), field('exit-code')]).toEqual([3, time, exit]);

    view.client.getRunDiagnosis.mockResolvedValueOnce(response(entry({ category, recommended_action: action, superseded: true }), { facts: pack }));
    view.binding.refreshKey = 2;
    await view.refresh();
    expect(view.actions()).not.toContain(action.kind);
    expect(view.text()).toContain('M1-T01');
    expect([field('attempts'), field('exit-code')]).toEqual([1, 2]);
  });

  test('a deterministic diagnosis with a valid scope suggestion leads with the scope retry and lists the path', async () => {
    const copy = MESSAGES.en.guided.m3.diagnosis;
    const view = await mountSummary({});
    expect(view.actions()).toEqual(['retry_with_scope', 'retry', 'replan', 'view_diagnosis', 'later']);
    expect(view.primaries().map((node) => node.props['data-action'])).toEqual(['retry_with_scope']);
    expect(view.button('retry_with_scope').props.children).toBe(copy.retryWithScope(1));
    const text = view.text();
    // Facts from the fact pack, the model's reading marked as such.
    for (const fragment of ['M1-T02', copy.categories.deterministic, 'tests/test_web_server.py pins the response keys.']) {
      expect(text).toContain(fragment);
    }
    expect(text).toContain(`${copy.caveat} · ${copy.analysisBy('agy_sub:gemini-4-carbon@medium')}`);
    expect(view.tree().find((node) => node.props['data-field'] === 'attempts')?.props.children).toBe(3);
    expect(view.tree().find((node) => node.props['data-field'] === 'exit-code')?.props.children).toBe(1);
    expect(view.tree().find((node) => node.props['data-field'] === 'elapsed')?.props.children).toBe('37m 30s');
    expect(view.tree().find((node) => node.props['data-field'] === 'scope-paths')).toBeTruthy();
    expect(view.client.getRunDiagnosis).toHaveBeenCalledWith('run-abc123');
  });

  test('confirming the scope retry lists its effects, then sends the diagnosis and a fresh key once confirmed', async () => {
    const view = await mountSummary({});
    await view.click(view.button('retry_with_scope'));
    expect(view.client.retryRun).not.toHaveBeenCalled();
    const confirm = view.tree().find((node) => node.props['data-confirm-open'] === 'retry_with_scope');
    assert(confirm);
    expect(view.primaries()).toHaveLength(1);
    expect(view.tree().find((node) => node.props['data-field'] === 'confirm-paths')).toBeTruthy();
    expect(view.tree().find((node) => node.props['data-field'] === 'confirm-note')?.props.children).toBe('Update the pinned key set.');
    const submit = view.primaries()[0];
    expect(submit.props.children).toBe(MESSAGES.en.guided.m3.diagnosis.confirm.submit);
    await view.click(submit);
    expect(view.client.retryRun).toHaveBeenCalledOnce();
    const [runId, body] = view.client.retryRun.mock.calls[0];
    expect(runId).toBe('run-abc123');
    expect(body).toMatchObject({
      diagnosis_id: 'd1', scope_extension: { task_id: 'M1-T02', add_paths: ['tests/test_web_server.py'] },
      note: 'Update the pinned key set.', note_source: 'diagnosis',
    });
    expect(body?.idempotency_key).toMatch(/^[0-9a-f-]{36}$/);
    expect(view.binding.onRetried).toHaveBeenCalledOnce();
    expect(view.tree().some((node) => node.props['data-confirm-open'])).toBe(false);
  });

  test('a failed confirmation keeps its key for the next attempt and shows the stale message', async () => {
    const view = await mountSummary({});
    const stale = Object.assign(new Error('stale'), { status: 409, code: 'DIAGNOSIS_STALE' });
    view.client.retryRun.mockRejectedValueOnce(stale);
    await view.click(view.button('retry_with_scope'));
    await view.click(view.primaries()[0]);
    expect(view.text()).toContain(MESSAGES.en.guided.m3.diagnosis.errors.DIAGNOSIS_STALE);
    // A stale diagnosis is read again so the panel can follow the run's current failure.
    expect(view.client.getRunDiagnosis).toHaveBeenCalledTimes(2);
    await view.click(view.primaries()[0]);
    const [first, second] = view.client.retryRun.mock.calls.map(([, body]) => body?.idempotency_key);
    expect(second).toBe(first);
    // Cancelling returns to the action buttons without calling the server again.
    await view.click(view.button('retry_with_scope'));
    const cancel = view.tree().find((node) => node.type === 'button' && node.props.children === MESSAGES.en.guided.m3.diagnosis.confirm.cancel);
    assert(cancel);
    await view.click(cancel);
    expect(view.client.retryRun).toHaveBeenCalledTimes(2);
    expect(view.actions()[0]).toBe('retry_with_scope');
  });

  test('a replacement diagnosis needs a new confirmation for its own scope', async () => {
    const view = await mountSummary({});
    await view.click(view.button('retry_with_scope'));
    const paths = ['tests/another_test.py'];
    const next = response(entry({ diagnosis_id: 'd2', recommended_action: { ...SCOPE, add_paths: paths } }));
    next.facts.failed_tasks[0].out_of_scope_tests = next.signals.out_of_scope_tests = paths;
    let release!: () => void;
    view.client.getRunDiagnosis.mockReturnValueOnce(new Promise(resolve => { release = () => resolve(next); }));
    view.client.retryRun.mockRejectedValueOnce(Object.assign(new Error('stale'), { status: 409, code: 'DIAGNOSIS_STALE' }));
    await view.click(view.primaries()[0]);
    expect(view.primaries()[0].props.disabled).toBe(true);
    await act(async () => { release(); });
    expect(view.tree().some(node => node.props['data-confirm-open'])).toBe(false);
    await view.click(view.button('retry_with_scope'));
    expect(view.client.retryRun).toHaveBeenCalledOnce();
    await view.click(view.primaries()[0]);
    const [first, second] = view.client.retryRun.mock.calls.map(([, body]) => body!);
    expect(second).toMatchObject({ diagnosis_id: 'd2', scope_extension: { add_paths: paths } });
    expect(second.idempotency_key).not.toBe(first.idempotency_key);
  });

  test('a retry key follows the trimmed note within one confirmation', async () => {
    const view = await mountSummary({ data: response(entry({ category: 'transient', recommended_action: TIMEOUT })) });
    view.client.retryRun.mockRejectedValue(new Error('lost response'));
    await view.click(view.button('retry_with_note'));
    for (const value of ['Try A', ' Try A ', 'Try B', 'Try A']) {
      const note = view.tree().find(node => node.type === 'textarea')!;
      await act(async () => { (note.props.onChange as (event: unknown) => void)({ currentTarget: { value } }); });
      await view.click(view.primaries()[0]);
    }
    const [first, same, edited, restored] = view.client.retryRun.mock.calls.map(([, body]) => body!);
    expect(first).toEqual(same);
    expect(first).toEqual(restored);
    expect(edited.idempotency_key).not.toBe(first.idempotency_key);
  });

  test('a replayed key reads as the retry it repeats: no error, the confirmation closes and the run is read again', async () => {
    const view = await mountSummary({});
    view.client.retryRun.mockResolvedValueOnce({
      run_id: 'run-abc123', status: 'READY_FOR_FINAL_GATE', retried_tasks: ['M1-T02'], replayed: true,
      applied: { scope_extension_event_id: 41, gate_timeout_event_id: null, note: 'Update the pinned key set.' },
    } as Awaited<ReturnType<typeof view.client.retryRun>>);
    await view.click(view.button('retry_with_scope'));
    await view.click(view.primaries()[0]);
    expect(view.tree().some((node) => node.props.role === 'alert')).toBe(false);
    expect(view.tree().some((node) => node.props['data-confirm-open'])).toBe(false);
    expect(view.binding.onRetried).toHaveBeenCalledOnce();
  });

  test.each(['en', 'zh'] as const)('every /retry rejection reads in %s inside the confirmation', async (locale) => {
    const copy = MESSAGES[locale].guided.m3.diagnosis;
    const failures: [Error, string][] = [
      [Object.assign(new Error('Run run-abc123 is RUNNING, not FAILED'), { status: 409, code: 'RUN_NOT_FAILED' }), copy.errors.RUN_NOT_FAILED],
      [Object.assign(new Error('Repository already has active run run-x'), { status: 409, code: 'RUN_BUSY' }), copy.errors.RUN_BUSY],
      [Object.assign(new Error('stale'), { status: 409, code: 'DIAGNOSIS_STALE' }), copy.errors.DIAGNOSIS_STALE],
      // A 400 has only the server's reason.
      [Object.assign(new Error("'tests/x.py' is already covered by allowed_paths."), { status: 400 }),
        copy.requestRejected("'tests/x.py' is already covered by allowed_paths.")],
    ];
    for (const [failure, message] of failures) {
      const view = await mountSummary({ locale });
      view.client.retryRun.mockRejectedValueOnce(failure);
      await view.click(view.button('retry_with_scope'));
      await view.click(view.primaries()[0]);
      const alert = view.tree().find((node) => node.props.role === 'alert');
      expect(alert?.props.children, failure.message).toBe(message);
      // The confirmation stays open beside the message, so the user can retry it or cancel.
      expect(view.tree().some((node) => node.props['data-confirm-open'] === 'retry_with_scope'), failure.message).toBe(true);
      expect(view.binding.onRetried).not.toHaveBeenCalled();
      unmountAll();
    }
  });

  test('a transient timeout confirms the new timeout; retry with a note lets the user edit the note', async () => {
    const copy = MESSAGES.zh.guided.m3.diagnosis;
    const timedOut = response(entry({ category: 'transient', recommended_action: TIMEOUT }), {
      facts: { ...facts([1, 124]), gate_timeout_sec: 2400 },
    });
    const view = await mountSummary({ data: timedOut, locale: 'zh' });
    expect(view.actions()).toEqual(['retry_with_gate_timeout', 'retry', 'retry_with_note', 'view_diagnosis', 'later']);
    expect(view.button('retry_with_gate_timeout').props.children).toBe(copy.retryWithTimeout(3600));
    await view.click(view.button('retry_with_gate_timeout'));
    // From the timeout in force (the fact pack) to the suggested one.
    expect(view.tree().find((node) => node.props['data-field'] === 'confirm-timeout')?.props.children)
      .toBe(copy.confirm.timeoutValue(2400, 3600));
    expect(view.text()).toContain('每次门禁最长从 2400 秒延长到 3600 秒');
    await view.click(view.primaries()[0]);
    expect(view.client.retryRun.mock.calls[0][1]).toMatchObject({ diagnosis_id: 'd1', gate_timeout_sec: 3600 });

    await view.click(view.button('retry_with_note'));
    const note = view.tree().find((node) => node.type === 'textarea');
    assert(note);
    expect(view.primaries()[0].props.disabled).toBe(true);
    await act(async () => { (note.props.onChange as (event: unknown) => void)({ currentTarget: { value: 'Use the package mirror.' } }); });
    expect(view.text()).toContain(copy.confirm.noteFromYou);
    await view.click(view.primaries()[0]);
    expect(view.client.retryRun.mock.calls[1][1]).toMatchObject({ note: 'Use the package mirror.', note_source: 'human', diagnosis_id: 'd1' });
  });

  test('a run without a guided session offers no replan, and a deterministic failure without a fix leads with the diagnosis', async () => {
    const view = await mountSummary({ onStopAndReplan: undefined });
    expect(view.actions()).toEqual(['retry_with_scope', 'retry', 'view_diagnosis', 'later']);
    unmountAll();
    const unfixable = await mountSummary({ onStopAndReplan: undefined, data: response(entry({ recommended_action: null })) });
    expect(unfixable.actions()).toEqual(['view_diagnosis', 'retry', 'later']);
    expect(unfixable.primaries().map((node) => node.props['data-action'])).toEqual(['view_diagnosis']);
  });

  test('each diagnosis state shows a static status and at most one primary button', async () => {
    const copy = MESSAGES.en.guided.m3.diagnosis;
    const states: [string, RunDiagnosisResponse | Error, string | null][] = [
      ['load error', new Error('offline'), copy.loadFailed],
      ['none', response(null), copy.none],
      ['running', response(entry({ status: 'running', category: null, recommended_action: null })), copy.running],
      ['failed', response(entry({ status: 'failed', category: null, recommended_action: null, reason: 'read_only_violation' })),
        `${copy.failedStatus} ${copy.reasons.read_only_violation}`],
      ['skipped', response(null, { skipped: { reason: 'limit_reached', trigger: 'auto' } }),
        `${copy.skipped} ${copy.reasons.limit_reached}`],
      ['skipped after an earlier diagnosis', response(entry({ superseded: true }), { skipped: { reason: 'limit_reached' } }),
        `${copy.skipped} ${copy.reasons.limit_reached}`],
      ['superseded', response(entry({ superseded: true })), copy.superseded],
      ['undetermined', response(entry({ category: 'undetermined', recommended_action: null })), null],
      ['transient', response(entry({ category: 'transient', recommended_action: { kind: 'retry' } })), null],
      ['deterministic', response(entry()), null],
    ];
    for (const [name, data, status] of states) {
      for (const primary of [true, false]) {
        const view = await mountSummary({ data, primary });
        expect(view.primaries().length, `${name} primary=${primary}`).toBe(primary ? 1 : 0);
        if (status) expect(view.text(), name).toContain(status);
        // A failed, skipped or running diagnosis shows no category and no proposed fix.
        if (name !== 'transient' && name !== 'deterministic') {
          expect(view.actions()[0], name).toBe('retry');
          expect(view.tree().some((node) => node.props['data-field'] === 'scope-paths'), name).toBe(false);
        }
        if (name === 'running') expect(view.button('diagnose').props.disabled, name).toBe(true);
        unmountAll();
      }
    }
  });

  test('asking for a diagnosis sends the locale and the expression style, then reads the diagnosis again', async () => {
    const style = { tone: 'strict', clarity: 'technical', structure: 'detailed' };
    const view = await mountSummary({ data: response(null), locale: 'zh' }, { getItem: () => JSON.stringify(style) });
    expect(view.button('diagnose').props.children).toBe(MESSAGES.zh.guided.m3.diagnosis.diagnose);
    await view.click(view.button('diagnose'));
    expect(view.client.startRunDiagnosis).toHaveBeenCalledWith('run-abc123', { locale: 'zh', expression_style: style });
    expect(view.client.getRunDiagnosis).toHaveBeenCalledTimes(2);
  });

  async function openDiagnosis(chat: RunDiagnosisResponse['chat'] = []) {
    const view = await mountSummary({ data: response(entry(), { chat }) });
    await view.click(view.button('view_diagnosis'));
    const dialog = () => view.tree().find(isDiagnosisDialog)!.props;
    const rediagnose = () => act(async () => { (dialog().onRediagnose as (model: string) => void)('two:second@high'); });
    return { ...view, dialog, rediagnose };
  }

  test('accepted requests wait for a fresh read, even if the event stream overtakes that read', async () => {
    const view = await mountSummary({ data: response(null) });
    let fail!: () => void;
    view.client.getRunDiagnosis.mockReturnValueOnce(new Promise((_, reject) => { fail = () => reject(new Error('late')); }));
    await view.click(view.button('diagnose'));
    expect(view.button('diagnose').props.disabled).toBe(true);
    await view.click(view.button('diagnose'));
    expect(view.client.startRunDiagnosis).toHaveBeenCalledOnce();
    view.client.getRunDiagnosis.mockResolvedValueOnce(response(entry({ diagnosis_id: 'd2' })));
    view.binding.refreshKey = 2;
    await view.refresh();
    await act(async () => fail());
    expect(view.actions()).toContain('retry_with_scope');
    expect(view.text()).not.toContain(MESSAGES.en.guided.m3.diagnosis.loadFailed);
    expect(view.client.getRunDiagnosis).toHaveBeenCalledTimes(3);
  });

  test.each(['accepted', 'DIAGNOSIS_IN_PROGRESS', 'DIAGNOSIS_STALE'])('after %s, retry a failed read without another POST', async code => {
    const view = await openDiagnosis();
    if (code !== 'accepted') view.client.startRunDiagnosis.mockRejectedValueOnce(Object.assign(new Error(code), { status: 409, code }));
    view.client.getRunDiagnosis.mockRejectedValueOnce(new Error('offline'));
    await view.rediagnose();
    expect(view.client.getRunDiagnosis).toHaveBeenCalledTimes(2);
    expect(view.text()).toContain(MESSAGES.en.guided.m3.diagnosis.loadFailed);
    expect(view.dialog().diagnosing).toBe(false);
    expect(view.button('retry_with_scope').props.disabled).toBe(true);
    expect(await (view.dialog().onSend as (message: string) => Promise<boolean>)('old?')).toBe(false);
    expect(view.client.sendDiagnosisChat).not.toHaveBeenCalled();
    let finish!: () => void;
    view.client.getRunDiagnosis.mockReturnValueOnce(new Promise(resolve => {
      finish = () => resolve(response(entry({ diagnosis_id: 'd2' })));
    }));
    await view.rediagnose();
    expect(view.dialog().startStatus).toBe('loading');
    expect(view.dialog().diagnosing).toBe(true);
    await view.rediagnose();
    await act(async () => finish());
    expect(view.client.getRunDiagnosis).toHaveBeenCalledTimes(3);
    expect(view.client.startRunDiagnosis).toHaveBeenCalledOnce();
    expect((view.dialog().data as RunDiagnosisResponse).current_id).toBe('d2');
    expect(view.button('retry_with_scope').props.disabled).toBe(false);
    expect(view.dialog().error).toBeNull();
  });

  test.each(['success', 'failure'])('late start %s cannot touch a new project with the same IDs', async outcome => {
    const view = await openDiagnosis();
    let finish!: () => void;
    view.client.startRunDiagnosis.mockReturnValueOnce(new Promise((resolve, reject) => {
      finish = () => outcome === 'failure' ? reject(new Error('late')) : resolve({ diagnosis_id: 'd2', status: 'running' });
    }));
    await view.rediagnose();
    const next = fakeClient(response(entry()));
    view.binding.client = next;
    await view.refresh();
    expect(view.dialog().diagnosing).toBe(false);
    await act(async () => finish());
    expect(next.getRunDiagnosis).toHaveBeenCalledOnce();
    expect(view.dialog().error).toBeNull();
  });

  async function pendingChat(chat: RunDiagnosisResponse['chat'] = []) {
    const view = await openDiagnosis(chat);
    let finish!: (error?: boolean) => void;
    view.client.sendDiagnosisChat.mockReturnValueOnce(new Promise((resolve, reject) => {
      finish = error => error ? reject(new Error('Late failure')) : resolve({
        reply: 'Answer', turn: 1 + chat.length / 2, responding_model: 'stub:one', facts_at: 9,
      });
    }));
    let sent!: Promise<boolean>;
    await act(async () => { sent = (view.dialog().onSend as (message: string) => Promise<boolean>)('Why?'); });
    return { ...view, sent, finish };
  }

  test.each(['history first', 'receipt first'])('identical questions appear once per turn, %s', async order => {
    const pair: RunDiagnosisResponse['chat'] = [
      { role: 'user', content: 'Why?' }, { role: 'assistant', content: 'Answer', model: 'stub:one' },
    ];
    const view = await pendingChat(pair);
    let read!: () => void;
    const historyFirst = order === 'history first';
    view.client.getRunDiagnosis.mockReturnValueOnce(new Promise(resolve => {
      read = () => resolve(response(entry(), { chat: historyFirst ? [...pair, ...pair] : pair }));
    }));
    view.binding.refreshKey = 2;
    await view.refresh();
    if (historyFirst) await act(async () => read());
    await act(async () => { view.finish(); expect(await view.sent).toBe(true); });
    if (!historyFirst) await act(async () => read());
    expect(view.client.sendDiagnosisChat).toHaveBeenCalledOnce();
    expect((view.dialog().data as RunDiagnosisResponse).chat).toEqual([...pair, ...pair]);
  });

  test.each(['diagnosis', 'workspace'])('a new %s is isolated from earlier chat results', async change => {
    const view = await pendingChat();
    if (change === 'workspace') view.binding.client = fakeClient(response(entry()));
    else view.client.getRunDiagnosis.mockResolvedValueOnce(response(entry({ diagnosis_id: 'd2' })));
    view.binding.refreshKey = 2;
    await view.refresh();
    await act(async () => { view.finish(change === 'diagnosis'); });
    expect((view.dialog().data as RunDiagnosisResponse).chat).toEqual([]);
    expect(view.dialog().error).toBeNull();
    expect(await view.sent).toBe(false);
    expect(view.client.sendDiagnosisChat).toHaveBeenCalledOnce();
    if (change === 'workspace') expect(view.binding.client.sendDiagnosisChat).not.toHaveBeenCalled();
  });

  test('the dialog opens from the summary and chats with the current diagnosis', async () => {
    const view = await mountSummary({});
    await view.click(view.button('view_diagnosis'));
    const dialog = view.tree().find(isDiagnosisDialog);
    assert(dialog);
    expect(dialog.props).toMatchObject({ title: MESSAGES.en.guided.m3.diagnosis.dialog.title('abc123'), diagnosing: false });
    let sent = false;
    await act(async () => { sent = await (dialog.props.onSend as (message: string) => Promise<boolean>)('Why this file?'); });
    expect(sent).toBe(true);
    expect(view.client.sendDiagnosisChat).toHaveBeenCalledWith('run-abc123', expect.objectContaining({
      diagnosis_id: 'd1', message: 'Why this file?', locale: 'en', expression_style: expect.any(Object),
    }));
    const reopened = view.tree().find(isDiagnosisDialog);
    expect((reopened?.props.data as RunDiagnosisResponse).chat).toEqual([
      { role: 'user', content: 'Why this file?' },
      { role: 'assistant', content: 'It pins six keys.', model: 'agy_sub:g@medium' },
    ]);
    await act(async () => { (reopened?.props.onRediagnose as (model: string | null) => void)('two:second@high'); });
    expect(view.client.startRunDiagnosis).toHaveBeenCalledWith('run-abc123', expect.objectContaining({ model: 'two:second@high' }));
    await act(async () => { (reopened?.props.onClose as () => void)(); });
    expect(view.tree().some(isDiagnosisDialog)).toBe(false);
  });
});

describe('failed-run panel', () => {
  test('without a diagnosis binding the panel keeps retry, replan and later with retry primary', () => {
    const html = renderToStaticMarkup(createElement(FailedRunDecisionPanel, {
      runId: 'run-abc123', detail: 'Milestone M1 failed.', locale: 'en', busy: false,
      onRetry: () => {}, onStopAndReplan: () => {}, onLater: () => {},
    }));
    const copy = MESSAGES.en.guided.m3.failed;
    expect((html.match(/data-primary="true"/g) ?? [])).toHaveLength(1);
    expect(html).toMatch(new RegExp(`data-action="retry" data-primary="true"[^>]*>${copy.retry}<`));
    expect(html).toContain(copy.replan.replace('&', '&amp;'));
    expect(html).toContain(copy.later);
    expect(html).not.toContain(MESSAGES.en.guided.m3.diagnosis.diagnose);
  });

  test('the actions come before the hints and the raw failure output, so the primary button stays in view', () => {
    const html = renderToStaticMarkup(createElement(FailedRunDecisionPanel, {
      runId: 'run-abc123', detail: 'Milestone M1 failed.\nFULL GATE OUTPUT', locale: 'en', busy: false,
      onRetry: () => {}, onStopAndReplan: () => {}, onLater: () => {},
    }));
    const copy = MESSAGES.en.guided.m3.failed;
    const primary = html.indexOf('data-primary="true"');
    expect(primary).toBeGreaterThan(-1);
    expect(primary).toBeLessThan(html.indexOf(copy.retryHint));
    expect(html.indexOf(copy.retryHint)).toBeLessThan(html.indexOf('FULL GATE OUTPUT'));
  });
});

describe('diagnosis styles', () => {
  test('categories use neutral tokens and counts use tabular numerals', () => {
    expect(diagnosisCss).not.toMatch(/--status-passed\b|--[\w-]*\b(?:green|emerald|lime|success)\b/i);
    const tag = /\.failure-diagnosis__tag \{([^}]*)\}/.exec(diagnosisCss)?.[1] ?? '';
    expect(tag).not.toContain('--status-');
    expect(/\.failure-diagnosis__facts dd \{[^}]*tabular-nums/.test(diagnosisCss)).toBe(true);
    expect(/td\[data-numeric='true'\] \{[^}]*tabular-nums/.test(diagnosisCss)).toBe(true);
    expect(diagnosisCss).not.toMatch(/animation|@keyframes|gradient/);
  });

  test('the confirmation step keeps clear of the drawer edge when it is scrolled into view', () => {
    const confirm = /\.failure-diagnosis__confirm \{([^}]*)\}/.exec(diagnosisCss)?.[1] ?? '';
    expect(confirm).toMatch(/scroll-margin-block:\s*1rem/);
  });
});
