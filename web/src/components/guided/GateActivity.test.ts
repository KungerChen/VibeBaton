import { receiptCases } from './gateReceipt.testSupport';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { GateLiveLog, GateReceipt } from '../../api/client';
import { formatDurationSec } from '../../engine/liveClock';
import { stubTestDom } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import { GateActivity, gateNowSec, LiveGateView, pollGateLog, runningGate, runningGates, testSummary } from './GateActivity';

const started = (id: number, scope: string, target: string, index = 1, total = 1) => ({
  id, kind: 'gate_started', created_at: 1000,
  payload_json: JSON.stringify({
    scope, target_id: target, index, total, command: `cmd-${id}`, timeout_sec: 3600, log_key: `${scope}-${target}-k-${index}`,
  }),
});

const receipt = (eventId: number, target: string, exit = 0, output = ''): GateReceipt => ({
  event_id: eventId, scope: 'milestone', target_id: target, command: `gate-${eventId}`, exit_code: exit,
  passed: exit === 0, duration_sec: 1787, output_tail: output, created_at: 2000,
});

function renderGate(props: Partial<Parameters<typeof GateActivity>[0]>) {
  return renderToStaticMarkup(createElement(GateActivity, {
    runId: 'r', scope: 'milestone', targetId: 'M1', events: [], receipts: [], active: false, locale: 'en', ...props,
  }));
}

describe('runningGate', () => {
  test.each(receiptCases)('%s receipt', (_, receipts, _state, flag) => {
    const html = renderGate({ locale: 'zh', receipts });
    expect(html.match(/data-passed="([^"]+)"/)?.[1]).toBe(flag);
  });
  test('rejects an intermediate OK when receipt verification failed despite exit code zero', () => {
    const html = renderGate({
      scope: 'task', targetId: 'T1',
      receipts: [{ ...receipt(1, 'T1', 0, 'Ran 3 tests in 1.0s\n\nOK'), scope: 'task', passed: false }],
    });
    expect(html).toContain('Failed');
    expect(html).not.toContain('Ran 3 tests in 1.0s · OK');
  });
  test('late receipts must match the running candidate, suite and command index', () => {
    const start = started(8, 'milestone', 'M1');
    const binding = { gate_suite_id: 'new', candidate: { candidate_id: 'C2' }, index: 1 };
    const events = [{ ...start, payload: { ...JSON.parse(start.payload_json), ...binding } }];
    const done = { ...receipt(9, 'M1'), ...binding };
    for (const stale of [{ gate_suite_id: 'old' }, { candidate: { candidate_id: 'C1' } }, { index: 2 }]) {
      const late = { ...done, ...stale };
      expect(runningGate(events, [late], 'milestone', 'M1')).toMatchObject({ event_id: 8 });
    }
    expect(runningGate(events, [done], 'milestone', 'M1')).toBeNull();
  });
  test('finds the newest start of this target that no later receipt closed', () => {
    const events = [started(1, 'milestone', 'M1'), started(2, 'milestone', 'M1', 2, 2), started(3, 'task', 'M1')];
    expect(runningGate(events, [], 'milestone', 'M1')).toMatchObject({ event_id: 2, index: 2, total: 2 });
    expect(runningGate(events, [receipt(4, 'M1')], 'milestone', 'M1')).toBeNull();
    expect(runningGate(events, [receipt(4, 'M2')], 'milestone', 'M1')).toMatchObject({ event_id: 2 });
    expect(runningGate(events, null, 'milestone', 'M9')).toBeNull();
  });
});

