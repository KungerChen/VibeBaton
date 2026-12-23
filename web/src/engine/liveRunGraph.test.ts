import { applyNodeChanges } from '@xyflow/react';
import { createElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import { CanvasWorkspace } from '../components/CanvasWorkspace';
import { flagship_4tier } from '../data/presets/flagship_4tier';
import type { LiveRunSnapshot, RunTelemetry, StageTelemetry } from '../types/graph';
import { flowToGraph, graphToFlow } from './flowAdapter';
import { formatDurationSec } from './liveClock';
import {
  buildLiveRunGraph,
  deriveLiveRoleStates,
  LIVE_GRAPH_ID,
  mapRunStatusToCanvasRunState,
  mapRunStatusToExecutionState,
  projectLiveRunCanvas,
} from './liveRunGraph';
import {
  EXPECTED_V1_EXECUTORS,
  EXPECTED_V1_PHASES,
  EXPECTED_V1_PHASES_AT_42,
  LEGACY_REPAIR_EVENTS,
  V1_REPAIR_EVENTS,
  type RepairFixtureEvent,
} from './repairEvents.fixture';

vi.mock('@xyflow/react', async (importOriginal) => ({
  ...await importOriginal<typeof import('@xyflow/react')>(),
  // The outer provider fills its store after mount. Let React Flow seed its own store during SSR.
  ReactFlowProvider: ({ children }: { children: ReactNode }) => children,
}));

describe('formatDurationSec', () => {
  test('formats zero, seconds, minutes, and hours in en and zh', () => {
    expect(formatDurationSec(0, 'en')).toBe('0s');
    expect(formatDurationSec(0, 'zh')).toBe('0秒');
    expect(formatDurationSec(42.5, 'en')).toBe('42.5s');
    expect(formatDurationSec(42.5, 'zh')).toBe('42.5秒');
    expect(formatDurationSec(754, 'en')).toBe('12m 34s');
    expect(formatDurationSec(754, 'zh')).toBe('12分34秒');
    expect(formatDurationSec(19440, 'en')).toBe('5h 24m');
    expect(formatDurationSec(19440, 'zh')).toBe('5时24分');
  });
});

describe('mapRunStatusToExecutionState', () => {
  test('maps backend statuses onto canvas execution states', () => {
    expect(mapRunStatusToExecutionState('PASSED')).toBe('passed');
    expect(mapRunStatusToExecutionState('READY_FOR_FINAL_GATE')).toBe('active');
    expect(mapRunStatusToExecutionState('GATE_CHECKING')).toBe('active');
    expect(mapRunStatusToExecutionState('WAITING_HUMAN')).toBe('active');
    expect(mapRunStatusToExecutionState('PAUSED')).toBe('retrying');
    expect(mapRunStatusToExecutionState('ESCALATED')).toBe('escalated');
    expect(mapRunStatusToExecutionState('FAILED')).toBe('failed');
    expect(mapRunStatusToExecutionState('PENDING')).toBe('idle');
  });
});

describe('canvas run state', () => {
  test.each([
    ['running', ['PLANNING', 'RUNNING', 'IN_PROGRESS', 'REVIEWING', 'GATE_CHECKING', ' running ']],
    ['paused', ['PAUSED', 'WAITING_HUMAN']],
    ['failed', ['FAILED', 'REJECTED', 'CANCELLED']],
    ['complete', ['READY_FOR_FINAL_GATE', 'COMPLETED', 'PASSED', 'APPROVED']],
    ['complete', ['PENDING', 'SUPERSEDED', 'SOMETHING_NEW', '', null, undefined, 7]],
  ])('%s comes from %j', (state, statuses) => {
    for (const status of statuses) expect(mapRunStatusToCanvasRunState(status), String(status)).toBe(state);
  });

  const failedTask = (status: string, events: LiveRunSnapshot['events'] = []) => buildLiveRunGraph({
    run: { id: 'r1', status },
    milestones: [{ id: 'M1', status: 'RUNNING' }],
    tasks: [{ id: 'T1', milestone_id: 'M1', status: 'PASSED' }, { id: 'T2', milestone_id: 'M1', status: 'FAILED' }],
    events, quotas: [],
  }, 'en');
  const intoT2 = 'live-edge-live-planner-to-live-task-T2';

  test('a failed run names the edges into its failed nodes; any other run names none', () => {
    const view = failedTask('FAILED');
    expect(view.runState).toBe('failed');
    expect(view.failedEdgeIds).toEqual(new Set([intoT2]));
    for (const status of ['RUNNING', 'PAUSED', 'COMPLETED', '']) expect(failedTask(status).failedEdgeIds.size).toBe(0);
  });

  test('a failed task shown as escalated still has a failed edge', () => {
    const view = failedTask('FAILED', [
      { id: 1, kind: 'run_created', payload_json: JSON.stringify({ repair_contract: 1 }) },
      { id: 2, kind: 'task_failed', task_id: 'T2' },
    ]);
    expect(view.nodeStates['live-task-T2']).toBe('escalated');
    expect(view.failedEdgeIds.has(intoT2)).toBe(true);
  });
});

describe('buildLiveRunGraph', () => {
  const sampleSnapshot: LiveRunSnapshot = {
    run: { id: 'run-stage3', status: 'READY_FOR_FINAL_GATE', mode: 'overnight' },
    milestones: [
      { id: 'M1', title: 'Core Contracts', status: 'PASSED' },
      { id: 'M2', title: 'UI Wiring', status: 'PASSED' },
    ],
    tasks: [
      { id: 'T1', milestone_id: 'M1', title: 'Define schema', status: 'PASSED', current_role: 'critical_executor' },
      { id: 'T2', milestone_id: 'M1', title: 'Build client', status: 'PASSED', assignee_role: 'bulk_worker' },
      { id: 'T3', milestone_id: 'M2', title: 'Render canvas', status: 'PASSED', current_role: 'bulk_worker' },
    ],
    events: [
      { id: 1, kind: 'plan_registered', task_id: null, message: 'Plan registered' },
      { id: 2, kind: 'role_invoked', task_id: 'T2', message: 'Invoking bulk_worker (dsh_opencode/deepseek-chat)' },
    ],
    quotas: [],
    telemetry: null,
  };

  const planningStage: StageTelemetry = {
    id: 'PLANNING',
    kind: 'planning',
    title: 'DAG Planning',
    status: 'PLANNING',
    wall_sec: 20,
    task_sum_sec: 0,
    passed_tasks: 0,
    total_tasks: 0,
    started_at: 100,
    is_active: true,
  };

  test('builds planning -> milestones/tasks -> L0 final gate DAG with states and glowing edges', () => {
    const view = buildLiveRunGraph(sampleSnapshot, 'en');
    expect(view.graph.id).toBe(LIVE_GRAPH_ID);
    expect(view.graph.nodes.map((n) => n.id)).toEqual([
      'live-planner',
      'live-task-T1',
      'live-task-T2',
      'live-ms-M1',
      'live-task-T3',
      'live-ms-M2',
      'live-final-gate',
    ]);
    expect(view.nodeStates['live-planner']).toBe('passed');
    expect(view.nodeStates['live-ms-M2']).toBe('passed');
    expect(view.nodeStates['live-final-gate']).toBe('active');
    expect(view.graph.nodes.find((n) => n.id === 'live-task-T2')?.config).toEqual({
      provider: 'dsh_opencode',
      model: 'deepseek-chat',
    });
    expect(view.traversedEdgeIds.has('live-edge-live-planner-to-live-task-T1')).toBe(true);
    expect(view.activeEdgeIds.has('live-edge-live-ms-M2-to-live-final-gate')).toBe(true);
    expect(view.graph.nodes.every(({ config }) => config?.duration_sec === undefined)).toBe(true);
    expect(buildLiveRunGraph({ ...sampleSnapshot, telemetry: undefined }, 'en', 150)).toStrictEqual(view);
  });

  test('localizes planner and gate titles in Chinese', () => {
    const view = buildLiveRunGraph(sampleSnapshot, 'zh');
    expect(view.graph.nodes.find((n) => n.id === 'live-planner')?.label).toBe('01_PLAN · 战术规划');
    expect(view.graph.nodes.find((n) => n.id === 'live-final-gate')?.label).toBe('L0 验收并合并');
  });

  test('leaves the non-panel graph deep-equal to the previous output', () => {
    const view = buildLiveRunGraph({
      run: { id: 'run-overnight', status: 'COMPLETED' },
      milestones: [],
      tasks: [],
      events: [],
      quotas: [],
    }, 'en');

    expect(view).toStrictEqual({
      graph: {
        schema_version: '1.0',
        id: LIVE_GRAPH_ID,
        name: 'Live Run · run-overnight',
        difficulty: 'live',
        description: 'Live execution workflow for run-overnight (COMPLETED).',
        nodes: [
          {
            id: 'live-planner',
            type: 'planner_node',
            label: '01_PLAN · Tactical Plan',
            role: 'tactical_planner',
            position: { x: 0, y: 120 },
            config: undefined,
          },
          {
            id: 'live-final-gate',
            type: 'human_gate_node',
            label: 'L0 Final Gate',
            role: 'brainstorm_and_final_gate',
            position: { x: 340, y: 120 },
            config: { provider: 'host_native', model: 'L0' },
          },
        ],
        edges: [{
          id: 'live-edge-live-planner-to-live-final-gate',
          source: 'live-planner',
          target: 'live-final-gate',
          sourceHandle: 'dag',
          targetHandle: 'in',
        }],
      },
      nodeStates: { 'live-planner': 'passed', 'live-final-gate': 'passed' },
      activeEdgeIds: new Set(),
      traversedEdgeIds: new Set(['live-edge-live-planner-to-live-final-gate']),
      runState: 'complete',
      failedEdgeIds: new Set(),
    });
  });

  const panelStage: StageTelemetry = {
    id: '00_PANEL',
    kind: 'panel',
    title: 'Panel & Synthesis',
    status: 'RUNNING',
    wall_sec: 20,
    task_sum_sec: 0,
    passed_tasks: 0,
    total_tasks: 0,
    started_at: 100,
    is_active: true,
  };

  const panelSnapshot: LiveRunSnapshot = {
    run: { id: 'run-panel', status: 'RUNNING' },
    milestones: [],
    tasks: [],
    events: [
      {
        id: 1,
        kind: 'panel_started',
        message: 'Panel started with 2 specialists',
        payload_json: JSON.stringify({ member_count: 2 }),
      },
      {
        id: 2,
        kind: 'panel_member_completed',
        message: 'Panel specialist ux completed',
        payload_json: JSON.stringify({
          member_id: 'ux',
          perspective: 'UX & Copy',
          provider: 'claude_sub',
          model: 'opus@high',
          ok: true,
        }),
      },
      {
        id: 3,
        kind: 'panel_member_completed',
        message: 'Panel specialist safety failed',
        payload_json: JSON.stringify({
          member_id: 'safety',
          perspective: 'Source & Safety',
          provider: 'codex_sub',
          model: 'gpt-6.2-sol@max',
          ok: false,
          error: 'timeout',
        }),
      },
    ],
    quotas: [],
    telemetry: { elapsed_sec: 20, server_now: 120, stages: [panelStage], models: [] },
  };

  test('synthesizes specialist and synthesizer nodes before 01_PLAN from panel events', () => {
    const view = buildLiveRunGraph(panelSnapshot, 'en');

    expect(view.graph.nodes.map((n) => n.id)).toEqual([
      'live-panel-specialist-ux',
      'live-panel-specialist-safety',
      'live-panel-synthesizer',
      'live-planner',
      'live-final-gate',
    ]);
    expect(view.graph.nodes.find((n) => n.id === 'live-panel-specialist-ux')?.label).toBe('Specialist · UX & Copy');
    expect(view.graph.nodes.find((n) => n.id === 'live-panel-specialist-safety')?.label).toBe('Specialist · Source & Safety');
    expect(view.graph.nodes.find((n) => n.id === 'live-panel-synthesizer')?.label).toBe('Synthesizer');

    expect(view.nodeStates['live-panel-specialist-ux']).toBe('passed');
    expect(view.nodeStates['live-panel-specialist-safety']).toBe('failed');
    expect(view.nodeStates['live-panel-synthesizer']).toBe('active');

    expect(view.graph.nodes.find((n) => n.id === 'live-panel-specialist-ux')?.config).toEqual({
      provider: 'claude_sub',
      model: 'opus@high',
    });
    expect(view.graph.nodes.find((n) => n.id === 'live-panel-synthesizer')?.config).toEqual({
      duration_sec: 20,
      started_at: 100,
      is_timing_active: true,
    });

    expect(view.graph.edges.map(({ source, target }) => [source, target])).toEqual([
      ['live-panel-specialist-ux', 'live-panel-synthesizer'],
      ['live-panel-specialist-safety', 'live-panel-synthesizer'],
      ['live-panel-synthesizer', 'live-planner'],
      ['live-planner', 'live-final-gate'],
    ]);
    expect(view.graph.edges.find((e) => e.target === 'live-planner')).toMatchObject({
      source: 'live-panel-synthesizer',
      sourceHandle: 'out',
      targetHandle: 'in',
    });
    expect(view.traversedEdgeIds.has('live-edge-live-panel-specialist-ux-to-live-panel-synthesizer')).toBe(true);
  });

  test('localizes the panel graph nodes in Chinese', () => {
    const view = buildLiveRunGraph(panelSnapshot, 'zh');
    expect(view.graph.nodes.find((n) => n.id === 'live-panel-specialist-ux')?.label).toBe('会诊专家 · UX & Copy');
    expect(view.graph.nodes.find((n) => n.id === 'live-panel-synthesizer')?.label).toBe('综合裁决');
  });

  test('synthesizes the panel group from the 00_PANEL telemetry stage alone', () => {
    const view = buildLiveRunGraph({
      run: { id: 'run-panel', status: 'RUNNING' },
      milestones: [],
      tasks: [],
      events: [],
      quotas: [],
      telemetry: { elapsed_sec: 20, stages: [panelStage], models: [] },
    }, 'en');

    expect(view.graph.nodes.map((n) => n.id)).toEqual([
      'live-panel-synthesizer',
      'live-planner',
      'live-final-gate',
    ]);
    expect(view.graph.edges.map((e) => e.id)).toEqual([
      'live-edge-live-panel-synthesizer-to-live-planner',
      'live-edge-live-planner-to-live-final-gate',
    ]);
    expect(view.nodeStates['live-panel-synthesizer']).toBe('active');
  });

  test('advances an active planner from the snapshot clock', () => {
    const snapshot: LiveRunSnapshot = {
      run: { id: 'run-planning', status: 'PLANNING' },
      milestones: [],
      tasks: [],
      events: [],
      quotas: [],
      telemetry: { elapsed_sec: 20, server_now: 120, stages: [planningStage], models: [] },
    };

    const timing = { duration_sec: 20, started_at: 100, is_timing_active: true };
    expect(buildLiveRunGraph(snapshot, 'en').graph.nodes[0].config).toEqual(timing);
    expect(buildLiveRunGraph(snapshot, 'en', 119).graph.nodes[0].config).toEqual(timing);
    expect(buildLiveRunGraph(snapshot, 'en', 123).graph.nodes[0].config).toEqual({
      ...timing,
      duration_sec: 23,
    });
  });

  test('keeps the canvas layout when a running snapshot only advances its clock', () => {
    const telemetry: RunTelemetry = {
      elapsed_sec: 20,
      server_now: 120,
      models: [],
      stages: [{
        id: 'M1', kind: 'milestone', title: 'Core Contracts', status: 'RUNNING',
        wall_sec: 20, task_sum_sec: 8, passed_tasks: 1, total_tasks: 2,
        started_at: 100, is_active: true,
      }],
      task_timings: { T2: { duration_sec: 8, started_at: 112, is_active: true } },
    };
    const snapshot: LiveRunSnapshot = {
      ...sampleSnapshot,
      run: { id: 'run-active', status: 'RUNNING' },
      milestones: sampleSnapshot.milestones.map((ms) => ms.id === 'M1' ? { ...ms, status: 'RUNNING' } : ms),
      tasks: sampleSnapshot.tasks.map((task) => task.id === 'T2' ? { ...task, status: 'RUNNING' } : task),
      telemetry,
    };
    const first = projectLiveRunCanvas(buildLiveRunGraph(snapshot, 'en').graph);
    const refreshed = buildLiveRunGraph({
      ...snapshot,
      telemetry: {
        ...telemetry,
        elapsed_sec: 25,
        server_now: 125,
        stages: [{ ...telemetry.stages[0], wall_sec: 25 }],
        task_timings: { T2: { duration_sec: 13, started_at: 112, is_active: true } },
      },
    }, 'en');
    const next = projectLiveRunCanvas(refreshed.graph);

    const taskId = 'live-task-T2';
    const position = { x: 640, y: 380 };
    const flow = graphToFlow(first.graph);
    const dragged = applyNodeChanges([
      { id: taskId, type: 'position', position },
      { id: taskId, type: 'select', selected: true },
    ], flow.nodes);
    const nodes = next.signature === first.signature ? dragged : graphToFlow(next.graph).nodes;
    expect(nodes.find(({ id }) => id === taskId)).toMatchObject({ position, selected: true });
    expect(first.nodeTimings.get(taskId)?.duration_sec).toBe(8);
    expect(next.nodeTimings.get(taskId)).toEqual({ duration_sec: 13, started_at: 112, is_timing_active: true });
    expect(next.nodeTimings.has('live-ms-M1')).toBe(false);

    const noop = () => {};
    const canvas = renderToStaticMarkup(createElement(CanvasWorkspace, {
      ...flow,
      nodes,
      liveTiming: { nodeTimings: next.nodeTimings, server_now: 125, now_epoch_sec: 128 },
      onNodesChange: noop,
      onEdgesChange: noop,
      onConnect: noop,
      onSelectionChange: noop,
      activeEdgeIds: refreshed.activeEdgeIds,
      traversedEdgeIds: refreshed.traversedEdgeIds,
    }));
    expect(canvas).toContain('translate(640px,380px)');
    expect(canvas).toContain('baton-node--selected');
    expect(canvas).toContain('<span class="sr-only">Live timer running</span><span aria-hidden="true">●</span>16s');

    const shared = flowToGraph(first.graph, nodes, flow.edges);
    const sharedTask = shared.nodes.find(({ id }) => id === taskId);
    expect(sharedTask?.position).toEqual(position);
    expect(sharedTask?.config).toEqual({ provider: 'dsh_opencode', model: 'deepseek-chat' });
    expect(shared.nodes.find(({ id }) => id === 'live-ms-M1')?.config).toBeUndefined();
  });

  test('a milestone review shows as not started until every task has passed', () => {
    const review = (...statuses: string[]) => {
      const view = buildLiveRunGraph({
        run: { id: 'run-review', status: 'RUNNING' },
        milestones: [{ id: 'M1', status: 'RUNNING' }],
        tasks: statuses.map((status, index) => ({ id: `T${index + 1}`, milestone_id: 'M1', status })),
        events: [], quotas: [],
        telemetry: {
          elapsed_sec: 20, server_now: 120, models: [], task_timings: {},
          stages: [{
            id: 'M1', kind: 'milestone', title: 'M1', status: 'RUNNING', wall_sec: 20, task_sum_sec: 8,
            passed_tasks: 1, total_tasks: 2, started_at: 100, is_active: true,
          }],
        },
      }, 'en', 125);
      const passedEdge = 'live-edge-live-task-T1-to-live-ms-M1';
      return {
        state: view.nodeStates['live-ms-M1'],
        seconds: view.graph.nodes.find(({ id }) => id === 'live-ms-M1')?.config?.duration_sec,
        walked: view.traversedEdgeIds.has(passedEdge),
        flowing: view.activeEdgeIds.has(passedEdge),
      };
    };
    for (const status of ['RUNNING', 'GATE_CHECKING', 'WAITING_HUMAN', 'PENDING']) {
      expect(review('PASSED', status), status).toEqual({ state: 'idle', seconds: undefined, walked: true, flowing: false });
    }
    expect(review('PASSED', 'PASSED')).toEqual({ state: 'active', seconds: 25, walked: true, flowing: true });
  });

  test.each([
    // run, milestone, tasks -> review card, final gate card
    ['a failed task keeps its review and the final gate not started', 'FAILED', 'FAILED', ['PASSED', 'FAILED'], 'idle', 'idle'],
    ['a rejected review fails on its own card only', 'FAILED', 'FAILED', ['PASSED', 'PASSED'], 'failed', 'idle'],
    ['a milestone that stopped without a failed task still shows where', 'FAILED', 'FAILED', ['PASSED', 'PENDING'], 'failed', 'idle'],
    ['a run that stopped with nothing else failed shows it on the final gate', 'FAILED', 'RUNNING', ['PASSED', 'RUNNING'], 'idle', 'failed'],
    ['a decision during the build', 'WAITING_HUMAN', 'RUNNING', ['PASSED', 'WAITING_HUMAN'], 'idle', 'idle'],
    ['a pause during the build', 'PAUSED', 'RUNNING', ['PASSED', 'RUNNING'], 'idle', 'idle'],
    ['a decision after the last review', 'WAITING_HUMAN', 'PASSED', ['PASSED', 'PASSED'], 'passed', 'active'],
    ['a rejected final gate', 'REJECTED', 'PASSED', ['PASSED', 'PASSED'], 'passed', 'failed'],
  ])('%s', (_name, run, milestone, tasks, review, gate) => {
    const { nodeStates } = buildLiveRunGraph({
      run: { id: 'run-turns', status: run },
      milestones: [{ id: 'M1', status: milestone }],
      tasks: tasks.map((status, index) => ({ id: `T${index + 1}`, milestone_id: 'M1', status })),
      events: [], quotas: [],
    }, 'en');
    expect([nodeStates['live-ms-M1'], nodeStates['live-final-gate']]).toEqual([review, gate]);
  });

  test.each(['GATE_CHECKING', 'COOLDOWN'])('keeps the %s task timing pill at its recorded duration', (status) => {
    const snapshot: LiveRunSnapshot = {
      ...sampleSnapshot,
      run: { id: 'run-active', status: 'RUNNING' },
      tasks: [{ id: 'T2', milestone_id: 'M1', title: 'Build client', status }],
      telemetry: {
        elapsed_sec: 25,
        server_now: 125,
        stages: [],
        models: [],
        task_timings: { T2: { duration_sec: 13, started_at: null, is_active: true } },
      },
    };
    const view = buildLiveRunGraph(snapshot, 'en');
    const { graph, nodeTimings } = projectLiveRunCanvas(view.graph);
    const noop = () => {};
    const canvas = renderToStaticMarkup(createElement(CanvasWorkspace, {
      ...graphToFlow(graph),
      liveTiming: { nodeTimings, server_now: 125, now_epoch_sec: 128 },
      onNodesChange: noop,
      onEdgesChange: noop,
      onConnect: noop,
      onSelectionChange: noop,
      activeEdgeIds: view.activeEdgeIds,
      traversedEdgeIds: view.traversedEdgeIds,
    }));

    expect(canvas).toContain('class="baton-node-timing gap-1" data-active="true"');
    expect(canvas).toContain('<span aria-hidden="true">●</span>13s</span>');
  });

  test('reuses the layout as timing starts, stops, or disappears', () => {
    const snapshot: LiveRunSnapshot = {
      run: { id: 'run-planning', status: 'PLANNING' },
      milestones: [], tasks: [], events: [], quotas: [],
    };
    const initial = projectLiveRunCanvas(buildLiveRunGraph(snapshot, 'en').graph);
    const active = projectLiveRunCanvas(buildLiveRunGraph({
      ...snapshot,
      telemetry: { elapsed_sec: 20, server_now: 120, stages: [planningStage], models: [] },
    }, 'en').graph);
    const stopped = projectLiveRunCanvas(buildLiveRunGraph({
      ...snapshot,
      run: { ...snapshot.run, status: 'FAILED' },
      telemetry: {
        elapsed_sec: 22, server_now: 122, models: [],
        stages: [{ ...planningStage, wall_sec: 22, is_active: false, started_at: null }],
      },
    }, 'en').graph);

    expect(active.signature).toBe(initial.signature);
    expect(stopped.signature).toBe(initial.signature);
    expect(initial.nodeTimings.has('live-planner')).toBe(false);
    expect(stopped.nodeTimings.get('live-planner')).toEqual({
      duration_sec: 22, started_at: null, is_timing_active: false,
    });
  });

  test('changes the layout signature when the task topology or model assignment changes', () => {
    const initial = projectLiveRunCanvas(buildLiveRunGraph(sampleSnapshot, 'en').graph);
    const addedTask = projectLiveRunCanvas(buildLiveRunGraph({
      ...sampleSnapshot,
      tasks: [...sampleSnapshot.tasks, { id: 'T4', milestone_id: 'M2', status: 'PENDING' }],
    }, 'en').graph);
    const reassigned = projectLiveRunCanvas(buildLiveRunGraph({
      ...sampleSnapshot,
      tasks: sampleSnapshot.tasks.map((task) =>
        task.id === 'T2' ? { ...task, assigned_model: 'codex_sub/codex-sol' } : task),
    }, 'en').graph);

    expect(addedTask.signature).not.toBe(initial.signature);
    expect(reassigned.signature).not.toBe(initial.signature);
  });

  test('matches active and completed timing rows by task and milestone ID', () => {
    const snapshot: LiveRunSnapshot = {
      ...sampleSnapshot,
      run: { id: 'run-active', status: 'RUNNING' },
      milestones: sampleSnapshot.milestones.map((ms) => (
        ms.id === 'M1' ? { ...ms, status: 'RUNNING' } : ms
      )),
      tasks: sampleSnapshot.tasks.map((task) => (
        task.id === 'T2' ? { ...task, status: 'RUNNING' } : task
      )),
      telemetry: {
        elapsed_sec: 60,
        server_now: 160,
        models: [],
        stages: [
          { ...planningStage, status: 'PASSED', started_at: null, is_active: false },
          {
            id: 'M2', kind: 'milestone', title: 'UI Wiring', status: 'PASSED',
            wall_sec: 15, task_sum_sec: 6, passed_tasks: 1, total_tasks: 1,
            started_at: null, is_active: false,
          },
          {
            id: 'M1', kind: 'milestone', title: 'Core Contracts', status: 'RUNNING',
            wall_sec: 40, task_sum_sec: 20, passed_tasks: 1, total_tasks: 2,
            started_at: 120, is_active: true,
          },
        ],
        task_timings: {
          T1: { duration_sec: 20, started_at: null, is_active: false },
          T2: { duration_sec: 12, started_at: 148, is_active: true },
        },
      },
    };

    const { graph } = buildLiveRunGraph(snapshot, 'en', 165);
    const configs = Object.fromEntries(graph.nodes.map(({ id, config }) => [id, config]));
    expect(configs['live-planner']).toEqual({ duration_sec: 20, started_at: null, is_timing_active: false });
    expect(configs['live-task-T1']).toEqual({ duration_sec: 20, started_at: null, is_timing_active: false });
    expect(configs['live-task-T2']).toEqual({
      provider: 'dsh_opencode',
      model: 'deepseek-chat',
      duration_sec: 17,
      started_at: 148,
      is_timing_active: true,
    });
    expect(configs['live-task-T3']?.duration_sec).toBeUndefined();
    expect(configs['live-ms-M1']).toBeUndefined();
    expect(configs['live-ms-M2']).toEqual({ duration_sec: 15, started_at: null, is_timing_active: false });
    expect(configs['live-final-gate']?.duration_sec).toBeUndefined();
  });
});

describe('deriveLiveRoleStates', () => {
  test('mirrors active live roles onto static preset nodes and stays idle for completed runs', () => {
    const running: LiveRunSnapshot = {
      run: { id: 'run-active', status: 'RUNNING' },
      milestones: [{ id: 'M1', title: 'M1', status: 'IN_PROGRESS' }],
      tasks: [{ id: 'T1', milestone_id: 'M1', title: 'T1', status: 'RUNNING', current_role: 'bulk_worker' }],
      events: [],
      quotas: [],
    };
    const activeStates = deriveLiveRoleStates(flagship_4tier, running);
    const l1 = flagship_4tier.nodes.find((n) => n.role === 'tactical_planner');
    const l3 = flagship_4tier.nodes.find((n) => n.role === 'bulk_worker');
    expect(l1 && activeStates[l1.id]).toBe('passed');
    expect(l3 && activeStates[l3.id]).toBe('active');

    const completed: LiveRunSnapshot = {
      ...running,
      run: { id: 'run-done', status: 'COMPLETED' },
    };
    const idleStates = deriveLiveRoleStates(flagship_4tier, completed);
    expect(Object.values(idleStates).every((s) => s === 'idle')).toBe(true);
  });
});

describe('live canvas row spacing', () => {
  // A worker card renders about 175px tall and a reviewer card about 280px, so rows 150px apart overlapped.
  test('stacked task cards in one milestone leave a gap taller than a card', () => {
    const snapshot: LiveRunSnapshot = {
      run: { id: 'run-rows', status: 'RUNNING', mode: 'overnight' },
      milestones: [{ id: 'M1', title: 'Rows', status: 'RUNNING' }],
      tasks: [1, 2, 3].map((n) => ({ id: `M1-T${n}`, milestone_id: 'M1', title: `Task ${n}`, status: 'PENDING' })),
      events: [],
      quotas: [],
      telemetry: null,
    };
    const { nodes } = buildLiveRunGraph(snapshot, 'en', 0).graph;
    const y = (id: string) => nodes.find((n) => n.id === id)?.position?.y ?? Number.NaN;
    expect(y('live-task-M1-T2') - y('live-task-M1-T1')).toBeGreaterThanOrEqual(200);
    expect(y('live-task-M1-T3') - y('live-task-M1-T2')).toBeGreaterThanOrEqual(200);
    expect(y('live-ms-M1')).toBe(y('live-task-M1-T2'));
  });
});

describe('live canvas dependency columns', () => {
  const spec = (deps: string[]) => JSON.stringify({ depends_on: deps });
  const snapshot: LiveRunSnapshot = {
    run: { id: 'run-deps', status: 'RUNNING', mode: 'overnight' },
    milestones: [
      { id: 'M1', title: 'Chain', status: 'RUNNING' },
      { id: 'M2', title: 'Flat', status: 'PENDING' },
    ],
    tasks: [
      { id: 'M1-T1', milestone_id: 'M1', title: 'Contract', status: 'PASSED', spec_json: spec([]) },
      { id: 'M1-R1', milestone_id: 'M1', title: 'Part 1', status: 'RUNNING', spec_json: spec(['M1-T1']) },
      { id: 'M1-R2', milestone_id: 'M1', title: 'Part 2', status: 'RUNNING', spec_json: spec(['M1-T1']) },
      { id: 'M1-R3', milestone_id: 'M1', title: 'Part 3', status: 'PASSED', spec_json: spec(['M1-T1']) },
      // A dependency on another milestone is already satisfied by that milestone's review.
      { id: 'M1-T2', milestone_id: 'M1', title: 'Integrate', status: 'PENDING', spec_json: spec(['M1-R1', 'M1-R2', 'M1-R3', 'M0-T9']) },
      { id: 'M2-T1', milestone_id: 'M2', title: 'Alone 1', status: 'PENDING', spec_json: spec([]) },
      { id: 'M2-T2', milestone_id: 'M2', title: 'Alone 2', status: 'PENDING' },
    ],
    events: [],
    quotas: [],
    telemetry: null,
  };
  const { nodes, edges } = buildLiveRunGraph(snapshot, 'en', 0).graph;
  const pos = (id: string) => nodes.find((n) => n.id === id)?.position ?? { x: Number.NaN, y: Number.NaN };
  const linked = (from: string, to: string) => edges.some((e) => e.source === from && e.target === to);

  test('tasks sit in one column per dependency depth inside a milestone', () => {
    const x = (id: string) => pos(`live-task-${id}`).x;
    expect(x('M1-R1')).toBe(x('M1-R2'));
    expect(x('M1-R2')).toBe(x('M1-R3'));
    expect(x('M1-R1')).toBeGreaterThan(x('M1-T1'));
    expect(x('M1-T2')).toBeGreaterThan(x('M1-R1'));
    expect(pos('live-ms-M1').x).toBeGreaterThan(x('M1-T2'));
    // Later milestones and the final gate move right of the wider milestone.
    expect(x('M2-T1')).toBeGreaterThan(pos('live-ms-M1').x);
    expect(pos('live-final-gate').x).toBeGreaterThan(pos('live-ms-M2').x);
  });

  test('edges follow depends_on and only the last tasks feed the milestone review', () => {
    expect(linked('live-task-M1-T1', 'live-task-M1-R1')).toBe(true);
    expect(linked('live-task-M1-R3', 'live-task-M1-T2')).toBe(true);
    expect(linked('live-planner', 'live-task-M1-T1')).toBe(true);
    expect(linked('live-planner', 'live-task-M1-R1')).toBe(false);
    expect(linked('live-task-M1-T1', 'live-ms-M1')).toBe(false);
    expect(linked('live-task-M1-R1', 'live-ms-M1')).toBe(false);
    expect(linked('live-task-M1-T2', 'live-ms-M1')).toBe(true);
    expect(edges.some((e) => e.source.includes('M0-T9'))).toBe(false);
  });

  test('a milestone without dependencies keeps the single-column layout', () => {
    expect(pos('live-task-M2-T1').x).toBe(pos('live-task-M2-T2').x);
    expect(pos('live-task-M2-T2').y - pos('live-task-M2-T1').y).toBeGreaterThanOrEqual(200);
    expect(pos('live-ms-M2').x - pos('live-task-M2-T1').x).toBe(340);
    expect(linked('live-ms-M1', 'live-task-M2-T1')).toBe(true);
    expect(linked('live-ms-M1', 'live-task-M2-T2')).toBe(true);
  });

  test('a dependency cycle does not hang and still draws every task', () => {
    const cyclic: LiveRunSnapshot = {
      ...snapshot,
      milestones: [{ id: 'M1', title: 'Cycle', status: 'RUNNING' }],
      tasks: [
        { id: 'M1-A', milestone_id: 'M1', title: 'A', status: 'PENDING', spec_json: spec(['M1-B']) },
        { id: 'M1-B', milestone_id: 'M1', title: 'B', status: 'PENDING', spec_json: spec(['M1-A']) },
      ],
    };
    const graph = buildLiveRunGraph(cyclic, 'en', 0).graph;
    expect(graph.nodes.filter((n) => n.id.startsWith('live-task-'))).toHaveLength(2);
  });
});

describe('live task executor and reviewer', () => {
  const snapshot = (events: Record<string, unknown>[]): LiveRunSnapshot => ({
    run: { id: 'run-x', status: 'RUNNING' },
    milestones: [{ id: 'M1', title: 'M1', status: 'RUNNING' }],
    tasks: [{ id: 'M1-T1', milestone_id: 'M1', title: 'Bulk task', status: 'PASSED', current_role: 'bulk_worker' }],
    events,
    quotas: [],
  });
  const taskConfig = (view: ReturnType<typeof buildLiveRunGraph>) =>
    view.graph.nodes.find((node) => node.id === 'live-task-M1-T1')?.config;
  const allocateAndExecute = [
    { kind: 'task_allocated', task_id: 'M1-T1', message: 'Allocated M1-T1 to dsh_opencode:deepseek-v4.1-flash@max' },
    { kind: 'role_invoked', task_id: 'M1-T1', message: 'Invoking bulk_worker (dsh_opencode/deepseek-v4.1-flash@max)' },
    { kind: 'role_completed', task_id: 'M1-T1', message: 'Completed bulk_worker (dsh_opencode/deepseek-v4.1-flash@max) in 9.0s (ok)' },
  ];

  test('keeps the executor after the micro review and lists the reviewer separately', () => {
    const view = buildLiveRunGraph(snapshot([
      ...allocateAndExecute,
      { kind: 'role_invoked', task_id: 'M1-T1', message: 'Invoking micro_orchestrator (codex_sub/gpt-6.2-astra@xhigh+fast)' },
      { kind: 'role_completed', task_id: 'M1-T1', message: 'Completed micro_orchestrator (codex_sub/gpt-6.2-astra@xhigh+fast) in 5.0s (ok)' },
      { kind: 'task_review_passed', task_id: 'M1-T1', message: 'ok' },
    ]), 'zh', undefined, { providerConcurrency: { dsh_opencode: 4, codex_sub: 1 } });
    expect(taskConfig(view)).toMatchObject({
      provider: 'dsh_opencode', model: 'deepseek-v4.1-flash@max', concurrency: 4,
      reviewer_provider: 'codex_sub', reviewer_model: 'gpt-6.2-astra@xhigh+fast', review_state: 'passed',
    });
  });

  test('reads the allocation before any role runs and follows an executor fallback', () => {
    expect(taskConfig(buildLiveRunGraph(snapshot(allocateAndExecute.slice(0, 1)), 'en'))).toMatchObject({
      provider: 'dsh_opencode', model: 'deepseek-v4.1-flash@max',
    });
    const view = buildLiveRunGraph(snapshot([
      ...allocateAndExecute,
      { kind: 'role_invoked', task_id: 'M1-T1', message: 'Invoking micro_orchestrator (codex_sub/gpt-6.2-astra@xhigh+fast)' },
      { kind: 'task_review_rejected', task_id: 'M1-T1', message: 'fix' },
      { kind: 'role_invoked', task_id: 'M1-T1', message: 'Invoking bulk_worker (codex_sub/gpt-6.2-sol@max)' },
    ]), 'en', undefined, { providerConcurrency: { dsh_opencode: 4, codex_sub: 1 } });
    const config = taskConfig(view);
    expect(config).toMatchObject({ provider: 'codex_sub', model: 'gpt-6.2-sol@max', review_state: 'rejected' });
    expect(config?.concurrency).toBeUndefined();
  });

  test('sets config.domain only when task has a legal domain and ends review-in-progress on task_scene_review_unresolved', () => {
    const withoutDomain = buildLiveRunGraph({
      run: { id: 'r1', status: 'RUNNING' },
      milestones: [{ id: 'M1', idx: 0, title: 'M1', status: 'RUNNING' }],
      tasks: [{ id: 'M1-T1', milestone_id: 'M1', title: 'Build', status: 'RUNNING', assignee_role: 'critical_executor' }],
      events: [
        { kind: 'role_invoked', task_id: 'M1-T1', message: 'Invoking micro_orchestrator (codex_sub/gpt-6.2-astra@xhigh)' },
        { kind: 'task_scene_review_unresolved', task_id: 'M1-T1', message: 'Scene review left open (rejects_exhausted); the milestone review decides' },
      ],
      quotas: [],
    }, 'en');
    const noDomainCfg = taskConfig(withoutDomain)!;
    expect('domain' in noDomainCfg).toBe(false);
    expect(noDomainCfg.review_state).toBe('rejected');

    const withDomain = buildLiveRunGraph({
      run: { id: 'r2', status: 'RUNNING' },
      milestones: [{ id: 'M1', idx: 0, title: 'M1', status: 'RUNNING' }],
      tasks: [{
        id: 'M1-T1',
        milestone_id: 'M1',
        title: 'UI',
        status: 'PENDING',
        assignee_role: 'bulk_worker',
        spec_json: JSON.stringify({ id: 'M1-T1', domain: 'frontend' }),
      }],
      events: [],
      quotas: [],
    }, 'en');
    expect(taskConfig(withDomain)?.domain).toBe('frontend');
  });
});

describe('live milestone remediation rounds', () => {
  const baseEvents = [
    { id: 1, kind: 'plan_registered', message: 'Plan registered' },
    { id: 2, kind: 'role_invoked', milestone_id: 'M1', message: 'Invoking milestone_reviewer (claude_sub/opus@max)' },
    { id: 3, kind: 'role_completed', milestone_id: 'M1', message: 'Completed milestone_reviewer (claude_sub/opus@max) in 12.0s (ok)' },
    { id: 4, kind: 'milestone_rejected', milestone_id: 'M1', message: 'Needs fix in engine routing' },
    {
      id: 5,
      kind: 'milestone_fix_round',
      milestone_id: 'M1',
      message: 'Started milestone remediation round 1',
      payload_json: JSON.stringify({ round: 1 }),
    },
    {
      id: 6,
      kind: 'role_invoked',
      milestone_id: 'M1',
      task_id: null,
      message: 'Invoking critical_executor (codex_sub/gpt-6.2-sol@high+fast)',
    },
  ];

  test('marks a running milestone in remediation as retrying with the fix executor and round number', () => {
    const snapshot: LiveRunSnapshot = {
      run: { id: 'run-fix', status: 'RUNNING' },
      milestones: [{ id: 'M1', title: 'Engine Routing and Fallback Guardrails', status: 'RUNNING' }],
      tasks: [{ id: 'M1-T1', milestone_id: 'M1', title: 'Route tasks', status: 'PASSED', current_role: 'bulk_worker' }],
      events: baseEvents,
      quotas: [],
    };

    const viewZh = buildLiveRunGraph(snapshot, 'zh');
    const msNodeZh = viewZh.graph.nodes.find((node) => node.id === 'live-ms-M1');
    expect(viewZh.nodeStates['live-ms-M1']).toBe('retrying');
    expect(msNodeZh?.role).toBe('critical_executor');
    expect(msNodeZh?.config).toMatchObject({
      provider: 'codex_sub',
      model: 'gpt-6.2-sol@high+fast',
      fix_round: 1,
    });
    expect(msNodeZh?.label).toContain('（第 1 轮修复）');

    const viewEn = buildLiveRunGraph(snapshot, 'en');
    const msNodeEn = viewEn.graph.nodes.find((node) => node.id === 'live-ms-M1');
    expect(viewEn.nodeStates['live-ms-M1']).toBe('retrying');
    expect(msNodeEn?.label).toContain('(Fix #1)');

    const noop = () => {};
    const flow = graphToFlow(viewEn.graph, viewEn.nodeStates);
    const canvas = renderToStaticMarkup(createElement(CanvasWorkspace, {
      ...flow,
      onNodesChange: noop,
      onEdgesChange: noop,
      onConnect: noop,
      onSelectionChange: noop,
      activeEdgeIds: viewEn.activeEdgeIds,
      traversedEdgeIds: viewEn.traversedEdgeIds,
    }));
    expect(canvas).toContain('baton-node--retrying');
    expect(canvas).toContain('RETRY');
    expect(canvas).toContain('L2 Critical Executor');
    expect(canvas).toContain('OpenAI Codex / gpt-6.2-sol@high+fast');
    expect(canvas).toContain('(Fix #1)');

    const roleStates = deriveLiveRoleStates(flagship_4tier, snapshot);
    const l1Reviewer = flagship_4tier.nodes.find((node) => node.role === 'milestone_reviewer')!;
    const l2Critical = flagship_4tier.nodes.find((node) => node.role === 'critical_executor')!;
    expect(roleStates[l2Critical.id]).toBe('retrying');
    expect(roleStates[l1Reviewer.id]).not.toBe('active');
  });

  test('returns the milestone node to active milestone_reviewer when re-review starts or voided', () => {
    const rereviewing: LiveRunSnapshot = {
      run: { id: 'run-fix', status: 'RUNNING' },
      milestones: [{ id: 'M1', title: 'Engine Routing', status: 'RUNNING' }],
      tasks: [{ id: 'M1-T1', milestone_id: 'M1', title: 'Route tasks', status: 'PASSED', current_role: 'bulk_worker' }],
      events: [
        ...baseEvents,
        { id: 7, kind: 'role_completed', milestone_id: 'M1', message: 'Completed critical_executor (codex_sub/gpt-6.2-sol@high+fast) in 45.0s (ok)' },
        { id: 8, kind: 'milestone_fix_applied', milestone_id: 'M1', message: 'Applied remediation round 1 onto milestone/fix-m1', payload_json: JSON.stringify({ round: 1 }) },
        { id: 9, kind: 'role_invoked', milestone_id: 'M1', message: 'Invoking milestone_reviewer (claude_sub/opus@max)' },
      ],
      quotas: [],
    };

    const view = buildLiveRunGraph(rereviewing, 'zh');
    const msNode = view.graph.nodes.find((node) => node.id === 'live-ms-M1');
    expect(view.nodeStates['live-ms-M1']).toBe('active');
    expect(msNode?.role).toBe('milestone_reviewer');
    expect(msNode?.config).toEqual({ provider: 'claude_sub', model: 'opus@max' });
    expect(msNode?.label).toBe('M1 · Engine Routing');

    const roleStates = deriveLiveRoleStates(flagship_4tier, rereviewing);
    const l1Reviewer = flagship_4tier.nodes.find((node) => node.role === 'milestone_reviewer')!;
    const l2Critical = flagship_4tier.nodes.find((node) => node.role === 'critical_executor')!;
    expect(roleStates[l1Reviewer.id]).toBe('active');
    expect(roleStates[l2Critical.id]).toBe('passed');

    const voided: LiveRunSnapshot = {
      ...rereviewing,
      events: [
        ...baseEvents,
        {
          id: 7,
          kind: 'milestone_fix_round_voided',
          milestone_id: 'M1',
          message: 'Voided milestone fix round 1 after authentication expired',
          payload_json: JSON.stringify({ round: 1 }),
        },
      ],
    };
    const voidedView = buildLiveRunGraph(voided, 'zh');
    expect(voidedView.nodeStates['live-ms-M1']).toBe('active');
    expect(voidedView.graph.nodes.find((node) => node.id === 'live-ms-M1')?.role).toBe('milestone_reviewer');
  });
});

describe('live canvas repair purposes', () => {
  const fixtureEvent = (
    id: number, kind: string, task_id: string | null, message: string, payload: Record<string, unknown>,
  ): RepairFixtureEvent => ({
    id, run_id: 'repair-v1', task_id, milestone_id: 'M1', kind, actor: 'engine', message,
    payload_json: JSON.stringify(payload), created_at: 1_766_000_000 + id,
  });
  const snapshotFrom = (
    events: readonly RepairFixtureEvent[],
    overrides: Partial<LiveRunSnapshot> = {},
  ): LiveRunSnapshot => ({
    run: { id: 'repair-v1', status: 'RUNNING' },
    milestones: [{ id: 'M1', title: 'Repair', status: 'RUNNING' }],
    tasks: [
      { id: 'T1', milestone_id: 'M1', title: 'Task 1', status: 'PASSED', current_role: 'bulk_worker' },
      { id: 'T2', milestone_id: 'M1', title: 'Task 2', status: 'FAILED', current_role: 'bulk_worker' },
    ],
    events: events.map((event) => ({ ...event })),
    quotas: [],
    ...overrides,
  });
  const taskConfig = (view: ReturnType<typeof buildLiveRunGraph>, id: string) =>
    view.graph.nodes.find((node) => node.id === `live-task-${id}`)?.config;
  const node = (view: ReturnType<typeof buildLiveRunGraph>, id: string) =>
    view.graph.nodes.find((item) => item.id === id);

  test('delegated task review stays on the review seat and keeps the actual executor', () => {
    const view = buildLiveRunGraph(snapshotFrom(V1_REPAIR_EVENTS), 'en');
    const t1 = taskConfig(view, 'T1');
    expect(t1).toMatchObject({
      provider: EXPECTED_V1_EXECUTORS.T1.provider,
      model: EXPECTED_V1_EXECUTORS.T1.model,
      reviewer_provider: 'codex_sub',
      reviewer_model: 'gpt-6.2-astra@xhigh',
      review_state: 'passed',
      repair_phase: EXPECTED_V1_PHASES.T1,
    });
    expect(view.nodeStates['live-task-T1']).toBe('passed');
  });

  test('same-grade independent calls keep separate seats and show fallback, step-up, wait and pass', () => {
    const full = buildLiveRunGraph(snapshotFrom(V1_REPAIR_EVENTS), 'en');
    const t2 = taskConfig(full, 'T2');
    expect(t2).toMatchObject({
      provider: EXPECTED_V1_EXECUTORS.T2.provider,
      model: EXPECTED_V1_EXECUTORS.T2.model,
      reviewer_provider: 'codex_sub',
      reviewer_model: 'gpt-6.2-sol@high',
      review_state: 'rejected',
      repair_phase: EXPECTED_V1_PHASES.T2,
    });
    expect(full.nodeStates['live-task-T2']).toBe('escalated');
    // The same base model sits on both seats as two independent calls, without a step-up tag.
    expect(t2?.provider).toBe(t2?.reviewer_provider);
    expect(t2?.model).toBe(t2?.reviewer_model);
    expect(t2).not.toHaveProperty('capability_upgrade');

    // Before the round-2 call T2 still runs the round-1 target; the round-2 call then uses High.
    const beforeStepUp = buildLiveRunGraph(
      snapshotFrom(V1_REPAIR_EVENTS.filter((event) => event.id <= 56)), 'en',
    );
    expect(taskConfig(beforeStepUp, 'T2')).toMatchObject({
      provider: 'codex_sub', model: 'gpt-6.2-sol@medium', repair_phase: 'awaiting_review',
    });
    const afterStepUp = buildLiveRunGraph(
      snapshotFrom(V1_REPAIR_EVENTS.filter((event) => event.id <= 62)), 'en',
    );
    expect(taskConfig(afterStepUp, 'T2')).toMatchObject({
      provider: EXPECTED_V1_EXECUTORS.T2.provider, model: EXPECTED_V1_EXECUTORS.T2.model,
      repair_phase: 'awaiting_review',
    });

    // T1's repair round 1 fell back to openai_http while the reviewer stayed on Sol.
    const afterFallback = buildLiveRunGraph(
      snapshotFrom(V1_REPAIR_EVENTS.filter((event) => event.id <= 35)), 'en',
    );
    expect(taskConfig(afterFallback, 'T1')).toMatchObject({
      provider: EXPECTED_V1_EXECUTORS.T1.provider, model: EXPECTED_V1_EXECUTORS.T1.model,
      reviewer_provider: 'codex_sub', reviewer_model: 'gpt-6.2-sol@high', repair_phase: 'awaiting_review',
    });
  });

  test('a malformed review shows correction instead of passing or staying in review', () => {
    const at42 = snapshotFrom(V1_REPAIR_EVENTS.filter((event) => event.id <= 42), { run: { id: 'repair-v1', status: 'REVIEWING' } });
    const view = buildLiveRunGraph(at42, 'en');
    const t1 = taskConfig(view, 'T1');
    expect(t1?.repair_phase).toBe(EXPECTED_V1_PHASES_AT_42.T1);
    expect(view.nodeStates['live-task-T1']).not.toBe('passed');
    expect(view.nodeStates['live-task-T1']).not.toBe('active');
    expect(t1?.review_state).not.toBe('running');
    expect(t1?.review_state).not.toBe('passed');

    const stalled = snapshotFrom([
      ...V1_REPAIR_EVENTS.filter((event) => event.id <= 41),
      fixtureEvent(42, 'review_invalid', 'T1', 'Review rv-t1-2 is malformed', { action: 'wait' }),
    ]);
    const stalledView = buildLiveRunGraph(stalled, 'en');
    expect(taskConfig(stalledView, 'T1')?.repair_phase).toBe('human');
    expect(stalledView.nodeStates['live-task-T1']).toBe('escalated');
    expect(taskConfig(stalledView, 'T1')?.review_state).toBeUndefined();
  });

  test('pairs role events by call_id so a stale completion cannot replace the current seat', () => {
    const events = [
      fixtureEvent(10, 'role_invoked', 'T1', 'Invoking micro_orchestrator (codex_sub/gpt-6.2-sol@medium)', {
        call_id: 'c-review-1', purpose: 'task_review', role: 'micro_orchestrator',
        provider: 'codex_sub', model: 'gpt-6.2-sol@medium',
      }),
      fixtureEvent(11, 'role_invoked', 'T1', 'Invoking milestone_reviewer (codex_sub/gpt-6.2-astra@xhigh)', {
        call_id: 'c-review-2', purpose: 'task_review', role: 'milestone_reviewer',
        provider: 'codex_sub', model: 'gpt-6.2-astra@xhigh',
      }),
      fixtureEvent(12, 'role_completed', 'T1', 'Completed micro_orchestrator (codex_sub/gpt-6.2-sol@medium) in 5.0s (ok)', {
        call_id: 'c-review-1', purpose: 'task_review', role: 'micro_orchestrator',
        provider: 'codex_sub', model: 'gpt-6.2-sol@medium', status: 'ok',
      }),
      fixtureEvent(13, 'role_invoked', 'T1', 'Invoking milestone_reviewer (codex_sub/gpt-6.2-astra@xhigh)', {
        call_id: 'c-review-2', purpose: 'task_review', role: 'milestone_reviewer',
        provider: 'codex_sub', model: 'gpt-6.2-astra@xhigh',
      }),
      fixtureEvent(14, 'review_issues_updated', 'T1', 'Review passed', {
        review_id: 'rv-1', verdict: 'pass', new_finding: [], persistent: [], regression: [], resolved: [],
      }),
    ];
    const view = buildLiveRunGraph(snapshotFrom(events), 'en');
    expect(taskConfig(view, 'T1')).toMatchObject({
      reviewer_provider: 'codex_sub', reviewer_model: 'gpt-6.2-astra@xhigh',
      review_state: 'passed', repair_phase: 'passed',
    });
  });

  test('milestone repair and review calls follow purpose and the round', () => {
    const fixing = buildLiveRunGraph(snapshotFrom(V1_REPAIR_EVENTS.filter((event) => event.id <= 71)), 'en');
    expect(node(fixing, 'live-ms-M1')).toMatchObject({
      role: 'critical_executor',
      config: { provider: 'codex_sub', model: 'gpt-6.2-sol@high', fix_round: 1 },
    });
    expect(fixing.nodeStates['live-ms-M1']).toBe('retrying');
    expect(node(fixing, 'live-ms-M1')?.label).toContain('(Fix #1)');

    const reviewing = buildLiveRunGraph(snapshotFrom(V1_REPAIR_EVENTS), 'en');
    expect(node(reviewing, 'live-ms-M1')).toMatchObject({
      role: 'milestone_reviewer',
      config: { provider: 'codex_sub', model: 'gpt-6.2-astra@xhigh' },
    });
    expect(node(reviewing, 'live-ms-M1')?.label).not.toContain('(Fix #');
  });

  test('legacy runs without purpose keep the previous role-based canvas reading', () => {
    const view = buildLiveRunGraph(snapshotFrom(LEGACY_REPAIR_EVENTS), 'en');
    const t1 = taskConfig(view, 'T1');
    expect(t1).toMatchObject({
      provider: 'codex_sub', model: 'gpt-6.2-sol@high',
      reviewer_provider: 'codex_sub', reviewer_model: 'gpt-6.2-sol',
      review_state: 'running',
    });
    expect(t1).not.toHaveProperty('repair_phase');
    expect(node(view, 'live-ms-M1')).toMatchObject({
      role: 'milestone_reviewer',
      config: { provider: 'codex_sub', model: 'gpt-6.2-astra@xhigh' },
    });
    expect(node(view, 'live-ms-M1')?.config).not.toHaveProperty('repair_phase');
  });
});

