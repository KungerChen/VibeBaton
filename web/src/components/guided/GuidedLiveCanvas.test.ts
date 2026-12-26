import { createElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, beforeEach, describe, expect, test, vi } from 'vitest';
import type { Edge, ReactFlowProps } from '@xyflow/react';
import type { RunHandoff } from '../../api/client';
import { buildLiveRunGraph } from '../../engine/liveRunGraph';
import { MESSAGES } from '../../i18n/messages';
import { mount, unmountAll } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import type { CanvasWorkspaceProps } from '../CanvasWorkspace';
import type { BatonFlowNode } from '../nodes/BatonNode';

let canvas: CanvasWorkspaceProps | undefined;
let canvasRenderCount = 0;
let flowEdges: Edge[] = [];
vi.mock('@xyflow/react', async (load) => {
  const flow = await load<typeof import('@xyflow/react')>();
  return {
    ...flow,
    ReactFlow: (props: ReactFlowProps<BatonFlowNode>) => {
      flowEdges = props.edges ?? [];
      return createElement(flow.ReactFlow<BatonFlowNode>, props);
    },
    // Let React Flow seed its store from the canvas props during SSR.
    ReactFlowProvider: ({ children }: { children: ReactNode }) => children,
  };
});
vi.mock('../CanvasWorkspace', async (load) => ({
  ...await load<typeof import('../CanvasWorkspace')>(),
  CanvasWorkspace: (props: CanvasWorkspaceProps) => { canvasRenderCount += 1; canvas = props; return null; },
}));

const { canvasEditingProps } = await import('../CanvasWorkspace');
const { canvasFocusIds, GuidedLiveCanvas } = await import('./GuidedLiveCanvas');

const snapshot: LiveRunSnapshot = {
  run: { id: 'r1', status: 'RUNNING' },
  milestones: [{ id: 'M1', status: 'RUNNING' }],
  tasks: [{ id: 'T1', milestone_id: 'M1', status: 'PASSED' }],
  events: [], quotas: [],
};
const view = buildLiveRunGraph(snapshot, 'en');
const recordedEdge = 'live-edge-live-planner-to-live-task-T1';
const plannedEdge = 'live-edge-live-task-T1-to-live-ms-M1';
const handoffs = [{ id: 'planner>task:T1', recorded: true }, { id: 'task:T1>milestone:M1', recorded: false }] as RunHandoff[];

function draw(selection: Parameters<typeof GuidedLiveCanvas>[0]['selection'], locale: 'en' | 'zh' = 'en', graphView = view) {
  const onSelect = vi.fn();
  const html = renderToStaticMarkup(createElement(GuidedLiveCanvas, { view: graphView, handoffs, selection, locale, onSelect }));
  assert(canvas);
  return { html, onSelect, props: canvas };
}
const edge = (edges: Edge[], id: string) => edges.find((item) => item.id === id);
const node = (nodes: BatonFlowNode[], id: string) => nodes.find((item) => item.id === id);

beforeEach(() => { canvas = undefined; canvasRenderCount = 0; flowEdges = []; });
afterEach(() => { unmountAll(); });

