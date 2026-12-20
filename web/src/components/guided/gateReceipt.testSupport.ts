import type { GateReceipt } from '../../api/client';

const pass = { event_id: 12, scope: 'milestone', target_id: 'M1', command: 'npm test', exit_code: 0,
  passed: true, duration_sec: 1, created_at: 100, output_tail: '', gate_suite_id: 'new' } as const;
const failed = { ...pass, passed: false };
const old = { ...failed, event_id: 10, gate_suite_id: 'old' };
const legacy: Partial<GateReceipt> = { ...pass };
delete legacy.passed;
const olderPass = { ...old, passed: true };

export const receiptCases: [string, GateReceipt[], string, string][] = [
  ['rerun', [pass, old], 'passed', 'true'],
  ['new failure', [failed, olderPass], 'failed', 'false'],
  ['explicit failure', [failed], 'failed', 'false'],
  ['zero tests', [{ ...pass, zero_tests: true } as GateReceipt], 'failed', 'false'],
  ['zero in tail', [{ ...pass, output_tail: 'Ran 0 tests in 0.01s' }], 'failed', 'false'],
  ['missing verdict', [legacy as GateReceipt], 'unconfirmed', 'unconfirmed'],
];
