import { assert, describe, expect, test } from 'vitest';
import type { DiagnosisFacts, DiagnosisRecommendedAction, RunDiagnosisEntry } from '../../api/diagnosis';
import { MESSAGES } from '../../i18n/messages';
import {
  currentDiagnosis, failedTaskSummary, primaryFailureAction, retryRequestFor, type FailureActionPlan,
} from './failureDiagnosis';

function facts(exitCodes: (number | null)[] = [1, 1, 1], extra: Partial<DiagnosisFacts['failed_tasks'][number]> = {}): DiagnosisFacts {
  return {
    run: { status: 'FAILED', mode: 'overnight', summary: 'Milestone M1 failed.', created_at: 1, finished_at: 2, has_guided_session: false },
    milestones: [{ milestone_id: 'M1', status: 'FAILED' }],
    tasks: [{ task_id: 'M1-T02', status: 'FAILED' }],
    failed_tasks: [{
      task_id: 'M1-T02', allowed_paths: ['src/vibebaton/web_server.py'], verify_cmd: 'python -m unittest', attempts: 3,
      executions: [
        { model: 'codex_sub:gpt-6.2-sol@max', duration_sec: 1043.5, cost_usd: null },
        { model: 'codex_sub:gpt-6.2-sol@max', duration_sec: 729.6, cost_usd: null },
        { model: 'codex_sub:gpt-6.2-sol@max', duration_sec: 476.6, cost_usd: null },
      ],
      gate_receipts: exitCodes.map((exit_code) => ({ exit_code, duration_sec: 30 })),
      last_error: 'Gate failed.', out_of_scope_tests: ['tests/test_web_server.py'], ...extra,
    }],
    gate_timeout_sec: 1800,
    failure_epoch: 0,
  };
}

function diagnosis(category: RunDiagnosisEntry['category'], action: DiagnosisRecommendedAction | null = null,
  extra: Partial<RunDiagnosisEntry> = {}): RunDiagnosisEntry {
  return {
    diagnosis_id: 'd1', trigger: 'auto', status: 'completed', category, recommended_action: action, heterogeneous: true,
    superseded: false, target: 'agy_sub:gemini-4-carbon@medium', created_at: 3, ...extra,
  };
}

const SCOPE: DiagnosisRecommendedAction = {
  kind: 'retry_with_scope', task_id: 'M1-T02', add_paths: ['tests/test_web_server.py'], note: 'Update the pinned key set.',
};
const TIMEOUT: DiagnosisRecommendedAction = { kind: 'retry_with_gate_timeout', task_id: 'M1-T02', gate_timeout_sec: 3600, note: null };

function plan(primary: FailureActionPlan['primary'], secondary: FailureActionPlan['secondary']) {
  return { primary, secondary };
}

