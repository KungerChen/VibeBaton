import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { RepairPreviewResponse, RepairSlot, RepairSnapshot, RepairTarget, WorkflowLineup } from '../../api/client';
import { TestDocument } from '../../testSupport/reactDom';
import {
  repairLaunchFields, repairPreviewBody, repairPreviewKey, repairPreviewReducer, repairSlotRows, snapshotMatches,
  useRepairPreview, type RepairPreviewFetch, type RepairPreviewInput, type RepairPreviewState,
} from './repairPreview';

const WORKSPACE = { path: '/repo', generation: 1 };
const LINEUP: WorkflowLineup = { roles: { critical_executor: 'codex', bulk_worker: 'claude_sub' },
  model_overrides: { critical_executor: 'gpt-x@medium' } };
const BASE: RepairPreviewInput = { workspace: WORKSPACE, lineup: LINEUP, allow: false };

const target = (extra: Partial<RepairTarget> = {}): RepairTarget =>
  ({ role: 'critical_executor', provider: 'codex', model: 'gpt-x', effort: 'medium', speed: '', ...extra });

function slot(extra: Partial<RepairSlot> = {}): RepairSlot {
  return { start: target(), upgrades: [], takeovers: [], fallbacks: [], highest_effort: 'medium', restriction: '',
    unavailable_reason: '', verified_capability: true, ...extra };
}

function repairSnapshot(allow: boolean, highest: 'high' | 'xhigh' = 'high',
  workspace = WORKSPACE): RepairSnapshot {
  const plan = (slots: RepairSlot[]) => ({ slots, version: 1, generated_at: '2026-12-18T00:00:00Z', authorization: {
    workspace: workspace.path, seats: [], allow_repair_effort_step_up: allow, escalate_role: 'critical_executor',
    lineup_digest: 'lineup', scenes_digest: 'scenes', exclusions: [] } });
  return {
    version: 1, workspace, allow_repair_effort_step_up: allow, lineup_digest: 'lineup', scenes_digest: 'scenes',
    plans: {
      'task:critical_executor': plan([slot({
        upgrades: allow ? [{ target: target({ effort: highest }), role_takeover: false, capability_upgrade: true,
          availability_fallback: false }] : [],
        fallbacks: [target({ provider: 'codex_api' })],
        highest_effort: allow ? highest : 'medium',
      })]),
      'milestone:': plan([slot({
        start: target({ role: 'bulk_worker', provider: 'claude_sub', model: 'sonnet', effort: '' }),
        takeovers: [{ target: target({ model: 'gpt-y', effort: 'high' }), role_takeover: true, capability_upgrade: false,
          availability_fallback: false }],
        highest_effort: '', restriction: 'locked', unavailable_reason: '',
      })]),
    },
  };
}

describe('preview identity', () => {
  test.each<[string, Partial<RepairPreviewInput>]>([
    ['workspace path', { workspace: { path: '/other', generation: 1 } }],
    ['workspace generation', { workspace: { path: '/repo', generation: 2 } }],
    ['model', { lineup: { ...LINEUP, model_overrides: { critical_executor: 'gpt-x@high' } } }],
    ['provider', { lineup: { ...LINEUP, roles: { ...LINEUP.roles, bulk_worker: 'codex' } } }],
    ['scenes', { scenes: { code: { review: [], execute: ['codex:gpt-x'] } } as never }],
    ['switch', { allow: true }],
  ])('a different %s is a different preview', (_name, change) => {
    expect(repairPreviewKey({ ...BASE, ...change })).not.toBe(repairPreviewKey(BASE));
  });

  test('key order does not matter, and the body carries exactly the previewed fields', () => {
    const reordered = { ...BASE, lineup: { model_overrides: { ...LINEUP.model_overrides },
      roles: { bulk_worker: 'claude_sub', critical_executor: 'codex' } } };
    expect(repairPreviewKey(reordered)).toBe(repairPreviewKey(BASE));
    expect(repairPreviewBody(BASE)).toEqual({ lineup: LINEUP, allow_repair_effort_step_up: false });
  });

  test.each([
    ['matching', repairSnapshot(false), true],
    ['other switch position', repairSnapshot(true), false],
    ['other workspace', repairSnapshot(false, 'high', { path: '/repo', generation: 9 }), false],
    ['missing', null, false],
  ] as const)('%s response %s usable', (_name, snapshot, usable) => {
    expect(snapshotMatches(snapshot, BASE)).toBe(usable);
  });
});

