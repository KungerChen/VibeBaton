import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ApiError, type BatonApiClient, type GuidedSession, type GuidedSessionPatch } from '../../api/client';
import { sameWorkspace, type WorkspaceIdentity } from '../../lib/workspaceEvents';

export type GuidedSessionApi = Pick<BatonApiClient, 'getGuidedSession' | 'saveGuidedSession' | 'resetGuidedSession'>;

export class PendingLaunchConflict extends Error {}

export function isSessionConflictError(reason: unknown): reason is ApiError {
  return reason instanceof ApiError && reason.status === 409 && reason.code === 'SESSION_CONFLICT';
}

function pendingLaunchId(value: unknown): string | null {
  try {
    const parsed: unknown = typeof value === 'string' ? JSON.parse(value) : value;
    const id = parsed && typeof parsed === 'object' ? (parsed as { launch_request_id?: unknown }).launch_request_id : null;
    return typeof id === 'string' && id ? id : null;
  } catch { return null; }
}

export type BlueprintDraft = {
  guided_input?: string;
  guided_carried_draft_token?: string;
  guided_pasted_rfc?: string;
  guided_entry?: 'chat' | 'paste' | 'saved-editor';
  selected_l0_model?: string | null;
};

// Reply metadata echoes the displayed selection even when the user never changed it.
function editedModelChoice(edit: GuidedSessionPatch['brainstorm']) {
  return edit?.guided_turn_snapshot === undefined ? edit?.selected_l0_model : undefined;
}

// A reply or a parent snapshot copies the RFC into the editor without a paste event.
function hasRfcMetadata(edit: GuidedSessionPatch['brainstorm']) {
  return edit?.guided_turn_snapshot !== undefined || edit?.latest_rfc_draft !== undefined;
}

function mixesDraftSources(metadata: GuidedSessionPatch['brainstorm'], edit: GuidedSessionPatch['brainstorm']) {
  return (metadata?.guided_turn_snapshot !== undefined && editedModelChoice(edit) !== undefined)
    || (hasRfcMetadata(metadata) && !hasRfcMetadata(edit) && typeof edit?.guided_pasted_rfc === 'string');
}

// Preserve the user's edits separately from the values copied into a server patch.
type LaunchCheckContext = {
  expected: GuidedSession;
  expectedRevision?: number;
  pendingLaunchId?: string | null;
};
type QueuedSave = { patch: GuidedSessionPatch; edits: BlueprintDraft; checkLaunch?: LaunchCheckContext };
type SaveSource = 'rfc-seed' | { guided_input: string };

export function blueprintEdits(patch: GuidedSessionPatch, source?: SaveSource): BlueprintDraft {
  // Keep the input until the stage is acknowledged, without sending the text twice.
  const draft: BlueprintDraft = typeof source === 'object' ? { ...source } : {};
  const edit = patch.brainstorm;
  if (typeof edit?.guided_input === 'string') {
    draft.guided_input = edit.guided_input;
    if (typeof edit.guided_carried_draft_token === 'string') draft.guided_carried_draft_token = edit.guided_carried_draft_token;
  }
  if (source !== 'rfc-seed' && !hasRfcMetadata(edit) && typeof edit?.guided_pasted_rfc === 'string') {
    draft.guided_pasted_rfc = edit.guided_pasted_rfc;
  }
  if (edit?.guided_entry === 'chat' || edit?.guided_entry === 'paste') {
    // A mode-only switch reopens the stored text, including a deliberate clear.
    draft.guided_entry = edit.guided_entry === 'paste' && edit.guided_pasted_rfc === undefined
      ? 'saved-editor' : edit.guided_entry;
  }
  const model = editedModelChoice(edit);
  if (model !== undefined) draft.selected_l0_model = model;
  return draft;
}

/** The workbench holds this lock from before its final save through the switch result. */
export interface GuidedSessionSwitchLock {
  flush(): Promise<void>;
  release(): void;
}

