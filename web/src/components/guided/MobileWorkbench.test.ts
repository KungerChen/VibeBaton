import { act, createElement } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, BatonApiClient, type RunDiffFile } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import { useMobileViewport } from '../../lib/mobileViewport';
import { MobileWorkbench } from './MobileWorkbench';

// Unmount first: effect cleanups still use the stubbed globals. Extra window/document fields go in mount's `setup` option.
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

/** `mount` flushes one `act`; wait one more macrotask for the mocked requests to land. */
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });

function makeSnapshot(status = 'WAITING_HUMAN', runId = 'run-mobile-01'): LiveRunSnapshot & Record<string, unknown> {
  const nowSec = 1_800_000_000;
  return {
    run: { id: runId, status, human_prompt: 'Approve schema change?' },
    milestones: [{ id: 'M1', title: 'Core API', status: 'IN_PROGRESS' }],
    tasks: [
      { id: 'T1', title: 'Setup DB', status: 'PASSED' },
      { id: 'T2', title: 'Run migration', status: status === 'FAILED' ? 'FAILED' : 'COOLDOWN' },
    ],
    events: [
      { id: 1, kind: 'quota_waiting_until_reset', message: 'sleeping', payload_json: JSON.stringify({ provider: 'claude_sub', wait_sec: 1800, reset_at: nowSec + 1800 }) },
    ],
    quotas: [
      { provider: 'claude_sub', cooldown_until: nowSec + 1800, reset_at: nowSec + 1800, quota_kind: 'window_cooldown', rate_limit_summary: 'resets soon' },
    ],
    open_decisions: status === 'WAITING_HUMAN'
      ? [{ decision_id: 'dec-1', decision_kind: 'task_gate', milestone_id: 'M1', task_id: 'T2', candidate_sha: null, reason: 'Approve schema change?' }]
      : [],
    decision_blocking: {
      'dec-1': { in_milestone: 2, later_milestones: 1, later_tasks: 4 },
    },
    telemetry: {
      server_now: nowSec,
      elapsed_sec: 95,
      stages: [],
      models: [],
      billing: {
        has_exact_billing: true,
        reported_calls: 2,
        total_calls: 2,
        total_cost_usd: 0.42,
        total_prompt_tokens: 100,
        total_completion_tokens: 50,
        total_cached_tokens: 0,
        total_tokens: 150,
      },
    },
  };
}

async function renderSignOff(client: BatonApiClient, locale: 'en' | 'zh' = 'en', allowRemoteFinalize = true) {
  const onToast = vi.fn();
  const element = (runId?: string) => createElement(MobileWorkbench, {
    client, locale, snapshot: makeSnapshot('READY_FOR_FINAL_GATE', runId), recentRuns: [], inboxItems: [], liveNowSec: 1_800_000_000,
    controlsBusy: false, isRemoteSession: true, allowRemoteFinalize, onChangeLocale: vi.fn(), onSelectRun: vi.fn(),
    onChangeRun: vi.fn().mockResolvedValue(true), onOpenSettings: vi.fn(), onSignOut: vi.fn(), onToast,
  });
  const { container, render } = await mount(element(), { innerWidth: 390 });
  await flush();
  const switchRun = async (runId: string) => { await render(element(runId)); await flush(); };
  return { container, onToast, switchRun };
}

/** Every run lists the same deferred files; each on-demand request stays pending until the test settles it. */
async function renderWithDeferredDiffs() {
  const client = new BatonApiClient();
  const requests: { runId: string; path: string; succeed: (text: string) => Promise<void>; fail: () => Promise<void> }[] = [];
  const file = (path: string, text?: string): RunDiffFile => ({
    path, status: 'modified', binary: false, additions: 1, deletions: 0, priority: 1, reasons: [], task_ids: [], milestone_ids: [],
    deferred: text === undefined, truncated: false,
    hunks: text === undefined ? [] : [{ old_start: 1, old_lines: 0, new_start: 1, new_lines: 1, header: '@@ -1,0 +1 @@', lines: [{ type: 'add', old: null, new: 1, text }] }],
  });
  const response = (runId: string, files: RunDiffFile[]) => ({
    run_id: runId, base_sha: 'aaa', head_sha: 'bbb', totals: { files: files.length, additions: 1, deletions: 0 }, milestones: [], files,
  });
  vi.spyOn(client, 'getRunDiff').mockImplementation((runId, path) => {
    if (!path) return Promise.resolve(response(runId, [file('src/a.py'), file('src/b.py')]));
    return new Promise((resolve, reject) => requests.push({
      runId, path,
      succeed: (text) => act(async () => { resolve(response(runId, [file(path, text)])); }),
      fail: () => act(async () => { reject(new Error('offline')); }),
    }));
  });
  return { requests, ...await renderSignOff(client) };
}

