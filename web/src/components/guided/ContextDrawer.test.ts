import { act, Children, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import {
  ApiError, BatonApiClient, type ApprovalPolicySnapshot, type OpenDecision, type RunSnapshot, type UpdateRunApprovalPolicyResult,
} from '../../api/client';
import { buildLiveRunGraph } from '../../engine/liveRunGraph';
import type { PlanLintReport } from '../../engine/planLint';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { LIVE_EVENT_LIMIT } from '../../state/runStore';
import { deferred, elements, mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import { ApprovalPolicyPicker } from '../settings/ApprovalPolicyPicker';
import {
  ContextDrawer, DrawerDetails, DrawerPanel, drawerDetailsKey, NodeHandoffs, readDrawerDetails, RelayNodePanel, RunDecisionPanel,
  RunOverviewPanel, shortRunId, ShortRunId, writeDrawerDetails,
  type DrawerOwner, type RunDecisionPanelProps,
} from './ContextDrawer';
import { drawerOwner } from './GuidedWorkbench';

function memoryStorage(initial: Record<string, string> = {}) {
  const values = new Map(Object.entries(initial));
  return {
    values,
    getItem: vi.fn((key: string) => values.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => { values.set(key, value); }),
  };
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

describe('drawer owner', () => {
  test('a pending decision owns the drawer even while something is selected', () => {
    expect(drawerOwner(true, null)).toBe('decision');
    expect(drawerOwner(true, { kind: 'node', id: 'live-task-T1' })).toBe('decision');
    expect(drawerOwner(true, { kind: 'node', id: 'live-planner' })).toBe('decision');
    expect(drawerOwner(true, { kind: 'edge', id: 'live-edge-live-planner-to-live-task-T1' })).toBe('decision');
  });

  test('without a decision the selection owns it, and with nothing selected the run overview does', () => {
    expect(drawerOwner(false, { kind: 'node', id: 'live-task-T1' })).toBe('task');
    for (const id of ['live-planner', 'live-ms-M1', 'live-final-gate', 'live-panel-synthesizer']) {
      expect(drawerOwner(false, { kind: 'node', id }), id).toBe('node');
    }
    expect(drawerOwner(false, { kind: 'edge', id: 'live-edge-live-planner-to-live-task-T1' })).toBe('handoff');
    expect(drawerOwner(false, null)).toBe('overview');
  });

  test('a panel that is not the owner stays mounted but hidden', () => {
    const shown = renderToStaticMarkup(createElement(DrawerPanel, { panel: 'task', owner: 'task' }, 'Task body'));
    const hidden = renderToStaticMarkup(createElement(DrawerPanel, { panel: 'task', owner: 'decision' }, 'Task body'));
    expect(shown).toContain('data-panel="task"');
    expect(shown).not.toContain('hidden');
    expect(hidden).toContain('hidden=""');
    expect(hidden).toContain('Task body');
  });
});

describe('drawer frame', () => {
  test('is a docked InspectorPanel that keeps its label and owner, with a header naming the kind of content', () => {
    for (const locale of ['en', 'zh'] as const) {
      const { guided, palette } = MESSAGES[locale];
      const titles: Record<DrawerOwner, string> = {
        overview: guided.relay.overview.title, task: guided.nodeDetail.title, decision: palette.groups.inbox,
        node: guided.relay.drawerAria, handoff: guided.relay.drawerAria,
      };
      for (const owner of Object.keys(titles) as DrawerOwner[]) {
        const html = renderToStaticMarkup(createElement(ContextDrawer, { locale, owner }, 'Drawer body'));
        expect(html).toMatch(new RegExp(`^<aside class="inspector-panel"[^>]* aria-label="${guided.relay.drawerAria}">`));
        expect(html).toContain(`data-owner="${owner}"`);
        expect(html).toMatch(new RegExp(`<h2 class="inspector-panel__title"[^>]*>${titles[owner]}</h2>`));
        expect(html).not.toContain('<dialog');
        expect(html).not.toContain('sheet__close');
      }
    }
  });

  test('the run overview does not repeat the title of the frame', () => {
    const snap = { run: { id: 'r1', status: 'RUNNING' }, milestones: [], tasks: [], events: [], quotas: [] } as LiveRunSnapshot;
    const html = renderToStaticMarkup(createElement(ContextDrawer, { locale: 'en', owner: 'overview' },
      createElement(RunOverviewPanel, { snapshot: snap, view: buildLiveRunGraph(snap, 'en'), locale: 'en' })));
    expect(html.split(`>${MESSAGES.en.guided.relay.overview.title}<`)).toHaveLength(2);
  });
});

describe('pending selection note', () => {
  test('names the selected task in both languages while a decision owns the drawer', () => {
    const notes = {
      en: 'Handle the pending decision first; the selected task will show afterwards',
      zh: '请先处理待决事项，处理后会显示所选任务',
    };
    for (const locale of ['en', 'zh'] as const) {
      const html = renderToStaticMarkup(createElement(ContextDrawer,
        { locale, owner: 'decision', pendingSelectionNotice: true }, 'Drawer body'));
      expect(html).toContain(notes[locale]);
      expect(html).toContain('data-pending-selection="true"');
      expect(html).toContain('Drawer body');
    }
  });

  test('stays quiet without a pending selection', () => {
    const html = renderToStaticMarkup(createElement(ContextDrawer,
      { locale: 'en', owner: 'task', pendingSelectionNotice: false }, 'Drawer body'));
    expect(html).not.toContain(MESSAGES.en.landing.pendingSelection);
    expect(html).not.toContain('data-pending-selection');
  });
});

describe('remembered technical details', () => {
  test('one key per panel type, collapsed by default and when storage fails', () => {
    expect(drawerDetailsKey('task')).toBe('vibebaton.drawerDetails.task');
    const storage = memoryStorage();
    expect(readDrawerDetails(storage, 'task')).toBe(false);
    expect(readDrawerDetails(null, 'task')).toBe(false);
    writeDrawerDetails(storage, 'task', true);
    expect(storage.values.get('vibebaton.drawerDetails.task')).toBe('open');
    expect(readDrawerDetails(storage, 'task')).toBe(true);
    expect(readDrawerDetails(storage, 'handoff')).toBe(false);
    writeDrawerDetails(storage, 'task', false);
    expect(readDrawerDetails(storage, 'task')).toBe(false);
    const broken = { getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('blocked'); } };
    expect(readDrawerDetails(broken, 'task')).toBe(false);
    expect(() => writeDrawerDetails(broken, 'task', true)).not.toThrow();
  });

  async function mountDetails(panel: DrawerOwner, storage: ReturnType<typeof memoryStorage>) {
    let view: ReactNode;
    function Probe() { view = DrawerDetails({ panel, locale: 'en', children: 'Model: sonnet' }); return null; }
    await mount(createElement(Probe), { setup: ({ win }) => { Object.assign(win, { localStorage: storage }); } });
    const toggle = () => {
      const button = elements(view).find((node) => node.type === 'button');
      assert(button);
      return button;
    };
    return { toggle, click: async () => { await act(async () => { (toggle().props.onClick as () => void)(); }); } };
  }

  test('only the user\'s own click is stored, and the next panel of that type opens expanded', async () => {
    const storage = memoryStorage();
    const first = await mountDetails('task', storage);
    expect(first.toggle().props['aria-expanded']).toBe(false);
    expect(storage.setItem).not.toHaveBeenCalled();
    await first.click();
    expect(first.toggle().props['aria-expanded']).toBe(true);
    expect(storage.setItem).toHaveBeenCalledWith('vibebaton.drawerDetails.task', 'open');
    unmountAll();

    const again = await mountDetails('task', storage);
    expect(again.toggle().props['aria-expanded']).toBe(true);
    unmountAll();
    const other = await mountDetails('handoff', storage);
    expect(other.toggle().props['aria-expanded']).toBe(false);
    expect(storage.setItem).toHaveBeenCalledOnce();

    await other.click();
    await other.click();
    expect(storage.values.get('vibebaton.drawerDetails.handoff')).toBe('closed');
    expect(storage.values.get('vibebaton.drawerDetails.task')).toBe('open');
  });

  test('a collapsed section keeps its content in the page but hidden', () => {
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, localStorage:memoryStorage() });
    const closed = renderToStaticMarkup(createElement(DrawerDetails, { panel: 'node', locale: 'en' }, 'Model: sonnet'));
    expect(closed).toContain('aria-expanded="false"');
    expect(closed).toContain('hidden=""');
    expect(closed).toContain(MESSAGES.en.guided.relay.details);
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, localStorage:memoryStorage({ 'vibebaton.drawerDetails.node': 'open' }) });
    const open = renderToStaticMarkup(createElement(DrawerDetails, { panel: 'node', locale: 'zh' }, 'Model: sonnet'));
    expect(open).toContain('aria-expanded="true"');
    expect(open).not.toContain('hidden=""');
    expect(open).toContain(MESSAGES.zh.guided.relay.details);
  });
});

