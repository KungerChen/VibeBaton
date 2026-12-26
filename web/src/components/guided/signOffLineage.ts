import type { BatonApiClient, HumanInterventions, OutlierResult, RunLineageFields, UnattendedChecklist } from '../../api/client';
import type { WorkspaceIdentity } from '../../lib/workspaceEvents';
import type { ApprovalActivityCounts } from './BriefingRunBlock';
import type { LineageRevision } from './lineageTargets';

// The workbench needs these before the sign-off page loads, so nothing here may import that page.

export function isCompletedTask(status: unknown): boolean {
  return status === 'PASSED' || status === 'COMPLETED';
}

/** One audited `review_separation_waived` event: the node, round, model and person who waived it. */
export interface WaivedAnnotation {
  node: string;
  round: number;
  model: string;
  actor: string;
}

/** The current base SHA must come from an API response, not the historical approval event. */
export interface SignOffLineage {
  unattended?: UnattendedChecklist;
  markOutlier?: () => Promise<OutlierResult>;
  reportFor?: BatonApiClient['runReportUrl'];
  status: string;
  lineage: RunLineageFields;
  rootStartSha: string | null;
  currentBaseSha: string | null;
  mergedSha: string | null;
  preMergeSha: string | null;
  chain?: LineageRevision[];
  approvalActivity?: ApprovalActivityCounts;
  waivedAnnotations?: WaivedAnnotation[];
  human_interventions?: HumanInterventions;
  /** A backend response may provide these when the base has advanced. */
  guidance?: string;
  revertCommand?: string;
}

export function stringField(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

export function eventPayload(value: unknown): Record<string, unknown> | null {
  if (typeof value === 'string') {
    try { return eventPayload(JSON.parse(value)); } catch { return null; }
  }
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}

/**
 * The run's `review_separation_waived` events in event order. Events missing a node, non-negative
 * integer round, model or actor are skipped.
 */
export function waivedAnnotations(events: readonly Record<string, unknown>[]): WaivedAnnotation[] {
  const annotations: WaivedAnnotation[] = [];
  for (const event of events) {
    if (event.kind !== 'review_separation_waived') continue;
    const payload = eventPayload(event.payload) ?? eventPayload(event.payload_json) ?? {};
    const node = stringField(payload.node_id) ?? stringField(event.task_id) ?? stringField(event.milestone_id);
    const round = payload.round ?? event.round;
    const model = stringField(payload.model_key) ?? stringField(payload.model);
    const actor = stringField(payload.actor) ?? stringField(event.actor);
    if (!node || !model || !actor || typeof round !== 'number' || !Number.isSafeInteger(round) || round < 0) continue;
    annotations.push({ node, round, model, actor });
  }
  return annotations;
}

export function signOffApprovalActivity(events: readonly Record<string, unknown>[]): ApprovalActivityCounts | undefined {
  const policy = { auto_approved: 0, policy_updated: 0, scope_deferred: 0, scope_deferred_resolved: 0 };
  let humanApprovals = 0;
  let policyApplied = 0;
  for (const event of events) {
    switch (event.kind) {
      case 'approval_policy_updated': policy.policy_updated += 1; break;
      case 'scope_deferred': policy.scope_deferred += 1; break;
      case 'scope_deferred_resolved': policy.scope_deferred_resolved += 1; break;
      case 'auto_approved': policy.auto_approved += 1; break;
      case 'final_gate_approved':
        if (event.actor === 'human') humanApprovals += 1;
        break;
      case 'human_decision':
      case 'human_resolved': {
        const payload = eventPayload(event.payload) ?? eventPayload(event.payload_json);
        if (payload?.decision !== 'approve') break;
        if (payload.source === 'policy_apply' || payload.source === 'policy') policyApplied += 1;
        else if (event.actor === 'human') humanApprovals += 1;
        break;
      }
    }
  }
  const policyHandled = policy.auto_approved + policy.scope_deferred + policyApplied;
  if (policyHandled || Object.values(policy).some((count) => count > 0)) {
    return { ...policy, human_approvals: humanApprovals, policy_auto_handled: policyHandled };
  }
  return humanApprovals ? { human_approvals: humanApprovals } : undefined;
}

/** Read the complete chain; a revision's start SHA is not the root start SHA. */
export async function loadSignOffLineage(
  source: Pick<BatonApiClient, 'getLineageRun'> & Partial<Pick<BatonApiClient, 'withRunWorkspace' | 'runReportUrl'>>,
  runId: string, workspace?: WorkspaceIdentity,
): Promise<SignOffLineage> {
  const scoped = workspace && source.withRunWorkspace?.(workspace);
  if (workspace && !scoped) throw new Error('Cannot verify the sign-off workspace.');
  const client = scoped ?? source;
  const snapshot = await client.getLineageRun(runId);
  const run = snapshot.run;
  if (!run || run.id !== runId) throw new Error('Run lineage is unavailable.');
  const lineage: RunLineageFields = {
    parent_run_id: stringField(run.parent_run_id), base_ref: stringField(run.base_ref),
    start_sha: stringField(run.start_sha), result_sha: stringField(run.result_sha),
  };
  const status = stringField(run.status) ?? '';
  const chain: LineageRevision[] = [{ runId, status, startSha: lineage.start_sha, resultSha: lineage.result_sha }];
  let rootStartSha = lineage.start_sha;
  let parentId = lineage.parent_run_id;
  let childStart = lineage.start_sha;
  const seen = new Set([runId]);
  while (parentId) {
    if (seen.has(parentId)) throw new Error('Run lineage contains a cycle.');
    seen.add(parentId);
    const parent = (await client.getLineageRun(parentId)).run;
    if (!parent || parent.id !== parentId || stringField(parent.result_sha) !== childStart
      || stringField(parent.base_ref) !== lineage.base_ref) {
      throw new Error('Run lineage does not match its parent.');
    }
    rootStartSha = stringField(parent.start_sha);
    chain.push({ runId: parentId, status: stringField(parent.status) ?? '', startSha: rootStartSha, resultSha: childStart });
    childStart = rootStartSha;
    parentId = stringField(parent.parent_run_id);
  }
  const approval = [...snapshot.events].reverse().find((event) =>
    event.kind === 'final_gate_approved' || event.kind === 'final_gate_rolled_back');
  const payload = approval?.kind === 'final_gate_approved'
    ? eventPayload(approval.payload) ?? eventPayload(approval.payload_json) : null;
  const approvalActivity = signOffApprovalActivity(snapshot.events);
  const waived = waivedAnnotations(snapshot.events);
  const { unattended } = snapshot;
  if (unattended?.actions.some(action => !seen.has(action.run_id))
    || (!unattended && snapshot.events.some(event => event.kind === 'unattended_snapshot'))) {
    throw new Error('Missing or unrelated sign-off evidence.');
  }
  return {
    status, lineage, rootStartSha, chain: chain.reverse(),
    ...(unattended && {
      unattended, reportFor: client.runReportUrl?.bind(client),
      markOutlier: workspace && scoped?.markOutlier?.bind(scoped, runId, workspace),
    }),
    // GET /runs/{id} contains historical events, but does not report the live base head.
    currentBaseSha: null,
    mergedSha: stringField(payload?.merged_commit),
    preMergeSha: stringField(payload?.pre_merge_head),
    ...(approvalActivity ? { approvalActivity } : {}),
    ...(waived.length > 0 ? { waivedAnnotations: waived } : {}),
    ...(snapshot.human_interventions !== undefined
      ? { human_interventions: snapshot.human_interventions }
      : {}),
  };
}
