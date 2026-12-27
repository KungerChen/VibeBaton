import { act, createElement } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, BatonApiClient, type OpenDecision, type RunDiffFile } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, deferred, flush, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import { useMobileViewport } from '../../lib/mobileViewport';
import { MobileWorkbench, type MobileWorkbenchProps } from './MobileWorkbench';

// Unmount first: effect cleanups still use the stubbed globals. Extra window/document fields go in mount's `setup` option.
afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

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
      ? [{ decision_id: 'dec-1', decision_kind: 'task_scope_amendment', milestone_id: 'M1', task_id: 'T2', candidate_sha: null }]
      : [],
    decision_blocking: {
      'dec-1': { in_milestone: 2, later_milestones: 1, later_tasks: 4 },
    },
    telemetry: {
      server_now: nowSec, elapsed_sec: 95, stages: [], models: [],
      billing: { has_exact_billing: true, reported_calls: 2, total_calls: 2, total_cost_usd: 0.42, total_prompt_tokens: 100, total_completion_tokens: 50, total_cached_tokens: 0, total_tokens: 150 },
    },
  };
}

const interact = (el: TestElement, handler = 'onClick', event?: unknown) => act(async () => {
  await (propsOf(el)[handler] as (value?: unknown) => void)(event);
  await new Promise(resolve => setTimeout(resolve, 0));
});
const typeNote = (el: TestElement, value: string) => interact(el, 'onChange', { target: { value } });

async function renderMobile(client: BatonApiClient, props: Partial<MobileWorkbenchProps> = {}) {
  const onToast = vi.fn();
  const element = (next: Partial<MobileWorkbenchProps> = {}) => createElement(MobileWorkbench, {
    client, locale: 'zh', snapshot: makeSnapshot(), recentRuns: [], inboxItems: [], liveNowSec: 1_800_000_000,
    controlsBusy: false, isRemoteSession: false, allowRemoteFinalize: true, onChangeLocale: vi.fn(), onSelectRun: vi.fn(),
    onChangeRun: vi.fn().mockResolvedValue(true), onOpenSettings: vi.fn(), onSignOut: vi.fn(), onToast, ...props, ...next,
  });
  const { container, render: renderElement } = await mount(element(), { innerWidth: 390 });
  await flush();
  const render = async (next: Partial<MobileWorkbenchProps> = {}) => { await renderElement(element(next)); await flush(); };
  const query = (attribute: string) => collectElements(container, (el) => el.hasAttribute(attribute));
  return { container, onToast, render, query, press: interact };
}

function localClient() {
  const client = new BatonApiClient();
  client.mode = 'local';
  vi.spyOn(client, 'getRunLiveOutput').mockRejectedValue(new Error('no output'));
  return client;
}

const TWO_DECISIONS: OpenDecision[] = [
  { decision_id: 'dec-scope', decision_kind: 'task_scope_amendment', milestone_id: 'M1', task_id: 'T2', candidate_sha: null },
  { decision_id: 'dec-signoff', decision_kind: 'milestone_signoff', milestone_id: 'M1', task_id: null, candidate_sha: 'abc' },
];

function twoDecisionSnapshot() {
  return {
    ...makeSnapshot(),
    // The run keeps only the latest prompt; each decision's own question is in its opening event.
    run: { id: 'run-mobile-01', status: 'WAITING_HUMAN', human_prompt: 'Is M1 ready?' },
    events: [
      { id: 1, kind: 'waiting_human_decision', message: 'May T2 edit fonts.py?', task_id: 'T2', payload_json: JSON.stringify({ decision_id: 'dec-scope' }) },
      { id: 2, kind: 'waiting_human_decision', message: 'Is M1 ready?', milestone_id: 'M1', payload_json: JSON.stringify({ decision_id: 'dec-signoff' }) },
    ],
    open_decisions: TWO_DECISIONS,
    approval_policy: { gates: [], preset: 'balanced', version: 3 },
  } as unknown as LiveRunSnapshot;
}

