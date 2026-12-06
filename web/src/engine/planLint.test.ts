import { assert, describe, expect, test } from 'vitest';
import { MESSAGES } from '../i18n/messages';
import { groupFindingsByCheck, latestPlanLint, type PlanLintReport } from './planLint';

const initialReport: PlanLintReport = {
  version: 1,
  plan_sha256: 'a'.repeat(64),
  findings: [
    {
      check: 'parallel_overlap',
      severity: 'warning',
      milestone_id: 'M1',
      task_id: 'M1-T01',
      criterion_id: null,
      subjects: ['src/shared.py'],
      detail: "The task's allowed paths overlap with parallel task M1-T02.",
    },
    {
      check: 'empty_scope',
      severity: 'warning',
      milestone_id: 'M1',
      task_id: 'M1-T03',
      criterion_id: null,
      subjects: [],
      detail: 'An empty allowed_paths list permits edits anywhere in the repository.',
    },
    {
      check: 'criterion_unbound',
      severity: 'info',
      milestone_id: null,
      task_id: null,
      criterion_id: 'AC-2',
      subjects: [],
      detail: 'The criterion has no command binding.',
    },
    {
      check: 'verify_scope',
      severity: 'warning',
      milestone_id: 'M1',
      task_id: 'M1-T02',
      criterion_id: null,
      subjects: ['tests/test_routes.py'],
      detail: 'The command references existing tests outside the allowed paths.',
    },
    {
      check: 'criterion_unscheduled',
      severity: 'warning',
      milestone_id: null,
      task_id: null,
      criterion_id: 'AC-1',
      subjects: ['python -m unittest tests.test_routes'],
      detail: 'The criterion is bound to unscheduled verification commands.',
    },
  ],
  undetermined: [{ check: 'verify_scope', task_id: 'M1-T04', reason: 'discover_command' }],
  counts: { warning: 4, info: 1, undetermined: 1 },
};

const updatedReport: PlanLintReport = {
  version: 1,
  plan_sha256: 'b'.repeat(64),
  findings: [],
  undetermined: [],
  counts: { warning: 0, info: 0, undetermined: 0 },
};

function reported(payload: unknown) {
  return { kind: 'plan_lint_reported', payload };
}

describe('latestPlanLint', () => {
  test('returns null without a report event', () => {
    expect(latestPlanLint([])).toBeNull();
    expect(latestPlanLint([{ kind: 'plan_lint_failed' }])).toBeNull();
  });

  test('projects a report into counts and ordered groups with overview labels', () => {
    const result = latestPlanLint([reported(initialReport)]);
    assert(result);
    expect(result).toEqual({ report: initialReport, relinted: false });

    const [parallelOverlap, emptyScope, criterionUnbound, verifyScope, criterionUnscheduled] = initialReport.findings;
    const groups = groupFindingsByCheck(result.report);
    expect(groups).toEqual([
      { check: 'verify_scope', findings: [verifyScope] },
      { check: 'criterion_unscheduled', findings: [criterionUnscheduled] },
      { check: 'criterion_unbound', findings: [criterionUnbound] },
      { check: 'parallel_overlap', findings: [parallelOverlap] },
      { check: 'empty_scope', findings: [emptyScope] },
    ]);

    const { checks } = MESSAGES.en.guided.relay.overview.planLint;
    expect(groups.map(({ check }) => checks[check])).toEqual([
      'Verify command outside the whitelist',
      'Bound command not scheduled',
      'Criterion not bound',
      'Parallel task whitelists overlap',
      'Empty whitelist',
    ]);
  });

  test('returns only the latest report and marks a different plan hash as rechecked', () => {
    expect(latestPlanLint([reported(initialReport), reported(updatedReport), { kind: 'plan_lint_failed' }]))
      .toEqual({ report: updatedReport, relinted: true });
  });

  test('keeps the latest report for equal hashes without marking it as rechecked', () => {
    const sameHashReport = { ...updatedReport, plan_sha256: initialReport.plan_sha256 };
    expect(latestPlanLint([reported(initialReport), reported(sameHashReport)]))
      .toEqual({ report: sameHashReport, relinted: false });
  });

  test('marks a report as rechecked after returning to an earlier plan hash', () => {
    expect(latestPlanLint([reported(initialReport), reported(updatedReport), reported(initialReport)]))
      .toEqual({ report: initialReport, relinted: true });
  });

  test('derives missing counts from the findings and undetermined lists', () => {
    const { version, plan_sha256, findings, undetermined } = initialReport;
    expect(latestPlanLint([reported({ version, plan_sha256, findings, undetermined })]))
      .toEqual({ report: initialReport, relinted: false });
  });

  test('treats non-array lists as empty', () => {
    const result = latestPlanLint([reported({
      plan_sha256: updatedReport.plan_sha256,
      findings: { check: 'verify_scope' },
      undetermined: 'unknown',
      counts: 'unknown',
    })]);
    assert(result);
    expect(result).toEqual({ report: updatedReport, relinted: false });
    expect(groupFindingsByCheck(result.report)).toEqual([]);
  });

  test.each([{ payload: undefined }, { payload: null }, { payload: [] }, { payload: 'invalid' }])(
    'keeps the latest report slot for a malformed payload ($payload)',
    ({ payload }) => {
      expect(latestPlanLint([reported(initialReport), reported(payload)]))
        .toEqual({ report: { ...updatedReport, plan_sha256: '' }, relinted: false });
    },
  );

  test('normalizes malformed rows and preserves valid supplied counts', () => {
    const result = latestPlanLint([reported({
      plan_sha256: 42,
      findings: [
        null,
        { check: 'unknown_check', severity: 'warning' },
        { check: 'verify_scope', severity: 'invalid' },
        { check: 'verify_scope', severity: 'warning', task_id: 12, subjects: 'tests/test_routes.py' },
        { check: 'criterion_unbound', severity: 'info', subjects: [42, 'AC-2'] },
      ],
      undetermined: [null, { check: 'verify_scope', task_id: false, reason: 'ambiguous_module' }],
      counts: { warning: 0, info: 'invalid', undetermined: -1 },
    })]);
    assert(result);
    expect(result.report).toEqual({
      version: 1,
      plan_sha256: '',
      findings: [
        { check: 'verify_scope', severity: 'warning', milestone_id: null, task_id: null, criterion_id: null,
          subjects: [], detail: '' },
        { check: 'criterion_unbound', severity: 'info', milestone_id: null, task_id: null, criterion_id: null,
          subjects: ['AC-2'], detail: '' },
      ],
      undetermined: [{ check: 'verify_scope', task_id: null, reason: 'ambiguous_module' }],
      counts: { warning: 0, info: 1, undetermined: 1 },
    });
  });
});
