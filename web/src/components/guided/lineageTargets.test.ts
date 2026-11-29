import { assert, describe, expect, test } from 'vitest';
import {
  lineageTargets,
  rollbackPreview,
  type LineageTargetInput,
  type TimeMachineTarget,
} from './lineageTargets';

const SHA_BASE = 'a'.repeat(40);
const SHA_R1 = 'b'.repeat(40);
const SHA_R2 = 'c'.repeat(40);
const SHA_R3 = 'd'.repeat(40);
const SHA_MERGED = 'e'.repeat(40);
const SHA_MOVED = 'f'.repeat(40);

function baseInput(overrides: Partial<LineageTargetInput> = {}): LineageTargetInput {
  return {
    runId: 'r1',
    status: 'READY_FOR_FINAL_GATE',
    chain: [{ runId: 'r1', status: 'READY_FOR_FINAL_GATE', startSha: SHA_BASE, resultSha: SHA_R1 }],
    children: [],
    baseRef: 'main',
    rootStartSha: SHA_BASE,
    mergedSha: null,
    preMergeSha: null,
    currentBaseSha: SHA_BASE,
    readOnly: false,
    baseMoved: false,
    ...overrides,
  };
}

function assertTargetInvariants(targets: TimeMachineTarget[]) {
  const selectableModes: string[] = [];
  for (const target of targets) {
    expect(target.selectable).toBe(target.mode !== null);
    if (target.selectable) {
      expect(target.reason).toBeNull();
      expect(target.toSha).toBeTruthy();
      selectableModes.push(target.mode!);
    }
  }
  expect(new Set(selectableModes).size).toBe(selectableModes.length);
}

