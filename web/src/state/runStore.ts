import { useSyncExternalStore } from 'react';
import type { BatonApiClient } from '../api/client';
import type { LiveRunSnapshot, RunListItem } from '../types/graph';

/** Snapshots and the event log keep only the latest events; the Studio says so where it shows them. */
export const LIVE_EVENT_LIMIT = 200;

export type RunAction = 'pause' | 'resume' | 'approve' | 'reject' | 'retry';
export type RunSyncStatus = 'synced' | 'loading' | 'error';
export type RunStoreClient = Pick<
  BatonApiClient,
  'streamUrl' | 'listRuns' | 'getRun' | 'getLatestRun' | 'controlRun' | 'resolveRun' | 'retryRun'
> & Partial<Pick<BatonApiClient, 'withRecentRunEvents'>>;

export interface RunStoreState {
  /** Snapshot of the viewed run, with at most LIVE_EVENT_LIMIT events. */
  snapshot: LiveRunSnapshot | null;
  recentRuns: RunListItem[];
  /** The viewed run. */
  selectedRunId: string | null;
  /** The latest run the stream reported. */
  latestRunId: string | null;
  followLatest: boolean;
  syncStatus: RunSyncStatus;
  reconnecting: boolean;
  controlsBusy: boolean;
}

export interface RunStoreDeps {
  client: RunStoreClient;
  onError(error: unknown): void;
  /** The already verified snapshot when Studio opens a workspace-bound run link. */
  initialSnapshot?: LiveRunSnapshot;
  /** Called with every snapshot the store adopts as the viewed run. */
  onSnapshot?(snapshot: LiveRunSnapshot): void;
  /** Called with every snapshot the stream sends, before the store decides whether to adopt it. */
  onStreamSnapshot?(snapshot: LiveRunSnapshot): void;
  onStreamError?(): void;
  createEventSource?(url: string): EventSource;
}

export type RunStore = ReturnType<typeof createRunStore>;

const initialState: RunStoreState = {
  snapshot: null,
  recentRuns: [],
  selectedRunId: null,
  latestRunId: null,
  followLatest: true,
  syncStatus: 'synced',
  reconnecting: false,
  controlsBusy: false,
};