export interface GuidedSessionState {
  session: GuidedSession | null;
  /** Workspace returned with the loaded session, independently of the saved folder field. */
  workspace?: WorkspaceIdentity;
  loading: boolean;
  saving: boolean;
  /** Includes edits still in the debounce queue and writes waiting for retry. */
  pendingInput?: boolean;
  error: unknown | null;
  canSave?: boolean;
  /** A lost launch preparation receipt must be checked by reading, never by resending the write. */
  needsLaunchCheck?: boolean;
  /** Another window or device advanced the server revision; local edits stay readable without overwriting. */
  sessionConflict?: boolean;
  /** Advance the tracked revision after a server-side transition (e.g. brainstorm chat or run start). */
  syncRevision?(revision: number | undefined): void;
  /** Queue a partial server merge and update the local view immediately. */
  save(patch: GuidedSessionPatch, source?: SaveSource): void;
  /** Wait for all queued writes; call before a workspace switch or launch. */
  flush(): Promise<GuidedSession>;
  /** Persist and reuse one key until the session explicitly starts a new launch intent. */
  ensureLaunchRequestId(): Promise<string>;
  /** Discard queued edits and reset after any in-flight write settles. */
  reset(visible?: GuidedSession): Promise<GuidedSession>;
}

/** Entering the editor and recovering that choice should present the same current RFC. */
export function openRfcEditor(save: GuidedSessionState['save'], draft: GuidedSession['brainstorm'],
  current: string, other: BlueprintDraft = {}) {
  const entry = { ...other, guided_entry: 'paste' };
  const saved = draft.guided_pasted_rfc;
  if (current.trim() && !(typeof saved === 'string' && saved.trim())) {
    save({ brainstorm: { ...entry, guided_pasted_rfc: current } }, 'rfc-seed');
  } else save({ brainstorm: entry });
}

type ObjectValue = Record<string, unknown>;
const isObject = (value: unknown): value is ObjectValue =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const isLineupMap = (path: string) => path === 'workflow.lineup.roles' || path === 'workflow.lineup.model_overrides';

// Session patches recursively merge, except that an empty lineup map clears it.
// When composing patches, retain null tombstones until the server receives them.
function mergeObjects(base: ObjectValue, patch: ObjectValue, path = '', composing = false): ObjectValue {
  if (isLineupMap(path) && Object.keys(patch).length === 0) return {};
  const result = { ...base };
  for (const [key, value] of Object.entries(patch)) {
    const childPath = path ? `${path}.${key}` : key;
    if (isLineupMap(path) && value === null && !composing) delete result[key];
    else if (isObject(value)) result[key] = mergeObjects(isObject(result[key]) ? result[key] as ObjectValue : {}, value, childPath, composing);
    else result[key] = value;
  }
  return result;
}

/** The acknowledged session with every edit still waiting to be written. */
const withQueued = (saved: GuidedSession, queue: readonly QueuedSave[]) =>
  queue.reduce((view, { patch }) => mergeObjects(view, patch) as GuidedSession, saved);

function lineupMaps(patch: GuidedSessionPatch): (Record<string, string | null> | undefined)[] {
  return [patch.workflow?.lineup?.roles, patch.workflow?.lineup?.model_overrides];
}

function enqueue(queue: QueuedSave[], patch: GuidedSessionPatch, edits: BlueprintDraft): void {
  const previous = queue[queue.length - 1];
  const before = previous && lineupMaps(previous.patch);
  const after = lineupMaps(patch);
  // Clearing a map and adding entries requires two writes: a nonempty map merges on the server.
  const needsSeparateWrite = before?.some((map, index) => map !== undefined && Object.keys(map).length === 0
    && after[index] !== undefined && Object.keys(after[index]!).length > 0);
  const prior = previous?.patch.brainstorm;
  const mixed = mixesDraftSources(prior, patch.brainstorm) || mixesDraftSources(patch.brainstorm, prior);
  if (!previous || previous.checkLaunch || needsSeparateWrite || mixed) queue.push({ patch: structuredClone(patch), edits });
  else {
    previous.patch = mergeObjects(previous.patch, patch, '', true) as GuidedSessionPatch;
    Object.assign(previous.edits, edits);
  }
}

