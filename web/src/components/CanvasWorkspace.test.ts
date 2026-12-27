import { act, createElement, startTransition, use, useEffect, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import type { Edge, ReactFlowProps, useStoreApi, Viewport } from '@xyflow/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type RunHandoff } from '../api/client';
import { buildLiveRunGraph } from '../engine/liveRunGraph';
import { registerProviderDisplayNames } from '../i18n/presets';
import { stubTestDom, type TestElement } from '../testSupport/reactDom';
import { CanvasWorkspace, updateWorkspaceReadiness, type CanvasWorkspaceProps } from './CanvasWorkspace';
import { GuidedLiveCanvas, type GuidedLiveCanvasProps } from './guided/GuidedLiveCanvas';
import { LeftSidebar } from './LeftSidebar';
import { useLabState } from './lab/useLabState';
import type { BatonFlowNode } from './nodes/BatonNode';

const renderedNodes = new Map<boolean, BatonFlowNode[]>();
let renderedEdges: Edge[] = [];
const screenToFlowPosition = vi.fn(({ x, y }: { x: number; y: number }) => ({ x: (x - 40) / 2, y: (y - 20) / 2 }));
let initializeViewport = true;
let flowStore: ReturnType<typeof useStoreApi<BatonFlowNode>>;

vi.mock('@xyflow/react', async (load) => {
  const flow = await load<typeof import('@xyflow/react')>();
  return {
    ...flow,
    ReactFlow: ({ nodes = [], edges, nodesDraggable, onInit, onNodesChange, children }: ReactFlowProps<BatonFlowNode>) => {
      const store = flowStore = flow.useStoreApi<BatonFlowNode>();
      const instance = flow.useReactFlow<BatonFlowNode>();
      renderedNodes.set(nodesDraggable === false, nodes);
      renderedEdges = edges ?? [];
      useEffect(() => {
        if (initializeViewport) onInit?.({ ...instance, screenToFlowPosition });
      }, [instance, onInit]);
      // The real store adopts controlled nodes and reports sizes just as it does under the real component.
      useEffect(() => {
        store.setState({ onNodesChange });
        store.getState().setNodes(nodes);
      }, [store, nodes, onNodesChange]);
      return children;
    },
    Background: () => null,
    Controls: ({ children }: { children?: ReactNode }) => children,
    MiniMap: () => null,
  };
});

let container: TestElement;
let root: Root;

beforeEach(() => {
  ({ container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal }) as unknown as { container: TestElement; root: Root });
  renderedNodes.clear();
  screenToFlowPosition.mockClear();
  initializeViewport = true;
});

afterEach(() => {
  act(() => root.unmount());
  updateWorkspaceReadiness();
  vi.unstubAllGlobals();
});

const worker = (id: string, x = 0): BatonFlowNode => ({ id, type: 'baton', position: { x, y: 0 },
  data: { nodeType: 'worker_node', label: 'Build', provider: 'codex_sub', state: 'active' } });
const props: CanvasWorkspaceProps = {
  nodes: [worker('worker')], edges: [], activeEdgeIds: new Set(), traversedEdgeIds: new Set(),
  onNodesChange: vi.fn(), onEdgesChange: vi.fn(), onConnect: vi.fn(), onSelectionChange: vi.fn(),
};

