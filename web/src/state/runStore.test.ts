import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, onTestFinished, test, vi } from 'vitest';
import { BatonApiClient } from '../api/client';
import { deferred } from '../testSupport/reactDom';
import type { LiveRunSnapshot, RunListItem } from '../types/graph';
import { createRunStore, useRunStore, type RunStore, type RunStoreClient, type RunStoreState } from './runStore';

type Listener = (event: MessageEvent<string>) => void;

class FakeEventSource {
  readonly listeners = new Map<string, Set<Listener>>();
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;

  constructor(readonly url: string) {}

  addEventListener(type: string, listener: Listener) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(listener);
  }

  removeEventListener(type: string, listener: Listener) {
    this.listeners.get(type)?.delete(listener);
  }

  close() { this.closed = true; }

  emit(type: 'snapshot' | 'event', payload: unknown) {
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ data: JSON.stringify(payload) } as MessageEvent<string>);
    }
  }
}

function snapshot(id: string, status = 'RUNNING', events: Record<string, unknown>[] = []): LiveRunSnapshot {
  return { run: { id, status }, milestones: [], tasks: [], events, quotas: [{ provider: id }] };
}

function event(id: number, runId?: string): Record<string, unknown> {
  return runId === undefined ? { id, kind: 'role_invoked' } : { id, run_id: runId, kind: 'role_invoked' };
}

const runsList: RunListItem[] = [{
  id: 'run-1', status: 'RUNNING', mode: 'interactive', created_at: 1, updated_at: 2, finished_at: null,
  elapsed_sec: 1, passed_tasks: 0, total_tasks: 1, passed_milestones: 0, total_milestones: 1,
}];

function setup() {
  const sources: FakeEventSource[] = [];
  const client = {
    streamUrl: vi.fn(() => '/api/runs/stream'),
    listRuns: vi.fn(async () => runsList),
    getRun: vi.fn(async (id: string) => snapshot(id)),
    getLatestRun: vi.fn(async () => snapshot('run-latest')),
    controlRun: vi.fn(async (runId: string, action: 'pause' | 'resume') => ({ run_id: runId, status: action as string })),
    resolveRun: vi.fn(async (runId: string, decision: 'approve' | 'reject') => ({ run_id: runId, decision, daemon_pid: null })),
    retryRun: vi.fn(async (runId: string) => ({ run_id: runId, status: 'RUNNING', retried_tasks: ['M1-T1'] })),
  } satisfies RunStoreClient;
  const onError = vi.fn<(error: unknown) => void>();
  const onSnapshot = vi.fn<(value: LiveRunSnapshot) => void>();
  const onStreamSnapshot = vi.fn<(value: LiveRunSnapshot) => void>();
  const store = createRunStore({
    client,
    onError,
    onSnapshot,
    onStreamSnapshot,
    createEventSource: (url) => {
      const source = new FakeEventSource(url);
      sources.push(source);
      return source as unknown as EventSource;
    },
  });
  const source = () => {
    const current = sources.at(-1);
    if (!current) throw new Error('No event source was opened');
    return current;
  };
  return { store, client, onError, onSnapshot, onStreamSnapshot, sources, source };
}

function connected(initial?: LiveRunSnapshot, { timed = false } = {}) {
  if (timed) vi.useFakeTimers();
  const fixture = setup();
  onTestFinished(() => { fixture.store.disconnect(); if (timed) vi.useRealTimers(); });
  fixture.store.connect();
  if (initial) fixture.source().emit('snapshot', initial);
  return fixture;
}

/** Leave the next read unanswered until the test settles it. */
function holdNext(read: { mockReturnValueOnce(value: Promise<LiveRunSnapshot>): unknown }) {
  const pending = deferred<LiveRunSnapshot>();
  read.mockReturnValueOnce(pending.promise);
  return pending;
}

const flush = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