describe('runningGates', () => {
  const snapshotOf = (
    overrides: Partial<LiveRunSnapshot> = {},
  ): LiveRunSnapshot => ({
    run: { id: 'run-1', status: 'RUNNING' },
    milestones: [],
    tasks: [],
    quotas: [],
    events: [],
    ...overrides,
  });

  test('collects concurrent running tasks, active milestones, and final gate newest first, excluding closed ones', () => {
    const events = [
      started(1, 'task', 'T1', 1, 2),
      started(2, 'task', 'T2', 1, 1),
      started(3, 'milestone', 'M1', 1, 1),
      started(4, 'task', 'T_DONE', 1, 1),
      { id: 5, kind: 'final_gate_started', created_at: 1005 },
      started(6, 'final', 'run-1', 1, 2),
    ];
    const snapshot = snapshotOf({
      run: { id: 'run-1', status: 'READY_FOR_FINAL_GATE' },
      tasks: [
        { id: 'T1', status: 'GATE_CHECKING' },
        { id: 'T2', status: 'GATE_CHECKING' },
        { id: 'T_DONE', status: 'PASSED' },
      ],
      milestones: [
        { id: 'M1', status: 'RUNNING' },
      ],
      events,
    });
    const receipts: GateReceipt[] = [
      { ...receipt(7, 'T2', 0), scope: 'task' },
    ];
    expect(runningGates(snapshot, receipts).map((g) => `${g.scope}:${g.target_id}:${g.event_id}`)).toEqual([
      'final:run-1:6',
      'milestone:M1:3',
      'task:T1:1',
    ]);
  });

  test('closes a final gate once final_gate_failed or final_gate_approved lands after it', () => {
    const events = [
      { id: 5, kind: 'final_gate_started', created_at: 1005 },
      started(6, 'final', 'run-1', 1, 2),
      { id: 8, kind: 'final_gate_failed', created_at: 1008 },
    ];
    const snapshot = snapshotOf({
      run: { id: 'run-1', status: 'READY_FOR_FINAL_GATE' },
      events,
    });
    expect(runningGates(snapshot, [])).toEqual([]);
  });
});

describe('testSummary', () => {
  test('reads the closing unittest lines', () => {
    expect(testSummary('....\n------\nRan 1686 tests in 1657.348s\n\nFAILED (errors=2, skipped=10)\n'))
      .toBe('Ran 1686 tests in 1657.348s · FAILED (errors=2, skipped=10)');
    expect(testSummary('Ran 3 tests in 0.1s\n\nOK\n')).toBe('Ran 3 tests in 0.1s · OK');
    expect(testSummary('Ran 0 tests in 0.1s\n\nOK')).toBe('Ran 0 tests in 0.1s');
    expect(testSummary('npm run build ok')).toBeNull();
  });
});