describe('primaryFailureAction', () => {
  test('without a usable diagnosis the primary action is retry, with diagnose, replan and later beside it', () => {
    const withSession = plan('retry', ['diagnose', 'replan', 'later']);
    const withoutSession = plan('retry', ['diagnose', 'later']);
    expect(primaryFailureAction(null, null, true)).toMatchObject(withSession);
    expect(primaryFailureAction(null, facts(), false)).toMatchObject(withoutSession);
    // A diagnosis that exists but cannot drive an action also offers its view.
    for (const entry of [
      diagnosis(null, null, { status: 'running' }),
      diagnosis(null, null, { status: 'failed', reason: 'read_only_violation' }),
      diagnosis(null, null, { status: 'failed', reason: 'interrupted' }),
      diagnosis('undetermined'),
      diagnosis('deterministic', SCOPE, { superseded: true }),
    ]) {
      expect(primaryFailureAction(entry, facts(), true), JSON.stringify(entry))
        .toEqual({ ...plan('retry', ['diagnose', 'replan', 'view_diagnosis', 'later']), executable: null });
      expect(primaryFailureAction(entry, facts(), false).secondary).not.toContain('replan');
    }
  });

  test('a transient failure keeps retry as the primary action', () => {
    expect(primaryFailureAction(diagnosis('transient', { kind: 'retry', note: 'Flaky network.' }), facts(), true))
      .toEqual({ ...plan('retry', ['retry_with_note', 'view_diagnosis', 'later']), executable: null });
  });

  test('a transient timeout with a valid suggestion makes the timeout retry primary', () => {
    const entry = diagnosis('transient', TIMEOUT);
    expect(primaryFailureAction(entry, facts([1, 124]), false))
      .toEqual({ ...plan('retry_with_gate_timeout', ['retry', 'retry_with_note', 'view_diagnosis', 'later']), executable: TIMEOUT });
    // The last receipt must be a timeout, and the value must be within the cap.
    expect(primaryFailureAction(entry, facts([124, 1]), false).primary).toBe('retry');
    expect(primaryFailureAction(diagnosis('transient', { ...TIMEOUT, gate_timeout_sec: 7201 }), facts([124]), false).primary).toBe('retry');
    expect(primaryFailureAction(diagnosis('transient', { ...TIMEOUT, gate_timeout_sec: null }), facts([124]), false).primary).toBe('retry');
    expect(primaryFailureAction(entry, null, false).primary).toBe('retry');
    // The server takes only a whole number above the timeout in force (`facts.gate_timeout_sec`).
    expect(primaryFailureAction(diagnosis('transient', { ...TIMEOUT, gate_timeout_sec: 3600.5 }), facts([124]), false).primary)
      .toBe('retry');
    expect(primaryFailureAction(diagnosis('transient', { ...TIMEOUT, gate_timeout_sec: 1800 }), facts([124]), false).primary)
      .toBe('retry');
    expect(primaryFailureAction(entry, { ...facts([124]), gate_timeout_sec: 3600 }, false).primary).toBe('retry');
    expect(primaryFailureAction(entry, { ...facts([124]), gate_timeout_sec: 2400 }, false).primary).toBe('retry_with_gate_timeout');
    expect(primaryFailureAction(diagnosis('transient', { ...TIMEOUT, task_id: 'missing' }), facts([124]), false).executable).toBeNull();
  });

  test('a deterministic failure with a valid scope suggestion makes the scope retry primary', () => {
    expect(primaryFailureAction(diagnosis('deterministic', SCOPE), facts(), true))
      .toEqual({ ...plan('retry_with_scope', ['retry', 'replan', 'view_diagnosis', 'later']), executable: SCOPE });
    expect(primaryFailureAction(diagnosis('deterministic', SCOPE), facts(), false))
      .toEqual({ ...plan('retry_with_scope', ['retry', 'view_diagnosis', 'later']), executable: SCOPE });
  });

  test('a deterministic retry note joins the secondary actions', () => {
    const note: DiagnosisRecommendedAction = { kind: 'retry', note: 'Update the pinned key set.' };
    expect(primaryFailureAction(diagnosis('deterministic', note), facts(), true))
      .toEqual({ ...plan('replan', ['retry', 'retry_with_note', 'view_diagnosis', 'later']), executable: null });
    expect(primaryFailureAction(diagnosis('deterministic', note), facts(), false))
      .toEqual({ ...plan('view_diagnosis', ['retry', 'retry_with_note', 'later']), executable: null });
    // An absent or whitespace-only note leaves the panel without a note retry.
    for (const empty of [null, '', '   ']) {
      for (const session of [true, false]) {
        expect(primaryFailureAction(diagnosis('deterministic', { kind: 'retry', note: empty }), facts(), session).secondary)
          .not.toContain('retry_with_note');
      }
    }
  });

  test('a deterministic failure without an executable suggestion offers replan with a session, else the diagnosis', () => {
    const invalid: DiagnosisRecommendedAction[] = [
      { ...SCOPE, add_paths: [] },
      { ...SCOPE, add_paths: Array.from({ length: 11 }, (_, index) => `tests/t${index}.py`) },
      { ...SCOPE, task_id: 'M9-T09' },
      { ...SCOPE, task_id: null },
      TIMEOUT,
      { kind: 'stop_and_replan' },
      { kind: 'none' },
    ];
    for (const action of [null, ...invalid]) {
      expect(primaryFailureAction(diagnosis('deterministic', action), facts([124]), true), JSON.stringify(action))
        .toEqual({ ...plan('replan', ['retry', 'view_diagnosis', 'later']), executable: null });
      expect(primaryFailureAction(diagnosis('deterministic', action), facts([124]), false), JSON.stringify(action))
        .toEqual({ ...plan('view_diagnosis', ['retry', 'later']), executable: null });
    }
  });

  test('every plan names each action once', () => {
    const cases: [RunDiagnosisEntry | null, boolean][] = [
      [null, true], [diagnosis('transient', TIMEOUT), true], [diagnosis('deterministic', SCOPE), true], [diagnosis('deterministic'), false],
    ];
    for (const [entry, session] of cases) {
      const { primary, secondary } = primaryFailureAction(entry, facts([124]), session);
      expect(new Set([primary, ...secondary]).size).toBe(secondary.length + 1);
    }
  });
});