describe('runStore stream', () => {
  test('adopts the first stream snapshot with the latest 200 events and hands it to the app', async () => {
    const { store, onSnapshot, onStreamSnapshot, source, client } = connected();
    expect(client.streamUrl).toHaveBeenCalledOnce();
    expect(source().url).toBe('/api/runs/stream');
    const events = Array.from({ length: 250 }, (_, index) => event(index + 1));
    source().emit('snapshot', snapshot('run-1', 'RUNNING', events));

    const state = store.getState();
    expect(state.selectedRunId).toBe('run-1');
    expect(state.latestRunId).toBe('run-1');
    expect(state.followLatest).toBe(true);
    expect(state.syncStatus).toBe('synced');
    expect(state.snapshot?.events).toHaveLength(200);
    expect(state.snapshot?.events[0]).toEqual(event(51));
    expect(state.snapshot?.events.at(-1)).toEqual(event(250));
    expect(onStreamSnapshot).toHaveBeenCalledOnce();
    expect(onStreamSnapshot.mock.calls[0][0].events).toHaveLength(200);
    expect(onSnapshot).toHaveBeenCalledWith(state.snapshot);
    await flush();
    expect(store.getState().recentRuns).toEqual(runsList);
  });

  test('appends a stream event to the viewed run once by id and skips events of other runs', () => {
    const { store, source } = connected(snapshot('run-1', 'RUNNING', [event(1, 'run-1'), event(2, 'run-1')]));

    source().emit('event', event(3, 'run-1'));
    source().emit('event', event(3, 'run-1'));
    source().emit('event', event(2, 'run-1'));
    source().emit('event', event(4, 'run-2'));
    source().emit('event', event(5));

    expect(store.getState().snapshot?.events.map(({ id }) => id)).toEqual([1, 2, 3, 5]);
  });

  test('shares unchanged event rows only in the same run, including a sliding window', () => {
    const rows = Array.from({ length: 201 }, (_, index) => ({ ...event(index + 1), created_at: index }));
    const { store, source, onSnapshot, onStreamSnapshot } = connected(snapshot('A', 'RUNNING', rows.slice(0, 200)));
    const current = () => store.getState().snapshot!.events;
    const before = current();
    source().emit('snapshot', snapshot('A', 'RUNNING', rows));
    const after = current();
    expect(after).toEqual(rows.slice(1));
    expect(after.slice(0, 199).every((row, i) => row === before[i + 1])).toBe(true);
    source().emit('snapshot', snapshot('A', 'PAUSED', rows));
    expect(current()).toBe(after);
    const corrected = [{ ...after[0], created_at: 900 }, event(3), { ...after[2], payload: { edit: 1 } }, ...after.slice(3)];
    source().emit('snapshot', snapshot('A', 'PAUSED', corrected));
    expect(current()).toEqual(corrected);
    expect(current()[3]).toBe(after[3]);
    expect(onSnapshot.mock.lastCall?.[0]).toBe(store.getState().snapshot);
    expect(onStreamSnapshot.mock.lastCall?.[0].events).toEqual(corrected);
    source().emit('snapshot', snapshot('B', 'RUNNING', corrected));
    expect(current()[3]).not.toBe(after[3]);
  });

  test('keeps only the latest 200 events when single events arrive', () => {
    const { store, source } = connected(snapshot('run-1', 'RUNNING', Array.from({ length: 200 }, (_, index) => event(index + 1, 'run-1'))));
    source().emit('event', event(201, 'run-1'));

    const events = store.getState().snapshot?.events ?? [];
    expect(events).toHaveLength(200);
    expect(events[0]).toEqual(event(2, 'run-1'));
    expect(events.at(-1)).toEqual(event(201, 'run-1'));
  });

  test('reports a malformed snapshot and keeps the viewed run', () => {
    const { store, source, onError } = connected(snapshot('run-1'));
    source().emit('snapshot', { run: 'nope' });

    expect(onError).toHaveBeenCalledOnce();
    expect(store.getState().snapshot?.run?.id).toBe('run-1');
  });

  test('refreshes the recent runs when the latest run or its status changes', async () => {
    const { store, source, client } = connected();
    await flush();
    expect(client.listRuns).toHaveBeenCalledTimes(1);
    source().emit('snapshot', snapshot('run-1'));
    source().emit('snapshot', snapshot('run-1'));
    expect(client.listRuns).toHaveBeenCalledTimes(2);
    source().emit('snapshot', snapshot('run-1', 'PAUSED'));
    expect(client.listRuns).toHaveBeenCalledTimes(3);
    source().emit('snapshot', snapshot('run-2', 'PAUSED'));
    expect(client.listRuns).toHaveBeenCalledTimes(4);
  });

  test.each(['stream', 'pinned'])('refreshes history only for archive changes on a paused %s run', async (mode) => {
    const id = 'run-1';
    const paused = (n: number, updated_at: number, archived_at: number | null) => ({
      ...snapshot(id, 'PAUSED', [event(n)]), run: { id, status: 'PAUSED', updated_at, archived_at },
    });
    const initial = mode === 'stream' ? paused(1, 10, null) : snapshot('latest');
    const { store, source, client } = connected(initial, { timed: true });
    const deliver = async (next: LiveRunSnapshot) => {
      if (mode === 'stream') source().emit('snapshot', next);
      else client.getRun.mockResolvedValueOnce(next);
      await vi.advanceTimersByTimeAsync(3000);
    };
    if (mode === 'pinned') {
      client.getRun.mockResolvedValueOnce(paused(1, 10, null));
      await store.selectRun(id, true);
    }
    const row = { ...runsList[0], status: 'PAUSED' };
    client.listRuns.mockClear().mockResolvedValueOnce([{ ...row, archived_at: 20 }]).mockResolvedValue([{ ...row, archived_at: null }]);
    await deliver(paused(2, 20, 20));
    expect(store.getState().recentRuns[0]?.archived_at).toBe(20);
    await deliver(paused(3, 21, 20));
    await deliver(paused(3, 19, null));
    expect(client.listRuns).toHaveBeenCalledTimes(1);
    await deliver(paused(3, 22, null));
    expect(store.getState().recentRuns[0]?.archived_at).toBeNull();
    await deliver(paused(2, 20, 20));
    expect(client.listRuns).toHaveBeenCalledTimes(2);
  });

  test('a late history read cannot undo a newer pause in the list', async () => {
    const { store, source, client } = setup();
    const slow = deferred<RunListItem[]>();
    const paused = [{ ...runsList[0], status: 'PAUSED', elapsed_sec: 35 }];
    client.listRuns.mockReturnValueOnce(slow.promise).mockResolvedValueOnce(paused);
    store.connect();
    source().emit('snapshot', snapshot('run-1', 'PAUSED'));
    await flush();
    slow.resolve(runsList);
    await flush();
    store.disconnect();
    expect(store.getState().recentRuns).toEqual(paused);
  });

  test('sets reconnecting on an error and clears it on open or on the next message', () => {
    const { store, source } = connected();
    expect(store.getState().reconnecting).toBe(false);
    source().onerror?.();
    expect(store.getState().reconnecting).toBe(true);
    source().emit('snapshot', snapshot('run-1'));
    expect(store.getState().reconnecting).toBe(false);
    source().onerror?.();
    source().onopen?.();
    expect(store.getState().reconnecting).toBe(false);
    source().onerror?.();
    source().emit('event', event(1, 'run-1'));
    expect(store.getState().reconnecting).toBe(false);
  });

  test('stops receiving after disconnect, opens only one event source, and reset clears the state', () => {
    const { store, source, sources } = connected(snapshot('run-1', 'RUNNING', [event(1, 'run-1')]));
    const before = store.getState();
    store.disconnect();

    expect(source().closed).toBe(true);
    source().emit('snapshot', snapshot('run-2'));
    source().emit('event', event(2, 'run-1'));
    source().onerror?.();
    expect(store.getState()).toBe(before);
    expect(sources).toHaveLength(1);

    store.reset();
    expect(store.getState()).toEqual({
      snapshot: null, recentRuns: [], selectedRunId: null, latestRunId: null, followLatest: true,
      syncStatus: 'synced', reconnecting: false, controlsBusy: false,
    } satisfies RunStoreState);
  });

  test('notifies subscribers only when the state changes', () => {
    const { store, source } = setup();
    const listener = vi.fn();
    const unsubscribe = store.subscribe(listener);
    store.connect();
    source().onopen?.();
    expect(listener).not.toHaveBeenCalled();
    source().onerror?.();
    expect(listener).toHaveBeenCalledOnce();
    unsubscribe();
    source().onopen?.();
    expect(listener).toHaveBeenCalledOnce();
  });
});

