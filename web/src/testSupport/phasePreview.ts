import type { UnattendedPreview } from '../api/client';

export function phasePreview(workspace: UnattendedPreview['workspace'], enabled: boolean, confirmation: string): UnattendedPreview {
  const limit = { warn: 3, stop: 6 };
  const coverage = { reported: 0, total: 0 };
  return {
    workspace, confirmation, settings: { enabled, confirm_node_budget: true, use_recommended_limits: false },
    approval_policy: { preset: 'smart_guard', gates: ['milestone_amendment', 'final_merge'] }, pause_after_plan: false,
    limits: { invocations: limit, model_minutes: limit, reported_cost_usd: limit, rework: limit },
    usage: { invocations: 0, model_minutes: 0, reported_cost_usd: 0, rework: 0 },
    remaining: { invocations: 6, model_minutes: 6, reported_cost_usd: 6, rework: 6 },
    coverage, history_coverage: coverage,
  };
}