describe('the read-only relay graph', () => {
  test.each(['RUNNING', 'PASSED'])('renders a %s DSH task without a provider preflight badge', async (status) => {
    const { CanvasWorkspace } = await vi.importActual<typeof import('../CanvasWorkspace')>('../CanvasWorkspace');
    const graphView = buildLiveRunGraph({
      ...snapshot,
      tasks: [{ ...snapshot.tasks[0], status, assigned_model: 'dsh_opencode/deepseek-chat' }],
    }, 'en');
    const markup = renderToStaticMarkup(createElement(CanvasWorkspace, draw(null, 'en', graphView).props));

    expect(markup).toContain('DeepSeek Harness · OpenCode Go / deepseek-chat');
    expect(markup).toContain(`baton-node--${status === 'RUNNING' ? 'active' : 'passed'}`);
    expect(markup).not.toContain('baton-node__readiness');
  });

  test('turns editing off on the shared canvas and reports clicks on nodes, edges and empty space', () => {
    const { props, onSelect } = draw(null);
    expect(props.readOnly).toBe(true);
    props.onNodeClick!('live-ms-M1');
    expect(onSelect).toHaveBeenLastCalledWith({ kind: 'node', id: 'live-ms-M1' });
    props.onEdgeClick!(recordedEdge);
    expect(onSelect).toHaveBeenLastCalledWith({ kind: 'edge', id: recordedEdge });
    props.onPaneClick!();
    expect(onSelect).toHaveBeenLastCalledWith(null);
  });

  test('without readOnly the canvas keeps exactly the editing it has today', () => {
    expect(canvasEditingProps()).toEqual({ deleteKeyCode: ['Backspace', 'Delete'] });
    expect(canvasEditingProps(false)).toEqual({ deleteKeyCode: ['Backspace', 'Delete'] });
    expect(canvasEditingProps(true)).toEqual({
      nodesDraggable: false, nodesConnectable: false, elementsSelectable: false, edgesFocusable: false, deleteKeyCode: null,
    });
  });

  test('Tab walks the steps column by column with their name and state; lines are named but never a Tab stop', () => {
    const wide = buildLiveRunGraph({
      ...snapshot,
      milestones: [{ id: 'M1', status: 'PASSED' }, { id: 'M2', status: 'RUNNING' }],
      tasks: [{ id: 'T9', milestone_id: 'M2', title: 'Later', status: 'RUNNING' }, { id: 'T1', milestone_id: 'M1', title: 'First', status: 'PASSED' }],
    }, 'zh');
    const { props } = draw(null, 'zh', wide);
    const xs = props.nodes.map((item) => item.position.x);
    expect(xs).toEqual([...xs].sort((a, b) => a - b));
    const zh = MESSAGES.zh.guided.relay;
    expect(node(props.nodes, 'live-task-T9')).toMatchObject({ ariaRole: 'button', ariaLabel: `T9 · Later · ${zh.node.states.active}` });
    const names = Object.fromEntries(props.nodes.map((item) => [item.id, item.data.label]));
    for (const item of props.edges) expect(item.ariaLabel).toBe(zh.handoffAria(names[item.source], names[item.target]));
    expect(canvasEditingProps(true)).toMatchObject({ edgesFocusable: false });
  });

  test('the readable steps are the waiting ones, then failed, then running tasks, then the next to start', () => {
    const build = (tasks: Record<string, unknown>[], milestone = 'RUNNING') => buildLiveRunGraph({
      ...snapshot, milestones: [{ id: 'M1', status: milestone }], tasks: tasks.map((task) => ({ milestone_id: 'M1', ...task })),
    }, 'en');
    const running = build([{ id: 'T1', status: 'PASSED' }, { id: 'T2', status: 'RUNNING' }, { id: 'T3', status: 'PENDING' }]);
    // The running milestone only mirrors its task.
    expect(canvasFocusIds(running)).toEqual(['live-task-T2']);
    expect(canvasFocusIds(running, ['live-task-T1', 'gone'])).toEqual(['live-task-T1']);
    expect(canvasFocusIds(build([{ id: 'T1', status: 'FAILED' }, { id: 'T2', status: 'RUNNING' }]))).toEqual(['live-task-T1']);
    expect(canvasFocusIds(build([{ id: 'T1', status: 'PASSED' }]))).toEqual(['live-ms-M1']);
    const waiting = draw(null).props;
    expect(waiting.focus?.selectedIds).toEqual([]);
    expect(draw({ kind: 'edge', id: plannedEdge }).props.focus?.selectedIds).toEqual(['live-task-T1', 'live-ms-M1']);
  });

  test('recorded and planned-only edges are drawn differently, with a legend that says which is which', () => {
    const { html, props } = draw(null);
    expect(edge(props.edges, recordedEdge)?.style?.strokeDasharray).toBeUndefined();
    expect(edge(props.edges, plannedEdge)?.style?.strokeDasharray).toBe('6 5');
    expect(props.traversedEdgeIds.has(recordedEdge)).toBe(true);
    expect(props.traversedEdgeIds.has(plannedEdge)).toBe(false);
    expect(props.activeEdgeIds.has(plannedEdge)).toBe(false);
    expect(html).toContain(MESSAGES.en.guided.relay.legendRecorded);
    expect(html).toContain(MESSAGES.en.guided.relay.legendPlanned);
    expect(draw(null, 'zh').html).toContain(MESSAGES.zh.guided.relay.legendPlanned);
  });

  test('the selected node or edge is marked on the graph', () => {
    const picked = draw({ kind: 'edge', id: plannedEdge }).props;
    expect(edge(picked.edges, plannedEdge)?.className).toContain('guided-relay__edge--selected');
    expect(edge(picked.edges, plannedEdge)?.className).toContain('guided-relay__edge--unrecorded');
    expect(edge(picked.edges, recordedEdge)?.className ?? '').not.toContain('selected');
    expect(picked.nodes.some((item) => item.className?.includes('selected'))).toBe(false);

    const task = draw({ kind: 'node', id: 'live-task-T1' }).props;
    expect(node(task.nodes, 'live-task-T1')?.className).toBe('guided-relay__node--selected');
    expect(node(task.nodes, 'live-planner')?.className).toBeUndefined();
    expect(task.edges.some((item) => item.className?.includes('selected'))).toBe(false);
  });

  test('a node with models chosen by hand carries a Manual mark that says what was chosen; the others carry none', async () => {
    const { CanvasWorkspace } = await vi.importActual<typeof import('../CanvasWorkspace')>('../CanvasWorkspace');
    const title = 'Execution model: OpenAI Codex / GPT-6.2 Sol · High';
    renderToStaticMarkup(createElement(GuidedLiveCanvas, {
      view, handoffs, selection: null, locale: 'en', onSelect: vi.fn(), manualModels: { 'live-task-T1': title },
    }));
    assert(canvas);
    expect(node(canvas.nodes, 'live-task-T1')?.data.manual_models).toBe(title);
    expect(node(canvas.nodes, 'live-ms-M1')?.data).not.toHaveProperty('manual_models');
    const markup = renderToStaticMarkup(createElement(CanvasWorkspace, canvas));
    expect(markup.match(/data-manual-models="true"/g)).toHaveLength(1);
    expect(markup).toContain(`title="${title}"`);
    expect(markup).toContain(`>${MESSAGES.en.nodeCard.manual}</span>`);
    expect(draw(null).props.nodes.some((item) => 'manual_models' in item.data)).toBe(false);
  });
});