async function toggleFile(container: TestElement, path: string) {
  const row = collectElements(container, (el) => el.getAttribute('data-diff-path') === path)[0];
  await act(async () => { (propsOf(row.find('button')!).onClick as () => void)(); });
}

describe('MobileWorkbench', () => {
  test('useMobileViewport checks narrow widths safely', async () => {
    let verdict = false;
    function Probe() {
      verdict = useMobileViewport();
      return null;
    }
    const { unmount } = await mount(createElement(Probe), { innerWidth: 390 });
    expect(verdict).toBe(true);

    unmount();
    await mount(createElement(Probe), { innerWidth: 1280 });
    expect(verdict).toBe(false);
  });

  test('renders Status + Quotas, Decision Inbox with blocked scope, and Live Output tail in ZH and resolves decision', async () => {
    const client = new BatonApiClient();
    client.mode = 'local';
    vi.spyOn(client, 'getRunLiveOutput').mockResolvedValue({
      call: null, running: false, available: true, offset: 0, text: 'Line 1\nApplying patch...', eof: false, reset: false, capped: false,
    });
    const resolveSpy = vi.spyOn(client, 'resolveRunTask').mockResolvedValue({ ok: true } as never);

    const { container } = await mount(createElement(MobileWorkbench, {
      client,
      locale: 'zh',
      snapshot: makeSnapshot('WAITING_HUMAN'),
      recentRuns: [{ id: 'run-mobile-01', status: 'WAITING_HUMAN', created_at: 100, updated_at: 200 } as never],
      inboxItems: [],
      liveNowSec: 1_800_000_000,
      controlsBusy: false,
      isRemoteSession: true,
      allowRemoteFinalize: false,
      onChangeLocale: vi.fn(),
      onSelectRun: vi.fn(),
      onChangeRun: vi.fn().mockResolvedValue(true),
      onOpenSettings: vi.fn(),
      onSignOut: vi.fn(),
      onToast: vi.fn(),
    }), { innerWidth: 390 });
    await flush();

    expect(container.textContent).toContain('Claude Code');
    expect(container.textContent).toContain('阻塞本里程碑 2 个任务');
    expect(container.textContent).toContain('Applying patch...');

    const approveBtn = collectElements(container, (el) => el.getAttribute('data-mobile-decision') === 'approve')[0];
    await act(async () => { await (propsOf(approveBtn).onClick as () => void)(); });
    expect(resolveSpy).toHaveBeenCalledWith('run-mobile-01', { taskId: 'T2', choice: 'approve', note: '' });
  });

  test('renders FAILED model-switch retry and READY_FOR_FINAL_GATE diff + remote finalize guard in EN', async () => {
    const client = new BatonApiClient();
    client.mode = 'local';
    vi.spyOn(client, 'getRunLiveOutput').mockResolvedValue({
      call: null, running: false, available: false, offset: 0, text: '', eof: true, reset: false, capped: false,
    });
    vi.spyOn(client, 'getRunEvidence').mockResolvedValue({
      run_id: 'run-mobile-01',
      rfc_available: true,
      criteria: [],
      run_level_receipts: [{ event_id: 10, scope: 'milestone', target_id: 'M1', command: 'pytest -q', exit_code: 0, passed: true, duration_sec: 1.2, output_tail: '', created_at: 100 }],
      summary: { criteria: 0, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 1 },
    });
    vi.spyOn(client, 'getRunApproval').mockResolvedValue({ run_id: 'run-mobile-01', approval: null });
    vi.spyOn(client, 'getRunDiff').mockResolvedValue({
      run_id: 'run-mobile-01',
      base_sha: 'aaa',
      head_sha: 'bbb',
      totals: { files: 1, additions: 2, deletions: 1 },
      milestones: [{ id: 'M1', title: 'Core API', tasks: [{ id: 'T1', title: 'Setup DB' }] }],
      files: [{
        path: 'src/app.py',
        status: 'modified',
        binary: false,
        additions: 2,
        deletions: 1,
        priority: 1,
        reasons: [{ kind: 'core_task', task_id: 'T1' }],
        task_ids: ['T1'],
        milestone_ids: ['M1'],
        deferred: false,
        truncated: false,
        hunks: [{ old_start: 1, old_lines: 2, new_start: 1, new_lines: 3, header: '@@ -1,2 +1,3 @@', lines: [{ type: 'add', old: null, new: 2, text: 'new_line()' }] }],
      }],
    });

    const mergeSha = 'abcdef1234567890abcdef1234567890abcdef12';
    const targetSpy = vi.spyOn(client, 'getMergeTarget').mockResolvedValue({
      project: 'vibe-repo', run_id: 'run-mobile-01', base_ref: 'main', merge_sha: mergeSha,
    });
    const finalizeSpy = vi.spyOn(client, 'finalizeRun').mockResolvedValue({ accepted: true } as never);

    const { container, render } = await mount(createElement(MobileWorkbench, {
      client,
      locale: 'en',
      snapshot: makeSnapshot('READY_FOR_FINAL_GATE'),
      recentRuns: [],
      inboxItems: [],
      liveNowSec: 1_800_000_000,
      controlsBusy: false,
      isRemoteSession: true,
      allowRemoteFinalize: false,
      onChangeLocale: vi.fn(),
      onSelectRun: vi.fn(),
      onChangeRun: vi.fn().mockResolvedValue(true),
      onOpenSettings: vi.fn(),
      onSignOut: vi.fn(),
      onToast: vi.fn(),
    }), { innerWidth: 390 });
    await flush();

    expect(container.textContent).toContain('pytest -q');
    expect(container.textContent).toContain('src/app.py');
    expect(container.textContent).toContain(MESSAGES.en.guided.remoteAccess.mobileRemoteFinalizeDisabled);
    expect(targetSpy).toHaveBeenCalledWith('run-mobile-01');
    for (const text of ['vibe-repo', 'run-mobile-01', 'main', mergeSha.slice(0, 8)]) expect(container.textContent).toContain(text);
    expect(container.textContent).not.toContain(mergeSha);

    // Approve merge button stays disabled until allowRemoteFinalize=true and names the target branch.
    const approveMergeBtn = collectElements(container, (el) => el.hasAttribute('data-mobile-approve-merge'))[0];
    expect(propsOf(approveMergeBtn).disabled).toBe(true);
    expect(approveMergeBtn.textContent).toBe(MESSAGES.en.guided.remoteAccess.mobileApproveMergeInto('main'));

    // Expanding single-column diff reveals added line.
    const showDiffBtn = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.guided.remoteAccess.mobileShowDiff,
    )[0];
    await act(async () => { await (propsOf(showDiffBtn).onClick as () => void)(); });
    expect(container.textContent).toContain('new_line()');

    // Enabling allowRemoteFinalize lets mobile approve background merge.
    await render(createElement(MobileWorkbench, {
      client,
      locale: 'en',
      snapshot: makeSnapshot('READY_FOR_FINAL_GATE'),
      recentRuns: [],
      inboxItems: [],
      liveNowSec: 1_800_000_000,
      controlsBusy: false,
      isRemoteSession: true,
      allowRemoteFinalize: true,
      onChangeLocale: vi.fn(),
      onSelectRun: vi.fn(),
      onChangeRun: vi.fn().mockResolvedValue(true),
      onOpenSettings: vi.fn(),
      onSignOut: vi.fn(),
      onToast: vi.fn(),
    }));
    const enabledMergeBtn = collectElements(container, (el) => el.hasAttribute('data-mobile-approve-merge'))[0];
    expect(propsOf(enabledMergeBtn).disabled).toBe(false);
    expect(enabledMergeBtn.textContent).toBe(MESSAGES.en.guided.remoteAccess.mobileApproveMergeInto('main'));
    await act(async () => { await (propsOf(enabledMergeBtn).onClick as () => void)(); });
    expect(finalizeSpy).toHaveBeenCalledWith('run-mobile-01', { action: 'approve', note: '', background: true, reviewed_merge_sha: mergeSha });
  });

  test('shows a custom target and refreshes it after a 409 target drift without auto retry', async () => {
    const client = new BatonApiClient();
    client.mode = 'local';
    const firstSha = 'a1b2c3d4'.repeat(5), nextSha = 'f9e8d7c6'.repeat(5);
    const targetSpy = vi.spyOn(client, 'getMergeTarget')
      .mockResolvedValueOnce({ project: 'custom-repo', run_id: 'run-mobile-01', base_ref: 'release/next', merge_sha: firstSha })
      .mockResolvedValueOnce({ project: 'custom-repo', run_id: 'run-mobile-01', base_ref: 'hotfix/next', merge_sha: nextSha });
    const finalizeSpy = vi.spyOn(client, 'finalizeRun')
      .mockRejectedValueOnce(new ApiError(409, 'target moved', { code: 'UNATTENDED_CHECKLIST_CHANGED' }));
    const { container, onToast } = await renderSignOff(client, 'zh');
    const copy = MESSAGES.zh.guided.remoteAccess;
    const approveBtn = () => collectElements(container, (el) => el.hasAttribute('data-mobile-approve-merge'))[0];
    for (const text of ['custom-repo', 'release/next', firstSha.slice(0, 8)]) expect(container.textContent).toContain(text);
    expect(approveBtn().textContent).toBe(copy.mobileApproveMergeInto('release/next'));
    expect(propsOf(approveBtn()).disabled).toBe(false);

    await act(async () => { await (propsOf(approveBtn()).onClick as () => void)(); await new Promise((r) => setTimeout(r, 0)); });
    expect(finalizeSpy).toHaveBeenCalledExactlyOnceWith('run-mobile-01', { action: 'approve', note: '', background: true, reviewed_merge_sha: firstSha });
    expect(targetSpy).toHaveBeenCalledTimes(2);
    expect(onToast).not.toHaveBeenCalled();
    expect(container.textContent).toContain(copy.mobileMergeDrifted);
    for (const text of ['hotfix/next', nextSha.slice(0, 8)]) expect(container.textContent).toContain(text);
    expect(approveBtn().textContent).toBe(copy.mobileApproveMergeInto('hotfix/next'));
    expect(propsOf(approveBtn()).disabled).toBe(false);
  });

  test('disables approval on target load failure or missing target and retries the fetch', async () => {
    const client = new BatonApiClient();
    client.mode = 'local';
    const targetSpy = vi.spyOn(client, 'getMergeTarget')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ project: 'legacy-repo', run_id: 'run-mobile-01', base_ref: null, merge_sha: null });
    const { container } = await renderSignOff(client);
    const copy = MESSAGES.en.guided.remoteAccess;
    const approveBtn = () => collectElements(container, (el) => el.hasAttribute('data-mobile-approve-merge'))[0];
    expect(container.textContent).toContain(copy.mobileMergeLoadFailed);
    expect(container.textContent).not.toContain(copy.mobileMergeUnknown);
    expect(propsOf(approveBtn()).disabled).toBe(true);

    const retryBtn = collectElements(container, (el) => el.hasAttribute('data-mobile-target-retry'))[0];
    await act(async () => { await (propsOf(retryBtn).onClick as () => void)(); await new Promise((r) => setTimeout(r, 0)); });
    expect(targetSpy).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain(copy.mobileMergeUnknown);
    expect(container.textContent).toContain('legacy-repo');
    expect(container.textContent).not.toContain(copy.mobileApproveMergeInto('main'));
    expect(approveBtn().textContent).toBe(copy.mobileApproveMerge);
    expect(propsOf(approveBtn()).disabled).toBe(true);
  });

  test.each([
    { name: 'A → B', runs: ['run-b'] },
    { name: 'A → B → A', runs: ['run-b', 'run-mobile-01'] },
  ])('drops a late file diff from the first run after $name', async ({ runs }) => {
    const { requests, container, switchRun } = await renderWithDeferredDiffs();
    await toggleFile(container, 'src/a.py');
    for (const runId of runs) await switchRun(runId);
    await toggleFile(container, 'src/a.py');
    expect(requests.map((req) => req.runId)).toEqual(['run-mobile-01', runs.at(-1)]);

    await requests[0].succeed('stale_line()');
    expect(container.textContent).not.toContain('stale_line()');
    await requests[1].succeed('fresh_line()');
    expect(container.textContent).toContain('fresh_line()');
  });

  test('keeps both file diffs loaded concurrently in one run', async () => {
    const { requests, container } = await renderWithDeferredDiffs();
    await toggleFile(container, 'src/a.py');
    await toggleFile(container, 'src/b.py');
    await requests[1].succeed('line_b()');
    await requests[0].succeed('line_a()');
    expect(container.textContent).toContain('line_b()');
    await toggleFile(container, 'src/a.py');
    expect(container.textContent).toContain('line_a()');
    expect(requests.map((req) => req.path)).toEqual(['src/a.py', 'src/b.py']);
  });

  test('keeps file metadata after a failed diff load and retries on the next expand', async () => {
    const { requests, container } = await renderWithDeferredDiffs();
    await toggleFile(container, 'src/a.py');
    await requests[0].fail();
    expect(container.textContent).toContain('src/a.py');
    await toggleFile(container, 'src/a.py');
    await toggleFile(container, 'src/a.py');
    await requests[1].succeed('retried_line()');
    expect(container.textContent).toContain('retried_line()');
  });
});