function isRow(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isRows(value: unknown): value is Record<string, unknown>[] {
  return Array.isArray(value) && value.every(isRow);
}

export function isLiveSnapshot(value: unknown): value is LiveRunSnapshot {
  return isRow(value) && (value.run === null || isRow(value.run))
    && isRows(value.milestones) && isRows(value.tasks) && isRows(value.events) && isRows(value.quotas);
}

function withRecentEvents(snapshot: LiveRunSnapshot): LiveRunSnapshot {
  return { ...snapshot, events: snapshot.events.slice(-LIVE_EVENT_LIMIT) };
}

function runIdOf(snapshot: LiveRunSnapshot | null): string | null {
  return typeof snapshot?.run?.id === 'string' ? snapshot.run.id : null;
}

// A stream snapshot repeats the previous window. Share only identical, flat rows within that run.
// If a field is a newly decoded object, keep the new row rather than assume the contents match.
function shareEvents(next: LiveRunSnapshot, previous: LiveRunSnapshot | null): LiveRunSnapshot {
  if (!previous || !runIdOf(next) || runIdOf(previous) !== runIdOf(next)) return next;
  const old = new Map(previous.events.map(row => [row.id, row]));
  const events = next.events.map(row => {
    const prior = typeof row.id === 'number' && old.get(row.id);
    if (!prior) return row;
    const keys = Object.keys(row);
    return keys.length === Object.keys(prior).length && keys.every(key => Object.hasOwn(prior, key) && Object.is(row[key], prior[key]))
      ? prior : row;
  });
  const unchanged = events.length === previous.events.length && events.every((row, i) => row === previous.events[i]);
  return { ...next, events: unchanged ? previous.events : events };
}

/** An explicit null restores the run. Only older snapshots without this field need the history row. */
export function isRunArchived(run: LiveRunSnapshot['run'] | undefined, history?: readonly RunListItem[], id = run?.id): boolean {
  return (run?.archived_at === undefined ? history?.find(item => item.id === id)?.archived_at : run.archived_at) != null;
}

function historyChanged(previous: LiveRunSnapshot['run'] | undefined, next: LiveRunSnapshot['run'] | undefined): boolean {
  return previous?.id !== next?.id || previous?.status !== next?.status
    || (next?.archived_at !== undefined && next.archived_at !== (previous?.archived_at ?? null));
}

function lastEventId(snapshot: LiveRunSnapshot): number | null {
  const id = snapshot.events.at(-1)?.id;
  return typeof id === 'number' ? id : null;
}

/** Compare reads of the same run. A status change can update the run without appending an event. */
function isOlderSnapshot(incoming: LiveRunSnapshot, held: LiveRunSnapshot | null): boolean {
  const runId = runIdOf(incoming);
  if (held === null || runId === null || runId !== runIdOf(held)) return false;
  const incomingEventId = lastEventId(incoming);
  const heldEventId = lastEventId(held);
  const incomingAt = incoming.run?.updated_at;
  const heldAt = held.run?.updated_at;
  if (incomingEventId === heldEventId) {
    return typeof incomingAt === 'number' && typeof heldAt === 'number' && incomingAt < heldAt;
  }
  if (incomingEventId === null || heldEventId === null || incomingEventId > heldEventId) return false;
  return !(typeof incomingAt === 'number' && (typeof heldAt !== 'number' || incomingAt > heldAt));
}

/** One run action: pause and resume control the run, approve and reject resolve its decision, retry reopens a failed run; then refresh. */
export async function performRunAction(
  client: Pick<RunStoreClient, 'controlRun' | 'resolveRun' | 'retryRun'>,
  refresh: () => Promise<void>,
  onError: (error: unknown) => void,
  runId: string,
  action: RunAction,
  note = '',
): Promise<boolean> {
  try {
    if (action === 'pause' || action === 'resume') {
      await client.controlRun(runId, action);
    } else if (action === 'retry') {
      await client.retryRun(runId);
    } else {
      await client.resolveRun(runId, action, note);
    }
    await refresh();
    return true;
  } catch (error) {
    onError(error);
    return false;
  }
}

export function createRunStore({
  client,
  onError,
  initialSnapshot,
  onSnapshot,
  onStreamSnapshot,
  onStreamError,
  createEventSource = (url) => new EventSource(url),
}: RunStoreDeps) {
  let state: RunStoreState = initialSnapshot ? {
    ...initialState, snapshot: withRecentEvents(initialSnapshot), selectedRunId: runIdOf(initialSnapshot), followLatest: false,
  } : initialState;
  const listeners = new Set<() => void>();
  let latestRun: LiveRunSnapshot['run'] = null;
  let requestSeq = 0;
  let historySent = 0;
  let historyApplied = 0;
  let closeStream: (() => void) | null = null;
  const reader = client.withRecentRunEvents?.() ?? client;

  /** Read a run, or the latest one, with the window of events the workbench keeps. */
  async function readRun(id: string | null): Promise<LiveRunSnapshot> {
    return withRecentEvents(await (id ? reader.getRun(id) : reader.getLatestRun()));
  }

  function setState(patch: Partial<RunStoreState>) {
    const keys = Object.keys(patch) as (keyof RunStoreState)[];
    if (keys.every((key) => state[key] === patch[key])) return;
    state = { ...state, ...patch };
    for (const listener of listeners) listener();
  }

  function adopt(snapshot: LiveRunSnapshot, patch: Partial<RunStoreState> = {}) {
    // A full read that reached the server before the latest pushed snapshot must not replace it.
    if (isOlderSnapshot(snapshot, state.snapshot)) {
      setState({ ...patch, syncStatus: 'synced' });
      return;
    }
    const shared = shareEvents(snapshot, state.snapshot);
    setState({ ...patch, snapshot: shared, syncStatus: 'synced' });
    onSnapshot?.(shared);
  }

  function refreshRecentRuns(isCurrent: () => boolean) {
    const request = ++historySent;
    void client.listRuns().then((runs) => {
      if (!isCurrent() || request <= historyApplied) return;
      historyApplied = request;
      setState({ recentRuns: runs });
    }, () => {
      // History refresh failures do not block live updates.
    });
  }

  function connect() {
    disconnect();
    setState({ reconnecting: false });
    let active = true;
    const isActive = () => active;
    refreshRecentRuns(isActive);

    let source: EventSource;
    try {
      source = createEventSource(client.streamUrl());
    } catch (error) {
      onError(error);
      return;
    }

    function receiveSnapshot({ data }: MessageEvent<string>) {
      try {
        const parsed: unknown = JSON.parse(data);
        if (!isLiveSnapshot(parsed)) throw new Error('Invalid live run snapshot.');
        const snapshot = withRecentEvents(parsed);
        const streamRunId = runIdOf(snapshot);
        onStreamSnapshot?.(snapshot);
        const previousLatestRunId = state.latestRunId;

        // The viewed run changes with the stream only while it follows the latest run.
        const { selectedRunId, followLatest } = state;
        if (selectedRunId === null || selectedRunId === streamRunId || (followLatest && selectedRunId === previousLatestRunId)) {
          if (selectedRunId !== streamRunId) requestSeq += 1;
          adopt(snapshot, { latestRunId: streamRunId, selectedRunId: streamRunId, reconnecting: false });
        } else {
          setState({ latestRunId: streamRunId, reconnecting: false });
        }
        // A pushed snapshot can lose to a newer full read of the viewed run.
        const current = state.snapshot?.run?.id === streamRunId ? state.snapshot.run : snapshot.run;
        if (historyChanged(latestRun, current)) refreshRecentRuns(isActive);
        latestRun = current;
      } catch (error) {
        onError(error);
      }
    }

    function receiveEvent({ data }: MessageEvent<string>) {
      try {
        const event: unknown = JSON.parse(data);
        if (!isRow(event)) throw new Error('Invalid live run event.');
        const eventRunId = typeof event.run_id === 'string' ? event.run_id : null;
        const current = state.snapshot;
        const currentRunId = runIdOf(current);
        const lastId = current?.events.at(-1)?.id;
        const appends = current !== null && currentRunId !== null
          && !(state.selectedRunId && state.selectedRunId !== currentRunId)
          && !(eventRunId && eventRunId !== currentRunId)
          && !(typeof event.id === 'number' && typeof lastId === 'number' && event.id <= lastId);
        setState(appends
          ? { snapshot: { ...current, events: [...current.events, event].slice(-LIVE_EVENT_LIMIT) }, reconnecting: false }
          : { reconnecting: false });
      } catch (error) {
        onError(error);
      }
    }

    // SSE follows the most recently created run. A retried older run can still be executing.
    let pollingSeq: number | null = null;
    async function pollSelectedRun(trigger: 'timer' | 'foreground' = 'timer') {
      const { selectedRunId: id, latestRunId, snapshot } = state;
      const statuses = trigger === 'foreground' ? ['FAILED', 'READY_FOR_FINAL_GATE']
        : ['PENDING', 'PLANNING', 'RUNNING', 'WAITING_HUMAN', 'PAUSED'];
      if (!active || pollingSeq === requestSeq || !id || !latestRunId || id === latestRunId || id !== runIdOf(snapshot)
        || state.controlsBusy || state.syncStatus === 'loading'
        || !statuses.includes(String(snapshot?.run?.status))) return;
      const seq = requestSeq;
      const stillSelected = () => active && requestSeq === seq && state.selectedRunId === id && state.latestRunId !== id;
      pollingSeq = seq;
      try {
        const updated = await readRun(id);
        if (!stillSelected() || runIdOf(updated) !== id) return;
        adopt(updated);
        if (historyChanged(snapshot?.run, state.snapshot?.run)) refreshRecentRuns(stillSelected);
      } catch (error) {
        if (stillSelected() && state.syncStatus !== 'error') {
          setState({ syncStatus: 'error' });
          onError(error);
        }
      } finally {
        if (pollingSeq === seq) pollingSeq = null;
      }
    }
    const pollTimer = setInterval(() => void pollSelectedRun(), 3000);
    // A historical failure or final review can be archived or restored in another window between visits.
    const page = globalThis.document;
    let hidden = page?.visibilityState === 'hidden';
    function onVisibility() {
      const returning = hidden && page.visibilityState === 'visible';
      hidden = page.visibilityState === 'hidden';
      if (returning) void pollSelectedRun('foreground');
    }
    page?.addEventListener?.('visibilitychange', onVisibility);
    source.addEventListener('snapshot', receiveSnapshot);
    source.addEventListener('event', receiveEvent);
    source.onopen = () => setState({ reconnecting: false });
    source.onerror = () => {
      setState({ reconnecting: true });
      onStreamError?.();
    };
    closeStream = () => {
      active = false;
      clearInterval(pollTimer);
      page?.removeEventListener?.('visibilitychange', onVisibility);
      source.removeEventListener('snapshot', receiveSnapshot);
      source.removeEventListener('event', receiveEvent);
      source.onopen = null;
      source.onerror = null;
      source.close();
    };
  }

  function disconnect() {
    closeStream?.();
    closeStream = null;
  }

  function reset() {
    disconnect();
    requestSeq += 1;
    latestRun = null;
    setState(initialState);
  }

  async function loadRun(runId: string, followLatest: boolean) {
    if (!runId) return;
    const req = ++requestSeq;
    setState({ selectedRunId: runId, followLatest, syncStatus: 'loading' });
    try {
      const snapshot = await readRun(runId);
      if (req !== requestSeq || state.selectedRunId !== runId) return;
      adopt(snapshot);
      refreshRecentRuns(() => req === requestSeq);
    } catch (error) {
      if (req === requestSeq && state.selectedRunId === runId) {
        setState({ syncStatus: 'error' });
        onError(error);
      }
    }
  }

  /** The user opens a run from the run history; `pinned` keeps it even when a newer run starts. */
  const selectRun = (runId: string, pinned = false) => loadRun(runId, !pinned && runId === state.latestRunId);

  /** The workbench launched or restored its own run. */
  const followRun = (runId: string) => loadRun(runId, true);

  async function backToLatest() {
    if (state.latestRunId) {
      await loadRun(state.latestRunId, true);
    } else {
      setState({ followLatest: true });
    }
  }

  async function refresh() {
    const req = ++requestSeq;
    try {
      const targetId = state.selectedRunId;
      const useSelectedRun = Boolean(targetId && (!state.followLatest || targetId !== state.latestRunId));
      const snapshot = await readRun(useSelectedRun ? targetId : null);
      if (req !== requestSeq) return;
      adopt(snapshot, useSelectedRun ? {} : { selectedRunId: runIdOf(snapshot) });
      refreshRecentRuns(() => req === requestSeq);
    } catch (error) {
      if (req === requestSeq) {
        if (state.selectedRunId && state.selectedRunId !== runIdOf(state.snapshot)) {
          setState({ syncStatus: 'error' });
        }
        onError(error);
      }
    }
  }

  async function changeRun(runId: string, action: RunAction, note = ''): Promise<boolean> {
    if (state.controlsBusy) return false;
    setState({ controlsBusy: true });
    try {
      return await performRunAction(client, refresh, onError, runId, action, note);
    } finally {
      setState({ controlsBusy: false });
    }
  }

  return {
    getState: () => state,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    connect,
    disconnect,
    reset,
    selectRun,
    followRun,
    backToLatest,
    refresh,
    changeRun,
  };
}

export function useRunStore(store: RunStore): RunStoreState {
  return useSyncExternalStore(store.subscribe, store.getState, store.getState);
}