test('a focused canvas moves once its nodes are really measured, and again only for a new target', () => {
  vi.stubGlobal('DOMMatrixReadOnly', class { m22 = 1; });
  Object.assign(window, { DOMMatrixReadOnly, getComputedStyle: () => ({}) });
  const setViewport = vi.fn(({ x, y, zoom }: Viewport) => flowStore.setState({ transform: [x, y, zoom] }));
  const show = (selectedIds: string[] = []) => act(() => root.render(createElement(CanvasWorkspace, {
    ...props, nodes: [worker('near'), worker('far', 15_000)], readOnly: true, focus: { nodeIds: ['near'], selectedIds, locateLabel: 'Locate' },
  })));
  const measure = (id: string, offsetHeight = 200) => act(() => flowStore.getState().updateNodeInternals(new Map([[id, {
    id, nodeElement: { offsetWidth: 272, offsetHeight, getBoundingClientRect: () => ({}), querySelectorAll: () => [] } as unknown as HTMLDivElement,
  }]])));
  const at = (x: number) => ({ x: 284 - x, y: 285, zoom: 1 });

  show(['far']);
  act(() => flowStore.setState({
    width: 840, height: 770, domNode: { querySelector: () => ({}) } as unknown as HTMLDivElement,
    panZoom: { setViewport } as unknown as ReturnType<typeof flowStore.getState>['panZoom'],
  }));
  measure('near');
  expect(setViewport).not.toHaveBeenCalled();
  measure('far');
  expect(setViewport.mock.calls.map(([view]) => view)).toEqual([at(0), at(15_000)]);

  // Run updates bring new node objects, and a card may grow; neither moves the map or loses a size.
  setViewport.mockClear();
  show(['far']);
  const [near, far] = renderedNodes.get(true)!;
  measure('far', 240);
  const resized = renderedNodes.get(true)!;
  expect(resized.map((node) => [near, far].includes(node))).toEqual([true, false]);
  show(['far']);
  expect(renderedNodes.get(true)).toBe(resized);
  expect(setViewport).not.toHaveBeenCalled();
  expect(flowStore.getState().nodes.map((node) => node.measured?.height)).toEqual([200, 240]);
  show();
  expect(setViewport.mock.lastCall?.[0]).toEqual(at(0));
});

test('keeps Lab provider checks on the editable canvas and out of the read-only canvas', () => {
  act(() => root.render([
    createElement(CanvasWorkspace, { ...props, key: 'lab' }),
    createElement(CanvasWorkspace, { ...props, key: 'live', readOnly: true }),
  ]));
  const liveNodes = renderedNodes.get(true);
  expect(liveNodes?.[0].data.providerHealth).toBeUndefined();

  const providerHealth = new Map([['codex_sub', { provider: 'codex_sub', ok: true, detail: 'Ready' }]]);
  act(() => updateWorkspaceReadiness((current) => ({ ...current, providerHealth })));
  expect(renderedNodes.get(false)?.[0].data.providerHealth).toBe(providerHealth);
  expect(renderedNodes.get(true)).toBe(liveNodes);
});