describe('runStore returning to a visible page', () => {
  let fixture: ReturnType<typeof setup>;
  const visible = (visibilityState: 'hidden' | 'visible') => {
    Object.assign(document, { visibilityState });
    document.dispatchEvent(new Event('visibilitychange'));
  };
  const returnToPage = () => { visible('hidden'); visible('visible'); };
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('document', Object.assign(new EventTarget(), { visibilityState: 'visible' }));
    fixture = setup();
    fixture.store.connect();
    fixture.source().emit('snapshot', snapshot('latest', 'FAILED'));
  });
  afterEach(() => { fixture.store.disconnect(); vi.unstubAllGlobals(); vi.useRealTimers(); });

  test.each(['FAILED', 'READY_FOR_FINAL_GATE'])('refreshes the pinned %s run once without adding timer reads', async status => {
    const { store, client } = fixture;
    returnToPage();
    expect(client.getRun).not.toHaveBeenCalled();
    const archived = status === 'FAILED';
    const run = (value: boolean) => ({ ...snapshot('old', status), run: { id: 'old', status, archived_at: value ? 5 : null } });
    client.getRun.mockResolvedValueOnce(run(archived)).mockResolvedValue(run(!archived));
    await store.selectRun('old', true);
    client.listRuns.mockClear();
    visible('visible');
    visible('hidden');
    await vi.advanceTimersByTimeAsync(6100);
    expect(client.getRun).toHaveBeenCalledOnce();
    visible('visible');
    await vi.advanceTimersByTimeAsync(0);
    visible('visible');
    await vi.advanceTimersByTimeAsync(6100);
    expect(client.getRun).toHaveBeenCalledTimes(2);
    expect(store.getState().snapshot).toEqual(run(!archived));
    expect(client.listRuns).toHaveBeenCalledOnce();
    returnToPage();
    await vi.advanceTimersByTimeAsync(0);
    expect(client.getRun).toHaveBeenCalledTimes(3);
    expect(client.listRuns).toHaveBeenCalledOnce();
  });

  test.each(['latest', 'workspace', 'disconnect'])('ignores a late foreground read after %s', async change => {
    const { store, client, source } = fixture;
    const slow = deferred<LiveRunSnapshot>();
    client.getRun.mockResolvedValueOnce(snapshot('old', 'FAILED')).mockReturnValueOnce(slow.promise);
    await store.selectRun('old', true);
    returnToPage();
    returnToPage();
    expect(client.getRun).toHaveBeenCalledTimes(2);
    if (change === 'latest') source().emit('snapshot', snapshot('old', 'READY_FOR_FINAL_GATE'));
    else if (change === 'workspace') {
      store.reset();
      store.connect();
      source().emit('snapshot', snapshot('newest'));
      await store.selectRun('old', true);
    } else store.disconnect();
    const held = store.getState().snapshot;
    client.getRun.mockClear();
    returnToPage();
    slow.resolve(snapshot('old', 'COMPLETED'));
    await vi.advanceTimersByTimeAsync(0);
    expect(client.getRun).not.toHaveBeenCalled();
    expect(store.getState().snapshot).toBe(held);
  });

  test('an older selection still polling cannot block a foreground refresh or replace it later', async () => {
    const { store, client } = fixture;
    await store.selectRun('active', true);
    const poll = holdNext(client.getRun);
    returnToPage();
    expect(client.getRun).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(3000);
    client.getRun.mockResolvedValueOnce(snapshot('old', 'FAILED')).mockResolvedValueOnce(snapshot('old', 'COMPLETED'));
    await store.selectRun('old', true);
    returnToPage();
    poll.resolve(snapshot('active', 'PAUSED'));
    await vi.advanceTimersByTimeAsync(0);
    expect(store.getState().snapshot).toEqual(snapshot('old', 'COMPLETED'));
  });
});