describe('retryRequestFor', () => {
  test('carries the diagnosis, a fresh key and the exact effects shown in the confirmation', () => {
    expect(retryRequestFor('retry_with_scope', diagnosis('deterministic', SCOPE), '', 'k1')).toEqual({
      diagnosis_id: 'd1', idempotency_key: 'k1', scope_extension: { task_id: 'M1-T02', add_paths: ['tests/test_web_server.py'] },
      note: 'Update the pinned key set.', note_source: 'diagnosis',
    });
    expect(retryRequestFor('retry_with_gate_timeout', diagnosis('transient', TIMEOUT), '', 'k2')).toEqual({
      diagnosis_id: 'd1', idempotency_key: 'k2', gate_timeout_sec: 3600,
    });
  });

  test('a note is the diagnosis\'s only while it is left unchanged', () => {
    const entry = diagnosis('transient', { kind: 'retry', note: 'Flaky network.' });
    expect(retryRequestFor('retry_with_note', entry, ' Flaky network. ', 'k3')).toEqual({
      diagnosis_id: 'd1', idempotency_key: 'k3', note: 'Flaky network.', note_source: 'diagnosis',
    });
    expect(retryRequestFor('retry_with_note', entry, 'Use the mirror.', 'k4')).toEqual({
      diagnosis_id: 'd1', idempotency_key: 'k4', note: 'Use the mirror.', note_source: 'human',
    });
  });

  test('never sends a field the server would reject: no empty task, no zero timeout, no empty note', () => {
    const cases: [Parameters<typeof retryRequestFor>[0], DiagnosisRecommendedAction | null, string][] = [
      ['retry_with_scope', { ...SCOPE, task_id: null }, ''],
      ['retry_with_scope', { ...SCOPE, task_id: ' ' }, ''],
      ['retry_with_scope', { ...SCOPE, add_paths: [] }, ''],
      ['retry_with_scope', { ...SCOPE, add_paths: null }, ''],
      ['retry_with_scope', null, ''],
      ['retry_with_gate_timeout', { ...TIMEOUT, gate_timeout_sec: null }, ''],
      ['retry_with_gate_timeout', { ...TIMEOUT, gate_timeout_sec: 0 }, ''],
      ['retry_with_gate_timeout', { ...TIMEOUT, gate_timeout_sec: 3600.5 }, ''],
      ['retry_with_gate_timeout', null, ''],
      ['retry_with_note', { kind: 'retry', note: null }, '  '],
    ];
    for (const [action, suggested, note] of cases) {
      expect(retryRequestFor(action, diagnosis('deterministic', suggested), note, 'k'), `${action} ${JSON.stringify(suggested)}`).toBeNull();
    }
    // A diagnosis note always travels with its diagnosis_id, and absent fields are left out rather than sent empty.
    const keys = ['diagnosis_id', 'gate_timeout_sec', 'idempotency_key', 'note', 'note_source', 'scope_extension'];
    for (const request of [
      retryRequestFor('retry_with_scope', diagnosis('deterministic', { ...SCOPE, note: null }), '', 'k5'),
      retryRequestFor('retry_with_gate_timeout', diagnosis('transient', { ...TIMEOUT, note: 'Slow runner.' }), '', 'k6'),
      retryRequestFor('retry_with_note', diagnosis('transient', { kind: 'retry', note: 'Flaky.' }), 'Flaky.', 'k7'),
    ]) {
      assert(request);
      expect(Object.keys(request).every((key) => keys.includes(key))).toBe(true);
      expect(Object.values(request).every((value) => value !== undefined && value !== null && value !== '' && value !== 0)).toBe(true);
      if (request.note_source === 'diagnosis') expect(request.diagnosis_id).toBe('d1');
    }
    expect(retryRequestFor('retry_with_scope', diagnosis('deterministic', { ...SCOPE, note: null }), '', 'k5')).toEqual({
      diagnosis_id: 'd1', idempotency_key: 'k5', scope_extension: { task_id: 'M1-T02', add_paths: ['tests/test_web_server.py'] },
    });
  });
});