describe('the four run states on the relay graph', () => {
  const intoT2 = 'live-edge-live-planner-to-live-task-T2';
  const t2Out = 'live-edge-live-task-T2-to-live-ms-M1';
  const runHandoffs = [
    { id: 'planner>task:T1', recorded: true }, { id: 'planner>task:T2', recorded: true },
    { id: 'task:T2>milestone:M1', recorded: false },
  ] as RunHandoff[];
  const visual = (id: string) => edge(flowEdges, id)?.data?.visualState;
  const flowing = () => flowEdges.filter((item) => item.data?.visualState === 'flowing').map((item) => item.id);

  /** Renders the real shared canvas with the props GuidedLiveCanvas gives it. */
  async function show(status: string, task = 'RUNNING', milestone = 'RUNNING') {
    const { CanvasWorkspace } = await vi.importActual<typeof import('../CanvasWorkspace')>('../CanvasWorkspace');
    const graphView = buildLiveRunGraph({
      ...snapshot,
      run: { id: 'r1', status },
      milestones: [{ id: 'M1', status: milestone }],
      tasks: [snapshot.tasks[0], { id: 'T2', milestone_id: 'M1', status: task }],
    }, 'en');
    renderToStaticMarkup(createElement(GuidedLiveCanvas, {
      view: graphView, handoffs: runHandoffs, selection: null, locale: 'en', onSelect: vi.fn(),
    }));
    assert(canvas);
    renderToStaticMarkup(createElement(CanvasWorkspace, canvas));
    return canvas;
  }

  test.each([
    { status: 'RUNNING', runState: 'running', line: 'flowing', gate: 'idle' },
    { status: 'PAUSED', runState: 'paused', line: 'paused', gate: 'idle' },
    { status: 'WAITING_HUMAN', runState: 'paused', line: 'paused', gate: 'idle' },
    { status: 'FAILED', task: 'FAILED', runState: 'failed', line: 'failed', gate: 'idle' },
    { status: 'COMPLETED', task: 'PASSED', milestone: 'PASSED', runState: 'complete', line: 'static', gate: 'passed' },
    { status: '', runState: 'complete', line: 'static', gate: 'idle' },
    { status: 'SOMETHING_NEW', runState: 'complete', line: 'static', gate: 'idle' },
  ])('run "$status" is $runState: its line is $line and the final gate $gate', async ({ status, task, milestone, runState, line, gate }) => {
    const props = await show(status, task, milestone);
    expect(props.runState).toBe(runState);
    expect(visual(intoT2)).toBe(line);
    expect(flowing()).toEqual(runState === 'running' ? [intoT2] : []);
    expect(node(props.nodes, 'live-final-gate')?.data.state).toBe(gate);
  });

  test.each([
    ['RUNNING', 'RUNNING', 'RUNNING'], ['PAUSED', 'RUNNING', 'RUNNING'],
    ['FAILED', 'PASSED', 'FAILED'], ['COMPLETED', 'PASSED', 'PASSED'],
  ])('a handoff that was not recorded stays dashed and faded when the run is %s', async (status, task, milestone) => {
    await show(status, task, milestone);
    expect(edge(flowEdges, t2Out)).toMatchObject({
      data: { recorded: false, active: false, traversed: false, visualState: 'static' },
      style: { strokeDasharray: '6 5', opacity: 0.55 },
    });
  });

  test.each([['PAUSED', 'paused'], ['FAILED', 'static']])(
    'the same graph stops flowing as soon as the run turns %s', async (status, line) => {
      await show('RUNNING');
      expect(flowing()).toEqual([intoT2]);
      // Only the run status changes; the task still reads RUNNING, so its edge is still an active one.
      const props = await show(status);
      expect(props.activeEdgeIds.has(intoT2)).toBe(true);
      expect(visual(intoT2)).toBe(line);
      expect(flowing()).toEqual([]);
    });
});

