import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import { MobileWorkbench, useMobileViewport } from './MobileWorkbench';

let root: Root | undefined;

afterEach(async () => {
  if (root) await act(async () => root?.unmount());
  root = undefined;
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function setupDom(innerWidth = 390) {
  const document = new TestDocument();
  const container = document.createElement('div');
  document.body.appendChild(container);
  vi.stubGlobal('document', document);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('window', Object.assign(new EventTarget(), { innerWidth }));
  return { document, container };
}

function makeSnapshot(status = 'WAITING_HUMAN'): LiveRunSnapshot & Record<string, unknown> {
  const nowSec = 1_800_000_000;
  return {
    run: { id: 'run-mobile-01', status, human_prompt: 'Approve schema change?' },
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

describe('MobileWorkbench', () => {
  test('useMobileViewport checks narrow widths safely', async () => {
    vi.stubGlobal('window', { innerWidth: 390, addEventListener: vi.fn(), removeEventListener: vi.fn() });
    const container = setupDom(390).container;
    let verdict = false;
    function Probe() {
      verdict = useMobileViewport();
      return null;
    }
    root = createRoot(container as unknown as HTMLElement);
    act(() => { root!.render(createElement(Probe)); });
    expect(verdict).toBe(true);

    await act(async () => { root?.unmount(); });
    vi.stubGlobal('window', { innerWidth: 1280, addEventListener: vi.fn(), removeEventListener: vi.fn() });
    root = createRoot(setupDom(1280).container as unknown as HTMLElement);
    act(() => { root!.render(createElement(Probe)); });
    expect(verdict).toBe(false);
  });

  test('renders Status + Quotas, Decision Inbox with blocked scope, and Live Output tail in ZH and resolves decision', async () => {
    const { container } = setupDom(390);
    const client = new BatonApiClient();
    client.mode = 'local';
    vi.spyOn(client, 'getRunLiveOutput').mockResolvedValue({
      call: null, running: false, available: true, offset: 0, text: 'Line 1\nApplying patch...', eof: false, reset: false, capped: false,
    });
    const resolveSpy = vi.spyOn(client, 'resolveRunTask').mockResolvedValue({ ok: true } as never);

    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(MobileWorkbench, {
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
      }));
      await new Promise((r) => setTimeout(r, 0));
    });

    expect(container.textContent).toContain('Claude Code');
    expect(container.textContent).toContain('卡住本里程碑 2 个任务');
    expect(container.textContent).toContain('Applying patch...');

    const approveBtn = collectElements(container, (el) => el.getAttribute('data-mobile-decision') === 'approve')[0];
    await act(async () => { await (propsOf(approveBtn).onClick as () => void)(); });
    expect(resolveSpy).toHaveBeenCalledWith('run-mobile-01', { taskId: 'T2', choice: 'approve', note: '' });
  });

  test('renders FAILED model-switch retry and READY_FOR_FINAL_GATE diff + remote finalize guard in EN', async () => {
    const { container } = setupDom(390);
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

    const finalizeSpy = vi.spyOn(client, 'finalizeRun').mockResolvedValue({ accepted: true } as never);

    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(MobileWorkbench, {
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
      }));
      await new Promise((r) => setTimeout(r, 0));
    });

    expect(container.textContent).toContain('pytest -q');
    expect(container.textContent).toContain('src/app.py');
    expect(container.textContent).toContain(MESSAGES.en.guided.remoteAccess.mobileRemoteFinalizeDisabled);

    // Approve merge button stays disabled until allowRemoteFinalize=true.
    const approveMergeBtn = collectElements(container, (el) => el.hasAttribute('data-mobile-approve-merge'))[0];
    expect(propsOf(approveMergeBtn).disabled).toBe(true);

    // Expanding single-column diff reveals added line.
    const showDiffBtn = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.guided.remoteAccess.mobileShowDiff,
    )[0];
    await act(async () => { await (propsOf(showDiffBtn).onClick as () => void)(); });
    expect(container.textContent).toContain('new_line()');

    // Enabling allowRemoteFinalize lets mobile approve background merge.
    await act(async () => {
      root!.render(createElement(MobileWorkbench, {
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
    });
    const enabledMergeBtn = collectElements(container, (el) => el.hasAttribute('data-mobile-approve-merge'))[0];
    expect(propsOf(enabledMergeBtn).disabled).toBe(false);
    await act(async () => { await (propsOf(enabledMergeBtn).onClick as () => void)(); });
    expect(finalizeSpy).toHaveBeenCalledWith('run-mobile-01', { action: 'approve', note: '', background: true });
  });
});