describe('runStore follow latest', () => {
  test('updates a retried earlier run while SSE remains on a newer failed run', async () => {
    const { store, client } = connected(snapshot('new', 'FAILED'), { timed: true });
    client.getRun.mockResolvedValueOnce(snapshot('old', 'FAILED'));
    await store.selectRun('old');
    await vi.advanceTimersByTimeAsync(3100);
    expect(client.getRun).toHaveBeenCalledTimes(1);
    await store.changeRun('old', 'retry');
    client.getRun.mockResolvedValueOnce(snapshot('old', 'READY_FOR_FINAL_GATE'));
    await vi.advanceTimersByTimeAsync(3100);
    expect(store.getState().snapshot?.run?.status).toBe('READY_FOR_FINAL_GATE');
    expect(store.getState().latestRunId).toBe('new');
    await vi.advanceTimersByTimeAsync(6000);
    expect(client.getRun).toHaveBeenCalledTimes(3);
  });

  test('a delayed historical poll cannot replace another selection or update after disconnect', async () => {
    const { store, client } = connected(snapshot('latest', 'FAILED'), { timed: true });
    await store.selectRun('old');
    const waiting = holdNext(client.getRun);
    await vi.advanceTimersByTimeAsync(6100);
    expect(client.getRun).toHaveBeenCalledTimes(2);
    await store.selectRun('next');
    waiting.resolve(snapshot('old', 'COMPLETED'));
    await vi.advanceTimersByTimeAsync(10);
    expect(store.getState().snapshot?.run?.id).toBe('next');
    store.disconnect();
    await vi.advanceTimersByTimeAsync(6000);
    expect(client.getRun).toHaveBeenCalledTimes(3);
  });

  test('moves to a newer run while following the latest run', () => {
    const { store, source } = connected(snapshot('run-1'));
    source().emit('snapshot', snapshot('run-2'));

    expect(store.getState().selectedRunId).toBe('run-2');
    expect(store.getState().snapshot?.run?.id).toBe('run-2');
  });

  test('opening an older run turns following off so other runs only move the latest run', async () => {
    const { store, source, client } = connected(snapshot('run-2'));
    await store.selectRun('run-1');

    expect(client.getRun).toHaveBeenCalledWith('run-1');
    expect(store.getState()).toMatchObject({ selectedRunId: 'run-1', latestRunId: 'run-2', followLatest: false });
    expect(store.getState().snapshot?.run?.id).toBe('run-1');

    source().emit('snapshot', snapshot('run-3'));
    source().emit('event', event(9, 'run-3'));
    source().emit('snapshot', snapshot('run-4'));
    expect(store.getState()).toMatchObject({ selectedRunId: 'run-1', latestRunId: 'run-4', followLatest: false });
    expect(store.getState().snapshot?.run?.id).toBe('run-1');
    expect(store.getState().snapshot?.events).toEqual([]);

    // The viewed run's own updates still reach it.
    source().emit('snapshot', snapshot('run-1', 'PAUSED'));
    expect(store.getState().snapshot?.run?.status).toBe('PAUSED');
    expect(store.getState().followLatest).toBe(false);
  });

  test('back to latest returns to the latest run and follows again', async () => {
    const { store, source, client } = connected(snapshot('run-2'));
    await store.selectRun('run-1');
    source().emit('snapshot', snapshot('run-3'));

    await store.backToLatest();
    expect(client.getRun).toHaveBeenLastCalledWith('run-3');
    expect(store.getState()).toMatchObject({ selectedRunId: 'run-3', latestRunId: 'run-3', followLatest: true });
    expect(store.getState().snapshot?.run?.id).toBe('run-3');

    source().emit('snapshot', snapshot('run-4'));
    expect(store.getState().selectedRunId).toBe('run-4');
  });

  test('selecting the latest run keeps following on', async () => {
    const { store, source } = connected(snapshot('run-2'));
    await store.selectRun('run-2');
    expect(store.getState().followLatest).toBe(true);
    source().emit('snapshot', snapshot('run-3'));
    expect(store.getState().selectedRunId).toBe('run-3');
  });

  test('a just-launched run is not replaced by the previous latest run before the stream reports it', async () => {
    const { store, source, client } = connected(snapshot('run-old'));
    await store.selectRun('run-older');
    expect(store.getState().followLatest).toBe(false);

    const launched = holdNext(client.getRun);
    const following = store.followRun('run-new');
    expect(store.getState()).toMatchObject({ selectedRunId: 'run-new', followLatest: true, syncStatus: 'loading' });

    source().emit('snapshot', snapshot('run-old', 'PAUSED'));
    expect(store.getState().selectedRunId).toBe('run-new');
    expect(store.getState().snapshot?.run?.id).toBe('run-older');
    launched.resolve(snapshot('run-new', 'PLANNING'));
    await following;
    expect(store.getState().snapshot?.run?.id).toBe('run-new');
    expect(store.getState().syncStatus).toBe('synced');

    source().emit('snapshot', snapshot('run-old', 'COMPLETED'));
    expect(store.getState().snapshot?.run?.id).toBe('run-new');
    source().emit('snapshot', snapshot('run-new', 'RUNNING'));
    expect(store.getState().snapshot?.run?.status).toBe('RUNNING');
    // Following stays on, so the next run the stream reports is followed.
    source().emit('snapshot', snapshot('run-next'));
    expect(store.getState().selectedRunId).toBe('run-next');
  });

  test('ignores events while another run is being loaded', async () => {
    const { store, source, client } = connected(snapshot('run-1', 'RUNNING', [event(1, 'run-1')]));
    const pending = holdNext(client.getRun);
    const selecting = store.selectRun('run-0');
    source().emit('event', event(2, 'run-1'));
    expect(store.getState().snapshot?.events.map(({ id }) => id)).toEqual([1]);
    pending.resolve(snapshot('run-0'));
    await selecting;
  });
});