describe('a run update redraws only the steps and lines that look different', () => {
  const [T1, T2] = ['live-task-T1', 'live-task-T2'];
  const [intoT1, intoT2] = [T1, T2].map((id) => `live-edge-live-planner-to-${id}`);
  type Update = Partial<GuidedLiveCanvasProps> & { run?: object; task?: object; events?: Record<string, unknown>[] };
  /** Builds everything anew, as each snapshot from the server does; another `key` mounts a canvas with nothing to reuse. */
  function show({ run, task, events = [], locale = 'en', ...extra }: Update = {}, key = 'live') {
    const view = buildLiveRunGraph({
      run: { id: 'r1', status: 'RUNNING', ...run }, milestones: [{ id: 'M1', status: 'RUNNING' }], events, quotas: [],
      tasks: [{ id: 'T1', milestone_id: 'M1', status: 'PASSED' }, { id: 'T2', milestone_id: 'M1', status: 'RUNNING', ...task }],
    }, locale);
    const handoffs = ['planner>task:T1', 'planner>task:T2'].map((id) => ({ id, recorded: true }) as RunHandoff);
    act(() => root.render(createElement(GuidedLiveCanvas, { key, view, handoffs, selection: null, locale, onSelect: vi.fn(), ...extra })));
    return [renderedNodes.get(true)!, renderedEdges] as const;
  }
  const redrawn = (before: ReturnType<typeof show>, after: ReturnType<typeof show>) =>
    after.flat().filter((item) => !before.flat().includes(item)).map(({ id }) => id);

  test.each<[string, Update, string[] | 'all']>([
    ['progress', { events: [{ id: 1, kind: 'task_progress', task_id: 'T2', message: '50%' }] }, []],
    ['another run that looks the same', { run: { id: 'r2' } }, []],
    ['a selected step', { selection: { kind: 'node', id: T1 } }, [T1]],
    ['a selected line', { selection: { kind: 'edge', id: intoT2 } }, [intoT2]],
    ['a step id selected as a line', { selection: { kind: 'edge', id: T1 } }, []],
    ['a line id selected as a step', { selection: { kind: 'node', id: intoT2 } }, []],
    ['a step waiting for the user', { waitingNodeIds: [T2] }, [T2]],
    ['a model chosen by hand', { manualModels: { [T2]: 'GPT' } }, [T2]],
    ['a new title for the same task', { task: { title: 'New' } }, [T2, intoT2, `live-edge-${T2}-to-live-ms-M1`]],
    ['a failed step', { task: { status: 'FAILED' } }, [T2, intoT2]],
    ['a paused run', { run: { status: 'PAUSED' } }, [intoT2]],
    ['handoffs no longer recorded', { handoffs: [] }, [intoT1, intoT2]],
    ['another language', { locale: 'zh' }, 'all'],
  ])('%s', (_name, update, expected) => {
    const [before, after] = [show(), show(update)];
    expect(redrawn(before, after)).toEqual(expected === 'all' ? after.flat().map(({ id }) => id) : expected);
    if (!expected.length) expect(after.map((list, index) => list === before[index])).toEqual([true, true]);
    expect(after).toStrictEqual(show(update, 'fresh'));
  });

  test('a channel name registered after the card was drawn reaches the next equal snapshot, once', () => {
    const payload_json = { purpose: 'task_review', role: 'micro_orchestrator', provider: 'dsh_late_review', model: 'r' };
    const update = { task: { assigned_model: 'dsh_late/m' }, events: [{ id: 1, kind: 'role_invoked', task_id: 'T2', payload_json }] };
    for (const [id, name] of [['dsh_late', 'Late'], ['dsh_late_review', 'Reviewer'], ['dsh_late', 'Later']]) {
      const before = show(update);
      expect(show(update)[0]).toBe(before[0]);
      registerProviderDisplayNames({ [id]: name });
      expect(redrawn(before, show(update))).toEqual([T2]);
    }
  });

  test('order, functions, sets and undefined fields count; abandoned renders and other canvases share nothing', async () => {
    const render = (nodes: BatonFlowNode[], extra?: Partial<CanvasWorkspaceProps>) => root.render(
      createElement(CanvasWorkspace, { ...props, nodes, readOnly: true, focus: { nodeIds: [], locateLabel: '' }, ...extra }));
    const draw = (...args: Parameters<typeof render>) => {
      act(() => render(...args));
      return renderedNodes.get(true)!;
    };
    const [a, b] = draw([worker('a'), worker('b')]);
    const swapped = draw([worker('b'), worker('a')]);
    expect(swapped.map((node) => [b, a].indexOf(node))).toEqual([0, 1]);

    const pending = new Promise<null>(() => {});
    await act(async () => startTransition(() => render([worker('b', 9)], { children: createElement(() => use(pending)) })));
    expect(renderedNodes.get(true)).toHaveLength(1);
    expect(draw([worker('b'), worker('a')])).toBe(swapped);

    for (const create of [() => () => {}, () => new Set(), () => undefined]) {
      const withField = () => draw([{ ...worker('a'), domAttributes: { field: create() } } as BatonFlowNode])[0];
      const [without, first, second] = [draw([worker('a')])[0], withField(), withField()];
      expect([first === without, first === second]).toEqual([false, create() === undefined]);
    }
    expect(draw([worker('a')], { focus: undefined })[0]).not.toBe(draw([worker('a')], { focus: undefined })[0]);
  });
});

const six = Array(6).fill('flowing');
const failedEdgeIds = new Set(['e0']);
test.each<[string, number, Partial<CanvasWorkspaceProps>, string[]]>([
  ['the first six active edges flow, and a run is running by default', 6, {}, six],
  ['a seventh active edge does not flow', 7, {}, [...six, 'active']],
  ['nothing flows when paused', 2, { runState: 'paused' }, ['paused', 'paused']],
  ['nothing flows when failed', 2, { runState: 'failed' }, ['static', 'static']],
  ['nothing flows when complete', 2, { runState: 'complete' }, ['static', 'static']],
  ['a failed edge does not spend the flowing limit', 7, { failedEdgeIds }, ['failed', ...six]],
  ['a failed edge stays marked in a failed run', 2, { runState: 'failed', failedEdgeIds }, ['failed', 'static']],
])('edge visual states: %s', (_name, count, extra, expected) => {
  const ids = Array.from({ length: count }, (_, index) => `e${index}`);
  act(() => root.render(createElement(CanvasWorkspace, {
    ...props, nodes: [], edges: [...ids, 'idle'].map((id) => ({ id, source: 'a', target: 'b' })),
    activeEdgeIds: new Set([...ids].reverse()), traversedEdgeIds: new Set(['idle']), ...extra,
  })));
  expect(renderedEdges.at(-1)?.data).toMatchObject({ traversed: true, visualState: 'static' });
  expect(renderedEdges.slice(0, -1).map((edge) => edge.data?.visualState)).toEqual(expected);
});