describe('reducer and launch fields', () => {
  const key = repairPreviewKey(BASE);
  const loading: RepairPreviewState = { status: 'loading', key, seq: 2 };

  test('responses older than the latest request or for another input are dropped', () => {
    const snapshot = repairSnapshot(false);
    expect(repairPreviewReducer(loading, { type: 'loaded', key, seq: 1, snapshot })).toBe(loading);
    expect(repairPreviewReducer(loading, { type: 'loaded', key: 'other', seq: 2, snapshot })).toBe(loading);
    expect(repairPreviewReducer(loading, { type: 'failed', key, seq: 1 })).toBe(loading);
    expect(repairPreviewReducer({ status: 'idle' }, { type: 'loaded', key, seq: 3, snapshot })).toEqual({ status: 'idle' });
    expect(repairPreviewReducer(loading, { type: 'loaded', key, seq: 2, snapshot }))
      .toEqual({ status: 'ready', key, seq: 2, snapshot });
    expect(repairPreviewReducer(loading, { type: 'failed', key, seq: 2 })).toEqual({ status: 'failed', key, seq: 2 });
  });

  test('asked again for the same input, the path stays until the answer; another input starts empty', () => {
    const snapshot = repairSnapshot(false);
    const ask = (state: RepairPreviewState, to = key) => repairPreviewReducer(state, { type: 'request', key: to, seq: 3 });
    const again = ask({ status: 'ready', key, seq: 2, snapshot });
    expect(again).toEqual({ status: 'loading', key, seq: 3, snapshot });
    expect(ask(again)).toEqual(again);
    expect(ask(again, 'other')).toEqual({ status: 'loading', key: 'other', seq: 3 });
  });

  const ready = (allow: boolean): RepairPreviewState => ({ status: 'ready', key, seq: 2, snapshot: repairSnapshot(allow) });
  test.each<[string, RepairPreviewState, string | null, boolean, ReturnType<typeof repairLaunchFields>]>([
    ['ready, off', ready(false), key, false, { allow_repair_effort_step_up: false, repair_snapshot: repairSnapshot(false) }],
    ['ready, on', ready(true), key, true, { allow_repair_effort_step_up: true, repair_snapshot: repairSnapshot(true) }],
    ['stale, on', ready(true), 'changed', true, null],
    ['stale, off', ready(false), 'changed', false, {}],
    ['loading, on', loading, key, true, null],
    ['failed, on', { status: 'failed', key, seq: 2 }, key, true, null],
    ['failed, off', { status: 'failed', key, seq: 2 }, key, false, {}],
    ['idle, off', { status: 'idle' }, null, false, {}],
  ])('%s', (_name, state, current, allow, expected) => {
    expect(repairLaunchFields(state, current, allow)).toEqual(expected);
  });
});

describe('rows', () => {
  test('each seat shows its start, next step, ceiling, fixed item, fallbacks and limit', () => {
    expect(repairSlotRows(repairSnapshot(true), { models: [] }, 'en')).toEqual([
      { id: 'task:critical_executor#0', seat: expect.any(String), start: 'gpt-x Medium', next: 'gpt-x Medium → gpt-x High',
        highest: 'High', fixed: null, fallbacks: 'gpt-x Medium', limit: null },
      { id: 'milestone:#0', seat: expect.stringMatching(/^Milestone repair · /), start: 'sonnet',
        next: expect.stringMatching(/^Hand to .+: gpt-y High$/), highest: '—', fixed: 'Locked to this model; change it by hand',
        fallbacks: '—', limit: null },
    ]);
  });

  test('off says so on free seats, an unavailable seat names the server reason, and Chinese copy is used', () => {
    const off = repairSnapshot(false);
    off.plans['task:critical_executor'].slots[0].unavailable_reason = 'provider_removed';
    const [task, milestone] = repairSlotRows(off, { models: [] }, 'zh');
    expect(task.limit).toBe('暂不可用（provider_removed）');
    expect(milestone.fixed).toBe('节点已锁定，需手动改选');
    expect(milestone.seat.startsWith('里程碑返修 · ')).toBe(true);
    off.plans['task:critical_executor'].slots[0].unavailable_reason = '';
    expect(repairSlotRows(off, { models: [] }, 'en')[0].limit).toBe('Same-model effort increase is off');
  });
});