describe('runStore requests', () => {
  test('drops a stale run response', async () => {
    const { store, client, onSnapshot } = setup();
    const first = deferred<LiveRunSnapshot>();
    const second = deferred<LiveRunSnapshot>();
    client.getRun.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const selectingA = store.selectRun('run-a');
    const selectingB = store.selectRun('run-b');
    second.resolve(snapshot('run-b'));
    await selectingB;
    first.resolve(snapshot('run-a'));
    await selectingA;

    expect(store.getState().selectedRunId).toBe('run-b');
    expect(store.getState().snapshot?.run?.id).toBe('run-b');
    expect(onSnapshot).toHaveBeenCalledOnce();
  });

  test('trims a loaded run to the latest 200 events and refreshes the recent runs', async () => {
    const { store, client } = setup();
    client.getRun.mockResolvedValueOnce(snapshot('run-a', 'COMPLETED', Array.from({ length: 205 }, (_, index) => event(index))));
    await store.selectRun('run-a');
    await flush();
    expect(store.getState().snapshot?.events).toHaveLength(200);
    expect(store.getState().recentRuns).toEqual(runsList);
  });

  test('opening, refreshing and polling ask for recent events; an older service sending all of them is trimmed', async () => {
    const all = Array.from({ length: 205 }, (_, index) => event(index));
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const { pathname } = new URL(String(input), 'http://studio.test');
      if (pathname === '/api/health') return Response.json({ status: 'ok' });
      return Response.json(pathname === '/api/runs' ? { runs: runsList } : snapshot(pathname.split('/')[3], 'RUNNING', all));
    });
    const client = new BatonApiClient('', fetchImpl);
    const source = new FakeEventSource('');
    const store = createRunStore({ client, onError: vi.fn(), createEventSource: () => source as unknown as EventSource });
    await client.init(); // Studio creates the store before it finds the local server.
    vi.useFakeTimers();
    onTestFinished(() => { store.disconnect(); vi.useRealTimers(); });
    await store.refresh();
    expect(store.getState().snapshot?.events).toEqual(all.slice(-200));
    store.connect();
    source.emit('snapshot', snapshot('latest'));
    await store.selectRun('old', true);
    await store.refresh();
    await vi.advanceTimersByTimeAsync(3100);
    expect(store.getState().snapshot?.events).toEqual(all.slice(-200));
    expect(fetchImpl.mock.calls.map(([url]) => url).filter((url) => String(url).startsWith('/api/runs/'))).toEqual([
      '/api/runs/latest?events=recent', ...Array(3).fill('/api/runs/old?events=recent'),
    ]);
  });

  test('a failed run request sets the error status and reports the error', async () => {
    const { store, client, onError } = setup();
    const failure = new Error('Run not found');
    client.getRun.mockRejectedValueOnce(failure);
    await store.selectRun('run-missing');

    expect(store.getState().selectedRunId).toBe('run-missing');
    expect(store.getState().syncStatus).toBe('error');
    expect(onError).toHaveBeenCalledWith(failure);
  });

  test('ignores an empty run id', async () => {
    const { store, client } = setup();
    await store.selectRun('');
    expect(client.getRun).not.toHaveBeenCalled();
    expect(store.getState().selectedRunId).toBeNull();
  });

  test('refresh reads the latest run while following it and the selected run otherwise', async () => {
    const { store, source, client } = setup();
    await store.refresh();
    expect(client.getLatestRun).toHaveBeenCalledOnce();
    expect(store.getState().selectedRunId).toBe('run-latest');

    store.connect();
    source().emit('snapshot', snapshot('run-latest'));
    await store.refresh();
    expect(client.getLatestRun).toHaveBeenCalledTimes(2);
    expect(client.getRun).not.toHaveBeenCalled();

    await store.selectRun('run-1');
    client.getRun.mockClear();
    await store.refresh();
    expect(client.getRun).toHaveBeenCalledWith('run-1');
    expect(store.getState().selectedRunId).toBe('run-1');
  });

  test('a failed refresh of a run that is not shown yet sets the error status', async () => {
    const { store, client, onError } = setup();
    const pending = holdNext(client.getRun);
    void store.selectRun('run-1');
    client.getRun.mockRejectedValueOnce(new Error('offline'));
    await store.refresh();
    expect(store.getState().syncStatus).toBe('error');
    expect(onError).toHaveBeenCalledOnce();
  });

  test('invalidates a slow in-flight loadRun when SSE advances to a newer run while following latest', async () => {
    const { store, source, client } = connected(snapshot('run-1', 'RUNNING'));

    const slowRun1 = holdNext(client.getRun);
    const loadingRun1 = store.followRun('run-1');
    expect(store.getState()).toMatchObject({ selectedRunId: 'run-1', followLatest: true, syncStatus: 'loading' });

    // SSE moves the store forward to run-2 while loadRun('run-1') is still in flight.
    source().emit('snapshot', snapshot('run-2', 'RUNNING'));
    expect(store.getState()).toMatchObject({ selectedRunId: 'run-2', latestRunId: 'run-2', syncStatus: 'synced' });
    expect(store.getState().snapshot?.run?.id).toBe('run-2');

    // Resolving the stale loadRun('run-1') must not overwrite snapshot with run-1 while selectedRunId is run-2.
    slowRun1.resolve(snapshot('run-1', 'COMPLETED'));
    await loadingRun1;
    expect(store.getState().selectedRunId).toBe('run-2');
    expect(store.getState().snapshot?.run?.id).toBe('run-2');
  });

  test('refresh reads getRun(selectedRunId) when followLatest is false even if selectedRunId equals latestRunId', async () => {
    const { store, source, client } = setup();
    // Open run-1 via history/URL before stream reports it -> followLatest becomes false.
    await store.selectRun('run-1');
    expect(store.getState()).toMatchObject({ selectedRunId: 'run-1', followLatest: false });

    // Stream connects and reports run-1 as latestRunId while keeping followLatest false.
    store.connect();
    source().emit('snapshot', snapshot('run-1', 'PAUSED'));
    expect(store.getState()).toMatchObject({ selectedRunId: 'run-1', latestRunId: 'run-1', followLatest: false });

    // Backend now starts run-2, so getLatestRun would return run-2 if called.
    client.getRun.mockClear();
    client.getLatestRun.mockClear();
    client.getLatestRun.mockResolvedValueOnce(snapshot('run-2', 'RUNNING'));
    client.getRun.mockResolvedValueOnce(snapshot('run-1', 'COMPLETED'));

    await store.refresh();
    expect(client.getRun).toHaveBeenCalledWith('run-1');
    expect(client.getLatestRun).not.toHaveBeenCalled();
    expect(store.getState().selectedRunId).toBe('run-1');
    expect(store.getState().snapshot?.run?.id).toBe('run-1');
  });

  test.each([true, false])('an older read cannot undo a status-only update (has events: %s)', async (hasEvents) => {
    const { store, source, client, onSnapshot } = setup();
    const base = snapshot('run-1', 'WAITING_HUMAN', hasEvents ? [event(8)] : []);
    const waiting = { ...base, run: { ...base.run, updated_at: 10 } };
    const stopped = { ...base, run: { ...base.run, updated_at: 20, status: 'SUPERSEDED' } };
    store.connect();
    source().emit('snapshot', waiting);
    const stale = holdNext(client.getLatestRun);
    const refreshing = store.refresh();
    source().emit('snapshot', stopped);
    stale.resolve(waiting);
    await refreshing;
    expect(store.getState().snapshot).toEqual(stopped);
    expect(onSnapshot).toHaveBeenCalledTimes(2);
    // Without an update time the ordering is unknown. Keep accepting legacy snapshots.
    source().emit('snapshot', base);
    expect(store.getState().snapshot).toEqual(base);
    store.disconnect();
  });

  test('reset switches to an older same-id run in another workspace and ignores the old request', async () => {
    const { store, source, client } = setup();
    const run = (repo_path: string, updated_at: number) => ({
      ...snapshot('shared', 'RUNNING', [event(1)]), run: { id: 'shared', repo_path, status: 'RUNNING', updated_at },
    });
    store.connect();
    source().emit('snapshot', run('/a', 20));
    const stale = holdNext(client.getLatestRun);
    const refreshing = store.refresh();
    store.reset();
    store.connect();
    source().emit('snapshot', run('/b', 10));
    stale.resolve(run('/a', 21));
    await refreshing;
    expect(store.getState().snapshot).toEqual(run('/b', 10));
    store.disconnect();
  });

  test('a full read of the same run that the server answered before the latest pushed snapshot does not replace it', async () => {
    const { store, source, client, onSnapshot } = setup();
    const at = (base: LiveRunSnapshot, updatedAt: number): LiveRunSnapshot => ({ ...base, run: { ...base.run, updated_at: updatedAt } });
    store.connect();
    source().emit('snapshot', at(snapshot('run-1', 'RUNNING', [event(1), event(2)]), 10));

    // Read while the run was at event 2; the stream then pushes event 3 before the response lands.
    const stale = holdNext(client.getLatestRun);
    const refreshing = store.refresh();
    const pushed = at(snapshot('run-1', 'PAUSED', [event(1), event(2), event(3)]), 11);
    source().emit('snapshot', pushed);
    stale.resolve(at(snapshot('run-1', 'RUNNING', [event(1), event(2)]), 10));
    await refreshing;
    expect(store.getState().snapshot).toEqual(pushed);
    expect(store.getState().syncStatus).toBe('synced');
    expect(onSnapshot).toHaveBeenCalledTimes(2);

    // Fewer events but a later run update, the same last event, and another run are all adopted.
    const updated = at(snapshot('run-1', 'COMPLETED', [event(1), event(2)]), 12);
    client.getLatestRun.mockResolvedValueOnce(updated);
    await store.refresh();
    expect(store.getState().snapshot).toEqual(updated);
    const same = { ...at(snapshot('run-1', 'COMPLETED', [event(1), event(2)]), 12), tasks: [{ id: 'T1' }] };
    client.getLatestRun.mockResolvedValueOnce(same);
    await store.refresh();
    expect(store.getState().snapshot).toEqual(same);
    source().emit('snapshot', at(snapshot('run-2', 'RUNNING', [event(1)]), 1));
    expect(store.getState().snapshot?.run?.id).toBe('run-2');
  });
});