async function renderSignOff(client: BatonApiClient, locale: Locale = 'en', allowRemoteFinalize = true) {
  const ready = (runId?: string) => makeSnapshot('READY_FOR_FINAL_GATE', runId);
  const page = await renderMobile(client, { locale, snapshot: ready(), isRemoteSession: true, allowRemoteFinalize });
  return { ...page, switchRun: (runId: string) => page.render({ snapshot: ready(runId) }) };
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

async function confirmMerge(container: TestElement) {
  const confirm = collectElements(container, (el) => el.hasAttribute('data-mobile-confirm-merge'))[0];
  await interact(confirm);
}

describe('MobileWorkbench decisions', () => {
  test('each card shows its own question and note, and answers only its decision', async () => {
    const client = localClient();
    const resolve = vi.spyOn(client, 'resolveRun').mockResolvedValue({ run_id: 'run-mobile-01', decision: 'approve', daemon_pid: null });
    const { query, press, container, render } = await renderMobile(client, { snapshot: twoDecisionSnapshot() });
    const [scope, signoff] = query('data-decision-id');
    expect(scope.textContent).toContain('任务 T2 · 任务范围修订');
    expect(scope.textContent).toContain('May T2 edit fonts.py?');
    expect(scope.textContent).not.toContain('Is M1 ready?');
    expect(signoff.textContent).toContain('里程碑 M1 · 里程碑验收');
    expect(signoff.textContent).toContain('Is M1 ready?');

    const [scopeNote, signoffNote] = collectElements(container, (el) => el.tagName === 'INPUT');
    await typeNote(signoffNote, 'Looks good');
    await render({ snapshot: twoDecisionSnapshot() });
    expect(query('data-decision-id')[1]).toBe(signoff);
    expect([propsOf(scopeNote).value, propsOf(signoffNote).value]).toEqual(['', 'Looks good']);

    await press(collectElements(signoff, (el) => el.getAttribute('data-mobile-decision') === 'approve')[0]);
    expect(resolve).toHaveBeenCalledExactlyOnceWith('run-mobile-01', {
      decision: 'approve', note: 'Looks good', decision_id: 'dec-signoff', expected_policy_version: 3,
      idempotency_key: expect.any(String), auto_approve_same_kind: false,
    });
    expect(query('data-decision-id').map((el) => el.getAttribute('data-decision-id'))).toEqual(['dec-scope']);
    await render({ snapshot: twoDecisionSnapshot() });
    expect(query('data-decision-id')).toHaveLength(1);
    await render({ client: localClient(), snapshot: twoDecisionSnapshot() });
    expect(query('data-decision-id')).toHaveLength(2);
  });

  test.each(['project', 'run', 'updated list'])('a late answer stays with its decision after switching %s', async target => {
    const client = localClient();
    const resolveCall = deferred<Awaited<ReturnType<BatonApiClient['resolveRun']>>>();
    vi.spyOn(client, 'resolveRun').mockReturnValue(resolveCall.promise);
    const { container, render, query, press } = await renderMobile(client, { snapshot: twoDecisionSnapshot() });
    const note = () => collectElements(container, el => el.tagName === 'INPUT')[0];
    await typeNote(note(), 'Previous note');
    await press(query('data-mobile-decision')[0]);
    const snapshot = { ...twoDecisionSnapshot(), open_decisions: TWO_DECISIONS };
    if (target === 'run') snapshot.run = { ...snapshot.run, id: 'run-mobile-02' };
    if (target === 'updated list') snapshot.open_decisions = [TWO_DECISIONS[1]];
    await render({ client: target === 'project' ? localClient() : client, snapshot });
    await act(async () => resolveCall.resolve({ run_id: 'run-mobile-01', decision: 'approve', daemon_pid: 1 }));
    expect(query('data-decision-id').map(el => el.getAttribute('data-decision-id')))
      .toEqual(target === 'updated list' ? ['dec-signoff'] : ['dec-scope', 'dec-signoff']);
    expect(propsOf(note()).value).toBe('');
    if (target === 'updated list') {
      await render({ snapshot: twoDecisionSnapshot() });
      expect(query('data-decision-id')).toHaveLength(2);
    }
  });

  test('a review without an eligible model is handed over by choosing the new reviewer', async () => {
    const client = localClient();
    const resolve = vi.spyOn(client, 'resolveRun').mockResolvedValue({ run_id: 'run-mobile-01', decision: 'reassign_reviewer', daemon_pid: 1 });
    vi.spyOn(client, 'getNodeModels').mockResolvedValue({ run_id: 'run-mobile-01', editable: true, tasks: [], milestones: [],
      options: { execute: [], review: [{ provider: 'codex_sub', model: 'gpt-6.3-astra', label: 'GPT', family: '', efforts: [], default_effort: '' }] } });
    const blocked: OpenDecision = {
      ...TWO_DECISIONS[1], decision_kind: 'general', reason: 'review_separation_unsatisfiable',
      options: ['reassign_reviewer', 'abort'], blocked_reviewers: ['claude-opus-5-6'],
    };
    const { container, query, render } = await renderMobile(client, { snapshot: { ...makeSnapshot(), open_decisions: [blocked] } as LiveRunSnapshot });
    const find = (match: (el: TestElement) => boolean) => collectElements(container.ownerDocument.body, match)[0];
    expect(query('data-mobile-decision')).toHaveLength(0);
    await interact(find((el) => propsOf(el)?.value === 'reassign_reviewer'), 'onChange');
    const form = () => find((el) => el.tagName === 'FORM');
    await interact(form(), 'onSubmit', { preventDefault() {} });
    expect(resolve).not.toHaveBeenCalled();
    await interact(find((el) => el.getAttribute('aria-haspopup') === 'listbox'), 'onClick');
    await interact(find((el) => el.getAttribute('data-model-picker-option') === 'codex_sub:gpt-6.3-astra'), 'onClick');
    await interact(form(), 'onSubmit', { preventDefault() {} });
    expect(resolve.mock.calls[0][1]).toMatchObject({ decision: 'reassign_reviewer', review_model: 'codex_sub:gpt-6.3-astra' });
    expect(query('data-decision-id')).toHaveLength(0);
    await render({ snapshot: null });
    await render({ client: localClient() });
    expect(query('data-decision-id')).toHaveLength(1);
  });

  test('a decision older than the recent events still shows its own question', async () => {
    const snapshot = { ...twoDecisionSnapshot(), events: [],
      open_decisions: [{ ...TWO_DECISIONS[0], prompt: 'May T2 edit fonts.py?' }, { ...TWO_DECISIONS[1], prompt: 'Is M1 ready?' }] };
    const { query } = await renderMobile(localClient(), { snapshot: snapshot as unknown as LiveRunSnapshot });
    const [scope] = query('data-decision-id');
    expect(scope.textContent).toContain('May T2 edit fonts.py?');
    expect(scope.textContent).not.toContain('Is M1 ready?');
  });

  test('notes typed for one run do not follow to another', async () => {
    const { container, render } = await renderMobile(localClient(), { snapshot: makeSnapshot('READY_FOR_FINAL_GATE') });
    const note = () => collectElements(container, (el) => ['INPUT', 'TEXTAREA'].includes(el.tagName)).at(-1)!;
    await typeNote(note(), 'Rename it');
    expect(propsOf(note()).value).toBe('Rename it');
    await render({ snapshot: makeSnapshot('READY_FOR_FINAL_GATE', 'run-mobile-02') });
    expect(propsOf(note()).value).toBe('');
  });

  test('a run that is not loaded says so, and offers a retry once it failed', async () => {
    const onRetryLoad = vi.fn();
    const { container, query, press, render } = await renderMobile(localClient(), { snapshot: null, load: 'loading', onRetryLoad });
    expect(container.textContent).toContain(MESSAGES.zh.guided.remoteAccess.mobileRunLoading);
    await render({ snapshot: null, load: 'failed', onRetryLoad });
    expect(container.textContent).toContain(MESSAGES.zh.guided.remoteAccess.mobileRunLoadFailed);
    await press(query('data-mobile-run-retry')[0]);
    expect(onRetryLoad).toHaveBeenCalledOnce();
  });

  test('a refused answer keeps the card and says why', async () => {
    const client = localClient();
    vi.spyOn(client, 'resolveRun').mockRejectedValue(new ApiError(409, 'Decision is no longer open', { code: 'RUN_STATE_CONFLICT' }));
    const { query, press, onToast } = await renderMobile(client);
    await press(query('data-mobile-decision')[0]);
    expect(onToast).toHaveBeenCalledExactlyOnceWith(MESSAGES.zh.approvalPolicy.decisionChanged, 'err');
    expect(query('data-decision-id')).toHaveLength(1);
  });

  test('an exact file request lists the files and sends back its digest', async () => {
    const client = localClient();
    const resolve = vi.spyOn(client, 'resolveRun').mockResolvedValue({ run_id: 'run-mobile-01', decision: 'approve', daemon_pid: null });
    const request = {
      ...TWO_DECISIONS[0], purpose: 'repair_paths' as const, repair_paths_digest: 'digest-1',
      repair_paths: { baseline: {}, missing: [{ issue_id: 'B1', path: 'src/fonts.py', operation: 'modify', reason: 'fallback table' }] },
    } as unknown as OpenDecision;
    const props = (decision: OpenDecision) => ({ snapshot: { ...makeSnapshot(), open_decisions: [decision] } as LiveRunSnapshot });
    const { query, press, render, container } = await renderMobile(client, props({ ...request, repair_paths_digest: undefined }));
    expect(propsOf(query('data-mobile-decision')[0]).disabled).toBe(true);
    await render(props(request));
    expect(container.textContent).toContain('src/fonts.py');
    await press(query('data-mobile-decision')[0]);
    expect(resolve.mock.calls[0][1]).toMatchObject({ decision_id: 'dec-scope', repair_paths_digest: 'digest-1' });
  });

  test('pending work comes before the status card, and the connection notice follows the stream', async () => {
    const client = localClient();
    const { query, render } = await renderMobile(client);
    const order = () => query('data-mobile-card').map((el) => el.getAttribute('data-mobile-card'));
    const notice = () => query('data-field').find((el) => el.getAttribute('data-field') === 'mobile-reconnecting')?.textContent;
    expect(order()).toEqual(['inbox', 'status', 'progress']);
    expect(notice()).toBe('');
    await render({ snapshot: makeSnapshot('RUNNING'), reconnecting: true });
    expect(order()).toEqual(['status', 'progress']);
    expect(notice()).toBe(MESSAGES.zh.guided.remoteAccess.mobileReconnecting);
    await render({ snapshot: makeSnapshot('RUNNING'), reconnecting: false });
    expect(notice()).toBe('');
  });

  test('events without content are left out', async () => {
    const snapshot = { ...makeSnapshot('RUNNING'), events: [
      { id: 1, kind: 'task_changes', message: '', payload_json: '{"changed_files":["a.py"]}' },
      { id: 2, kind: 'gate_receipt', message: '', payload_json: '{"passed":true,"exit_code":0}' },
    ] } as LiveRunSnapshot;
    const { query } = await renderMobile(localClient(), { snapshot });
    const list = query('data-field').find((el) => el.getAttribute('data-field') === 'mobile-events')!;
    expect(collectElements(list, (el) => el.tagName === 'LI').map((el) => el.textContent)).toEqual(['门禁回执 · 通过']);
  });

  test('clock ticks reuse memoized live output tail and recent events until inputs change', async () => {
    const client = localClient();
    const lines = Array.from({ length: 65 }, (_, idx) => `log-line-${idx + 1}`).join('\n');
    vi.mocked(client.getRunLiveOutput).mockResolvedValue({
      call: { id: 7, artifact_key: 'k', role: 'executor', model: 'm', task_id: 'T1', milestone_id: 'M1', started_at: 1 },
      running: false, available: true, offset: lines.length, text: lines, eof: true, reset: false, capped: false,
    });
    let eventKindReads = 0;
    const snapshot = {
      ...makeSnapshot('RUNNING'),
      events: [{
        id: 1,
        get kind() { eventKindReads += 1; return 'gate_receipt'; },
        message: '',
        payload_json: '{"passed":true,"exit_code":0}',
      }],
    } as LiveRunSnapshot;

    const { query, render } = await renderMobile(client, { snapshot, locale: 'zh', liveNowSec: 1_800_000_000 });
    const output = () => query('data-field').find((el) => el.getAttribute('data-field') === 'mobile-live-output')!.textContent;
    const events = () => collectElements(
      query('data-field').find((el) => el.getAttribute('data-field') === 'mobile-events')!,
      (el) => el.tagName === 'LI',
    ).map((el) => el.textContent);

    expect(output()).not.toContain('log-line-5\n');
    expect(output()).toContain('log-line-6');
    expect(output()).toContain('log-line-65');
    expect(events()).toEqual(['门禁回执 · 通过']);
    const readsAfterMount = eventKindReads;
    expect(readsAfterMount).toBeGreaterThan(0);

    // A 1-second clock tick should not re-format unchanged snapshot events.
    await render({ snapshot, locale: 'zh', liveNowSec: 1_800_000_001 });
    expect(eventKindReads).toBe(readsAfterMount);
    expect(output()).toContain('log-line-65');

    // Switching locale invalidates the memoized event summaries.
    await render({ snapshot, locale: 'en', liveNowSec: 1_800_000_002 });
    expect(eventKindReads).toBeGreaterThan(readsAfterMount);
    expect(events()).toEqual(['Gate receipt · Passed']);
  });
});

describe('MobileWorkbench merge', () => {
  const sha = 'abcdef12'.repeat(5);
  const copy = MESSAGES.zh.guided.remoteAccess;

  const run_id = 'run-mobile-01';
  const running = { approval_id: 'a1', state: 'running', started_at: 1, result_sha: sha, phase: 'integrating' } as const;
  const proof = (command: string, passed = true) => ({
    run_id, rfc_available: true, criteria: [],
    run_level_receipts: [{ event_id: 10, scope: 'final' as const, target_id: run_id, command, exit_code: passed ? 0 : 1,
      passed, duration_sec: 1, output_tail: '', created_at: 100 }],
    summary: { criteria: 0, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 1 },
  });

  function mergeClient() {
    const client = localClient();
    vi.spyOn(client, 'getRunApproval').mockResolvedValue({ run_id, approval: null });
    vi.spyOn(client, 'getMergeTarget').mockResolvedValue({ project: 'repo', run_id, base_ref: 'main', merge_sha: sha });
    vi.spyOn(client, 'getRunEvidence').mockRejectedValue(new Error('none'));
    vi.spyOn(client, 'getRunDiff').mockRejectedValue(new Error('none'));
    return client;
  }

  async function openMerge(client: BatonApiClient, snapshot = makeSnapshot('READY_FOR_FINAL_GATE')) {
    const page = await renderMobile(client, { snapshot });
    await page.press(page.query('data-mobile-approve-merge')[0]);
    return page;
  }

  test.each(['COMPLETED', 'PAUSED', 'SUPERSEDED', 'running', 'target'])('a %s update invalidates an open merge confirmation', async mode => {
    const client = mergeClient();
    const approvalCall = deferred<Awaited<ReturnType<BatonApiClient['getRunApproval']>>>();
    vi.mocked(client.getRunApproval).mockReturnValueOnce(approvalCall.promise);
    const { container, query, render } = await openMerge(client);
    expect(query('data-mobile-confirm-merge')).toHaveLength(1);
    if (mode === 'running' || mode === 'target') {
      vi.mocked(client.getMergeTarget).mockResolvedValue({ project: 'repo', run_id, base_ref: 'next', merge_sha: 'b'.repeat(40) });
      await act(async () => approvalCall.resolve({ run_id, approval: mode === 'running'
        ? running
        : { approval_id: 'a1', state: 'failed', code: 'BASE_MOVED', error: 'Target changed' } }));
      if (mode === 'running') {
        const field = collectElements(container, el => el.tagName === 'TEXTAREA')[0];
        await typeNote(field, 'Later');
        expect(propsOf(query('data-mobile-revise')[0]).disabled).toBe(true);
      } else expect(container.textContent).toContain('next');
    } else await render({ snapshot: makeSnapshot(mode) });
    expect(query('data-mobile-confirm-merge')).toHaveLength(0);
  });

  test.each(['revise', 'approve', 'background'])('refreshes the shown run after %s finishes', async mode => {
    const client = mergeClient();
    const evidence = vi.mocked(client.getRunEvidence).mockResolvedValueOnce(proof('old gate')).mockResolvedValue(proof('fresh gate'));
    const action = mode === 'revise' ? 'revise' : 'approve';
    const result = { ok: true, run_id, action, status: action === 'revise' ? 'PAUSED' : 'COMPLETED',
      backup_tag: null, base_branch: 'main', base_head: sha, merged_commit: sha } as const;
    const accepted = { ok: true, run_id, action: 'approve', status: 'READY_FOR_FINAL_GATE',
      approval: running } as const;
    const approval = vi.mocked(client.getRunApproval);
    const finalize = vi.spyOn(client, 'finalizeRun').mockResolvedValue(mode === 'background' ? accepted : result);
    const onRunUpdated = vi.fn().mockResolvedValue(true);
    const timer = vi.spyOn(globalThis, 'setInterval');
    const { container, query, press } = await renderMobile(client, { snapshot: makeSnapshot('READY_FOR_FINAL_GATE'), onRunUpdated });
    if (mode === 'revise') {
      const field = collectElements(container, el => el.tagName === 'TEXTAREA')[0];
      await typeNote(field, 'Edit');
      await press(query('data-mobile-revise')[0]);
    } else {
      await press(query('data-mobile-approve-merge')[0]);
      await confirmMerge(container);
    }
    if (mode === 'background') {
      expect(onRunUpdated).not.toHaveBeenCalled();
      approval.mockResolvedValue({ run_id, approval: { approval_id: 'a1', state: 'succeeded', result } });
      const tick = timer.mock.calls.find(call => call[1] === 2000)![0] as () => void;
      await act(async () => { tick(); tick(); });
    }
    expect(finalize).toHaveBeenCalledOnce();
    expect(onRunUpdated).toHaveBeenCalledExactlyOnceWith(run_id);
    expect(evidence).toHaveBeenCalledTimes(mode === 'revise' ? 1 : 2);
    expect(container.textContent).toContain(mode === 'revise' ? 'old gate' : 'fresh gate');
    expect(client.getRunDiff).toHaveBeenCalledOnce();
  });

  test.each(['conflict', 'completed', 'unavailable'])('refreshes only gate evidence after %s and ignores old replies', async mode => {
    const client = mergeClient();
    let late: (() => void) | undefined;
    const evidence = vi.mocked(client.getRunEvidence);
    if (mode === 'unavailable') evidence.mockResolvedValueOnce(proof('old gate'));
    else evidence.mockReturnValueOnce(new Promise(resolve => { late = () => resolve(proof('old gate')); }))
      .mockResolvedValue(proof('fresh gate', mode === 'completed'));
    if (mode === 'completed') vi.mocked(client.getRunApproval).mockResolvedValue({ run_id, approval: running });
    else vi.spyOn(client, 'finalizeRun').mockRejectedValue(new ApiError(409, 'failed', { code: 'GATE_FAILED', gates: [
      { command: 'check', passed: false, exit_code: 1, duration_sec: 1 },
    ] }));
    const { container, render, press, query } = await renderMobile(client, { snapshot: makeSnapshot('READY_FOR_FINAL_GATE') });
    if (mode === 'completed') await render({ snapshot: makeSnapshot('COMPLETED') });
    else {
      await press(query('data-mobile-approve-merge')[0]);
      await confirmMerge(container);
    }
    await act(async () => late?.());
    expect(evidence).toHaveBeenCalledTimes(2);
    expect(client.getRunDiff).toHaveBeenCalledOnce();
    expect(client.getRunApproval).toHaveBeenCalledOnce();
    expect(container.textContent).not.toContain('old gate');
    if (mode === 'unavailable') {
      expect(container.textContent).toContain(MESSAGES.zh.guided.m3.signOff.outcome.evidenceUnavailable);
      evidence.mockResolvedValue(proof('fresh gate', false));
      await press(query('data-mobile-evidence-retry')[0]);
      expect(query('data-mobile-evidence-retry')).toHaveLength(0);
      expect(evidence).toHaveBeenCalledTimes(3);
      expect(client.finalizeRun).toHaveBeenCalledOnce();
      expect(client.getRunApproval).toHaveBeenCalledOnce();
      expect(client.getRunDiff).toHaveBeenCalledOnce();
    }
    expect(container.textContent).toContain(mode === 'completed' ? 'fresh gate通过' : 'fresh gate未通过');
  });

  test('archiving while confirming a merge keeps the review visible and discards the pending confirmation', async () => {
    const client = mergeClient();
    const snapshot = makeSnapshot('READY_FOR_FINAL_GATE');
    const { container, query, render } = await openMerge(client, snapshot);
    expect(query('data-mobile-confirm-merge')).toHaveLength(1);
    await render({ snapshot: { ...snapshot, run: { ...snapshot.run, archived_at: 123 } } });
    expect(query('data-mobile-confirm-merge')).toHaveLength(0);
    expect(query('data-mobile-approve-merge')).toHaveLength(0);
    expect(query('data-mobile-revise')).toHaveLength(0);
    expect(container.textContent).toContain(MESSAGES.zh.guided.workbench.archivedNotice);
    expect(query('data-mobile-card').some(el => el.getAttribute('data-mobile-card') === 'signoff')).toBe(true);
    expect(container.textContent).toContain(sha.slice(0, 8));
    await render({ snapshot });
    expect(query('data-mobile-confirm-merge')).toHaveLength(0);
    expect(query('data-mobile-approve-merge')).toHaveLength(1);
  });

  test.each([
    ['DIRTY_WORKTREE', { dirty_files: ['src/a.py', 'src/b.py'] }, [copy.mobileDirtyTitle, copy.mobileDirtyBody, 'src/a.py', 'src/b.py']],
    ['INTEGRATION_CONFLICT', { conflicts: ['src/c.py'], base_head: 'x' }, [copy.mobileMergeFailed, 'server detail', 'src/c.py']],
    ['BASE_CHECKED_OUT', {}, [copy.mobileMergeFailed, MESSAGES.zh.guided.m3.errors.BASE_CHECKED_OUT, 'server detail']],
  ])('%s is explained as itself, not as a changed target', async (code, details, shown) => {
    const client = mergeClient();
    vi.spyOn(client, 'finalizeRun').mockRejectedValue(new ApiError(409, 'server detail', { ...details, code }));
    const { container } = await openMerge(client);
    await confirmMerge(container);
    for (const text of shown) expect(container.textContent).toContain(text);
    expect(container.textContent).not.toContain(copy.mobileMergeDrifted);
    expect(client.getMergeTarget).toHaveBeenCalledOnce();
    expect(client.getRunEvidence).toHaveBeenCalledOnce();
  });

  test('a refusal that arrives after another run was picked is not shown on that run', async () => {
    const client = mergeClient();
    const finalize = deferred<never>();
    vi.spyOn(client, 'finalizeRun').mockReturnValue(finalize.promise);
    const { container, render, onToast } = await openMerge(client);
    await confirmMerge(container);
    await render({ snapshot: makeSnapshot('READY_FOR_FINAL_GATE', 'run-mobile-02') });
    await act(async () => { finalize.reject(new ApiError(409, 'server detail', { code: 'INTEGRATION_CONFLICT' })); });
    expect(container.textContent).not.toContain(copy.mobileMergeFailed);
    expect(onToast).not.toHaveBeenCalled();
  });

  test('an accepted merge is followed from its answer, so losing the next request cannot hide its failure', async () => {
    const client = mergeClient();
    const approval = vi.mocked(client.getRunApproval).mockResolvedValueOnce({ run_id, approval: null })
      .mockRejectedValueOnce(new Error('offline'));
    vi.spyOn(client, 'finalizeRun').mockResolvedValue({ ok: true, run_id, action: 'approve', status: 'READY_FOR_FINAL_GATE',
      approval: { ...running, approval_id: 'a2' } });
    const poll = vi.spyOn(globalThis, 'setInterval');
    const { container, query } = await openMerge(client);
    await confirmMerge(container);
    const tick = () => act(async () => { (poll.mock.calls.at(-1)![0] as () => void)(); await new Promise((r) => setTimeout(r, 0)); });
    await tick();
    expect(propsOf(query('data-mobile-approve-merge')[0]).disabled).toBe(true);
    expect(client.getRunEvidence).toHaveBeenCalledOnce();
    // A late answer about an older attempt changes nothing; the current one's failure is shown.
    approval.mockResolvedValueOnce({ run_id, approval: { approval_id: 'a1', state: 'failed', code: 'GATE_FAILED', error: 'old' } });
    await tick();
    expect(container.textContent).not.toContain(copy.mobileMergeFailed);
    expect(client.getRunEvidence).toHaveBeenCalledOnce();
    approval.mockResolvedValue({ run_id, approval: { approval_id: 'a2', state: 'failed', code: 'GATE_FAILED', error: 'check failed' } });
    await tick();
    expect(container.textContent).toContain(copy.mobileMergeFailed);
    expect(client.getRunEvidence).toHaveBeenCalledTimes(2);
  });

  test('cancelling the confirmation merges nothing', async () => {
    const client = mergeClient();
    const finalize = vi.spyOn(client, 'finalizeRun');
    const { container, query, press } = await openMerge(client);
    const dialog = query('data-field').find((el) => el.getAttribute('data-field') === 'mobile-merge-confirm')!;
    expect(dialog.textContent).toContain('main');
    expect(dialog.textContent).toContain(sha.slice(0, 8));
    await press(collectElements(dialog, (el) => el.textContent === copy.mobileMergeCancel && el.tagName === 'BUTTON')[0]);
    expect(query('data-mobile-confirm-merge')).toHaveLength(0);
    expect(finalize).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(copy.mobileMergeFailed);
  });

  test('a merge that fails in the background is reported once polling sees it', async () => {
    const client = mergeClient();
    vi.mocked(client.getRunApproval)
      .mockResolvedValueOnce({ run_id, approval: running })
      .mockResolvedValue({ run_id, approval: { approval_id: 'a1', state: 'failed', code: 'GATE_FAILED', error: 'check failed' } });
    const poll = vi.spyOn(globalThis, 'setInterval');
    const { container, query } = await renderMobile(client, { snapshot: makeSnapshot('READY_FOR_FINAL_GATE') });
    expect(container.textContent).toContain(MESSAGES.zh.guided.m3.signOff.background.integrating);
    expect(propsOf(query('data-mobile-approve-merge')[0]).disabled).toBe(true);
    await act(async () => { (poll.mock.calls.at(-1)![0] as () => void)(); await new Promise((r) => setTimeout(r, 0)); });
    expect(container.textContent).toContain(MESSAGES.zh.guided.m3.errors.GATE_FAILED);
    expect(propsOf(query('data-mobile-approve-merge')[0]).disabled).toBe(false);
  });
});

describe('MobileWorkbench', () => {
  function retryClient() {
    const client = localClient();
    vi.spyOn(client, 'getRunHandoff').mockRejectedValue(new Error('none'));
    return client;
  }

  test.each(['another run', 'another workspace', 'same run again'])('a late retry preserves a newer note on %s', async target => {
    const client = retryClient();
    const run_id = 'run-mobile-01';
    const retry = deferred<{ run_id: string; status: string; retried_tasks: string[] }>();
    vi.spyOn(client, 'retryRun').mockReturnValue(retry.promise);
    const onRunUpdated = vi.fn().mockResolvedValue(true);
    const snapshot = makeSnapshot('FAILED');
    const { container, press, query, render } = await renderMobile(client, { snapshot, onRunUpdated });
    const field = () => collectElements(container, el => el.tagName === 'INPUT')[0];
    await typeNote(field(), 'Old note');
    await press(query('data-mobile-retry-btn')[0]);
    if (target === 'another workspace') await render({ client: retryClient(), snapshot: makeSnapshot('FAILED') });
    else await render({ snapshot: makeSnapshot('FAILED', 'other') });
    if (target === 'same run again') await render({ snapshot });
    expect(propsOf(query('data-mobile-retry-btn')[0]).disabled).toBe(target === 'same run again');
    await typeNote(field(), 'New note');
    await act(async () => retry.resolve({ run_id, status: 'RUNNING', retried_tasks: ['T2'] }));
    expect(propsOf(field()).value).toBe('New note');
    expect(client.retryRun).toHaveBeenCalledExactlyOnceWith(run_id, { note: 'Old note' });
    expect(onRunUpdated).toHaveBeenCalledTimes(target === 'same run again' ? 1 : 0);
  });

  test('a failed refresh after retry offers a read without resubmitting the action', async () => {
    const client = retryClient();
    const run_id = 'run-mobile-01';
    const retry = vi.spyOn(client, 'retryRun').mockResolvedValue({ run_id, status: 'RUNNING', retried_tasks: ['T2'] });
    const onRunUpdated = vi.fn().mockResolvedValueOnce(false).mockResolvedValue(true);
    const { container, press, query, onToast } = await renderMobile(client, { snapshot: makeSnapshot('FAILED'), onRunUpdated });
    await press(query('data-mobile-retry-btn')[0]);
    expect(container.textContent).toContain('$0.4200');
    expect(query('data-mobile-retry-btn')).toHaveLength(0);
    expect(onToast).not.toHaveBeenCalled();
    await press(query('data-mobile-refresh-status')[0]);
    expect(retry).toHaveBeenCalledOnce();
    expect(onRunUpdated).toHaveBeenCalledTimes(2);
    expect(query('data-mobile-refresh-status')).toHaveLength(0);
  });

  test.each([
    ['PAUSED', 'data-mobile-control'], ['WAITING_HUMAN', 'data-mobile-decision'], ['FAILED', 'data-mobile-retry-btn'],
  ])('an archived %s run stays read-only until explicitly restored', async (status, action) => {
    const client = retryClient();
    const snapshot = makeSnapshot(status);
    const row = { id: 'run-mobile-01', status, archived_at: 42, mode: 'interactive', created_at: 1, updated_at: 42,
      finished_at: null, elapsed_sec: 15, passed_tasks: 1, total_tasks: 2, passed_milestones: 0, total_milestones: 1 };
    const { container, query, render } = await renderMobile(client, { snapshot, recentRuns: [row] });
    expect(container.textContent).toContain(MESSAGES.zh.guided.workbench.archivedNotice);
    expect(query(action).every(el => propsOf(el).disabled)).toBe(true);
    await render({ snapshot: { ...snapshot, run: { ...snapshot.run, archived_at: null } } });
    expect(container.textContent).not.toContain(MESSAGES.zh.guided.workbench.archivedNotice);
    expect(query(action).some(el => !propsOf(el).disabled)).toBe(true);
    await render({ snapshot: { ...snapshot, run: { ...snapshot.run, archived_at: 100 } }, recentRuns: [] });
    expect(query(action).every(el => propsOf(el).disabled)).toBe(true);
  });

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

  test('live output is read on from where the last read ended, so long output keeps moving', async () => {
    const client = localClient();
    const call = { id: 7, artifact_key: 'k', role: 'executor', model: 'm', task_id: 'T1', milestone_id: 'M1', started_at: 1 };
    const parts = ['first window\n', 'second window\n', 'newest line\n'];
    const read = vi.mocked(client.getRunLiveOutput).mockImplementation(async (_run, { offset }) => ({
      call, running: true, available: true, offset: Math.min(offset + 1, 3), text: parts[offset] ?? '', eof: offset >= 2, reset: false, capped: false,
    }));
    const { container, render } = await renderMobile(client, { snapshot: makeSnapshot('RUNNING') });
    await flush();
    expect(read.mock.calls.map(([, query]) => query.offset)).toEqual([0, 1, 2]);
    expect(container.textContent).toContain('newest line');
    // Without anything to follow there is nothing to ask the server for.
    read.mockClear();
    await render({ snapshot: { ...makeSnapshot('RUNNING', 'run-empty'), tasks: [], milestones: [] } as LiveRunSnapshot });
    expect(read).not.toHaveBeenCalled();
  });

  test('renders Status + Quotas, Decision Inbox with blocked scope, and Live Output tail in ZH and resolves decision', async () => {
    const client = localClient();
    vi.mocked(client.getRunLiveOutput).mockResolvedValue({
      call: { id: 7, artifact_key: 'k', role: 'executor', model: 'm', task_id: 'T1', milestone_id: 'M1', started_at: 1 },
      running: false, available: true, offset: 24, text: 'Line 1\nApplying patch...', eof: true, reset: false, capped: false,
    });
    const resolveSpy = vi.spyOn(client, 'resolveRun').mockResolvedValue({ run_id: 'run-mobile-01', decision: 'approve', daemon_pid: null });

    const { container } = await renderMobile(client, {
      isRemoteSession: true, allowRemoteFinalize: false,
      recentRuns: [{ id: 'run-mobile-01', status: 'RUNNING', created_at: 100, updated_at: 200 } as never],
    });

    expect(container.textContent).toContain('Claude Code');
    expect(container.textContent).toContain('run-mobile-01 (等待人工审批)');
    expect(container.textContent).toContain('阻塞本里程碑 2 个任务');
    expect(container.textContent).toContain('Applying patch...');

    const approveBtn = collectElements(container, (el) => el.getAttribute('data-mobile-decision') === 'approve')[0];
    await interact(approveBtn);
    expect(resolveSpy).toHaveBeenCalledWith('run-mobile-01', {
      decision: 'approve', note: '', decision_id: 'dec-1', expected_policy_version: 0,
      idempotency_key: expect.stringMatching(/^decision-/), auto_approve_same_kind: false,
    });
  });

  test('renders FAILED model-switch retry and READY_FOR_FINAL_GATE diff + remote finalize guard in EN', async () => {
    const client = localClient();
    vi.mocked(client.getRunLiveOutput).mockResolvedValue({
      call: null, running: false, available: false, offset: 0, text: '', eof: true, reset: false, capped: false,
    });
    vi.spyOn(client, 'getRunEvidence').mockResolvedValue({
      run_id: 'run-mobile-01', rfc_available: true, criteria: [],
      run_level_receipts: [{ event_id: 10, scope: 'milestone', target_id: 'M1', command: 'pytest -q', exit_code: 0, passed: true, duration_sec: 1.2, output_tail: '', created_at: 100 }],
      summary: { criteria: 0, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 1 },
    });
    vi.spyOn(client, 'getRunApproval').mockResolvedValue({ run_id: 'run-mobile-01', approval: null });
    vi.spyOn(client, 'getRunDiff').mockResolvedValue({
      run_id: 'run-mobile-01', base_sha: 'aaa', head_sha: 'bbb', totals: { files: 1, additions: 2, deletions: 1 },
      milestones: [{ id: 'M1', title: 'Core API', tasks: [{ id: 'T1', title: 'Setup DB' }] }],
      files: [{
        path: 'src/app.py', status: 'modified', binary: false, additions: 2, deletions: 1, priority: 1,
        reasons: [{ kind: 'core_task', task_id: 'T1' }], task_ids: ['T1'], milestone_ids: ['M1'], deferred: false, truncated: false,
        hunks: [{ old_start: 1, old_lines: 2, new_start: 1, new_lines: 3, header: '@@ -1,2 +1,3 @@', lines: [{ type: 'add', old: null, new: 2, text: 'new_line()' }] }],
      }],
    });

    const mergeSha = 'abcdef1234567890abcdef1234567890abcdef12';
    const targetSpy = vi.spyOn(client, 'getMergeTarget').mockResolvedValue({
      project: 'vibe-repo', run_id: 'run-mobile-01', base_ref: 'main', merge_sha: mergeSha,
    });
    const finalizeSpy = vi.spyOn(client, 'finalizeRun').mockResolvedValue({ accepted: true } as never);

    const { container, render, query } = await renderSignOff(client, 'en', false);

    expect(container.textContent).toContain('pytest -q');
    expect(container.textContent).toContain('src/app.py');
    expect(container.textContent).toContain(MESSAGES.en.guided.remoteAccess.mobileRemoteFinalizeDisabled);
    expect(targetSpy).toHaveBeenCalledWith('run-mobile-01');
    for (const text of ['vibe-repo', 'main', mergeSha.slice(0, 8)]) expect(container.textContent).toContain(text);
    expect(container.textContent).not.toContain(mergeSha);

    // Approve merge button stays disabled until allowRemoteFinalize=true and names the target branch.
    const approveMergeBtn = query('data-mobile-approve-merge')[0];
    expect(propsOf(approveMergeBtn).disabled).toBe(true);
    expect(approveMergeBtn.textContent).toBe(MESSAGES.en.guided.remoteAccess.mobileApproveMergeInto('main'));

    // Expanding single-column diff reveals added line.
    const showDiffBtn = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.guided.remoteAccess.mobileShowDiff,
    )[0];
    await interact(showDiffBtn);
    expect(container.textContent).toContain('new_line()');

    // Enabling allowRemoteFinalize lets mobile approve background merge.
    await render({ allowRemoteFinalize: true });
    const enabledMergeBtn = query('data-mobile-approve-merge')[0];
    expect(propsOf(enabledMergeBtn).disabled).toBe(false);
    expect(enabledMergeBtn.textContent).toBe(MESSAGES.en.guided.remoteAccess.mobileApproveMergeInto('main'));
    await interact(enabledMergeBtn);
    expect(finalizeSpy).not.toHaveBeenCalled();
    await confirmMerge(container);
    expect(finalizeSpy).toHaveBeenCalledWith('run-mobile-01', { action: 'approve', note: '', background: true, reviewed_merge_sha: mergeSha });
  });

  test('shows a custom target and refreshes it after a 409 target drift without auto retry', async () => {
    const client = localClient();
    const firstSha = 'a1b2c3d4'.repeat(5), nextSha = 'f9e8d7c6'.repeat(5);
    const targetSpy = vi.spyOn(client, 'getMergeTarget')
      .mockResolvedValueOnce({ project: 'custom-repo', run_id: 'run-mobile-01', base_ref: 'release/next', merge_sha: firstSha })
      .mockResolvedValueOnce({ project: 'custom-repo', run_id: 'run-mobile-01', base_ref: 'hotfix/next', merge_sha: nextSha });
    const finalizeSpy = vi.spyOn(client, 'finalizeRun')
      .mockRejectedValueOnce(new ApiError(409, 'target moved', { code: 'UNATTENDED_CHECKLIST_CHANGED' }));
    const { container, onToast, query } = await renderSignOff(client, 'zh');
    const copy = MESSAGES.zh.guided.remoteAccess;
    const approveBtn = () => query('data-mobile-approve-merge')[0];
    for (const text of ['custom-repo', 'release/next', firstSha.slice(0, 8)]) expect(container.textContent).toContain(text);
    expect(approveBtn().textContent).toBe(copy.mobileApproveMergeInto('release/next'));
    expect(propsOf(approveBtn()).disabled).toBe(false);

    await interact(approveBtn());
    await confirmMerge(container);
    expect(finalizeSpy).toHaveBeenCalledExactlyOnceWith('run-mobile-01', { action: 'approve', note: '', background: true, reviewed_merge_sha: firstSha });
    expect(targetSpy).toHaveBeenCalledTimes(2);
    expect(onToast).not.toHaveBeenCalled();
    expect(container.textContent).toContain(copy.mobileMergeDrifted);
    for (const text of ['hotfix/next', nextSha.slice(0, 8)]) expect(container.textContent).toContain(text);
    expect(approveBtn().textContent).toBe(copy.mobileApproveMergeInto('hotfix/next'));
    expect(propsOf(approveBtn()).disabled).toBe(false);
  });

  test('disables approval on target load failure or missing target and retries the fetch', async () => {
    const client = localClient();
    const targetSpy = vi.spyOn(client, 'getMergeTarget')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ project: 'legacy-repo', run_id: 'run-mobile-01', base_ref: null, merge_sha: null });
    const { container, query } = await renderSignOff(client);
    const copy = MESSAGES.en.guided.remoteAccess;
    const approveBtn = () => query('data-mobile-approve-merge')[0];
    expect(container.textContent).toContain(copy.mobileMergeLoadFailed);
    expect(container.textContent).not.toContain(copy.mobileMergeUnknown);
    expect(propsOf(approveBtn()).disabled).toBe(true);

    await interact(query('data-mobile-target-retry')[0]);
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

  test('drops earlier same-path diff response when re-expanded before settlement', async () => {
    const { requests, container } = await renderWithDeferredDiffs();
    await toggleFile(container, 'src/a.py');
    await toggleFile(container, 'src/a.py');
    await toggleFile(container, 'src/a.py');
    expect(requests).toHaveLength(2);
    await requests[1].succeed('newer_line()');
    await requests[0].succeed('older_line()');
    expect(container.textContent).toContain('newer_line()');
    expect(container.textContent).not.toContain('older_line()');
  });

  test('switching between FAILED runs auto-selects the new run first retry model and exposes retry input label', async () => {
    const client = localClient();
    const handoff = vi.spyOn(client, 'getRunHandoff').mockImplementation(async (runId) => ({
      run_id: runId,
      handoff: null,
      failed_models: [],
      retry_models: runId === 'run-fail-a'
        ? [{ provider: 'claude_sub', model: 'claude-opus-4', label: 'Opus 4', family: 'claude', efforts: [], default_effort: '' }]
        : [{ provider: 'codex_sub', model: 'gpt-5-codex', label: 'GPT-5 Codex', family: 'codex', efforts: [], default_effort: '' }],
    }));
    const { container, render } = await renderMobile(client, { snapshot: makeSnapshot('FAILED', 'run-fail-a'), locale: 'en' });
    const select = () => collectElements(container, (el) => el.tagName === 'SELECT')[0];
    const retryInput = () => collectElements(container, (el) => el.tagName === 'INPUT')[0];

    expect(propsOf(select()).value).toBe('claude_sub:claude-opus-4');
    expect(retryInput().getAttribute('aria-label')).toBe(MESSAGES.en.guided.remoteAccess.mobileRetryNote);

    await render({ snapshot: makeSnapshot('FAILED', 'run-fail-b'), locale: 'en' });
    expect(handoff).toHaveBeenCalledWith('run-fail-b');
    expect(propsOf(select()).value).toBe('codex_sub:gpt-5-codex');
  });

  test('sign-off exposes revise textarea label and per-file diff aria-expanded state', async () => {
    const { container, requests } = await renderWithDeferredDiffs();
    const reviseTextarea = collectElements(container, (el) => el.tagName === 'TEXTAREA')[0];
    expect(reviseTextarea.getAttribute('aria-label')).toBe(MESSAGES.en.guided.remoteAccess.mobileRevisePlaceholder);

    const rowBtn = () => collectElements(container, (el) => el.getAttribute('data-diff-path') === 'src/a.py')[0].find('button')!;
    expect(rowBtn().getAttribute('aria-expanded')).toBe('false');

    await toggleFile(container, 'src/a.py');
    expect(rowBtn().getAttribute('aria-expanded')).toBe('true');
    await requests[0].succeed('added_line()');
    expect(rowBtn().getAttribute('aria-expanded')).toBe('true');

    await toggleFile(container, 'src/a.py');
    expect(rowBtn().getAttribute('aria-expanded')).toBe('false');
  });

  test('revise binds targetInfo.workspace via withRunWorkspace', async () => {
    const client = localClient();
    const workspace = { path: '/repo/ws', generation: 3 };
    const bound = localClient();
    vi.spyOn(client, 'getMergeTarget').mockResolvedValue({
      project: 'repo', run_id: 'run-mobile-01', base_ref: 'main', merge_sha: 'a'.repeat(40), workspace,
    });
    const withWorkspace = vi.spyOn(client, 'withRunWorkspace').mockReturnValue(bound);
    const finalize = vi.spyOn(bound, 'finalizeRun').mockResolvedValue({
      ok: true, run_id: 'run-mobile-01', action: 'revise', status: 'PAUSED',
    } as never);

    const { container, query, press } = await renderSignOff(client, 'en');
    const reviseTextarea = collectElements(container, (el) => el.tagName === 'TEXTAREA')[0];
    await typeNote(reviseTextarea, 'Fix edge case');
    await press(query('data-mobile-revise')[0]);

    expect(withWorkspace).toHaveBeenCalledExactlyOnceWith(workspace);
    expect(finalize).toHaveBeenCalledExactlyOnceWith('run-mobile-01', { action: 'revise', note: 'Fix edge case' });
  });

  test('revise on an unattended run fetches previewUnattended and passes unattended.confirmation', async () => {
    const client = localClient();
    const workspace = { path: '/repo/ws', generation: 4 };
    const bound = localClient();
    vi.spyOn(client, 'getMergeTarget').mockResolvedValue({
      project: 'repo', run_id: 'run-mobile-01', base_ref: 'main', merge_sha: 'a'.repeat(40), workspace,
    });
    const withWorkspace = vi.spyOn(client, 'withRunWorkspace').mockReturnValue(bound);
    const preview = vi.spyOn(bound, 'previewUnattended').mockResolvedValue({ confirmation: 'tok-rev-1' } as never);
    const finalize = vi.spyOn(bound, 'finalizeRun').mockResolvedValue({
      ok: true, run_id: 'run-mobile-01', action: 'revise', status: 'SUPERSEDED',
    } as never);
    const snapshot = {
      ...makeSnapshot('READY_FOR_FINAL_GATE'),
      unattended: { merge_sha: 'a'.repeat(40), unresolved: [], actions: [] },
    } as unknown as LiveRunSnapshot;

    const { container, query, press } = await renderMobile(client, {
      locale: 'en', snapshot, isRemoteSession: true, allowRemoteFinalize: true,
    });
    const reviseTextarea = collectElements(container, (el) => el.tagName === 'TEXTAREA')[0];
    await typeNote(reviseTextarea, 'Tighten validation');
    await press(query('data-mobile-revise')[0]);

    expect(withWorkspace).toHaveBeenCalledExactlyOnceWith(workspace);
    expect(preview).toHaveBeenCalledExactlyOnceWith({ parent_run_id: 'run-mobile-01', expected_workspace: workspace });
    expect(finalize).toHaveBeenCalledExactlyOnceWith('run-mobile-01', {
      action: 'revise', note: 'Tighten validation', unattended: { confirmation: 'tok-rev-1' },
    });
  });
});
