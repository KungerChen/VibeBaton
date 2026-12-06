const CHECK_ORDER = [
  'verify_scope',
  'criterion_unscheduled',
  'criterion_unbound',
  'parallel_overlap',
  'empty_scope',
] as const;

export type PlanLintCheck = (typeof CHECK_ORDER)[number];

export interface PlanLintFinding {
  check: PlanLintCheck;
  severity: 'warning' | 'info';
  milestone_id: string | null;
  task_id: string | null;
  criterion_id: string | null;
  subjects: string[];
  detail: string;
}

export interface PlanLintUndetermined {
  check: PlanLintCheck;
  task_id: string | null;
  reason: string;
}

export interface PlanLintReport {
  version: number;
  plan_sha256: string;
  findings: PlanLintFinding[];
  undetermined: PlanLintUndetermined[];
  counts: { warning: number; info: number; undetermined: number };
}

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function stringOrNull(value: unknown): string | null {
  return typeof value === 'string' ? value : null;
}

function nonnegativeInteger(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
}

function isCheck(value: unknown): value is PlanLintCheck {
  return CHECK_ORDER.some((check) => check === value);
}

function parseFindings(value: unknown): PlanLintFinding[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((entry: unknown) => {
    const { check, severity, milestone_id, task_id, criterion_id, subjects, detail } = asRecord(entry);
    if (!isCheck(check) || (severity !== 'warning' && severity !== 'info')) return [];
    return [{
      check,
      severity,
      milestone_id: stringOrNull(milestone_id),
      task_id: stringOrNull(task_id),
      criterion_id: stringOrNull(criterion_id),
      subjects: Array.isArray(subjects)
        ? subjects.filter((subject: unknown): subject is string => typeof subject === 'string')
        : [],
      detail: stringOrNull(detail) ?? '',
    }];
  });
}

function parseUndetermined(value: unknown): PlanLintUndetermined[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((entry: unknown) => {
    const { check, task_id, reason } = asRecord(entry);
    if (!isCheck(check)) return [];
    return [{ check, task_id: stringOrNull(task_id), reason: stringOrNull(reason) ?? '' }];
  });
}

/** Read decoded payloads from events ordered oldest first. A recheck requires two known hashes. */
export function latestPlanLint(
  events: readonly { kind: string; payload?: unknown }[],
): { report: PlanLintReport; relinted: boolean } | null {
  const hashes = new Set<string>();
  let latest: Record<string, unknown> | undefined;
  let latestHash = '';
  for (const { kind, payload } of events) {
    if (kind !== 'plan_lint_reported') continue;
    latest = asRecord(payload);
    latestHash = stringOrNull(latest.plan_sha256) ?? '';
    if (latestHash.trim()) hashes.add(latestHash);
  }
  if (!latest) return null;

  const findings = parseFindings(latest.findings);
  const undetermined = parseUndetermined(latest.undetermined);
  const counts = asRecord(latest.counts);
  return {
    report: {
      version: nonnegativeInteger(latest.version) || 1,
      plan_sha256: latestHash,
      findings,
      undetermined,
      counts: {
        warning: nonnegativeInteger(counts.warning) ?? findings.filter(({ severity }) => severity === 'warning').length,
        info: nonnegativeInteger(counts.info) ?? findings.filter(({ severity }) => severity === 'info').length,
        undetermined: nonnegativeInteger(counts.undetermined) ?? undetermined.length,
      },
    },
    relinted: hashes.size > 1,
  };
}

/** Group checks with findings in display order, preserving the order within each check. */
export function groupFindingsByCheck(report: PlanLintReport): { check: PlanLintCheck; findings: PlanLintFinding[] }[] {
  return CHECK_ORDER
    .map((check) => ({ check, findings: report.findings.filter((finding) => finding.check === check) }))
    .filter(({ findings }) => findings.length > 0);
}
