import type {
  ArtifactText,
  PanelTrace,
  PanelTraceDecision,
  PanelTraceMember,
  PanelTraceProposal,
  RunPanelTraceResponse,
} from '../../api/client';
import { PANEL_SPECIALIST_NODE_PREFIX, PANEL_SYNTHESIZER_NODE_ID } from '../../engine/liveRunGraph';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function hasTraceContainers(value: unknown): value is PanelTrace {
  if (!isRecord(value) || value.version !== 1 || !Array.isArray(value.members) || !Array.isArray(value.decisions)) {
    return false;
  }
  const membersValid = value.members.every((member) =>
    isRecord(member) && Array.isArray(member.proposals) && member.proposals.every((proposal) =>
      isRecord(proposal) && Array.isArray(proposal.citations) && proposal.citations.every(isRecord)));
  const decisionsValid = value.decisions.every((decision) =>
    isRecord(decision)
    && Array.isArray(decision.adopted)
    && Array.isArray(decision.turned_down)
    && decision.turned_down.every(isRecord)
    && Array.isArray(decision.invalid_references)
    && decision.invalid_references.every(isRecord));
  return membersValid && decisionsValid;
}

function readArtifactText(value: unknown): ArtifactText | null {
  if (!isRecord(value)) return null;
  return typeof value.text === 'string'
    && typeof value.truncated === 'boolean'
    && typeof value.bytes === 'number'
    ? value as unknown as ArtifactText
    : null;
}

export function isPanelNodeId(id: string): boolean {
  return id.startsWith(PANEL_SPECIALIST_NODE_PREFIX) || id === PANEL_SYNTHESIZER_NODE_ID;
}

export function specialistMemberId(nodeId: string): string | null {
  return nodeId.startsWith(PANEL_SPECIALIST_NODE_PREFIX) && nodeId.length > PANEL_SPECIALIST_NODE_PREFIX.length
    ? nodeId.slice(PANEL_SPECIALIST_NODE_PREFIX.length)
    : null;
}

/** Keep unknown enum values intact while rejecting records without the containers the views require. */
export function readPanelTraceResponse(raw: unknown, runId: string): RunPanelTraceResponse {
  const empty: RunPanelTraceResponse = {
    run_id: runId,
    has_panel: false,
    has_trace: false,
    trace: null,
    reports: {},
    master_spec: null,
  };
  if (!isRecord(raw)) return empty;

  const responseRunId = typeof raw.run_id === 'string' ? raw.run_id : runId;
  const hasPanel = raw.has_panel === true;
  if (!hasPanel || raw.has_trace !== true || !hasTraceContainers(raw.trace)) {
    return { ...empty, run_id: responseRunId, has_panel: hasPanel };
  }

  const reports = Object.create(null) as Record<string, ArtifactText | null>;
  if (isRecord(raw.reports)) {
    for (const [memberId, value] of Object.entries(raw.reports)) {
      if (value === null) reports[memberId] = null;
      else {
        const report = readArtifactText(value);
        if (report) reports[memberId] = report;
      }
    }
  }
  return {
    run_id: responseRunId,
    has_panel: true,
    has_trace: true,
    trace: raw.trace,
    reports,
    master_spec: readArtifactText(raw.master_spec),
  };
}

export type ProposalOutcome =
  | { kind: 'adopted'; decisionId: string; topic: string }
  | { kind: 'turned_down'; decisionId: string; topic: string; reason: string }
  | { kind: 'conflict'; decisionId: string; topic: string };

export function proposalOutcomes(trace: PanelTrace): Map<string, ProposalOutcome[]> {
  const outcomes = new Map<string, ProposalOutcome[]>();
  for (const member of trace.members) {
    for (const proposal of member.proposals) outcomes.set(proposal.id, []);
  }
  for (const decision of trace.decisions) {
    for (const proposalId of decision.adopted) {
      outcomes.get(proposalId)?.push({ kind: 'adopted', decisionId: decision.id, topic: decision.topic });
    }
    for (const entry of decision.turned_down) {
      outcomes.get(entry.proposal_id)?.push({
        kind: 'turned_down',
        decisionId: decision.id,
        topic: decision.topic,
        reason: entry.reason,
      });
    }
    for (const entry of decision.invalid_references) {
      if (entry.role === 'conflict') {
        outcomes.get(entry.proposal_id)?.push({
          kind: 'conflict',
          decisionId: decision.id,
          topic: decision.topic,
        });
      }
    }
  }
  return outcomes;
}

export function orderDecisions(trace: PanelTrace): {
  disagreements: PanelTraceDecision[];
  others: PanelTraceDecision[];
} {
  return {
    disagreements: trace.decisions.filter((decision) => decision.disagreement),
    others: trace.decisions.filter((decision) => !decision.disagreement),
  };
}

export function proposalOwner(trace: PanelTrace, proposalId: string): PanelTraceMember | null {
  return trace.members.find((member) => member.proposals.some((proposal) => proposal.id === proposalId)) ?? null;
}

export function proposalsByKind(member: PanelTraceMember): Record<PanelTraceProposal['kind'], PanelTraceProposal[]> {
  const grouped: Record<PanelTraceProposal['kind'], PanelTraceProposal[]> = {
    finding: [],
    recommendation: [],
    risk: [],
  };
  for (const proposal of member.proposals) {
    if (proposal.kind === 'finding' || proposal.kind === 'recommendation' || proposal.kind === 'risk') {
      grouped[proposal.kind].push(proposal);
    }
  }
  return grouped;
}