test('a node lists its handoffs as buttons, so a line can be opened without the pointer', () => {
  const onSelect = vi.fn();
  const edges = [{ id: 'e1', source: 'p', target: 't' }, { id: 'e2', source: 't', target: 'm' }, { id: 'e3', source: 'p', target: 'm' }];
  const props = { edges, labelOf: (id: string) => `Step ${id}`, locale: 'en' as const, onSelect };
  const rows = elements(NodeHandoffs({ ...props, nodeId: 't' })).filter((node) => node.type === 'button');
  expect(rows.map((row) => renderToStaticMarkup(row).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim())).toEqual(['From Step p', 'To Step m']);
  (rows[1].props.onClick as () => void)();
  expect(onSelect).toHaveBeenCalledExactlyOnceWith('e2');
  expect(NodeHandoffs({ ...props, nodeId: 'alone' })).toBeNull();
});

describe('node and overview panels', () => {
  const snapshot: LiveRunSnapshot = {
    run: { id: 'r1', status: 'RUNNING' },
    milestones: [{ id: 'M1', title: 'Core', status: 'PENDING' }],
    tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Write', status: 'PASSED' }, { id: 'T2', milestone_id: 'M1', title: 'Test', status: 'RUNNING' }],
    events: [{ id: 3, kind: 'role_invoked', message: 'Invoking tactical_planner (claude_sub/sonnet)' }],
    quotas: [],
    telemetry: { elapsed_sec: 5, server_now: 10, models: [], stages: [{ id: 'PLANNING', kind: 'planning', title: 'Plan',
      status: 'PASSED', wall_sec: 90, task_sum_sec: 0, passed_tasks: 0, total_tasks: 0, started_at: null, is_active: false }] },
  };
  const view = buildLiveRunGraph(snapshot, 'en');
  const node = (id: string) => {
    const found = view.graph.nodes.find((item) => item.id === id);
    assert(found);
    return found;
  };

  test('a node panel says who the step is and how it is doing; the model and time sit in the details', () => {
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, localStorage:memoryStorage() });
    const copy = MESSAGES.en.guided.relay;
    const planner = renderToStaticMarkup(createElement(RelayNodePanel, { node: node('live-planner'), state: 'passed', locale: 'en' }));
    expect(planner).toContain(node('live-planner').label);
    expect(planner).toContain(copy.node.kinds.planner_node);
    expect(planner).toContain(copy.node.states.passed);
    expect(planner).toContain('L1 Tactical Planner');
    expect(planner).toContain('Claude Code / sonnet');
    expect(planner).toContain('1m 30s');
    const gate = renderToStaticMarkup(createElement(RelayNodePanel, { node: node('live-final-gate'), state: 'idle', locale: 'zh' }));
    expect(gate).toContain(MESSAGES.zh.guided.relay.node.kinds.human_gate_node);
    expect(gate).toContain(MESSAGES.zh.guided.relay.node.states.idle);
    expect(gate).toContain(`<dd data-field="cost">${MESSAGES.zh.guided.relay.node.noModelCall}</dd>`);
    // No timing was reported for the gate.
    expect(gate).toContain(`<dd data-field="elapsed">${MESSAGES.zh.guided.relay.unknown}</dd>`);
  });

  test('planner node shows skipped in lean flow, reported cost when billed, and "Not reported" when unbilled', () => {
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, localStorage: memoryStorage() });
    const leanSnap: LiveRunSnapshot = {
      run: { id: 'r-lean', status: 'RUNNING' },
      milestones: [{ id: 'M1', title: 'Small', status: 'RUNNING' }],
      tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Small', status: 'RUNNING' }],
      events: [{ id: 1, kind: 'plan_flow_selected', payload_json: JSON.stringify({ flow: 'lean', reason: 'small_rfc_has_verification' }) }],
      quotas: [],
      telemetry: { elapsed_sec: 1, server_now: 2, models: [], stages: [] },
    };
    const leanView = buildLiveRunGraph(leanSnap, 'zh');
    const leanPlanner = leanView.graph.nodes.find((item) => item.id === 'live-planner');
    assert(leanPlanner);
    const leanHtml = renderToStaticMarkup(createElement(RelayNodePanel, {
      node: leanPlanner, state: 'passed', locale: 'zh', models: [], leanFlow: true,
    }));
    expect(leanHtml).toContain(`<dd data-field="model">${MESSAGES.zh.guided.relay.node.skippedInLean}</dd>`);
    expect(leanHtml).toContain(`<dd data-field="cost">${MESSAGES.zh.guided.relay.node.notCalled}</dd>`);

    const plannerHtml = (locale: Locale, cost_usd: number | null) => renderToStaticMarkup(createElement(RelayNodePanel, {
      node: node('live-planner'), state: 'passed', locale,
      models: [{
        actor: 'tactical_planner:sonnet', role: 'tactical_planner', provider: 'claude_sub', display_provider: 'Claude Code', model: 'sonnet',
        calls: 1, duration_sec: 90, avg_sec: 90, share_pct: 100, estimated: false, cost_usd,
      }],
    }));
    const billedHtml = plannerHtml('en', 0.125);
    expect(billedHtml).toContain('<dd data-field="cost">$0.1250</dd>');

    const unbilledHtml = plannerHtml('zh', null);
    expect(unbilledHtml).toContain(`<dd data-field="cost">${MESSAGES.zh.inspector.billingNotReported}</dd>`);
    expect(unbilledHtml).not.toContain('$0.00');
  });

  test('the cost line joins the amount and how many calls reported it, and leaves out what is missing', () => {
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, localStorage: memoryStorage() });
    const line = (billing?: object) => {
      const shown = { ...snapshot, telemetry: billing && { elapsed_sec: 1, stages: [], models: [], billing } } as LiveRunSnapshot;
      const html = renderToStaticMarkup(createElement(RunOverviewPanel, { snapshot: shown, view, locale: 'zh' }));
      return /<p data-field="cost">([^<]*)<\/p>/.exec(html)?.[1];
    };
    expect(line({ total_cost_usd: 1234.5, total_calls: 12, reported_calls: 9 })).toBe('总费用 $1,234.50 · 12 次调用中 9 次上报了用量');
    expect(line({ total_cost_usd: null, total_calls: 2, reported_calls: 0 })).toBe('总费用 未上报 · 2 次调用中 0 次上报了用量');
    expect(line()).toBe('总费用 未上报');
  });

  test('the overview says how the run is doing, how many tasks are done and who works now', () => {
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, localStorage:memoryStorage() });
    const copy = MESSAGES.en.guided.relay.overview;
    const html = renderToStaticMarkup(createElement(RunOverviewPanel, { snapshot, view, locale: 'en' }));
    expect(html).toContain(copy.statuses.RUNNING);
    expect(html).toContain(copy.tasksDone(1, 2));
    expect(html).toContain(copy.holder(node('live-task-T2').label));
    // The header names the run; the overview does not repeat its ID.
    expect(html).not.toContain('r1');

    const idle = { ...snapshot, run: { id: 'r1', status: 'PAUSED' }, tasks: [{ id: 'T1', milestone_id: 'M1', status: 'PASSED' }],
      milestones: [{ id: 'M1', status: 'PASSED' }] };
    const zh = renderToStaticMarkup(createElement(RunOverviewPanel, { snapshot: idle, view: buildLiveRunGraph(idle, 'zh'), locale: 'zh' }));
    expect(zh).toContain(MESSAGES.zh.guided.relay.overview.statuses.PAUSED);
    expect(zh).toContain(MESSAGES.zh.guided.relay.overview.tasksDone(1, 1));
    expect(zh).toContain(MESSAGES.zh.guided.relay.overview.noHolder);

    const historicalWithMissingShare: LiveRunSnapshot = {
      ...idle,
      run: { id: 'r1', status: 'COMPLETED' },
      telemetry: {
        elapsed_sec: 12,
        stages: [],
        models: [
          {
            actor: 'tactical_planner:sonnet',
            role: 'tactical_planner',
            provider: 'claude_sub',
            display_provider: 'Claude Code',
            model: 'sonnet',
            calls: 2,
            duration_sec: 12,
            avg_sec: 6,
            share_pct: undefined as unknown as number,
            estimated: false,
          },
          {
            actor: 'bulk_worker:flash',
            role: 'bulk_worker',
            provider: 'dsh_opencode',
            display_provider: 'DSH',
            model: 'flash',
            calls: 1,
            duration_sec: 4,
            avg_sec: 4,
            share_pct: Number.NaN,
            estimated: false,
          },
        ],
      },
    };
    const historicalHtml = renderToStaticMarkup(createElement(RunOverviewPanel, {
      snapshot: historicalWithMissingShare,
      view: buildLiveRunGraph(historicalWithMissingShare, 'en'),
      locale: 'en',
    }));
    expect(historicalHtml).toContain('0.0%');
  });
});

