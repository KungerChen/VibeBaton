import type { GateCommandResult } from '../../api/client';

type Gate = Partial<GateCommandResult> & {
  event_id?: number; index?: number; scope?: string; target_id?: string; gate_suite_id?: string;
  candidate?: { candidate_id?: string; candidate_sha?: string };
  zero_tests?: boolean;
};
export type Verdict = 'passed' | 'failed' | 'unconfirmed';

// Match evidence.zero_tests, including older receipts that only carry the output.
const zeroTests = /^\s*(?:=+\s*)?(?:ran 0 tests?|no tests ran|collected 0 items|(?:[#\u2139]\s*)?tests\s+0(?=\s|$)|tests:\s*0\s+total|no test files found|no tests found)\b|^1\.\.0(?:[ \t]+#.*)?[ \t]*\r?$/im;

export function verdict(gate?: Gate | null): Verdict {
  if (!gate) return 'unconfirmed';
  if (gate.passed === false || gate.environment_error != null || gate.zero_tests
    || (Number.isInteger(gate.exit_code) && gate.exit_code !== 0)
    || [gate.output_tail, gate.stdout, gate.stderr].some(text =>
      typeof text === 'string' && zeroTests.test(text.replace(/\x1b\[[0-9;]*m/g, '')))) return 'failed';
  return gate.passed === true && gate.exit_code === 0 ? 'passed' : 'unconfirmed';
}

export function unconfirmed(locale: string) {
  return locale === 'zh' ? '未确认' : 'Unconfirmed';
}

export function receiptDetail(gate: Gate, copy: { couldNotRun: (reason: string) => string; exitCode: (code: number) => string }) {
  if (gate.environment_error) return copy.couldNotRun(gate.environment_error);
  return typeof gate.exit_code === 'number' ? copy.exitCode(gate.exit_code) : '—';
}

export function receiptView(gate: Gate, locale: string) {
  const state = verdict(gate);
  const passed = state === 'passed';
  const flag = state === 'unconfirmed' ? state : passed;
  const label = state === 'unconfirmed' ? unconfirmed(locale)
    : locale === 'zh' ? (passed ? '通过' : '未通过') : (passed ? 'Passed' : 'Failed');
  return { flag, label, suffix: state === 'unconfirmed' ? state : passed ? 'pass' : 'fail' };
}

const target = (g: Gate) => JSON.stringify([g.scope, g.target_id]);

function sameRound(a: Gate, b: Gate) {
  return a.gate_suite_id === b.gate_suite_id && a.candidate?.candidate_id === b.candidate?.candidate_id
    && a.candidate?.candidate_sha === b.candidate?.candidate_sha;
}

export function closesGate(r: Gate, start: Gate) {
  return r.scope === start.scope && r.target_id === start.target_id && Number(r.event_id) > Number(start.event_id)
    && sameRound(r, start) && (r.index == null || r.index === start.index);
}

// Event order, not transport order. Legacy receipts supersede only the same command.
// Unnumbered merge results already form one batch, even for repeated commands.
function currentGates<T extends Gate>(gates: readonly T[]): T[] {
  const newest = new Map<string, T>();
  const seen = new Set<string>();
  return [...gates].sort((a, b) => (b?.event_id ?? 0) - (a?.event_id ?? 0)).filter(g => {
    if (g?.event_id == null) return true;
    const key = target(g);
    const last = newest.get(key);
    if (!last) newest.set(key, g);
    else if (!sameRound(last, g)) return false;
    if (g.gate_suite_id) return true;
    const command = key + g.command;
    if (seen.has(command)) return false;
    seen.add(command);
    return true;
  });
}

export function gateResult(gates: readonly Gate[]): Verdict {
  const states = currentGates(gates).map(verdict);
  if (states.includes('failed')) return 'failed';
  return states.length && !states.includes('unconfirmed') ? 'passed' : 'unconfirmed';
}

export function receiptHistory<T extends Gate>(receipts: readonly T[], locale: string) {
  const current = new Set(currentGates(receipts));
  return receipts.map(receipt => {
    const view = receiptView(receipt, locale);
    const history = current.has(receipt) ? '' : locale === 'zh' ? '历史 · ' : 'History · ';
    return { receipt, ...view, history, label: history + view.label };
  });
}