describe('runStore controls', () => {
  test('pause and resume use controlRun, approve and reject use resolveRun with the note, then refresh', async () => {
    const { store, client } = setup();
    await expect(store.changeRun('run-1', 'pause')).resolves.toBe(true);
    await expect(store.changeRun('run-1', 'resume')).resolves.toBe(true);
    await expect(store.changeRun('run-1', 'approve', 'Looks good')).resolves.toBe(true);
    await expect(store.changeRun('run-1', 'reject', 'Needs tests')).resolves.toBe(true);

    expect(client.controlRun.mock.calls).toEqual([['run-1', 'pause'], ['run-1', 'resume']]);
    expect(client.resolveRun.mock.calls).toEqual([['run-1', 'approve', 'Looks good'], ['run-1', 'reject', 'Needs tests']]);
    expect(client.getLatestRun).toHaveBeenCalledTimes(1);
    expect(client.getRun).toHaveBeenCalledTimes(3);
    expect(store.getState().controlsBusy).toBe(false);
  });

  test('retry reopens a failed run through retryRun, then refreshes', async () => {
    const { store, client } = setup();
    await expect(store.changeRun('run-1', 'retry')).resolves.toBe(true);
    expect(client.retryRun.mock.calls).toEqual([['run-1']]);
    expect(client.controlRun).not.toHaveBeenCalled();
    expect(client.resolveRun).not.toHaveBeenCalled();
    expect(store.getState().controlsBusy).toBe(false);
  });

  test('refuses a second action while one is in flight', async () => {
    const { store, client } = setup();
    const pending = deferred<{ run_id: string; status: string }>();
    client.controlRun.mockReturnValueOnce(pending.promise);
    const first = store.changeRun('run-1', 'pause');
    expect(store.getState().controlsBusy).toBe(true);
    await expect(store.changeRun('run-1', 'resume')).resolves.toBe(false);
    expect(client.controlRun).toHaveBeenCalledOnce();
    pending.resolve({ run_id: 'run-1', status: 'PAUSED' });
    await expect(first).resolves.toBe(true);
    expect(store.getState().controlsBusy).toBe(false);
  });

  test('a failed action reports the error, returns false and clears busy', async () => {
    const { store, client, onError } = setup();
    const failure = new Error('Run is not paused');
    client.resolveRun.mockRejectedValueOnce(failure);
    await expect(store.changeRun('run-1', 'approve')).resolves.toBe(false);
    expect(client.resolveRun).toHaveBeenCalledWith('run-1', 'approve', '');
    expect(onError).toHaveBeenCalledWith(failure);
    expect(store.getState().controlsBusy).toBe(false);
    expect(client.getLatestRun).not.toHaveBeenCalled();
  });
});