describe('fitting the graph again when it grows', () => {
  test('the structure key changes with the steps and lines, not with their status', async () => {
    const { relayStructureKey } = await import('./GuidedLiveCanvas');
    const planning = buildLiveRunGraph({ run: { id: 'r1', status: 'PLANNING' }, milestones: [], tasks: [], events: [], quotas: [] }, 'en');
    const later = buildLiveRunGraph({ ...snapshot, tasks: [{ id: 'T1', milestone_id: 'M1', status: 'RUNNING' }] }, 'en');
    expect(relayStructureKey(planning)).not.toBe(relayStructureKey(view));
    expect(relayStructureKey(later)).toBe(relayStructureKey(view));
    expect(relayStructureKey(buildLiveRunGraph(snapshot, 'zh'))).toBe(relayStructureKey(view));
  });

  test('renders nodes in a single pass without a mirror double-render and memoizes callbacks and props', async () => {
    const onSelect = vi.fn();
    const waitingNodeIds = ['live-task-T1'];
    const mounted = await mount(createElement(GuidedLiveCanvas, {
      view, handoffs, selection: null, locale: 'en', waitingNodeIds, onSelect,
    }));
    expect(canvasRenderCount).toBe(1);
    assert(canvas);
    const firstProps = canvas;
    expect(node(firstProps.nodes, 'live-task-T1')?.data.state).toBe('passed');
    expect(firstProps.waitingNodeIds?.has('live-task-T1')).toBe(true);

    // Re-rendering with identical props is skipped by React.memo.
    await mounted.render(createElement(GuidedLiveCanvas, {
      view, handoffs, selection: null, locale: 'en', waitingNodeIds, onSelect,
    }));
    expect(canvasRenderCount).toBe(1);

    // Updating view renders CanvasWorkspace once (no useNodesState mirror second render) with stable click handlers.
    const nextView = buildLiveRunGraph({
      ...snapshot,
      tasks: [{ id: 'T1', milestone_id: 'M1', status: 'FAILED' }],
    }, 'en');
    await mounted.render(createElement(GuidedLiveCanvas, {
      view: nextView, handoffs, selection: null, locale: 'en', waitingNodeIds, onSelect,
    }));
    expect(canvasRenderCount).toBe(2);
    assert(canvas);
    expect(node(canvas.nodes, 'live-task-T1')?.data.state).toBe('failed');
    expect(canvas.onNodesChange).toBe(firstProps.onNodesChange);
    expect(canvas.onNodeClick).toBe(firstProps.onNodeClick);
    expect(canvas.onEdgeClick).toBe(firstProps.onEdgeClick);
    expect(canvas.onPaneClick).toBe(firstProps.onPaneClick);
    expect(canvas.waitingNodeIds).toBe(firstProps.waitingNodeIds);

    canvas.onNodeClick!('live-task-T1');
    expect(onSelect).toHaveBeenLastCalledWith({ kind: 'node', id: 'live-task-T1' });
    canvas.onEdgeClick!(recordedEdge);
    expect(onSelect).toHaveBeenLastCalledWith({ kind: 'edge', id: recordedEdge });
    canvas.onPaneClick!();
    expect(onSelect).toHaveBeenLastCalledWith(null);
  });
});