async function checkLaunchSave(api: GuidedSessionApi, context: LaunchCheckContext, workspace?: WorkspaceIdentity) {
  const { expected, expectedRevision, pendingLaunchId: expectedPendingId } = context;
  const { workspace: source, ...saved } = await api.getGuidedSession();
  const pending = saved.workflow.guided_pending_launch;
  const sameContent = expectedRevision !== undefined
    ? saved.revision === expectedRevision
      || (saved.revision === expectedRevision + 1 && expectedPendingId && pendingLaunchId(pending) === expectedPendingId)
    : saved.workflow.launch_request_id === expected.workflow.launch_request_id
      && (pending == null || pending === expected.workflow.guided_pending_launch)
      && JSON.stringify(saved.brainstorm) === JSON.stringify(expected.brainstorm);
  if (!sameContent || !sameWorkspace(workspace ?? null, source ?? null) || saved.workspace_path !== expected.workspace_path
    || saved.active_stage !== expected.active_stage || saved.active_run_id !== expected.active_run_id) {
    throw new Error('The session changed before the launch was confirmed');
  }
  return saved;
}

export function createLaunchRequestId(): string {
  if (typeof globalThis.crypto?.randomUUID === 'function') return globalThis.crypto.randomUUID();
  if (typeof globalThis.crypto?.getRandomValues !== 'function') throw new Error('Secure random IDs are unavailable');
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** Keep api stable for the lifetime of a workspace; flush before changing workspaces. */
export function useGuidedSession(api: GuidedSessionApi, debounceMs = 400,
  preserveDraft?: (workspace: WorkspaceIdentity, draft: BlueprintDraft) => void): GuidedSessionState {
  const [session, setSession] = useState<GuidedSession | null>(null);
  const [workspace, setWorkspace] = useState<WorkspaceIdentity>();
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState<boolean | 'reset'>(false);
  const [needsLaunchCheck, setNeedsLaunchCheck] = useState(false);
  const [sessionConflict, setSessionConflict] = useState(false);
  const [error, setError] = useState<unknown | null>(null);
  const sessionRef = useRef<GuidedSession | null>(null);
  const revisionRef = useRef<number | undefined>(undefined);
  const sessionConflictRef = useRef(false);
  const workspaceRef = useRef<WorkspaceIdentity | undefined>(undefined);
  const queue = useRef<QueuedSave[]>([]);
  const resetQueue = useRef<QueuedSave[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const inFlight = useRef<Promise<GuidedSession> | null>(null);
  const inFlightWrite = useRef<QueuedSave | null>(null);
  const launchKeyPromise = useRef<Promise<string> | null>(null);
  const mounted = useRef(false);
  const resetting = useRef(false);
  const generation = useRef(0);

  const publish = (view: GuidedSession) => {
    sessionRef.current = view;
    if (mounted.current) setSession(view);
  };
  // Compare unacknowledged edits to the saved version when this workspace is next loaded.
  const keepEdits = useCallback(() => {
    const source = workspaceRef.current;
    if (!preserveDraft || !source) return;
    const draft: BlueprintDraft = {};
    for (const write of [inFlightWrite.current, ...queue.current, ...resetQueue.current]) Object.assign(draft, write?.edits);
    if (Object.keys(draft).length) preserveDraft(source, draft);
  }, [preserveDraft]);

  // Transfer edits before the next workspace installs its leave guard, even on a mobile resize.
  useLayoutEffect(() => keepEdits, [api, keepEdits]);
  useEffect(() => {
    const read = new AbortController();
    const currentGeneration = ++generation.current;
    mounted.current = true;
    setSession(null);
    setWorkspace(undefined);
    setLoading(true);
    setSaving(false);
    setNeedsLaunchCheck(false);
    setSessionConflict(false);
    setError(null);
    void api.getGuidedSession(read.signal).then(({ workspace, ...loaded }) => {
      if (read.signal.aborted) return;
      workspaceRef.current = workspace;
      publish(loaded);
      revisionRef.current = typeof loaded.revision === 'number' ? loaded.revision : undefined;
      setWorkspace(workspace);
    }).catch((reason: unknown) => {
      if (!read.signal.aborted) setError(reason);
    }).finally(() => {
      if (!read.signal.aborted) setLoading(false);
    });
    return () => {
      read.abort();
      mounted.current = false;
      if (generation.current === currentGeneration) generation.current += 1;
      clearTimeout(timer.current);
      queue.current = [];
      resetQueue.current = [];
      sessionRef.current = null;
      revisionRef.current = undefined;
      sessionConflictRef.current = false;
      workspaceRef.current = undefined;
      inFlight.current = null;
      inFlightWrite.current = null;
      launchKeyPromise.current = null;
      resetting.current = false;
    };
  }, [api, keepEdits]);

  const flush = useCallback(async (): Promise<GuidedSession> => {
    const currentGeneration = generation.current;
    clearTimeout(timer.current);
    timer.current = undefined;
    if (resetting.current) throw new Error('Session reset is in progress');
    if (inFlight.current) {
      await inFlight.current;
      if (generation.current !== currentGeneration || resetting.current) throw new Error('Session changed during save');
      if (queue.current.length) return flush();
    }
    if (!sessionRef.current) throw new Error('Session is not loaded');
    if (!queue.current.length) return sessionRef.current;
    const workspace = workspaceRef.current;
    if (mounted.current) setSaving(true);
    let preparationFailure: { reason: unknown } | undefined;
    const operation = (async () => {
      while (queue.current.length) {
        const write = queue.current.shift()!;
        inFlightWrite.current = write;
        const { patch } = write;
        const preparing = typeof patch.workflow?.guided_pending_launch === 'string' ? sessionRef.current : null;
        const rev = revisionRef.current;
        let saved: GuidedSession;
        try {
          saved = write.checkLaunch ? await checkLaunchSave(api, write.checkLaunch, workspace)
            : rev !== undefined ? await api.saveGuidedSession(patch, workspace, rev)
            : workspace ? await api.saveGuidedSession(patch, workspace)
            : await api.saveGuidedSession(patch);
        } catch (reason) {
          if (generation.current === currentGeneration) {
            if (isSessionConflictError(reason)) {
              if (resetting.current) resetQueue.current.unshift(write);
              else keepEdits();
              queue.current = [];
              sessionConflictRef.current = true;
              setSessionConflict(true);
              setNeedsLaunchCheck(false);
              throw preparing ? new PendingLaunchConflict() : reason;
            }
            if (preparing && reason instanceof ApiError && reason.status === 403) {
              throw reason;
            }
            queue.current.unshift(write);
            // startRun has not been called. The server may still have saved the frozen request.
            if (preparing && !write.checkLaunch) {
              write.checkLaunch = {
                expected: preparing,
                expectedRevision: rev,
                pendingLaunchId: pendingLaunchId(patch.workflow?.guided_pending_launch),
              };
              preparationFailure = { reason };
              continue;
            }
            if (write.checkLaunch) setNeedsLaunchCheck(true);
          }
          throw reason;
        } finally {
          if (generation.current === currentGeneration) inFlightWrite.current = null;
        }
        if (generation.current !== currentGeneration) throw new Error('Session changed during save');
        if (write.checkLaunch) setNeedsLaunchCheck(false);
        if (typeof saved.revision === 'number') revisionRef.current = saved.revision;
        publish(withQueued(saved, queue.current));
      }
      // Reading back the receipt must never turn a failed preparation into an automatic launch.
      if (preparationFailure) throw preparationFailure.reason;
      return sessionRef.current!;
    })();
    inFlight.current = operation;
    try {
      const saved = await operation;
      if (mounted.current && generation.current === currentGeneration) setError(null);
      return saved;
    } catch (reason) {
      if (mounted.current && generation.current === currentGeneration) {
        setError(sessionConflictRef.current || (preparationFailure && !queue.current.length) ? null : reason);
      }
      throw reason;
    } finally {
      if (inFlight.current === operation) inFlight.current = null;
      if (mounted.current && generation.current === currentGeneration && !resetting.current) setSaving(false);
    }
  }, [api, keepEdits]);

  const syncRevision = useCallback((revision: number | undefined) => {
    if (typeof revision === 'number') {
      revisionRef.current = revision;
      if (sessionRef.current) sessionRef.current = { ...sessionRef.current, revision };
    }
  }, []);

  const save = useCallback<GuidedSessionState['save']>((patch, source) => {
    if (!sessionRef.current || resetting.current || sessionConflictRef.current) throw new Error('Session is not ready to save');
    enqueue(queue.current, patch, blueprintEdits(patch, source));
    publish(mergeObjects(sessionRef.current, patch) as GuidedSession);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => { void flush().catch(() => {}); }, Math.max(0, debounceMs));
  }, [debounceMs, flush]);

  const ensureLaunchRequestId = useCallback((): Promise<string> => {
    if (launchKeyPromise.current) return launchKeyPromise.current;
    const operation = (async () => {
      const currentGeneration = generation.current;
      if (!sessionRef.current) throw new Error('Session is not loaded');
      const id = sessionRef.current.workflow.launch_request_id || createLaunchRequestId();
      if (!sessionRef.current.workflow.launch_request_id) save({ workflow: { launch_request_id: id } });
      const saved = await flush();
      if (generation.current !== currentGeneration || resetting.current) throw new Error('Session changed during launch preparation');
      if (saved.workflow.guided_pending_launch) throw new PendingLaunchConflict();
      if (saved.workflow.launch_request_id !== id) throw new Error('Launch request ID was not saved');
      return id;
    })();
    launchKeyPromise.current = operation;
    void operation.finally(() => {
      if (launchKeyPromise.current === operation) launchKeyPromise.current = null;
    }).catch(() => {});
    return operation;
  }, [flush, save]);

  const reset = useCallback(async (visible?: GuidedSession): Promise<GuidedSession> => {
    if (resetting.current) throw new Error('Session reset is already in progress');
    if (!sessionRef.current) throw new Error('Session is not loaded');
    const currentGeneration = generation.current;
    const workspace = workspaceRef.current;
    resetting.current = true;
    clearTimeout(timer.current);
    resetQueue.current = queue.current;
    queue.current = [];
    if (mounted.current) setSaving('reset');
    try {
      // A started write must finish before reset, or it could restore the discarded draft.
      if (inFlight.current) await inFlight.current.catch(() => {});
      if (generation.current !== currentGeneration) throw new Error('Session changed during reset');
      resetQueue.current = [...queue.current, ...resetQueue.current];
      queue.current = [];
      const fresh = await (visible ? api.resetGuidedSession(workspace, visible)
        : workspace ? api.resetGuidedSession(workspace) : api.resetGuidedSession());
      if (generation.current !== currentGeneration) throw new Error('Session changed during reset');
      publish(fresh);
      revisionRef.current = typeof fresh.revision === 'number' ? fresh.revision : undefined;
      sessionConflictRef.current = false;
      if (mounted.current) { setError(null); setNeedsLaunchCheck(false); setSessionConflict(false); }
      return fresh;
    } catch (reason) {
      if (generation.current === currentGeneration) {
        if (sessionConflictRef.current) keepEdits();
        else queue.current = [...queue.current, ...resetQueue.current];
        if (sessionRef.current) publish(withQueued(sessionRef.current, queue.current));
        // A failed Start Over is shown by the action itself. Retrying a save would not retry the reset.
        if (mounted.current && !visible) setError(reason);
      }
      throw reason;
    } finally {
      if (generation.current === currentGeneration) {
        resetQueue.current = [];
        resetting.current = false;
        if (mounted.current) setSaving(false);
      }
    }
  }, [api, keepEdits]);

  const pendingInput = [inFlightWrite.current, ...queue.current, ...resetQueue.current]
    .some(write => write?.edits.guided_input !== undefined);
  return { session, workspace, loading, saving: !!saving, pendingInput, error, needsLaunchCheck, sessionConflict,
    canSave: Boolean(session && saving !== 'reset' && !needsLaunchCheck && !sessionConflict),
    syncRevision, save, flush, ensureLaunchRequestId, reset };
}
