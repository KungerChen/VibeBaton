import { act, createElement, StrictMode } from 'react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { ApiError, type GuidedSession, type GuidedSessionPatch } from '../../api/client';
import { deferred, mount, unmountAll } from '../../testSupport/reactDom';
import { createLaunchRequestId, PendingLaunchConflict, useGuidedSession, type GuidedSessionApi, type GuidedSessionState } from './useGuidedSession';

function initialSession(): GuidedSession {
  return {
    schema_version: 1, active_stage: 'setup', workspace_path: '/repo',
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: { mode: null, lineup: { roles: { old: 'old-provider' }, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
    active_run_id: null, open_human_gate: null, open_drawer: null,
  };
}

describe('useGuidedSession', () => {
  let state: GuidedSessionState;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('crypto', { randomUUID: vi.fn(() => 'stable-launch-id') });
  });

  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  async function mountSession(api: GuidedSessionApi, strict = false, preserveDraft?: Parameters<typeof useGuidedSession>[2]) {
    function Probe({ client }: { client: GuidedSessionApi }) { state = useGuidedSession(client, 400, preserveDraft); return null; }
    const element = createElement(Probe, { client: api });
    const { render } = await mount(strict ? createElement(StrictMode, null, element) : element);
    return {
      async rerender(client: GuidedSessionApi) {
        await render(createElement(Probe, { client }));
      },
    };
  }

  test('loads on mount and coalesces edits into a debounced partial save', async () => {
    const loaded = initialSession();
    const saved = { ...loaded, active_stage: 'blueprint' as const, brainstorm: { ...loaded.brainstorm, latest_rfc_draft: '# edited' } };
    const api = { getGuidedSession: vi.fn().mockResolvedValue(loaded), saveGuidedSession: vi.fn().mockResolvedValue(saved), resetGuidedSession: vi.fn() };
    await mountSession(api);
    expect(state.loading).toBe(false);
    expect(state.session).toEqual(loaded);
    act(() => {
      state.save({ active_stage: 'blueprint' });
      state.save({ brainstorm: { latest_rfc_draft: '# edited' } });
    });
    expect(state.session?.brainstorm.latest_rfc_draft).toBe('# edited');
    await act(async () => { vi.advanceTimersByTime(399); });
    expect(api.saveGuidedSession).not.toHaveBeenCalled();
    await act(async () => { vi.advanceTimersByTime(1); });
    expect(api.saveGuidedSession).toHaveBeenCalledOnce();
    expect(api.saveGuidedSession).toHaveBeenCalledWith({ active_stage: 'blueprint', brainstorm: { latest_rfc_draft: '# edited' } });
    expect(state.session).toEqual(saved);
  });

  test('serializes writes and keeps a newer edit visible while the first write is in flight', async () => {
    const loaded = initialSession();
    const first = deferred<GuidedSession>();
    const firstSaved = { ...loaded, brainstorm: { ...loaded.brainstorm, latest_rfc_draft: '# first' } };
    const secondSaved = { ...firstSaved, brainstorm: { ...firstSaved.brainstorm, selected_l0_model: 'codex:test' } };
    const api = { getGuidedSession: vi.fn().mockResolvedValue(loaded), saveGuidedSession: vi.fn().mockReturnValueOnce(first.promise).mockResolvedValueOnce(secondSaved), resetGuidedSession: vi.fn() };
    await mountSession(api);
    act(() => state.save({ brainstorm: { latest_rfc_draft: '# first' } }));
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(state.saving).toBe(true);
    act(() => state.save({ brainstorm: { selected_l0_model: 'codex:test' } }));
    expect(state.session?.brainstorm.selected_l0_model).toBe('codex:test');
    expect(api.saveGuidedSession).toHaveBeenCalledTimes(1);
    await act(async () => { first.resolve(firstSaved); });
    expect(api.saveGuidedSession).toHaveBeenCalledTimes(2);
    expect(state.session).toEqual(secondSaved);
    expect(state.saving).toBe(false);
  });

  test('binds every draft write to the workspace that supplied the session', async () => {
    const workspace = { path: '/repo', generation: 7 };
    const loaded = initialSession();
    const api = {
      getGuidedSession: vi.fn().mockResolvedValue({ ...loaded, workspace }),
      saveGuidedSession: vi.fn().mockResolvedValue(loaded),
      resetGuidedSession: vi.fn(),
    };
    await mountSession(api);
    const draft = { brainstorm: { latest_rfc_draft: '# Source draft' } };
    const stage = { active_stage: 'blueprint' } as const;
    await act(async () => { state.save(draft); await state.flush(); });
    await act(async () => { state.save(stage); vi.advanceTimersByTime(400); });

    expect(api.saveGuidedSession.mock.calls).toEqual([[draft, workspace], [stage, workspace]]);
  });

  test('preserves in-flight pasted text without recovering the old run selection', async () => {
    const alpha = { path: '/repo', generation: 7 };
    const beta = { path: '/beta', generation: 8 };
    const loaded = initialSession();
    const first = deferred<GuidedSession>();
    const source = { getGuidedSession: vi.fn().mockResolvedValue({ ...loaded, workspace: alpha }),
      saveGuidedSession: vi.fn().mockReturnValue(first.promise), resetGuidedSession: vi.fn() };
    const target = { getGuidedSession: vi.fn().mockResolvedValue({ ...loaded, workspace: beta }),
      saveGuidedSession: vi.fn(), resetGuidedSession: vi.fn() };
    const preserveDraft = vi.fn();
    const hook = await mountSession(source, false, preserveDraft);
    const draft = { guided_entry: 'paste', guided_pasted_rfc: '# Unsaved RFC' };
    act(() => state.save({ active_run_id: 'run-alpha', brainstorm: draft }));
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(state.saving).toBe(true);

    await hook.rerender(target);
    await act(async () => { first.resolve({ ...loaded, brainstorm: { ...loaded.brainstorm, ...draft } }); });

    expect(preserveDraft).toHaveBeenCalledExactlyOnceWith(alpha, draft);
    expect(target.saveGuidedSession).not.toHaveBeenCalled();
    expect(state.session).toEqual(loaded);
  });

  test.each(['explicit', 'automatic', 'retry'])('separates a failed reply from a later model choice (%s)', async mode => {
    const workspace = { path: '/repo', generation: 7 };
    const loaded = initialSession();
    const save = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue(loaded);
    if (mode !== 'retry') save.mockRejectedValueOnce(new Error('offline'));
    const api = { getGuidedSession: vi.fn().mockResolvedValue({ ...loaded, workspace }), saveGuidedSession: save, resetGuidedSession: vi.fn() };
    const preserve = vi.fn();
    const hook = await mountSession(api, false, preserve);
    const reply = { brainstorm: { guided_turn_snapshot: '{}', selected_l0_model: 'codex:old' } };
    const edits = { selected_l0_model: mode === 'automatic' ? null : 'codex:last', guided_input: 'New notes' };
    await act(async () => { state.save(reply); await expect(state.flush()).rejects.toThrow('offline'); });
    await act(async () => {
      state.save({ brainstorm: { selected_l0_model: 'codex:first' } });
      state.save({ brainstorm: { guided_input: edits.guided_input } });
      state.save({ brainstorm: { selected_l0_model: edits.selected_l0_model } });
      if (mode === 'retry') await state.flush();
      else await expect(state.flush()).rejects.toThrow('offline');
    });
    await hook.rerender({ ...api });
    if (mode === 'retry') {
      expect(save.mock.calls).toEqual([[reply, workspace], [reply, workspace], [{ brainstorm: edits }, workspace]]);
      expect(preserve).not.toHaveBeenCalled();
    } else expect(preserve).toHaveBeenCalledExactlyOnceWith(workspace, edits);
  });

  test.each(['reply', 'snapshot'])('preserves only manual RFC edits around an automatic %s', async source => {
    const workspace = { path: '/repo', generation: 7 };
    const api = { getGuidedSession: vi.fn().mockResolvedValue({ ...initialSession(), workspace }),
      saveGuidedSession: vi.fn(), resetGuidedSession: vi.fn() };
    const preserve = vi.fn();
    const hook = await mountSession(api, false, preserve);
    const generated = { brainstorm: { guided_pasted_rfc: '# Generated', ...(source === 'reply'
      ? { guided_turn_snapshot: '{}', selected_l0_model: 'codex:old' } : { latest_rfc_draft: '# Generated' }) } };
    const manual = { brainstorm: { guided_pasted_rfc: '', selected_l0_model: null } };
    for (const writes of [[generated], [manual, generated], [generated, manual]]) {
      act(() => { for (const patch of writes) state.save(patch); });
      await hook.rerender({ ...api });
      if (writes.length === 1) expect.soft(preserve).not.toHaveBeenCalled();
      else expect.soft(preserve).toHaveBeenCalledExactlyOnceWith(workspace, manual.brainstorm);
      preserve.mockClear();
    }
    expect(api.saveGuidedSession).not.toHaveBeenCalled();
  });

  test('preserves map clear followed by additions as two ordered writes', async () => {
    const loaded = initialSession();
    const cleared = { ...loaded, workflow: { ...loaded.workflow, lineup: { roles: {}, model_overrides: {} } } };
    const replaced = { ...cleared, workflow: { ...cleared.workflow, lineup: { roles: { planner: 'new-provider' }, model_overrides: {} } } };
    const api = { getGuidedSession: vi.fn().mockResolvedValue(loaded), saveGuidedSession: vi.fn().mockResolvedValueOnce(cleared).mockResolvedValueOnce(replaced), resetGuidedSession: vi.fn() };
    await mountSession(api);
    act(() => {
      state.save({ workflow: { lineup: { roles: {} } } });
      state.save({ workflow: { lineup: { roles: { planner: 'new-provider' } } } });
    });
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(api.saveGuidedSession.mock.calls).toEqual([
      [{ workflow: { lineup: { roles: {} } } }],
      [{ workflow: { lineup: { roles: { planner: 'new-provider' } } } }],
    ]);
    expect(state.session?.workflow.lineup.roles).toEqual({ planner: 'new-provider' });
  });

  test('keeps null map deletions in a coalesced server patch', async () => {
    const loaded = initialSession();
    const saved = { ...loaded, workflow: { ...loaded.workflow, lineup: { roles: { planner: 'new' }, model_overrides: {} } } };
    const api = { getGuidedSession: vi.fn().mockResolvedValue(loaded), saveGuidedSession: vi.fn().mockResolvedValue(saved), resetGuidedSession: vi.fn() };
    await mountSession(api);
    act(() => {
      state.save({ workflow: { lineup: { roles: { old: null } } } });
      state.save({ workflow: { lineup: { roles: { planner: 'new' } } } });
    });
    expect(state.session?.workflow.lineup.roles).toEqual({ planner: 'new' });
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(api.saveGuidedSession).toHaveBeenCalledWith({ workflow: { lineup: { roles: { old: null, planner: 'new' } } } });
  });

  test('persists one launch ID before returning, retains it on failure and reuses it on retry', async () => {
    const loaded = initialSession();
    const failure = new Error('disk unavailable');
    const save = vi.fn<(patch: GuidedSessionPatch) => Promise<GuidedSession>>()
      .mockRejectedValueOnce(failure)
      .mockImplementation(async (patch) => ({ ...loaded, workflow: { ...loaded.workflow, launch_request_id: patch.workflow!.launch_request_id! } }));
    const api = { getGuidedSession: vi.fn().mockResolvedValue(loaded), saveGuidedSession: save, resetGuidedSession: vi.fn() };
    await mountSession(api);
    await act(async () => { await expect(state.ensureLaunchRequestId()).rejects.toBe(failure); });
    expect(state.error).toBe(failure);
    expect(state.session?.workflow.launch_request_id).toBe('stable-launch-id');
    await act(async () => {
      const [first, second] = await Promise.all([state.ensureLaunchRequestId(), state.ensureLaunchRequestId()]);
      expect(first).toBe('stable-launch-id');
      expect(second).toBe(first);
    });
    expect(save).toHaveBeenCalledTimes(2);
    expect(save.mock.calls.map(([patch]) => patch.workflow?.launch_request_id)).toEqual(['stable-launch-id', 'stable-launch-id']);
    expect(crypto.randomUUID).toHaveBeenCalledOnce();
    expect(state.error).toBeNull();
  });

  test('reset waits for an in-flight save and discards queued edits', async () => {
    const loaded = initialSession();
    const write = deferred<GuidedSession>();
    const resetResult = initialSession();
    const api = { getGuidedSession: vi.fn().mockResolvedValue(loaded), saveGuidedSession: vi.fn().mockReturnValue(write.promise), resetGuidedSession: vi.fn().mockResolvedValue(resetResult) };
    await mountSession(api);
    act(() => state.save({ brainstorm: { latest_rfc_draft: '# old' } }));
    await act(async () => { vi.advanceTimersByTime(400); });
    act(() => state.save({ active_stage: 'blueprint' }));
    let resetPromise!: Promise<GuidedSession>;
    act(() => { resetPromise = state.reset(); });
    expect(api.resetGuidedSession).not.toHaveBeenCalled();
    await act(async () => { write.resolve(loaded); await resetPromise; });
    expect(api.resetGuidedSession).toHaveBeenCalledOnce();
    expect(api.saveGuidedSession).toHaveBeenCalledOnce();
    expect(state.session).toEqual(resetResult);
  });

  test('keeps queued edits available for retry if reset fails', async () => {
    const loaded = initialSession();
    const edited = { ...loaded, brainstorm: { ...loaded.brainstorm, latest_rfc_draft: '# draft' } };
    const failure = new Error('reset failed');
    const api = { getGuidedSession: vi.fn().mockResolvedValue(loaded), saveGuidedSession: vi.fn().mockResolvedValue(edited), resetGuidedSession: vi.fn().mockRejectedValue(failure) };
    await mountSession(api);
    act(() => state.save({ brainstorm: { latest_rfc_draft: '# draft' } }));
    await act(async () => { await expect(state.reset()).rejects.toBe(failure); });
    expect(state.session?.brainstorm.latest_rfc_draft).toBe('# draft');
    await act(async () => { await state.flush(); });
    expect(api.saveGuidedSession).toHaveBeenCalledWith({ brainstorm: { latest_rfc_draft: '# draft' } });
    expect(state.error).toBeNull();
  });

  test('a failed in-flight save and failed reset preserve both older and newer edits', async () => {
    const loaded = initialSession();
    const write = deferred<GuidedSession>();
    const firstSaved = { ...loaded, brainstorm: { ...loaded.brainstorm, latest_rfc_draft: '# draft' } };
    const finalSaved = { ...firstSaved, active_stage: 'blueprint' as const };
    const resetFailure = new Error('reset failed');
    const api = {
      getGuidedSession: vi.fn().mockResolvedValue(loaded),
      saveGuidedSession: vi.fn().mockReturnValueOnce(write.promise).mockResolvedValueOnce(firstSaved).mockResolvedValueOnce(finalSaved),
      resetGuidedSession: vi.fn().mockRejectedValue(resetFailure),
    };
    await mountSession(api);
    act(() => state.save({ brainstorm: { latest_rfc_draft: '# draft' } }));
    await act(async () => { vi.advanceTimersByTime(400); });
    act(() => state.save({ active_stage: 'blueprint' }));
    let resetPromise!: Promise<GuidedSession>;
    act(() => { resetPromise = state.reset(); });
    await act(async () => { write.reject(new Error('write failed')); await expect(resetPromise).rejects.toBe(resetFailure); });
    expect(state.session).toMatchObject({ active_stage: 'blueprint', brainstorm: { latest_rfc_draft: '# draft' } });
    await act(async () => { await state.flush(); });
    expect(api.saveGuidedSession.mock.calls.slice(1)).toEqual([
      [{ brainstorm: { latest_rfc_draft: '# draft' } }],
      [{ active_stage: 'blueprint' }],
    ]);
    expect(state.session).toEqual(finalSaved);
  });

  test('an old client response cannot overwrite or save edits in a new client session', async () => {
    const old = initialSession();
    const next = { ...initialSession(), workspace_path: '/next' };
    const oldWrite = deferred<GuidedSession>();
    const oldApi = { getGuidedSession: vi.fn().mockResolvedValue(old), saveGuidedSession: vi.fn().mockReturnValue(oldWrite.promise), resetGuidedSession: vi.fn() };
    const nextSaved = { ...next, brainstorm: { ...next.brainstorm, latest_rfc_draft: '# next' } };
    const nextApi = { getGuidedSession: vi.fn().mockResolvedValue(next), saveGuidedSession: vi.fn().mockResolvedValue(nextSaved), resetGuidedSession: vi.fn() };
    const hook = await mountSession(oldApi);
    act(() => state.save({ brainstorm: { latest_rfc_draft: '# old' } }));
    await act(async () => { vi.advanceTimersByTime(400); });
    await hook.rerender(nextApi);
    expect(state.saving).toBe(false);
    act(() => state.save({ brainstorm: { latest_rfc_draft: '# next' } }));
    await act(async () => { oldWrite.resolve(old); });
    expect(state.session?.workspace_path).toBe('/next');
    expect(state.session?.brainstorm.latest_rfc_draft).toBe('# next');
    await act(async () => { vi.advanceTimersByTime(400); });
    expect(oldApi.saveGuidedSession).toHaveBeenCalledTimes(1);
    expect(nextApi.saveGuidedSession).toHaveBeenCalledWith({ brainstorm: { latest_rfc_draft: '# next' } });
    expect(state.session).toEqual(nextSaved);
  });

  test('ignores the stale first load in Strict Mode', async () => {
    const oldLoad = deferred<GuidedSession>();
    const currentLoad = deferred<GuidedSession>();
    const api = { getGuidedSession: vi.fn().mockReturnValueOnce(oldLoad.promise).mockReturnValueOnce(currentLoad.promise), saveGuidedSession: vi.fn(), resetGuidedSession: vi.fn() };
    await mountSession(api, true);
    const current = { ...initialSession(), workspace_path: '/current' };
    await act(async () => { currentLoad.resolve(current); });
    await act(async () => { oldLoad.resolve({ ...initialSession(), workspace_path: '/stale' }); });
    expect(state.session?.workspace_path).toBe('/current');
  });

  test('creates a UUID-shaped ID from secure random bytes when randomUUID is unavailable', () => {
    vi.stubGlobal('crypto', { getRandomValues: (bytes: Uint8Array) => bytes.fill(0) });
    expect(createLaunchRequestId()).toBe('00000000-0000-4000-8000-000000000000');
  });

  test('sends expected_revision on every PUT, advances it on ack, and supports syncRevision', async () => {
    const workspace = { path: '/repo', generation: 3 };
    const loaded = { ...initialSession(), revision: 2 };
    const rev3 = { ...loaded, revision: 3, brainstorm: { ...loaded.brainstorm, guided_pasted_rfc: '# v1' } };
    const rev6 = { ...rev3, revision: 6, active_stage: 'blueprint' as const };
    const save = vi.fn().mockResolvedValueOnce(rev3).mockResolvedValueOnce(rev6);
    const api = { getGuidedSession: vi.fn().mockResolvedValue({ ...loaded, workspace }), saveGuidedSession: save, resetGuidedSession: vi.fn() };
    await mountSession(api);

    await act(async () => {
      state.save({ brainstorm: { guided_pasted_rfc: '# v1' } });
      await state.flush();
    });
    expect(save).toHaveBeenLastCalledWith({ brainstorm: { guided_pasted_rfc: '# v1' } }, workspace, 2);

    act(() => state.syncRevision?.(5));
    await act(async () => {
      state.save({ active_stage: 'blueprint' });
      await state.flush();
    });
    expect(save).toHaveBeenLastCalledWith({ active_stage: 'blueprint' }, workspace, 5);
  });

  test('enters conflict mode on 409 SESSION_CONFLICT without overwriting server or dropping local draft', async () => {
    const workspace = { path: '/repo', generation: 1 };
    const loaded = { ...initialSession(), revision: 4 };
    const conflict = new ApiError(409, 'Session updated elsewhere', { code: 'SESSION_CONFLICT' });
    const save = vi.fn().mockRejectedValueOnce(conflict);
    const api = { getGuidedSession: vi.fn().mockResolvedValue({ ...loaded, workspace }), saveGuidedSession: save, resetGuidedSession: vi.fn() };
    await mountSession(api);

    await act(async () => {
      state.save({ brainstorm: { guided_pasted_rfc: '# Local unsent draft' } });
      await expect(state.flush()).rejects.toBe(conflict);
    });
    expect(state.sessionConflict).toBe(true);
    expect(state.canSave).toBe(false);
    expect(state.error).toBeNull();
    // Local draft stays visible for the user to copy and is never resent to the server.
    expect(state.session?.brainstorm.guided_pasted_rfc).toBe('# Local unsent draft');
    await act(async () => { await state.flush(); });
    expect(save).toHaveBeenCalledTimes(1);
  });

  test('maps 409 SESSION_CONFLICT during atomic launch freeze to PendingLaunchConflict without retrying', async () => {
    const workspace = { path: '/repo', generation: 1 };
    const loaded = { ...initialSession(), revision: 2 };
    const conflict = new ApiError(409, 'Another window prepared a launch', { code: 'SESSION_CONFLICT' });
    const save = vi.fn().mockRejectedValueOnce(conflict);
    const api = { getGuidedSession: vi.fn().mockResolvedValue({ ...loaded, workspace }), saveGuidedSession: save, resetGuidedSession: vi.fn() };
    await mountSession(api);

    const pending = JSON.stringify({ launch_request_id: 'key-a', rfc_markdown: '# Draft A', mode: 'overnight', lineup: loaded.workflow.lineup });
    await act(async () => {
      state.save({
        brainstorm: { latest_rfc_draft: '# Draft A', guided_pasted_rfc: '# Draft A' },
        workflow: { launch_request_id: 'key-a', guided_pending_launch: pending },
      });
      await expect(state.flush()).rejects.toBeInstanceOf(PendingLaunchConflict);
    });
    expect(state.sessionConflict).toBe(true);
    expect(state.canSave).toBe(false);
    expect(state.needsLaunchCheck).toBe(false);
    expect(api.getGuidedSession).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenCalledTimes(1);
  });

  test('rechecks uncertain atomic launch freeze via GET using revision without auto-launching', async () => {
    const workspace = { path: '/repo', generation: 1 };
    const loaded = { ...initialSession(), revision: 2 };
    const pending = JSON.stringify({ launch_request_id: 'key-a', rfc_markdown: '# Draft A', mode: 'overnight', lineup: loaded.workflow.lineup });
    const committed = {
      ...loaded, revision: 3,
      brainstorm: { ...loaded.brainstorm, latest_rfc_draft: '# Draft A', guided_pasted_rfc: '# Draft A' },
      workflow: { ...loaded.workflow, launch_request_id: 'key-a', guided_pending_launch: pending },
    };
    const api = {
      getGuidedSession: vi.fn()
        .mockResolvedValueOnce({ ...loaded, workspace })
        .mockResolvedValueOnce({ ...committed, workspace }),
      saveGuidedSession: vi.fn().mockRejectedValueOnce(new Error('network timeout')),
      resetGuidedSession: vi.fn(),
    };
    await mountSession(api);

    await act(async () => {
      state.save({
        brainstorm: { latest_rfc_draft: '# Draft A', guided_pasted_rfc: '# Draft A' },
        workflow: { launch_request_id: 'key-a', guided_pending_launch: pending },
      });
      await expect(state.flush()).rejects.toThrow('network timeout');
    });
    // Recheck read back our committed freeze at revision 3, without resending PUT or auto-launching.
    expect(api.saveGuidedSession).toHaveBeenCalledTimes(1);
    expect(api.getGuidedSession).toHaveBeenCalledTimes(2);
    expect(state.needsLaunchCheck).toBe(false);
    expect(state.sessionConflict).toBe(false);
    expect(state.session?.revision).toBe(3);
    expect(state.session?.workflow.guided_pending_launch).toBe(pending);
  });
});