describe('lineageTargets', () => {
  test('root run allows only original_base (abandon_all) while current is marked current', () => {
    const input = baseInput();
    const targets = lineageTargets(input);
    assertTargetInvariants(targets);

    const base = targets.find((t) => t.key === 'base');
    const current = targets.find((t) => t.key === 'run:r1');
    expect(base).toEqual({
      key: 'base',
      kind: 'original_base',
      runId: null,
      toSha: SHA_BASE,
      mode: 'abandon_all',
      selectable: true,
      reason: null,
    });
    expect(current).toEqual({
      key: 'run:r1',
      kind: 'current',
      runId: 'r1',
      toSha: SHA_R1,
      mode: null,
      selectable: false,
      reason: 'current',
    });
    expect(targets.filter((t) => t.selectable)).toHaveLength(1);
  });

  test('2-level revision allows both original_base (abandon_all) and previous_revision (revert_revision)', () => {
    const input = baseInput({
      runId: 'r2',
      chain: [
        { runId: 'r1', status: 'SUPERSEDED', startSha: SHA_BASE, resultSha: SHA_R1 },
        { runId: 'r2', status: 'READY_FOR_FINAL_GATE', startSha: SHA_R1, resultSha: SHA_R2 },
      ],
    });
    const targets = lineageTargets(input);
    assertTargetInvariants(targets);

    expect(targets.find((t) => t.key === 'base')).toEqual({
      key: 'base',
      kind: 'original_base',
      runId: null,
      toSha: SHA_BASE,
      mode: 'abandon_all',
      selectable: true,
      reason: null,
    });
    expect(targets.find((t) => t.key === 'run:r1')).toEqual({
      key: 'run:r1',
      kind: 'previous_revision',
      runId: 'r1',
      toSha: SHA_R1,
      mode: 'revert_revision',
      selectable: true,
      reason: null,
    });
    expect(targets.find((t) => t.key === 'run:r2')).toMatchObject({
      key: 'run:r2',
      kind: 'current',
      mode: null,
      selectable: false,
      reason: 'current',
    });
  });

  test('3-level chain disables middle ancestor with reason middle', () => {
    const input = baseInput({
      runId: 'r3',
      chain: [
        { runId: 'r1', status: 'SUPERSEDED', startSha: SHA_BASE, resultSha: SHA_R1 },
        { runId: 'r2', status: 'SUPERSEDED', startSha: SHA_R1, resultSha: SHA_R2 },
        { runId: 'r3', status: 'READY_FOR_FINAL_GATE', startSha: SHA_R2, resultSha: SHA_R3 },
      ],
    });
    const targets = lineageTargets(input);
    assertTargetInvariants(targets);

    expect(targets.find((t) => t.key === 'run:r1')).toEqual({
      key: 'run:r1',
      kind: 'middle',
      runId: 'r1',
      toSha: SHA_R1,
      mode: null,
      selectable: false,
      reason: 'middle',
    });
    expect(targets.find((t) => t.key === 'run:r2')).toMatchObject({
      key: 'run:r2',
      kind: 'previous_revision',
      mode: 'revert_revision',
      selectable: true,
      reason: null,
    });
    expect(targets.find((t) => t.key === 'base')).toMatchObject({
      key: 'base',
      kind: 'original_base',
      mode: 'abandon_all',
      selectable: true,
      reason: null,
    });
  });

  test('COMPLETED merged run allows only pre_merge (undo), and disables it when base moved', () => {
    const mergedInput = baseInput({
      runId: 'r2',
      status: 'COMPLETED',
      chain: [
        { runId: 'r1', status: 'SUPERSEDED', startSha: SHA_BASE, resultSha: SHA_R1 },
        { runId: 'r2', status: 'COMPLETED', startSha: SHA_R1, resultSha: SHA_R2 },
      ],
      mergedSha: SHA_MERGED,
      preMergeSha: SHA_BASE,
      currentBaseSha: SHA_MERGED,
      baseMoved: false,
    });
    const targets = lineageTargets(mergedInput);
    assertTargetInvariants(targets);

    expect(targets.find((t) => t.key === 'pre_merge')).toEqual({
      key: 'pre_merge',
      kind: 'pre_merge',
      runId: null,
      toSha: SHA_BASE,
      mode: 'undo',
      selectable: true,
      reason: null,
    });
    expect(targets.find((t) => t.key === 'base')).toMatchObject({
      selectable: false,
      mode: null,
      reason: 'merged',
    });
    expect(targets.find((t) => t.key === 'run:r1')).toMatchObject({
      selectable: false,
      mode: null,
      reason: 'merged',
    });

    const movedFlagTargets = lineageTargets({ ...mergedInput, baseMoved: true });
    assertTargetInvariants(movedFlagTargets);
    expect(movedFlagTargets.find((t) => t.key === 'pre_merge')).toMatchObject({
      kind: 'pre_merge',
      mode: null,
      selectable: false,
      reason: 'base_moved',
    });

    const movedShaTargets = lineageTargets({ ...mergedInput, currentBaseSha: SHA_MOVED });
    assertTargetInvariants(movedShaTargets);
    expect(movedShaTargets.find((t) => t.key === 'pre_merge')).toMatchObject({
      kind: 'pre_merge',
      mode: null,
      selectable: false,
      reason: 'base_moved',
    });
  });

  test('handles readOnly, missing SHAs, not_settled runs, and child revisions', () => {
    const readOnlyTargets = lineageTargets(
      baseInput({
        runId: 'r2',
        status: 'SUPERSEDED',
        readOnly: true,
        children: ['r3'],
        chain: [
          { runId: 'r1', status: 'SUPERSEDED', startSha: SHA_BASE, resultSha: SHA_R1 },
          { runId: 'r2', status: 'SUPERSEDED', startSha: SHA_R1, resultSha: SHA_R2 },
        ],
      }),
    );
    assertTargetInvariants(readOnlyTargets);
    expect(readOnlyTargets.every((t) => !t.selectable)).toBe(true);
    for (const target of readOnlyTargets) {
      expect(target.reason).toBe('read_only');
    }

    const childTargets = lineageTargets(
      baseInput({
        runId: 'r1',
        status: 'PAUSED',
        children: ['r2'],
      }),
    );
    assertTargetInvariants(childTargets);
    expect(childTargets.find((t) => t.key === 'run:r2')).toEqual({
      key: 'run:r2',
      kind: 'child',
      runId: 'r2',
      toSha: null,
      mode: null,
      selectable: false,
      reason: 'newer',
    });

    const missingShaTargets = lineageTargets(
      baseInput({
        runId: 'r2',
        status: 'PAUSED',
        rootStartSha: null,
        chain: [
          { runId: 'r1', status: 'SUPERSEDED', startSha: null, resultSha: SHA_R1 },
          { runId: 'r2', status: 'PAUSED', startSha: null, resultSha: SHA_R2 },
        ],
      }),
    );
    assertTargetInvariants(missingShaTargets);
    expect(missingShaTargets.find((t) => t.key === 'base')).toMatchObject({
      selectable: false,
      mode: null,
      reason: 'sha_missing',
    });
    expect(missingShaTargets.find((t) => t.key === 'run:r1')).toMatchObject({
      selectable: false,
      mode: null,
      reason: 'sha_missing',
    });

    const runningTargets = lineageTargets(
      baseInput({
        runId: 'r1',
        status: 'RUNNING',
        chain: [{ runId: 'r1', status: 'RUNNING', startSha: SHA_BASE, resultSha: null }],
      }),
    );
    assertTargetInvariants(runningTargets);
    expect(runningTargets.find((t) => t.key === 'base')).toMatchObject({
      selectable: false,
      mode: null,
      reason: 'not_settled',
    });
  });

  test('rollbackPreview describes branch, SHAs, dropped/kept items, and rfcCompareRunId for every mode', () => {
    const twoLevel = baseInput({
      runId: 'r2',
      status: 'READY_FOR_FINAL_GATE',
      chain: [
        { runId: 'r1', status: 'SUPERSEDED', startSha: SHA_BASE, resultSha: SHA_R1 },
        { runId: 'r2', status: 'READY_FOR_FINAL_GATE', startSha: SHA_R1, resultSha: SHA_R2 },
      ],
    });
    const twoLevelTargets = lineageTargets(twoLevel);

    const revertTarget = twoLevelTargets.find((t) => t.mode === 'revert_revision');
    assert(revertTarget);
    expect(rollbackPreview(revertTarget, twoLevel)).toEqual({
      mode: 'revert_revision',
      branch: 'baton/runs/r2',
      fromSha: SHA_R2,
      toSha: SHA_R1,
      dropped: ['r2'],
      kept: ['r1'],
      rfcCompareRunId: 'r1',
    });

    const abandonTarget = twoLevelTargets.find((t) => t.mode === 'abandon_all');
    assert(abandonTarget);
    expect(rollbackPreview(abandonTarget, twoLevel)).toEqual({
      mode: 'abandon_all',
      branch: 'baton/runs/r2',
      fromSha: SHA_R2,
      toSha: SHA_BASE,
      dropped: ['r1', 'r2'],
      kept: [],
      rfcCompareRunId: null,
    });

    const mergedInput = baseInput({
      runId: 'r2',
      status: 'COMPLETED',
      baseRef: null,
      chain: [
        { runId: 'r1', status: 'SUPERSEDED', startSha: SHA_BASE, resultSha: SHA_R1 },
        { runId: 'r2', status: 'COMPLETED', startSha: SHA_R1, resultSha: SHA_R2 },
      ],
      mergedSha: SHA_MERGED,
      preMergeSha: SHA_BASE,
      currentBaseSha: SHA_MERGED,
    });
    const undoTarget = lineageTargets(mergedInput).find((t) => t.mode === 'undo');
    assert(undoTarget);
    expect(rollbackPreview(undoTarget, mergedInput)).toEqual({
      mode: 'undo',
      branch: 'main',
      fromSha: SHA_MERGED,
      toSha: SHA_BASE,
      dropped: [],
      kept: ['r2'],
      rfcCompareRunId: null,
    });
  });
});