describe('run controls and run decisions name their run', () => {
  const RUN = 'run-20261127-ff00aa';
  const copy = MESSAGES.en.guided.relay;
  const base: LiveRunSnapshot = { run: { id: RUN, status: 'RUNNING' }, milestones: [], tasks: [], events: [], quotas: [] };

  const overview = <P extends object>(snapshot: RunSnapshot, props = {} as P, locale: Locale = 'en') =>
    ({ snapshot, view: buildLiveRunGraph(snapshot, locale), locale, ...props });
  const overviewHtml = (...args: Parameters<typeof overview>) =>
    renderToStaticMarkup(createElement(RunOverviewPanel, overview(...args)));
  const policyApply = (decision_id: string) => ({
    decision: 'approve', decision_id, expected_policy_version: 2, idempotency_key: expect.any(String), source: 'policy_apply',
  });
  const windowEvents = (firstId: number) =>
    Array.from({ length: LIVE_EVENT_LIMIT }, (_, index) => ({ id: index + firstId, kind: 'task_started' }));

  const deferral = (id: number) => ({ id, kind: 'scope_deferred', payload: { deferral_id: `d${id}` } });

  async function probe<P>(component: (props: P) => ReactNode, props: P) {
    let view: ReactNode;
    let current = props;
    function Probe() { view = component(current); return null; }
    const mounted = await mount(createElement(Probe));
    async function render(next: P) {
      current = next;
      await mounted.render(createElement(Probe));
    }
    const button = (text: string) => elements(view).find((node) => node.type === 'button' && node.props.children === text);
    return {
      render,
      buttons: () => elements(view).filter((node) => node.type === 'button'),
      button,
      async click(label: string) {
        const target = button(label);
        assert(target, `Expected ${label}`);
        expect(target.props.disabled).not.toBe(true);
        await act(async () => { await (target.props.onClick as () => void | Promise<void>)(); });
      },
      field: () => elements(view).find((node) => node.type === 'textarea'),
      inputs: () => elements(view).filter((node) => node.type === 'input'),
      component: (type: unknown) => elements(view).find((node) => node.type === type),
      /** Picks gates in the open policy editor; returns the props the picker had before that. */
      async pickGates(gates: ApprovalPolicySnapshot['gates']) {
        const picker = elements(view).find((node) => node.type === ApprovalPolicyPicker);
        assert(picker);
        await act(async () => { (picker.props.onChange as (next: typeof gates) => void)(gates); });
        return picker.props;
      },
      html: () => renderToStaticMarkup(view),
    };
  }

  test.each([[null, 12, false], [10, null, true], [undefined, 12, true]] as const)(
    'the selected run and history agree on archive state (snapshot %s, history %s)', (archived_at, previous, archived) => {
      const shown = { ...base, run: { id: RUN, status: 'PAUSED', archived_at } };
      const row = { id: RUN, status: 'PAUSED', mode: 'interactive', created_at: 1, updated_at: 12, finished_at: null,
        elapsed_sec: 1, passed_tasks: 0, total_tasks: 1, passed_milestones: 0, total_milestones: 1, archived_at: previous };
      const html = overviewHtml(shown, {
        controls: { busy: false, synced: true, changeRun: vi.fn() }, history: { runs: [row], onSelect: vi.fn() },
      });
      expect(html.includes(MESSAGES.en.guided.inbox.archived + '</option>')).toBe(archived);
      expect(html.includes(copy.overview.resumeRun)).toBe(!archived);
    },
  );

  test('the short ID is the last six characters of the run ID', () => {
    expect(shortRunId(RUN)).toBe('ff00aa');
    expect(shortRunId('r1')).toBe('r1');
    const html = renderToStaticMarkup(createElement(ShortRunId, { runId: RUN }));
    expect(html).toBe(`<code class="run-short-id" title="${RUN}">ff00aa</code>`);
  });

  test.each([
    ['RUNNING', 'pause', copy.overview.pauseRun],
    ['PAUSED', 'resume', copy.overview.resumeRun],
  ] as const)('a %s run offers %s and sends the shown run', async (status, action, label) => {
    const changeRun = vi.fn();
    const shown = { ...base, run: { id: RUN, status } };
    const panel = await probe(RunOverviewPanel, overview(shown, { controls: { busy: false, synced: true, changeRun } }));
    const control = panel.button(label);
    assert(control, `Expected ${label}`);
    expect(control.props.disabled).toBe(false);
    (control.props.onClick as () => void)();
    expect(changeRun).toHaveBeenCalledWith(RUN, action);
    unmountAll();

    for (const controls of [{ busy: true, synced: true }, { busy: false, synced: false }]) {
      const blocked = await probe(RunOverviewPanel, overview(shown, { controls: { ...controls, changeRun } }));
      expect(blocked.button(label)?.props.disabled).toBe(true);
      unmountAll();
    }
  });

  test('other statuses and an overview without controls offer neither pause nor resume', async () => {
    for (const status of ['WAITING_HUMAN', 'FAILED', 'COMPLETED']) {
      const shown = { ...base, run: { id: RUN, status } };
      const html = overviewHtml(shown, { controls: { busy: false, synced: true, changeRun: vi.fn() } });
      expect(html, status).not.toContain(copy.overview.pauseRun);
      expect(html, status).not.toContain(copy.overview.resumeRun);
    }
    const bare = overviewHtml(base);
    expect(bare).not.toContain(copy.overview.pauseRun);
  });

  test('approve and reject send the run named on them with the note; the note clears only after a success', async () => {
    const onDecide = vi.fn<(runId: string, action: 'approve' | 'reject', note: string) => Promise<boolean>>()
      .mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    const panel = await probe(RunDecisionPanel, { runId: RUN, question: 'Change the plan?', milestoneId: null, locale: 'en',
      busy: false, onDecide });
    const field = () => { const node = panel.field(); assert(node); return node; };
    await act(async () => { (field().props.onChange as (event: unknown) => void)({ currentTarget: { value: 'Keep tests' } }); });
    await panel.click(copy.rejectRun);
    expect(onDecide).toHaveBeenLastCalledWith(RUN, 'reject', 'Keep tests');
    expect(field().props.value).toBe('Keep tests');
    await panel.click(copy.approveRun);
    expect(onDecide).toHaveBeenLastCalledWith(RUN, 'approve', 'Keep tests');
    expect(field().props.value).toBe('');
    unmountAll();

    const busy = await probe(RunDecisionPanel, { runId: RUN, question: '', milestoneId: 'M1', locale: 'en', busy: true, onDecide });
    expect(busy.buttons().length).toBe(2);
    expect(busy.buttons().every((node) => node.props.disabled === true)).toBe(true);
  });

  const POLICY: ApprovalPolicySnapshot = {
    gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard', version: 1,
  };
  const NEXT_POLICY: ApprovalPolicySnapshot = { gates: ['final_merge'], preset: 'final_gate_only', version: 2 };
  const approvalCopy = MESSAGES.en.approvalPolicy;
  const open = (id: string, kind: OpenDecision['decision_kind'] = 'milestone_amendment'): OpenDecision => ({
    decision_id: id, decision_kind: kind, milestone_id: 'M1', task_id: null, candidate_sha: null,
  });

  test('the run overview shows the effective preset and version, and the switch sends the version it read', async () => {
    const updated: UpdateRunApprovalPolicyResult = { ...NEXT_POLICY, open_decisions: [], newly_exempt_decision_ids: [] };
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json(updated));
    const client = new BatonApiClient('', fetchImpl);
    client.mode = 'local';
    const onPolicyUpdated = vi.fn();
    const shown: RunSnapshot = { ...base, approval_policy: POLICY, open_decisions: [] };
    const props = overview(shown, { client, onPolicyUpdated });
    const panel = await probe(RunOverviewPanel, props);

    expect(panel.html()).toContain(approvalCopy.presets.smart_guard);
    expect(panel.html()).toContain(approvalCopy.version(1));
    await panel.click(approvalCopy.changeForRun);

    const picker = await panel.pickGates(['final_merge']);
    expect(picker.scope).toBe('run');
    expect(picker.gates).toEqual(POLICY.gates);
    await panel.click(approvalCopy.save);

    expect(fetchImpl).toHaveBeenCalledOnce();
    const [path, request] = fetchImpl.mock.calls[0];
    expect(path).toBe(`/api/runs/${RUN}/approval-policy`);
    expect(request?.method).toBe('POST');
    expect(JSON.parse(String(request?.body))).toEqual({
      gates: ['final_merge'],
      expected_policy_version: 1,
      idempotency_key: expect.stringMatching(/\S/),
    });
    expect(onPolicyUpdated).toHaveBeenCalledWith(RUN, updated);
    expect(panel.html()).toContain(approvalCopy.version(2));

    const other: RunSnapshot = { ...shown, run: { id: 'other-run', status: 'COMPLETED' } };
    await panel.render({ ...props, snapshot: other, view: buildLiveRunGraph(other, 'en') });
    expect(panel.html()).toContain(approvalCopy.version(1));
    expect(panel.button(approvalCopy.changeForRun)).toBeUndefined();
  });

  test('a 409 preserves the draft and requires another save against the newer version', async () => {
    const conflict = new ApiError(409, 'Approval policy version has changed', {
      code: 'RUN_STATE_CONFLICT', policy_version: 2, approval_policy: NEXT_POLICY, open_decisions: [],
    });
    const updateRunApprovalPolicy = vi.fn<BatonApiClient['updateRunApprovalPolicy']>()
      .mockRejectedValueOnce(conflict)
      .mockResolvedValueOnce({ ...POLICY, version: 3, open_decisions: [], newly_exempt_decision_ids: [] });
    const onApprovalRefresh = vi.fn();
    const shown: RunSnapshot = { ...base, approval_policy: POLICY, open_decisions: [] };
    const props = overview(shown, { client: { updateRunApprovalPolicy }, onApprovalRefresh });
    const panel = await probe(RunOverviewPanel, props);

    await panel.click(approvalCopy.changeForRun);
    await panel.render({ ...props, snapshot: { ...shown, approval_policy: NEXT_POLICY } });
    await panel.click(approvalCopy.save);

    expect(panel.html()).toContain(approvalCopy.decisionChanged);
    expect(panel.html()).toContain(approvalCopy.version(2));
    expect(panel.component(ApprovalPolicyPicker)?.props.gates).toEqual(POLICY.gates);
    expect(onApprovalRefresh).toHaveBeenCalledWith(RUN);
    expect(updateRunApprovalPolicy).toHaveBeenCalledOnce();
    expect(updateRunApprovalPolicy.mock.calls[0][1].expected_policy_version).toBe(1);

    await panel.click(approvalCopy.save);
    expect(updateRunApprovalPolicy).toHaveBeenLastCalledWith(RUN, {
      gates: POLICY.gates,
      expected_policy_version: 2,
      idempotency_key: expect.any(String),
    });
    expect(updateRunApprovalPolicy.mock.calls[1][1].idempotency_key).not.toBe(updateRunApprovalPolicy.mock.calls[0][1].idempotency_key);
    expect(panel.html()).toContain(approvalCopy.version(3));
  });

  test('newly exempt decisions become the single primary action and resolve with policy_apply', async () => {
    const updated: UpdateRunApprovalPolicyResult = {
      ...NEXT_POLICY, open_decisions: [open('d1'), open('d2')], newly_exempt_decision_ids: ['d1', 'd2'],
    };
    const updateRunApprovalPolicy = vi.fn(async () => updated);
    const resolveRun = vi.fn(async () => ({ run_id: RUN, decision: 'approve' as const, daemon_pid: 42 }));
    const shown: RunSnapshot = { ...base, run: { id: RUN, status: 'WAITING_HUMAN' }, approval_policy: POLICY,
      open_decisions: updated.open_decisions };
    const props = overview(shown, {
      primaryAction: true, onExportCase: vi.fn(), client: { updateRunApprovalPolicy, resolveRun },
    });
    const panel = await probe(RunOverviewPanel, props);
    expect(panel.html()).not.toContain('data-primary="true"');

    await panel.click(approvalCopy.changeForRun);
    expect(panel.button(approvalCopy.save)?.props['data-primary']).toBeUndefined();
    await panel.click(approvalCopy.save);
    expect(resolveRun).not.toHaveBeenCalled();

    const applyLabel = approvalCopy.applyPolicyAndContinue(2);
    const apply = panel.button(applyLabel);
    assert(apply);
    expect(apply.props['data-primary']).toBe('true');
    expect(panel.button(copy.overview.exportCase)?.props['data-primary']).toBeUndefined();
    expect(panel.html()).toContain(approvalCopy.effects.milestone_amendment);
    expect((panel.html().match(/data-primary="true"/g) ?? []).length).toBe(1);
    await panel.render({ ...props, snapshot: { ...shown, run: { id: RUN, status: 'PAUSED' } } });
    expect(panel.button(applyLabel)).toBeUndefined();
    expect(panel.html()).not.toContain('data-primary="true"');
    await panel.render({ ...props, primaryAction: false });
    expect(panel.html()).not.toContain('data-primary="true"');
    await panel.render(props);

    await panel.click(applyLabel);
    expect(resolveRun).toHaveBeenNthCalledWith(1, RUN, policyApply('d1'));
    expect(resolveRun).toHaveBeenNthCalledWith(2, RUN, policyApply('d2'));
    expect(panel.button(applyLabel)).toBeUndefined();
    expect(panel.html()).not.toContain('data-primary="true"');
  });

  test('open scope deferrals count until resolved and render with neutral tabular numerals', async () => {
    const events: Record<string, unknown>[] = [
      { id: 1, kind: 'scope_deferred', payload_json: JSON.stringify({ deferral_id: 'a', milestone_id: 'M1' }) },
      { id: 2, kind: 'scope_deferred', payload: { deferral_id: 'b', milestone_id: 'M1' } },
      { id: 3, kind: 'scope_deferred_resolved', payload_json: JSON.stringify({ deferral_ids: ['a'] }) },
      { id: 4, kind: 'scope_deferred_resolved', payload_json: JSON.stringify({ deferral_ids: ['unknown'] }) },
    ];
    const html = overviewHtml({ ...base, events });
    expect(html).toContain(approvalCopy.openDeferrals(1));
    expect(html).toContain('data-field="open-deferrals"');

    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./ContextDrawer.css', import.meta.url), 'utf8');
    const rule = css.match(/\.context-drawer__deferrals\s*\{[^}]*\}/)?.[0];
    assert(rule);
    expect(rule).toContain('font-variant-numeric: tabular-nums');
    expect(rule).toContain('var(--muted-foreground)');
    expect(rule).not.toMatch(/--status-/);
  });

  test('the overview counts deferrals that predate the workbench event window', async () => {
    const events = windowEvents(2);
    const resolved = { id: LIVE_EVENT_LIMIT + 2, kind: 'scope_deferred_resolved', payload: { deferral_ids: ['d1'] } };
    const getRun = vi.fn<BatonApiClient['getRun']>()
      .mockResolvedValueOnce({ ...base, events: [deferral(1), ...events] })
      .mockResolvedValueOnce({ ...base, events: [deferral(1), ...events, resolved] });
    const props = overview({ ...base, events }, { client: { getRun } });
    const panel = await probe(RunOverviewPanel, props);
    expect(getRun).toHaveBeenCalledWith(RUN);
    expect(panel.html()).toContain(approvalCopy.openDeferrals(1));

    await panel.render({ ...props, snapshot: { ...base, events: windowEvents(3) } });
    expect(getRun).toHaveBeenCalledOnce();
    expect(panel.html()).toContain(approvalCopy.openDeferrals(1));
    await panel.render({ ...props, snapshot: { ...base, events: [...events.slice(1), resolved] } });
    expect(getRun).toHaveBeenCalledTimes(2);
    expect(panel.html()).toContain(approvalCopy.openDeferrals(0));
  });

  test('the overview reads only its own events and never shows another client\'s history', async () => {
    const reader = () => ({ getRun: vi.fn<BatonApiClient['getRun']>(), getRunOverviewEvents: vi.fn<BatonApiClient['getRunOverviewEvents']>() });
    const [first, second, offline] = [reader(), reader(), reader()];
    const show = (client: ReturnType<typeof reader>, events: RunSnapshot['events'] = windowEvents(9)) =>
      overview({ ...base, events }, { client });
    const [late, unavailable] = Array.from({ length: 2 }, () => deferred<Pick<RunSnapshot, 'events'>>());
    first.getRunOverviewEvents.mockResolvedValueOnce({ events: [deferral(1)] }).mockReturnValueOnce(late.promise);
    // An older service ignores the view and sends the whole run.
    second.getRunOverviewEvents.mockResolvedValue({ ...base, events: [deferral(1), deferral(2), ...windowEvents(9)] } as RunSnapshot);
    offline.getRunOverviewEvents.mockReturnValue(unavailable.promise);
    const panel = await probe(RunOverviewPanel, show(first));
    expect(first.getRunOverviewEvents).toHaveBeenCalledWith(RUN);
    expect(panel.html()).toContain(approvalCopy.openDeferrals(1));

    // Local overview events scroll out while the read is pending, so its failure must not bring them back.
    await panel.render(show(offline, [deferral(7), { id: 8, kind: 'plan_lint_failed' }, ...windowEvents(9).slice(2)]));
    await panel.render(show(offline));
    expect(panel.html()).not.toContain('data-field="open-deferrals"');
    await act(async () => { unavailable.reject(new Error('offline')); });
    expect(panel.html()).toContain(approvalCopy.openDeferrals(0));
    expect(panel.html()).toContain(MESSAGES.en.guided.relay.overview.planLint.noRecord);
    expect(offline.getRunOverviewEvents).toHaveBeenCalledOnce();
    await panel.render(show(first));
    await panel.render(show(second));
    late.resolve({ events: [] });
    await panel.render(show(second));
    expect(panel.html()).toContain(approvalCopy.openDeferrals(2));
    for (const { getRun } of [first, second, offline]) expect(getRun).not.toHaveBeenCalled();
  });

  test('the overview reads again after a gap between windows, while plain progress keeps the result or the pending read', async () => {
    const reads = Array.from({ length: 4 }, () => deferred<Pick<RunSnapshot, 'events'>>());
    const getRunOverviewEvents = vi.fn<BatonApiClient['getRunOverviewEvents']>();
    for (const { promise } of reads) getRunOverviewEvents.mockReturnValueOnce(promise);
    const client = { getRun: vi.fn<BatonApiClient['getRun']>(), getRunOverviewEvents };
    const show = (events: RunSnapshot['events']) => overview({ ...base, events }, { client });
    const settle = (index: number, events?: RunSnapshot['events']) => act(async () => {
      if (events) reads[index].resolve({ events }); else reads[index].reject(new Error('offline'));
    });
    const panel = await probe(RunOverviewPanel, show([deferral(1), ...windowEvents(2).slice(1)]));
    // The deferral scrolls out of the window while the first read is pending.
    await panel.render(show(windowEvents(LIVE_EVENT_LIMIT)));
    expect(panel.html()).not.toContain('data-field="open-deferrals"');
    await settle(0, [deferral(1)]);
    expect(panel.html()).toContain(approvalCopy.openDeferrals(1));
    // The last event of one window is the first of the next, so nothing was missed.
    await panel.render(show(windowEvents(2 * LIVE_EVENT_LIMIT - 1)));
    expect(panel.html()).toContain(approvalCopy.openDeferrals(1));
    expect(getRunOverviewEvents).toHaveBeenCalledOnce();

    // Neither window shows what happened in between.
    await panel.render(show(windowEvents(1000)));
    expect(getRunOverviewEvents).toHaveBeenCalledTimes(2);
    expect(panel.html()).not.toContain('data-field="open-deferrals"');
    await panel.render(show(windowEvents(2000)));
    await settle(2, [deferral(1), deferral(900)]);
    await settle(1);
    expect(panel.html()).toContain(approvalCopy.openDeferrals(2));

    await panel.render(show([...windowEvents(3000).slice(1), deferral(4000)]));
    await settle(3);
    expect(panel.html()).toContain(approvalCopy.openDeferrals(1));
    expect(getRunOverviewEvents).toHaveBeenCalledTimes(4);
    expect(client.getRun).not.toHaveBeenCalled();
  });

  describe('plan check in the run overview', () => {
    const mixedReport: PlanLintReport = {
      version: 1,
      plan_sha256: 'a'.repeat(64),
      findings: [
        {
          check: 'criterion_unbound', severity: 'info', criterion_id: 'AC-2', milestone_id: null, task_id: null,
          subjects: [], detail: 'The criterion has no command binding.',
        },
        {
          check: 'criterion_unscheduled', severity: 'warning', criterion_id: 'AC-1', milestone_id: null, task_id: null,
          subjects: ['python -m unittest tests.test_routes'], detail: 'The bound command is not scheduled.',
        },
        {
          check: 'verify_scope', severity: 'warning', criterion_id: null, milestone_id: 'M1', task_id: 'M1-T01',
          subjects: ['tests/test_routes.py', 'tests/test_status.py'], detail: 'The tests are outside the whitelist.',
        },
      ],
      undetermined: [{ check: 'verify_scope', task_id: 'M1-T02', reason: 'discover_command' }],
      counts: { warning: 2, info: 1, undetermined: 1 },
    };
    const emptyReport: PlanLintReport = {
      version: 1, plan_sha256: 'b'.repeat(64), findings: [], undetermined: [],
      counts: { warning: 0, info: 0, undetermined: 0 },
    };
    const reported = { id: 1, kind: 'plan_lint_reported', payload_json: JSON.stringify(mixedReport) };
    const failed = { id: 2, kind: 'plan_lint_failed' };
    const rechecked = { id: 3, kind: 'plan_lint_reported', payload: emptyReport };

    function renderOverview(events: RunSnapshot['events'], locale: Locale) {
      const html = overviewHtml({ ...base, events }, { primaryAction: true, onExportCase: vi.fn() }, locale);
      expect(html.match(/<button\b/g)).toHaveLength(2);
      expect(html).not.toContain('data-primary="true"');
      return html;
    }

    describe.each(['en', 'zh'] as const)('%s', (locale) => {
      const copy = MESSAGES[locale].guided.relay.overview.planLint;

      test('shows three counts and a collapsed disclosure with findings in check order', () => {
        const html = renderOverview([reported], locale);
        expect(html).toContain(copy.title);
        expect(html).toContain(`<li>${copy.warnings} <strong>2</strong></li>`);
        expect(html).toContain(`<li>${copy.info} <strong>1</strong></li>`);
        expect(html).toContain(`<li>${copy.undetermined} <strong>1</strong></li>`);
        expect(html).toContain(`<details><summary><span>${copy.expand}</span><span>${copy.collapse}</span></summary>`);
        expect([...html.matchAll(/<h4>(.*?)<\/h4>/g)].map(([, heading]) => heading)).toEqual([
          copy.checks.verify_scope, copy.checks.criterion_unscheduled, copy.checks.criterion_unbound,
        ]);
        expect(html).toContain('<code>M1 · M1-T01</code><code>tests/test_routes.py</code><code>tests/test_status.py</code>');
        expect(html).toContain('<code>AC-1</code><code>python -m unittest tests.test_routes</code>');
        expect(html).toContain('<code>AC-2</code>');
        expect(html).not.toContain(copy.none);
      });

      test('shows the neutral empty state with zero findings', () => {
        const html = renderOverview([rechecked], locale);
        expect(html).toContain(copy.none);
        expect(html).not.toContain('<summary>');
        expect(html).not.toContain('--status-passed');
      });

      test('shows the no-record message for a run without plan check events', () => {
        expect(renderOverview([], locale)).toContain(copy.noRecord);
      });

      test('shows only the latest report and notes the changed plan hash', () => {
        const html = renderOverview([reported, rechecked], locale);
        expect(html).toContain(`<li>${copy.warnings} <strong>0</strong></li>`);
        expect(html).toContain(`<li>${copy.info} <strong>0</strong></li>`);
        expect(html).toContain(`<li>${copy.undetermined} <strong>0</strong></li>`);
        expect(html).toContain(copy.relinted);
        expect(html).not.toContain('tests/test_routes.py');
        expect(html).not.toContain(copy.checks.verify_scope);
      });

      test('shows failure only when the newest plan check event failed', () => {
        const withoutReport = renderOverview([failed], locale);
        expect(withoutReport).toContain(copy.failed);
        expect(withoutReport).not.toContain(copy.noRecord);
        const withReport = renderOverview([reported, failed, { id: 3, kind: 'task_started' }], locale);
        expect(withReport).toContain(copy.failed);
        expect(withReport).toContain('tests/test_routes.py');
        expect(renderOverview([reported, failed, rechecked], locale)).not.toContain(copy.failed);
      });
    });

    test('keeps a plan check that predates the event window and detects a newer hash', async () => {
      const events = windowEvents(2);
      const latest = { ...rechecked, id: LIVE_EVENT_LIMIT + 2 };
      const getRun = vi.fn<BatonApiClient['getRun']>()
        .mockResolvedValueOnce({ ...base, events: [reported, ...events] })
        .mockResolvedValueOnce({ ...base, events: [reported, ...events, latest] });
      const props = overview({ ...base, events }, { client: { getRun } });
      const panel = await probe(RunOverviewPanel, props);
      expect(getRun).toHaveBeenCalledWith(RUN);
      expect(panel.html()).toContain('tests/test_routes.py');

      await panel.render({ ...props, snapshot: { ...base, events: [...events.slice(1), latest] } });
      const copy = MESSAGES.en.guided.relay.overview.planLint;
      expect(getRun).toHaveBeenCalledTimes(2);
      expect(panel.html()).toContain(copy.relinted);
      expect(panel.html()).not.toContain('tests/test_routes.py');
    });

    test('uses tabular counts, neutral colors and wrapping for long subjects', async () => {
      const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
      const css = readFileSync(new URL('./ContextDrawer.css', import.meta.url), 'utf8');
      const rules = (css.match(/\.context-drawer__plan-lint[^{}]*\{[^}]*\}/g) ?? []).join('\n');
      expect(rules).toContain('font-variant-numeric: tabular-nums');
      expect(rules).toContain('font-family: var(--font-mono)');
      expect(rules).toContain('overflow-wrap: anywhere');
      expect(rules).not.toMatch(/--status-|green/);
    });
  });

  test.each(['milestone_amendment', 'milestone_signoff'] as const)('%s offers the same-kind opt-in', async (decisionKind) => {
    const onDecide = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    const panel = await probe(RunDecisionPanel, {
      runId: RUN, question: 'Change the plan?', milestoneId: 'M1', locale: 'en', busy: false,
      decisionKind, decisionId: 'd1', approvalPolicy: POLICY, onDecide,
    });
    expect(panel.html()).toContain(approvalCopy.autoApproveSameKind);
    const checkbox = panel.inputs().find((node) => node.props.type === 'checkbox');
    assert(checkbox);
    expect(checkbox.props.checked).toBe(false);
    await act(async () => {
      (checkbox.props.onChange as (event: { currentTarget: { checked: boolean } }) => void)({
        currentTarget: { checked: true },
      });
    });
    const options = { decision_id: 'd1', expected_policy_version: 1, idempotency_key: expect.any(String) };
    await panel.click(copy.rejectRun);
    expect(onDecide).toHaveBeenLastCalledWith(RUN, 'reject', '', options);
    await panel.click(copy.approveRun);
    expect(onDecide).toHaveBeenLastCalledWith(RUN, 'approve', '', { ...options, auto_approve_same_kind: true });
  });

  test.each([
    ['en', 'Holds up 3 tasks in this milestone, plus 2 later milestones with 7 tasks.'],
    ['zh', '阻塞本里程碑 3 个任务，后续还有 2 个里程碑、7 个任务等待执行'],
  ] as const)('the run decision card says how much work its own decision holds up (%s)', (locale, sentence) => {
    const card = (extra: Partial<RunDecisionPanelProps>) => renderToStaticMarkup(createElement(RunDecisionPanel, {
      runId: RUN, question: 'Change the plan?', milestoneId: 'M1', locale, busy: false,
      decisionKind: 'milestone_amendment', decisionId: 'd1', approvalPolicy: POLICY, onDecide: vi.fn(async () => true), ...extra,
    }));
    const decisionBlocking = {
      d1: { in_milestone: 3, later_milestones: 2, later_tasks: 7 },
      d2: { in_milestone: 9, later_milestones: 9, later_tasks: 9 },
      idle: { in_milestone: 0, later_milestones: 0, later_tasks: 0 },
    };
    const html = card({ decisionBlocking });
    expect(html).toContain(`<p class="run-decision__blocked" data-field="blocked">${sentence}</p>`);
    expect(html.match(/data-field="blocked"/g)).toHaveLength(1);
    // The sentence sits between the question and the note field, and the card still offers its two answers.
    expect(html.indexOf('Change the plan?')).toBeLessThan(html.indexOf('data-field="blocked"'));
    expect(html.indexOf('data-field="blocked"')).toBeLessThan(html.indexOf('<textarea'));
    expect(html).toContain(MESSAGES[locale].guided.relay.approveRun);

    // Nothing for all zeros, for a decision the snapshot does not count, and for a snapshot without the field.
    for (const extra of [{ decisionBlocking, decisionId: 'idle' }, { decisionBlocking, decisionId: 'other' },
      { decisionBlocking, decisionId: 'constructor' }, { decisionBlocking, decisionId: null }, {}]) {
      const none = card(extra);
      expect(none).not.toContain('data-field="blocked"');
      expect(none).toContain(MESSAGES[locale].guided.relay.approveRun);
    }
  });

  test.each(['merge_conflict', 'general', null] as const)('%s has no same-kind opt-in', (decisionKind) => {
    const html = renderToStaticMarkup(createElement(RunDecisionPanel, {
      runId: RUN, question: 'Change the plan?', milestoneId: 'M1', locale: 'en', busy: false,
      decisionKind, decisionId: 'd1', approvalPolicy: POLICY, onDecide: vi.fn(async () => true),
    }));
    expect(html).not.toContain(approvalCopy.autoApproveSameKind);
  });

  test('a waiting milestone can switch policies and confirm only the decisions the server exempts', async () => {
    const openDecisions = [open('signoff', 'milestone_signoff'), open('conflict', 'merge_conflict')];
    const initial: ApprovalPolicySnapshot = {
      ...POLICY, preset: 'custom', gates: ['milestone_amendment', 'milestone_signoff', 'final_merge'],
    };
    const updated: UpdateRunApprovalPolicyResult = {
      ...NEXT_POLICY, open_decisions: openDecisions, newly_exempt_decision_ids: ['signoff'],
    };
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json(updated))
      .mockResolvedValueOnce(Response.json({ run_id: RUN, decision: 'approve', daemon_pid: null }));
    const client = new BatonApiClient('', fetchImpl);
    client.mode = 'local';
    const onDecide = vi.fn();
    const panel = await probe(RunDecisionPanel, {
      runId: RUN, locale: 'en', milestoneId: 'M1', question: 'Sign off?', busy: false,
      decisionId: 'signoff', decisionKind: 'milestone_signoff', approvalPolicy: initial, openDecisions, client, onDecide,
    });
    await panel.click(approvalCopy.changeForRun);
    expect((await panel.pickGates(NEXT_POLICY.gates)).scope).toBe('run');
    expect(panel.html().match(/data-primary="true"/g)).toHaveLength(1);
    await panel.click(approvalCopy.save);

    expect(fetchImpl).toHaveBeenCalledOnce();
    expect(panel.button(copy.approveRun)).toBeUndefined();
    const applyLabel = approvalCopy.applyPolicyAndContinue(1);
    expect(panel.button(applyLabel)?.props['data-primary']).toBe('true');
    expect(panel.html().match(/data-primary="true"/g)).toHaveLength(1);
    expect(panel.html()).toContain(approvalCopy.effects.milestone_signoff);
    await panel.click(applyLabel);

    expect(fetchImpl).toHaveBeenCalledTimes(2);
    const [path, request] = fetchImpl.mock.calls[1];
    expect(path).toBe(`/api/runs/${RUN}/resolve`);
    expect(JSON.parse(String(request?.body))).toEqual({
      decision: 'approve', decision_id: 'signoff', expected_policy_version: 2,
      idempotency_key: expect.stringMatching(/\S/), source: 'policy_apply',
    });
    expect(onDecide).not.toHaveBeenCalled();
  });

  test('the decision panel swaps its primary and retries only the unfinished exemption with the same key', async () => {
    const resolved = { run_id: RUN, decision: 'approve', daemon_pid: null } as const;
    const resolveRun = vi.fn<BatonApiClient['resolveRun']>()
      .mockResolvedValueOnce(resolved).mockRejectedValueOnce(new Error('Connection interrupted')).mockResolvedValueOnce(resolved);
    const onApprovalRefresh = vi.fn();
    const onDecide = vi.fn(async () => true);
    const props: RunDecisionPanelProps = {
      runId: RUN, question: 'Sign off?', milestoneId: 'M1', locale: 'en', busy: false,
      decisionKind: 'milestone_signoff', decisionId: 'd1', approvalPolicy: NEXT_POLICY,
      client: { resolveRun }, onDecide, onApprovalRefresh,
    };
    const panel = await probe(RunDecisionPanel, props);
    expect(panel.button(copy.approveRun)?.props['data-primary']).toBe('true');
    await panel.render({ ...props, newlyExemptDecisionIds: ['d1', 'd2'], openDecisions: [open('d1', 'milestone_signoff'), open('d2')] });

    const applyLabel = approvalCopy.applyPolicyAndContinue(2);
    expect(panel.button(copy.approveRun)).toBeUndefined();
    expect(panel.button(applyLabel)?.props['data-primary']).toBe('true');
    expect((panel.html().match(/data-primary="true"/g) ?? []).length).toBe(1);
    expect(panel.html()).toContain(approvalCopy.effects.milestone_signoff);
    await panel.click(applyLabel);

    expect(panel.html()).toContain('Connection interrupted');
    const retryLabel = approvalCopy.applyPolicyAndContinue(1);
    expect(panel.button(retryLabel)?.props['data-primary']).toBe('true');
    await panel.click(retryLabel);
    expect(resolveRun).toHaveBeenNthCalledWith(1, RUN, policyApply('d1'));
    expect(resolveRun).toHaveBeenNthCalledWith(2, RUN, policyApply('d2'));
    expect(resolveRun.mock.calls[2]).toEqual(resolveRun.mock.calls[1]);
    expect(onDecide).not.toHaveBeenCalled();
    expect(onApprovalRefresh).toHaveBeenCalledWith(RUN);
    expect(panel.button(retryLabel)).toBeUndefined();
  });

  test.each(['en', 'zh'] as const)('a plan_signoff card has its own title, hint and buttons, and no policy editor or same-kind opt-in (%s)',
    async (locale) => {
      const plan = MESSAGES[locale].guided.decision.planSignoff;
      const relayCopy = MESSAGES[locale].guided.relay;
      const policyCopy = MESSAGES[locale].approvalPolicy;
      const onDecide = vi.fn(async () => true);
      const updateRunApprovalPolicy = vi.fn();
      const panel = await probe(RunDecisionPanel, {
        runId: RUN, question: 'The plan is ready: 2 milestones, 5 tasks.', milestoneId: null, locale, busy: false,
        decisionKind: 'plan_signoff', decisionId: 'plan-1', approvalPolicy: POLICY,
        openDecisions: [{ ...open('plan-1', 'plan_signoff'), milestone_id: null }],
        client: { updateRunApprovalPolicy, resolveRun: vi.fn() }, onDecide,
      });
      const html = panel.html();
      expect(html).toContain('data-decision-kind="plan_signoff"');
      for (const text of [plan.title, plan.hint, plan.approve, plan.reject]) expect(html).toContain(text.replaceAll('"', '&quot;'));
      for (const text of [relayCopy.runDecisionTitle('ff00aa'), relayCopy.runDecisionHint, relayCopy.approveRun,
        relayCopy.rejectRun, policyCopy.autoApproveSameKind, policyCopy.changeForRun, policyCopy.runTitle]) {
        expect(html).not.toContain(text);
      }
      expect(panel.inputs()).toEqual([]);
      expect(panel.html().match(/data-primary="true"/g)).toHaveLength(1);
      await panel.click(plan.approve);
      expect(onDecide).toHaveBeenLastCalledWith(RUN, 'approve', '', {
        decision_id: 'plan-1', expected_policy_version: 1, idempotency_key: expect.any(String),
      });
      await panel.click(plan.reject);
      expect(onDecide).toHaveBeenLastCalledWith(RUN, 'reject', '', expect.objectContaining({ decision_id: 'plan-1' }));
      expect(updateRunApprovalPolicy).not.toHaveBeenCalled();
    });

  test('appends localized domain label to the RunOverviewPanel task list row when task has a domain', () => {
    const task = (id: string, title: string, status: string, domain: string) => ({
      id, milestone_id: 'M1', title, status, tier: 'routine', assignee_role: 'bulk_worker', spec_json: JSON.stringify({ id, domain }),
    });
    const snap: LiveRunSnapshot = {
      ...base,
      milestones: [{ id: 'M1', idx: 0, title: 'UI', status: 'RUNNING' }],
      tasks: [task('M1-T1', 'Build offer', 'RUNNING', 'frontend'), task('M1-T2', 'Write copy', 'PENDING', 'copy')],
    };
    const enHtml = overviewHtml(snap);
    expect(enHtml).toContain('· Frontend</span>');
    expect(enHtml).toContain('· Writing</span>');

    const zhHtml = overviewHtml(snap, {}, 'zh');
    expect(zhHtml).toContain('· 前端</span>');
    expect(zhHtml).toContain('· 文案</span>');
  });

  test('constrains drawer panel grid track so wide children cannot widen the column', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./ContextDrawer.css', import.meta.url), 'utf8');
    const rule = css.match(/\.context-drawer__panel\s*\{[^}]*\}/)?.[0];
    assert(rule);
    expect(rule).toContain('grid-template-columns: minmax(0, 1fr)');
  });

  test('starting usePolicyApply on Run A and switching to Run B leaves Run B unblocked', async () => {
    const runA = 'run-apply-A';
    const runB = 'run-apply-B';
    const pendingA = deferred<{ run_id: string; decision: 'approve'; daemon_pid: null }>();
    const resolveRun = vi.fn<BatonApiClient['resolveRun']>((id) => id === runA ? pendingA.promise
      : Promise.resolve({ run_id: id, decision: 'approve' as const, daemon_pid: null }));
    const makeProps = (runId: string, decisionId: string) => {
      const snap: RunSnapshot = {
        ...base,
        run: { id: runId, status: 'WAITING_HUMAN' },
        approval_policy: NEXT_POLICY,
        open_decisions: [open(decisionId)],
      };
      return overview(snap, {
        newlyExemptDecisionIds: [decisionId], client: { updateRunApprovalPolicy: vi.fn(), resolveRun },
      });
    };

    const panel = await probe(RunOverviewPanel, makeProps(runA, 'dA'));
    const applyLabel = approvalCopy.applyPolicyAndContinue(1);

    // Start apply on Run A without resolving it.
    const applyBtnA = panel.button(applyLabel);
    assert(applyBtnA);
    let applyPromiseA: Promise<void> | undefined;
    await act(async () => {
      applyPromiseA = (applyBtnA.props.onClick as () => Promise<void>)();
      await Promise.resolve();
    });
    expect(panel.button(applyLabel)?.props.disabled).toBe(true);
    expect(panel.button(approvalCopy.changeForRun)?.props.disabled).toBe(true);

    // Switch to Run B while Run A is still in-flight: Run B must not be busy or blocked.
    await panel.render(makeProps(runB, 'dB'));
    expect(panel.button(applyLabel)?.props.disabled).toBe(false);
    expect(panel.button(approvalCopy.changeForRun)?.props.disabled).toBe(false);

    // Run B can apply immediately while Run A is still pending.
    await panel.click(applyLabel);
    expect(resolveRun).toHaveBeenCalledWith(runB, expect.objectContaining({ decision_id: 'dB', source: 'policy_apply' }));

    // Resolve Run A cleanly.
    await act(async () => {
      pendingA.resolve({ run_id: runA, decision: 'approve', daemon_pid: null });
      await applyPromiseA;
    });
  });

  test('in-flight savePolicy on Run A resolving or rejecting after switching to Run B does not wipe Run B draft or steal focus', async () => {
    const runA = 'run-save-A';
    const runB = 'run-save-B';
    const pendingSaveA = deferred<UpdateRunApprovalPolicyResult>();
    const pendingFailA = deferred<UpdateRunApprovalPolicyResult>();
    const updateRunApprovalPolicy = vi.fn<BatonApiClient['updateRunApprovalPolicy']>()
      .mockReturnValueOnce(pendingSaveA.promise).mockReturnValueOnce(pendingFailA.promise);
    const onPolicyUpdated = vi.fn();
    const makeElement = (runId: string) => {
      const snap: RunSnapshot = {
        ...base,
        run: { id: runId, status: 'RUNNING' },
        approval_policy: POLICY,
        open_decisions: [],
      };
      return createElement(RunOverviewPanel, overview(snap, { client: { updateRunApprovalPolicy }, onPolicyUpdated }));
    };

    const mounted = await mount(makeElement(runA));
    const findButton = (label: string) => mounted.container.find('button', (el) => el.textContent === label);
    const findEditor = () => mounted.container.find('div', (el) => el.className.includes('context-drawer__policy-editor'));
    const openEditor = () => act(async () => { (propsOf(findButton(approvalCopy.changeForRun)!).onClick as () => void)(); });
    async function startSave() {
      await openEditor();
      let saving: Promise<void> | undefined;
      await act(async () => {
        saving = (propsOf(findButton(approvalCopy.save)!).onClick as () => Promise<void>)();
        await Promise.resolve();
      });
      return { saving };
    }

    // Open editor and start saving on Run A.
    const { saving: savePromiseA } = await startSave();
    expect(propsOf(findButton(approvalCopy.changeForRun)!).disabled).toBe(true);

    // Switch to Run B while Run A's save is in flight: Run B is not disabled.
    await mounted.render(makeElement(runB));
    const changeBtnB = findButton(approvalCopy.changeForRun);
    assert(changeBtnB);
    expect(propsOf(changeBtnB).disabled).toBe(false);

    // Open Run B's policy editor and place focus elsewhere (not on "Change for run").
    await openEditor();
    assert(findEditor());
    mounted.doc.activeElement = mounted.doc.body;

    // Resolve Run A's save: Run B's editor stays open, version stays v1, focus is NOT stolen.
    const updatedA: UpdateRunApprovalPolicyResult = { ...NEXT_POLICY, open_decisions: [], newly_exempt_decision_ids: [] };
    await act(async () => {
      pendingSaveA.resolve(updatedA);
      await savePromiseA;
    });
    expect(findEditor()).toBeDefined();
    expect(mounted.container.textContent).toContain(approvalCopy.version(1));
    expect(mounted.doc.activeElement).toBe(mounted.doc.body);
    expect(mounted.doc.activeElement).not.toBe(findButton(approvalCopy.changeForRun));
    expect(onPolicyUpdated).toHaveBeenCalledWith(runA, updatedA);

    // Now start a second save on Run A that will reject with 409 conflict after switching back to Run B.
    await mounted.render(makeElement(runA));
    const { saving: failPromiseA } = await startSave();

    await mounted.render(makeElement(runB));
    await openEditor();
    expect(findEditor()).toBeDefined();

    const conflict = new ApiError(409, 'Approval policy version has changed', {
      code: 'RUN_STATE_CONFLICT', policy_version: 3, approval_policy: { ...NEXT_POLICY, version: 3 }, open_decisions: [],
    });
    await act(async () => {
      pendingFailA.reject(conflict);
      await failPromiseA;
    });

    // Run B's draft is preserved with no error alert from Run A and no focus hijack.
    expect(findEditor()).toBeDefined();
    expect(mounted.container.find('p', (el) => el.className.includes('context-drawer__policy-error'))).toBeUndefined();
    expect(mounted.container.textContent).toContain(approvalCopy.version(1));
  });

  test('overview falls back to drawer events when full-history getRun rejects', async () => {
    const getRun = vi.fn<BatonApiClient['getRun']>().mockRejectedValueOnce(new Error('Network down'));
    const props = overview({ ...base, events: [deferral(2), ...windowEvents(2).slice(1)] }, { client: { getRun } });
    const panel = await probe(RunOverviewPanel, props);
    expect(getRun).toHaveBeenCalledWith(RUN);
    expect(panel.html()).toContain(approvalCopy.openDeferrals(1));
    expect(panel.html()).toContain(MESSAGES.en.guided.relay.overview.planLint.noRecord);
    await panel.render({ ...props, snapshot: { ...base, events: windowEvents(3) } });
    expect(panel.html()).toContain(approvalCopy.openDeferrals(0));
    expect(getRun).toHaveBeenCalledOnce();
  });

  test('RunDecisionPanel scopes pending, error, and draft clearing to each run/decision key', async () => {
    const pendingApproveA = deferred<boolean>();
    const pendingRejectB = deferred<boolean>();
    const onDecide = vi.fn<RunDecisionPanelProps['onDecide']>((id, action) => {
      if (id === 'run-A' && action === 'approve') return pendingApproveA.promise;
      if (id === 'run-B' && action === 'reject') return pendingRejectB.promise;
      return Promise.resolve(true);
    });
    const makeProps = (runId: string, decisionId: string): RunDecisionPanelProps => ({
      runId, decisionId, question: `Question for ${decisionId}`, milestoneId: 'M1', locale: 'en', busy: false,
      decisionKind: 'milestone_amendment', approvalPolicy: POLICY, onDecide,
    });

    const panel = await probe(RunDecisionPanel, makeProps('run-A', 'dA'));
    await act(async () => {
      (panel.field()!.props.onChange as (event: unknown) => void)({ currentTarget: { value: 'Note A' } });
    });

    // Start submitting Decision A and leave it pending.
    let decidePromiseA: Promise<void> | undefined;
    await act(async () => {
      decidePromiseA = (panel.button(copy.approveRun)!.props.onClick as () => Promise<void>)();
      await Promise.resolve();
    });
    expect(panel.button(copy.approveRun)?.props.disabled).toBe(true);

    // Switch to Decision B in place: Decision B must not be blocked by Decision A.
    await panel.render(makeProps('run-B', 'dB'));
    expect(panel.button(copy.approveRun)?.props.disabled).toBe(false);
    expect(panel.field()?.props.value).toBe('');
    await act(async () => {
      (panel.field()!.props.onChange as (event: unknown) => void)({ currentTarget: { value: 'Note B' } });
    });

    // Late resolution of Decision A must NOT wipe Decision B's draft.
    await act(async () => {
      pendingApproveA.resolve(true);
      await decidePromiseA;
    });
    expect(panel.field()?.props.value).toBe('Note B');

    // Start rejecting Decision B, then switch to Decision C before Decision B rejects.
    let decidePromiseB: Promise<void> | undefined;
    await act(async () => {
      decidePromiseB = (panel.button(copy.rejectRun)!.props.onClick as () => Promise<void>)();
      await Promise.resolve();
    });
    await panel.render(makeProps('run-C', 'dC'));
    expect(panel.button(copy.approveRun)?.props.disabled).toBe(false);

    await act(async () => {
      pendingRejectB.reject(new Error('Decision B failed'));
      await decidePromiseB;
    });
    // Decision B's error must not leak onto Decision C.
    expect(panel.html()).not.toContain('Decision B failed');

    // And a displayed error on Decision C clears when switching to Decision D.
    onDecide.mockRejectedValueOnce(new Error('Decision C failed'));
    await panel.click(copy.approveRun);
    expect(panel.html()).toContain('Decision C failed');
    await panel.render(makeProps('run-D', 'dD'));
    expect(panel.html()).not.toContain('Decision C failed');
  });
});