describe('diagnosis copy', () => {
  function strings(value: unknown, path: string, out: [string, string][] = []): [string, string][] {
    if (typeof value === 'string') out.push([path, value]);
    else if (typeof value === 'function') out.push([`${path}()`, String(value(1, 'abc123'))], [`${path}(2)`, String(value(2, 'abc123'))]);
    else if (value && typeof value === 'object') for (const [key, entry] of Object.entries(value)) strings(entry, `${path}.${key}`, out);
    return out;
  }

  test('both locales have the same keys; English is ASCII in sentence case and Chinese has Han text', () => {
    const en = strings(MESSAGES.en.guided.m3.diagnosis, 'diagnosis');
    const zh = strings(MESSAGES.zh.guided.m3.diagnosis, 'diagnosis');
    expect(zh.map(([path]) => path)).toEqual(en.map(([path]) => path));
    for (const [path, text] of en) {
      expect(text, path).toMatch(/^[A-Z][\x20-\x7E]*$/);
      for (const sentence of text.split(/(?<=[.!?]) /)) expect(sentence, path).toMatch(/^[A-Z][^A-Z]*$/);
    }
    for (const [path, text] of zh) expect(text, path).toMatch(/\p{Script=Han}/u);
  });

  test('the failed copy keeps its keys', () => {
    expect(Object.keys(MESSAGES.en.guided.m3.failed).sort()).toEqual([
      'decisionTitle', 'description', 'details', 'later', 'noDetails', 'replan', 'replanHint', 'retry', 'retryHint', 'stopping', 'title',
    ]);
  });
});

describe('reading the response', () => {
  test('the current diagnosis is the one current_id names, else the latest', () => {
    const first = diagnosis('transient');
    const second = diagnosis('deterministic', null, { diagnosis_id: 'd2' });
    expect(currentDiagnosis({ diagnoses: [first, second], current_id: 'd1' })).toBe(first);
    expect(currentDiagnosis({ diagnoses: [first, second], current_id: null })).toBe(second);
    expect(currentDiagnosis({ diagnoses: [], current_id: null })).toBeNull();
    expect(currentDiagnosis(null)).toBeNull();
  });

  test('the summary facts come from the fact pack only', () => {
    expect(failedTaskSummary(facts([1, 124, 1]))).toEqual({
      taskId: 'M1-T02', moreTasks: 0, attempts: 3, durationSec: 1043.5 + 729.6 + 476.6, lastExitCode: 1,
    });
    const two = facts([]);
    two.failed_tasks.push({ ...two.failed_tasks[0], task_id: 'M1-T03' });
    expect(failedTaskSummary(two)).toMatchObject({ taskId: 'M1-T02', moreTasks: 1, lastExitCode: null });
    expect(failedTaskSummary(two, 'missing')).toBeNull();
    expect(failedTaskSummary({ ...two, failed_tasks: [] })).toBeNull();
    expect(failedTaskSummary(null)).toBeNull();
  });
});