describe('GateActivity', () => {
  test('archiving and restoring visibility do not advance a paused gate clock', () => {
    const run = { status: 'PAUSED', updated_at: 1200 };
    const events = [
      started(1, 'task', 'T1'),
      { kind: 'run_archived', created_at: 1100, payload: { previous_updated_at: 1025 } },
      { kind: 'run_unarchived', created_at: 1200, payload_json: '{"previous_updated_at":1100}' },
    ];
    expect(gateNowSec(run, events)).toBe(1025);
    expect(gateNowSec({ ...run, updated_at: 1210 }, events)).toBe(1210);
    expect(gateNowSec(run, [...events.slice(0, 1), { kind: 'run_archived', created_at: 1200 }])).toBe(1000);
  });

  test.each([
    ['PAUSED', 1025, 1020, '25s'], ['WAITING_HUMAN', 1025, 1035, '35s'],
    ['RUNNING', 1025, 1035, '1m 40s'], ['READY_FOR_FINAL_GATE', 1025, 1035, '1m 40s'],
  ] as const)('uses the last recorded activity only while suspended (%s)', (status, updated_at, created_at, elapsed) => {
    const html = renderGate({
      run: { status, updated_at }, active: true, events: [started(1, 'milestone', 'M1'), { id: 2, created_at }], nowSec: 1100,
    });
    expect(html).toContain(`Elapsed ${elapsed}`);
  });

  test.each(['COMPLETED', 'FAILED', 'SUPERSEDED'])('keeps receipts without a stale live command after %s', (status) => {
    const html = renderGate({ run: { status }, active: true, events: [started(2, 'milestone', 'M1')], receipts: [receipt(1, 'M1')] });
    expect(html).toContain('gate-1');
    expect(html).not.toContain('data-field="gate-live"');
  });

  test('a stopped check without a receipt is not reported as never started', () => {
    const html = renderGate({ run: { status: 'SUPERSEDED' }, scope: 'task', targetId: 'T1', active: true, events: [started(1, 'task', 'T1')] });
    expect(html).toContain('No gate receipts');
  });

  test('lists this target\'s receipts newest first with the test summary', () => {
    const html = renderGate({
      locale: 'zh', receipts: [receipt(5, 'M1', 0, 'Ran 1686 tests in 1787.2s\n\nOK'), receipt(9, 'M1', 1), receipt(7, 'M2')],
    });
    expect(html.indexOf('gate-9')).toBeLessThan(html.indexOf('gate-5'));
    expect(html).not.toContain('gate-7');
    expect(html).toContain('Ran 1686 tests in 1787.2s · OK');
    expect(html).toContain('未通过');
  });

  test('a startup failure names its reason instead of the exit code, while a normal 127 failure keeps it', () => {
    const reason = 'PermissionError: Access is denied';
    const html = renderGate({ receipts: [receipt(11, 'M1', 127), { ...receipt(12, 'M1', 127), environment_error: reason }] });
    const rows = [...html.matchAll(/<li [^>]*data-field="gate-receipt"[\s\S]*?<\/li>/g)].map((match) => match[0]);
    const environment = rows.find((row) => row.includes('gate-12'));
    const failure = rows.find((row) => row.includes('gate-11'));
    expect(environment).toContain(`Could not run: ${reason}`);
    expect(environment).not.toContain('exit code 127');
    expect(environment).not.toContain('gate-activity__pass');
    expect(failure).toContain('exit code 127');
    expect(failure).not.toContain('Could not run:');
  });

  test('says when nothing ran, and never shows a stale start of a finished target as live', () => {
    const html = renderGate({ events: [started(1, 'milestone', 'M1')] });
    expect(html).toContain('No gate check has run here yet.');
    expect(html).not.toContain('data-field="gate-live"');
  });

  test('shows the running command, its elapsed time and the latest output', () => {
    const gate = runningGate([started(1, 'task', 'T1')], [], 'task', 'T1')!;
    const html = renderToStaticMarkup(createElement(LiveGateView, {
      gate, locale: 'en', nowSec: 1125, failed: false,
      log: { run_id: 'r', log_key: gate.log_key, text: '....\nRan 9 tests in 2.0s\n\nOK', size: 30, truncated: true, finished: true, exit_code: 0 },
    }));
    expect(html).toContain('Running check 1 of 1');
    expect(html).toContain('cmd-1');
    expect(html).toContain(formatDurationSec(125, 'en', true));
    expect(html).toContain('Ran 9 tests in 2.0s · OK');
    expect(html).toContain('This check has finished.');
    expect(html).toContain('Earlier output is cut');
  });

  test('keeps targeted WSL2 and Windows platforms and scope visible in the existing live output', () => {
    const gate = runningGate([started(1, 'task', 'T1')], [], 'task', 'T1')!;
    const lines = [
      'WSL2 · 2 modules · targeted · SHA 0123456789ab',
      'Windows · 1 modules · SHA 0123456789ab',
      '2 modules, 2 WSL2, 1 Windows. Actual totals: passed',
      'Ran 42 tests in 12.345s',
      '',
      'OK',
    ];
    const html = renderToStaticMarkup(createElement(LiveGateView, {
      gate, locale: 'zh', nowSec: 1012, failed: false,
      log: { run_id: 'r', log_key: gate.log_key, text: lines.join('\n'), size: 300, truncated: false, finished: true, exit_code: 0 },
    }));
    expect(html).toContain('data-field="gate-live-output"');
    for (const line of lines.filter(Boolean)) expect(html).toContain(line);
    expect(html).toContain('Ran 42 tests in 12.345s · OK');
    expect(html).toContain('正在执行第 1/1 项检查');
  });

  test('a failed targeted check keeps its fallback reason and platform without an intermediate OK summary', () => {
    const gate = runningGate([started(1, 'task', 'T1')], [], 'task', 'T1')!;
    const fallback = 'WSL2 preflight unavailable (Ubuntu-24.04 is not installed). Using Windows parallel regression before testing.';
    const output = `${fallback}\nWindows · 2 modules · targeted · SHA 0123\nRan 5 tests in 1.0s\n\nOK`;
    const live = renderToStaticMarkup(createElement(LiveGateView, {
      gate, locale: 'en', nowSec: 1012, failed: false,
      log: { run_id: 'r', log_key: gate.log_key, text: output, size: 160, truncated: false, finished: true, exit_code: 1 },
    }));
    expect(live).toContain(fallback);
    expect(live).toContain('Windows · 2 modules · targeted');
    expect(live).not.toContain('Ran 5 tests in 1.0s · OK');
    const html = renderGate({
      scope: 'task', targetId: 'T1', events: [started(1, 'task', 'T1')],
      receipts: [{ ...receipt(2, 'T1', 1, output), scope: 'task' }],
    });
    expect(html).toContain('Failed');
    expect(html).not.toContain('gate-activity__pass');
    expect(html).toContain(fallback);
    expect(html).toContain('Windows · 2 modules · targeted');
    expect(html).not.toContain('Ran 5 tests in 1.0s · OK');
  });

  test('advancing nowSec ticks preserves output and skips redundant JSON.parse, ReceiptRow, and summary regex work', async () => {
    const { container, root: mounted } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
    const root = mounted as unknown as ReturnType<typeof createRoot>;
    const run = { id: 'r', status: 'RUNNING' };
    const events = [started(2, 'milestone', 'M1')];
    let receiptOutputReads = 0;
    const baseReceipt = receipt(1, 'M1', 0, 'Ran 12 tests in 1.5s\n\nOK');
    const trackedReceipt: GateReceipt = { ...baseReceipt };
    Object.defineProperty(trackedReceipt, 'output_tail', {
      enumerable: true,
      get() {
        receiptOutputReads += 1;
        return baseReceipt.output_tail;
      },
    });
    const receipts: GateReceipt[] = [trackedReceipt];
    const log: GateLiveLog = {
      run_id: 'r',
      log_key: 'milestone-M1-k-1',
      text: '....\nRan 8 tests in 0.8s\n\nOK',
      size: 28,
      truncated: false,
      finished: true,
      exit_code: 0,
    };
    const loadLog = vi.fn(async () => log);
    const parseSpy = vi.spyOn(JSON, 'parse');
    const matchAllSpy = vi.spyOn(String.prototype, 'matchAll');

    try {
      await act(async () => {
        root.render(createElement(GateActivity, {
          runId: 'r', run, scope: 'milestone', targetId: 'M1', events, receipts, active: true, locale: 'en', nowSec: 1100, loadLog,
        }));
        await Promise.resolve();
      });

      expect(container.textContent).toContain('Elapsed 1m 40s');
      expect(container.textContent).toContain('Ran 8 tests in 0.8s · OK');
      expect(container.textContent).toContain('Ran 12 tests in 1.5s · OK');
      expect(container.textContent).toContain('gate-1');

      const parseCallsAfterMount = parseSpy.mock.calls.length;
      const matchAllCallsAfterMount = matchAllSpy.mock.calls.length;
      const receiptReadsAfterMount = receiptOutputReads;
      expect(parseCallsAfterMount).toBeGreaterThan(0);
      expect(matchAllCallsAfterMount).toBeGreaterThan(0);
      expect(receiptReadsAfterMount).toBeGreaterThan(0);

      for (const nextNowSec of [1101, 1102, 1103]) {
        await act(async () => {
          root.render(createElement(GateActivity, {
            runId: 'r', run, scope: 'milestone', targetId: 'M1', events, receipts, active: true, locale: 'en', nowSec: nextNowSec, loadLog,
          }));
        });
      }

      expect(container.textContent).toContain('Elapsed 1m 43s');
      expect(container.textContent).toContain('Ran 8 tests in 0.8s · OK');
      expect(container.textContent).toContain('Ran 12 tests in 1.5s · OK');
      expect(container.textContent).toContain('gate-1');
      expect(parseSpy).toHaveBeenCalledTimes(parseCallsAfterMount);
      expect(matchAllSpy).toHaveBeenCalledTimes(matchAllCallsAfterMount);
      expect(receiptOutputReads).toBe(receiptReadsAfterMount);
    } finally {
      parseSpy.mockRestore();
      matchAllSpy.mockRestore();
      await act(async () => root.unmount());
      vi.unstubAllGlobals();
    }
  });
});