function dragEvent(name: string, dataTransfer: object) {
  return Object.assign(new Event(name, { bubbles: true, cancelable: true }), {
    clientX: 440, clientY: 220, dataTransfer,
  });
}

function renderLab() {
  const client = new BatonApiClient();
  const onToast = vi.fn();
  let lab!: ReturnType<typeof useLabState>;

  function Lab({ readOnly }: { readOnly: boolean }) {
    lab = useLabState({ client, apiMode: null, active: true, locale: 'en', onToast });
    return createElement('div', { className: 'lab-host' },
      createElement(LeftSidebar, {
        ...lab, presets: [], currentGraphId: lab.graph.id, onOpenTransfer: vi.fn(), caseExportAvailable: false, validation: null,
      }),
      createElement(CanvasWorkspace, { ...lab, key: lab.canvasKey, readOnly, onSelectionChange: lab.setSelection }),
    );
  }

  const render = (readOnly = false) => act(() => root.render(createElement(Lab, { readOnly })));
  render();
  return {
    get state() { return lab; },
    render,
    paletteButton: (label: string) => container.find('BUTTON', (el) => el.textContent === label)!,
    canvas: () => container.find('*', (el) => el.getAttribute('data-tour-id') === 'canvas-workspace')!,
  };
}

function dragFromPalette(paletteButton: TestElement, canvas: TestElement) {
  const data = new Map<string, string>();
  const dataTransfer = {
    dropEffect: 'none',
    setData: (type: string, value: string) => data.set(type, value),
    getData: (type: string) => data.get(type) ?? '',
  };
  const dragOver = dragEvent('dragover', dataTransfer);
  act(() => {
    paletteButton.dispatchEvent(dragEvent('dragstart', dataTransfer));
    canvas.dispatchEvent(dragOver);
    canvas.dispatchEvent(dragEvent('drop', dataTransfer));
  });
  return { accepted: dragOver.defaultPrevented, dropEffect: dataTransfer.dropEffect };
}

describe('Lab node palette drops', () => {
  test('adds the same worker defaults as clicking at the projected canvas position', () => {
    const lab = renderLab();
    const button = lab.paletteButton('Worker');
    act(() => { button.dispatchEvent(new Event('click', { bubbles: true })); });
    const clicked = lab.state.graph.nodes.at(-1)!;

    expect(dragFromPalette(button, lab.canvas())).toEqual({ accepted: true, dropEffect: 'move' });
    const dropped = lab.state.graph.nodes.at(-1);
    expect(screenToFlowPosition).toHaveBeenCalledExactlyOnceWith({ x: 440, y: 220 });
    expect(dropped?.id).not.toBe(clicked.id);
    expect(dropped).toEqual({ ...clicked, id: dropped?.id, position: { x: 200, y: 100 } });
  });

  test('adds the node to the Lab draft across a replay exit and uses client coordinates before viewport init', () => {
    initializeViewport = false;
    const lab = renderLab();
    const draft = lab.state.graph;
    act(() => lab.state.onToggleReplay());
    expect(lab.state.replayActive).toBe(true);

    dragFromPalette(lab.paletteButton('Gate'), lab.canvas());

    expect(lab.state.replayActive).toBe(false);
    expect(lab.state.graph.id).toBe(draft.id);
    expect(lab.state.graph.nodes).toHaveLength(draft.nodes.length + 1);
    expect(lab.state.graph.nodes.at(-1)).toMatchObject({
      type: 'gate_node', position: { x: 440, y: 220 }, config: { max_loops: 2 },
    });
  });

  test('ignores invalid node types and declines palette drops entirely in read-only mode', () => {
    const lab = renderLab();
    const count = lab.state.graph.nodes.length;
    const invalid = dragEvent('drop', { getData: () => 'unknown_node' });
    act(() => { lab.canvas().dispatchEvent(invalid); });
    expect(lab.state.graph.nodes).toHaveLength(count);

    lab.render(true);
    expect(dragFromPalette(lab.paletteButton('Worker'), lab.canvas())).toEqual({ accepted: false, dropEffect: 'none' });
    expect(lab.state.graph.nodes).toHaveLength(count);
    expect(screenToFlowPosition).not.toHaveBeenCalled();
  });
});