describe('useRunStore', () => {
  let root: ReturnType<typeof createRoot> | undefined;

  beforeEach(() => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {} });
  });

  afterEach(() => {
    act(() => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
  });

  test('renders the store state and follows its updates', async () => {
    const { store, source } = setup();
    let seen: RunStoreState | undefined;
    function Probe({ value }: { value: RunStore }) { seen = useRunStore(value); return null; }
    const container = { nodeType: 1, tagName: 'DIV', ownerDocument: null, addEventListener() {} };
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => root!.render(createElement(Probe, { value: store })));
    expect(seen?.snapshot).toBeNull();

    store.connect();
    await act(async () => source().emit('snapshot', snapshot('run-1')));
    expect(seen?.selectedRunId).toBe('run-1');
    expect(seen).toBe(store.getState());
  });
});

describe('one stream for the Studio', () => {
  const sources = import.meta.glob<string>(['../**/*.ts', '../**/*.tsx'], { query: '?raw', import: 'default', eager: true });

  test('only the run store opens an event stream', () => {
    const openers = Object.entries(sources)
      .filter(([path, text]) => !path.endsWith('.test.ts') && text.includes('new EventSource'))
      .map(([path]) => path);
    expect(Object.keys(sources)).toContain('../App.tsx');
    expect(Object.keys(sources)).toContain('../components/guided/GuidedWorkbench.tsx');
    expect(openers).toEqual(['./runStore.ts']);
  });
});