describe('pollGateLog', () => {
  afterEach(() => { vi.useRealTimers(); });

  test('reads again after each interval and stops once the log is finished', async () => {
    vi.useFakeTimers();
    const log = (finished: boolean): GateLiveLog => ({
      run_id: 'r', log_key: 'k', text: '', size: 0, truncated: false, finished, exit_code: finished ? 0 : null,
    });
    const answers = [Promise.reject(new Error('down')), Promise.resolve(log(false)), Promise.resolve(log(true))];
    answers[0].catch(() => undefined);
    const load = vi.fn(() => answers.shift()!);
    const seen: (boolean | null)[] = [];
    pollGateLog(load, (l) => seen.push(l ? l.finished : null), 3000);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(3000);
    await vi.advanceTimersByTimeAsync(3000);
    await vi.advanceTimersByTimeAsync(30000);
    expect(seen).toEqual([null, false, true]);
    expect(load).toHaveBeenCalledTimes(3);
  });

  test('stop cancels the next read', async () => {
    vi.useFakeTimers();
    const load = vi.fn(async (): Promise<GateLiveLog> => ({
      run_id: 'r', log_key: 'k', text: '', size: 0, truncated: false, finished: false, exit_code: null,
    }));
    const stop = pollGateLog(load, () => undefined, 3000);
    await vi.advanceTimersByTimeAsync(0);
    stop();
    await vi.advanceTimersByTimeAsync(30000);
    expect(load).toHaveBeenCalledTimes(1);
  });
});