describe('per-domain plans', () => {
  test('a domain row shows only where it differs from the role, and then names its domain', () => {
    const snapshot = repairSnapshot(true);
    const base = snapshot.plans['task:critical_executor'];
    const scene = structuredClone(base);
    scene.slots[0].start = { ...scene.slots[0].start, model: 'gpt-scene' };
    snapshot.plans = {
      'task:critical_executor': base, 'task:critical_executor:backend': structuredClone(base),
      'task:critical_executor:frontend': scene, 'task:critical_executor:copy': structuredClone(base),
      'milestone:': snapshot.plans['milestone:'], 'milestone:frontend': structuredClone(snapshot.plans['milestone:']),
    };
    const rows = repairSlotRows(snapshot, { models: [] }, 'zh');
    expect(rows.map((row) => row.id)).toEqual(['task:critical_executor#0', 'task:critical_executor:frontend#0', 'milestone:#0']);
    expect(rows[1].seat).toBe(`${rows[0].seat} · 前端`);
    expect(rows[1].start).toBe('gpt-scene Medium');
  });
});

describe('useRepairPreview', () => {
  afterEach(() => vi.unstubAllGlobals());

  async function harness(fetch: RepairPreviewFetch) {
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', { document });
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const root = createRoot(document.createElement('div') as unknown as HTMLElement);
    const seen: { current: ReturnType<typeof useRepairPreview> | null } = { current: null };
    function Probe({ input, refresh }: { input: RepairPreviewInput | null; refresh?: unknown }) {
      seen.current = useRepairPreview(fetch, input, refresh);
      return null;
    }
    const render = (input: RepairPreviewInput | null, refresh?: unknown) =>
      act(async () => root.render(createElement(Probe, { input, refresh })));
    return { seen, render, unmount: () => act(async () => root.unmount()) };
  }

  function deferredFetch() {
    const calls: { body: unknown; signal: AbortSignal; resolve(value: RepairPreviewResponse): void; reject(error: unknown): void }[] = [];
    const fetch = vi.fn<RepairPreviewFetch>((body, signal) => new Promise((resolve, reject) => {
      calls.push({ body, signal, resolve, reject });
    }));
    return { fetch, calls };
  }

  test('a changed input aborts and ignores the earlier response; a refresh asks again', async () => {
    const { fetch, calls } = deferredFetch();
    const view = await harness(fetch);
    await view.render(BASE);
    await view.render({ ...BASE, allow: true });
    expect(calls.map((call) => call.body)).toEqual([repairPreviewBody(BASE), repairPreviewBody({ ...BASE, allow: true })]);
    expect(calls[0].signal.aborted).toBe(true);
    await act(async () => calls[1].resolve({ repair_snapshot: repairSnapshot(true) }));
    await act(async () => calls[0].resolve({ repair_snapshot: repairSnapshot(false) }));
    expect(view.seen.current?.state).toMatchObject({ status: 'ready', snapshot: repairSnapshot(true) });
    expect(repairLaunchFields(view.seen.current!.state, view.seen.current!.key, true))
      .toEqual({ allow_repair_effort_step_up: true, repair_snapshot: repairSnapshot(true) });

    // A response for the other switch position or workspace is treated as a failure, never shown.
    await view.render({ ...BASE, allow: true }, 'catalog-2');
    await act(async () => calls[2].resolve({ repair_snapshot: repairSnapshot(false) }));
    expect(view.seen.current?.state.status).toBe('failed');
    await act(async () => view.seen.current!.retry());
    expect(calls).toHaveLength(4);
    await act(async () => calls[3].reject(new Error('offline')));
    expect(view.seen.current?.state.status).toBe('failed');
    expect(repairLaunchFields(view.seen.current!.state, view.seen.current!.key, true)).toBeNull();

    // Closing the confirmation resets it; the 409's own preview is accepted only for the current input.
    await view.render(null);
    expect(view.seen.current?.state).toEqual({ status: 'idle' });
    expect(view.seen.current!.replace(repairSnapshot(true))).toBe(false);
    await view.render(BASE);
    const changed = { ...repairSnapshot(false), version: 2 };
    let accepted = false;
    await act(async () => { accepted = view.seen.current!.replace(changed); });
    expect(accepted).toBe(true);
    await act(async () => calls[4].resolve({ repair_snapshot: repairSnapshot(false) }));
    expect(view.seen.current?.state).toMatchObject({ status: 'ready', snapshot: changed });
    expect(view.seen.current!.replace(repairSnapshot(true))).toBe(false);
    await view.unmount();
  });
});
