import type { RollbackMode } from '../../api/client';

export interface LineageRevision {
  runId: string;
  status: string;
  startSha: string | null;
  resultSha: string | null;
}

export interface LineageTargetInput {
  runId: string;
  status: string;
  /** Root first, viewed revision last. */
  chain: readonly LineageRevision[];
  children: readonly string[];
  baseRef: string | null;
  rootStartSha: string | null;
  mergedSha: string | null;
  preMergeSha: string | null;
  currentBaseSha: string | null;
  readOnly: boolean;
  baseMoved: boolean;
}

type TargetKind = 'original_base' | 'previous_revision' | 'middle' | 'current' | 'pre_merge' | 'child';
type DisabledReason = 'read_only' | 'merged' | 'not_settled' | 'middle' | 'sha_missing' | 'current' | 'base_moved' | 'newer';

export interface TimeMachineTarget {
  key: string;
  kind: TargetKind;
  runId: string | null;
  toSha: string | null;
  mode: RollbackMode | null;
  selectable: boolean;
  reason: DisabledReason | null;
}

export interface RollbackPreview {
  mode: RollbackMode;
  branch: string;
  fromSha: string | null;
  toSha: string;
  dropped: readonly string[];
  kept: readonly string[];
  rfcCompareRunId: string | null;
}

function makeTarget(
  kind: TargetKind, runId: string | null, toSha: string | null, reason: DisabledReason | null,
  candidate: RollbackMode | null = null,
): TimeMachineTarget {
  const mode = reason ? null : candidate;
  const key = runId !== null ? `run:${runId}` : kind === 'original_base' ? 'base' : kind;
  return { key, kind, runId, toSha, mode, selectable: mode !== null, reason };
}

export function lineageTargets(input: LineageTargetInput): TimeMachineTarget[] {
  const { chain, status, readOnly, rootStartSha, mergedSha, preMergeSha, currentBaseSha } = input;
  const current = chain.at(-1);
  const ancestors = chain.slice(0, -1);

  function unmergedReason(toSha: string | null, middle = false): DisabledReason | null {
    if (readOnly) return 'read_only';
    if (status === 'COMPLETED') return 'merged';
    if (status !== 'READY_FOR_FINAL_GATE' && status !== 'PAUSED') return 'not_settled';
    if (middle) return 'middle';
    return toSha ? null : 'sha_missing';
  }

  const targets = [makeTarget('original_base', null, rootStartSha, unmergedReason(rootStartSha), 'abandon_all')];
  for (const [index, revision] of ancestors.entries()) {
    if (index === ancestors.length - 1) {
      const toSha = current?.startSha ?? null;
      targets.push(makeTarget('previous_revision', revision.runId, toSha, unmergedReason(toSha), 'revert_revision'));
    } else {
      targets.push(makeTarget('middle', revision.runId, revision.resultSha, unmergedReason(revision.resultSha, true)));
    }
  }
  targets.push(makeTarget('current', current?.runId ?? input.runId, current?.resultSha ?? null,
    readOnly ? 'read_only' : 'current'));

  if (status === 'COMPLETED' || mergedSha || preMergeSha) {
    const baseMoved = input.baseMoved || (currentBaseSha && mergedSha
      && currentBaseSha.toLowerCase() !== mergedSha.toLowerCase());
    const reason = readOnly ? 'read_only' : baseMoved ? 'base_moved'
      : !preMergeSha || !mergedSha ? 'sha_missing' : status !== 'COMPLETED' ? 'not_settled' : null;
    targets.push(makeTarget('pre_merge', null, preMergeSha, reason, 'undo'));
  }

  for (const childId of input.children) {
    targets.push(makeTarget('child', childId, null, readOnly ? 'read_only' : 'newer'));
  }
  return targets;
}

export function rollbackPreview(target: TimeMachineTarget, input: LineageTargetInput): RollbackPreview | null {
  const { mode, toSha } = target;
  if (!target.selectable || !mode || !toSha) return null;
  if (mode === 'undo') {
    return {
      mode, branch: input.baseRef || 'main', fromSha: input.mergedSha, toSha,
      dropped: [], kept: [input.runId], rfcCompareRunId: null,
    };
  }

  const ancestors = input.chain.slice(0, -1).map((revision) => revision.runId);
  const revertRevision = mode === 'revert_revision';
  return {
    mode, branch: `baton/runs/${input.runId}`, fromSha: input.chain.at(-1)?.resultSha ?? null, toSha,
    dropped: revertRevision ? [input.runId] : [...ancestors, input.runId],
    kept: revertRevision ? ancestors : [],
    rfcCompareRunId: revertRevision ? target.runId : null,
  };
}
