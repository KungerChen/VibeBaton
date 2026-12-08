import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { GateLiveLog, GateReceipt } from '../../api/client';
import { formatDurationSec } from '../../engine/liveClock';
import { GateActivity, LiveGateView, pollGateLog, runningGate, testSummary } from './GateActivity';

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

describe('runningGate', () => {
  test('finds the newest start of this target that no later receipt closed', () => {
    const events = [started(1, 'milestone', 'M1'), started(2, 'milestone', 'M1', 2, 2), started(3, 'task', 'M1')];
    expect(runningGate(events, [], 'milestone', 'M1')).toMatchObject({ event_id: 2, index: 2, total: 2 });
    expect(runningGate(events, [receipt(4, 'M1')], 'milestone', 'M1')).toBeNull();
    expect(runningGate(events, [receipt(4, 'M2')], 'milestone', 'M1')).toMatchObject({ event_id: 2 });
    expect(runningGate(events, null, 'milestone', 'M9')).toBeNull();
  });
});

describe('testSummary', () => {
  test('reads the closing unittest lines', () => {
    expect(testSummary('....\n------\nRan 1686 tests in 1657.348s\n\nFAILED (errors=2, skipped=10)\n'))
      .toBe('Ran 1686 tests in 1657.348s · FAILED (errors=2, skipped=10)');
    expect(testSummary('Ran 3 tests in 0.1s\n\nOK\n')).toBe('Ran 3 tests in 0.1s · OK');
    expect(testSummary('npm run build ok')).toBeNull();
  });
});

describe('GateActivity', () => {
  test('lists this target\'s receipts newest first with the test summary', () => {
    const html = renderToStaticMarkup(createElement(GateActivity, {
      runId: 'r', scope: 'milestone', targetId: 'M1', events: [], active: false, locale: 'zh',
      receipts: [receipt(5, 'M1', 0, 'Ran 1686 tests in 1787.2s\n\nOK'), receipt(9, 'M1', 1), receipt(7, 'M2')],
    }));
    expect(html.indexOf('gate-9')).toBeLessThan(html.indexOf('gate-5'));
    expect(html).not.toContain('gate-7');
    expect(html).toContain('Ran 1686 tests in 1787.2s · OK');
    expect(html).toContain('未通过');
  });

  test('a startup failure names its reason instead of the exit code, while a normal 127 failure keeps it', () => {
    const reason = 'PermissionError: Access is denied';
    const html = renderToStaticMarkup(createElement(GateActivity, {
      runId: 'r', scope: 'milestone', targetId: 'M1', events: [], active: false, locale: 'en',
      receipts: [receipt(11, 'M1', 127), { ...receipt(12, 'M1', 127), environment_error: reason }],
    }));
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
    const html = renderToStaticMarkup(createElement(GateActivity, {
      runId: 'r', scope: 'milestone', targetId: 'M1', events: [started(1, 'milestone', 'M1')], receipts: [],
      active: false, locale: 'en',
    }));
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
