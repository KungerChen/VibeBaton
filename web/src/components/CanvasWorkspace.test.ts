import { act, createElement, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import type { Edge, ReactFlowProps } from '@xyflow/react';
import { afterEach, assert, beforeEach, describe, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../api/client';
import { collectElements, stubTestDom, type TestElement } from '../testSupport/reactDom';
import { CanvasWorkspace, updateWorkspaceReadiness, type CanvasWorkspaceProps } from './CanvasWorkspace';
import { LeftSidebar } from './LeftSidebar';
import { useLabState } from './lab/useLabState';
import type { BatonFlowNode } from './nodes/BatonNode';

const renderedNodes = new Map<boolean, BatonFlowNode[]>();
let renderedEdges: Edge[] = [];
const screenToFlowPosition = vi.fn(({ x, y }: { x: number; y: number }) => ({ x: (x - 40) / 2, y: (y - 20) / 2 }));
let initializeViewport = true;

vi.mock('@xyflow/react', async (load) => {
  const flow = await load<typeof import('@xyflow/react')>();
  return {
    ...flow,
    ReactFlow: ({ nodes, edges, nodesDraggable, onInit }: ReactFlowProps<BatonFlowNode>) => {
      const instance = flow.useReactFlow<BatonFlowNode>();
      renderedNodes.set(nodesDraggable === false, nodes ?? []);
      renderedEdges = edges ?? [];
      useEffect(() => {
        if (initializeViewport) onInit?.({ ...instance, screenToFlowPosition });
      }, [instance, onInit]);
      return null;
    },
    Background: () => null,
    Controls: () => null,
    MiniMap: () => null,
  };
});

let container: TestElement;
let root: Root;

beforeEach(() => {
  const mounted = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  container = mounted.container;
  root = mounted.root as unknown as Root;
  renderedNodes.clear();
  screenToFlowPosition.mockClear();
  initializeViewport = true;
});

afterEach(() => {
  act(() => root.unmount());
  updateWorkspaceReadiness();
  vi.unstubAllGlobals();
});

test('keeps Lab provider checks on the editable canvas and out of the read-only canvas', () => {
  const props: CanvasWorkspaceProps = {
    nodes: [{ id: 'worker', type: 'baton', position: { x: 0, y: 0 },
      data: { nodeType: 'worker_node', label: 'Build', provider: 'codex_sub', state: 'active' } }],
    edges: [],
    onNodesChange: vi.fn(),
    onEdgesChange: vi.fn(),
    onConnect: vi.fn(),
    onSelectionChange: vi.fn(),
    activeEdgeIds: new Set(),
    traversedEdgeIds: new Set(),
  };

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

describe('edge visual states', () => {
  function edgeStates(count: number, extra: Partial<CanvasWorkspaceProps> = {}) {
    const ids = Array.from({ length: count }, (_, index) => `e${index}`);
    act(() => root.render(createElement(CanvasWorkspace, {
      nodes: [], edges: [...ids, 'idle'].map((id) => ({ id, source: 'a', target: 'b' })),
      onNodesChange: vi.fn(), onEdgesChange: vi.fn(), onConnect: vi.fn(), onSelectionChange: vi.fn(),
      activeEdgeIds: new Set([...ids].reverse()), traversedEdgeIds: new Set(['idle']), ...extra,
    })));
    expect(renderedEdges.at(-1)?.data).toMatchObject({ traversed: true, visualState: 'static' });
    return renderedEdges.slice(0, -1).map((edge) => edge.data?.visualState);
  }
  const six = Array(6).fill('flowing');

  test('flows at most the first six active edges and runs by default', () => {
    expect(edgeStates(6)).toEqual(six);
    expect(edgeStates(7)).toEqual([...six, 'active']);
  });

  test.each([['paused', 'paused'], ['failed', 'static'], ['complete', 'static']] as const)(
    'has no flowing edges when %s', (runState, expected) => {
      expect(edgeStates(2, { runState })).toEqual([expected, expected]);
    });

  test('marks failed edges without spending the flowing limit on them', () => {
    const failedEdgeIds = new Set(['e0']);
    expect(edgeStates(7, { failedEdgeIds })).toEqual(['failed', ...six]);
    expect(edgeStates(2, { runState: 'failed', failedEdgeIds })).toEqual(['failed', 'static']);
  });
});

function findElement(predicate: (element: TestElement) => boolean) {
  const result = collectElements(container, predicate)[0];
  assert(result);
  return result;
}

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
        presets: [], currentGraphId: lab.graph.id, onSelectPreset: lab.onSelectPreset,
        onAddNode: lab.onAddNode, onOpenTransfer: vi.fn(), caseExportAvailable: false, validation: null,
      }),
      createElement(CanvasWorkspace, {
        key: lab.canvasKey, readOnly, nodes: lab.nodes, edges: lab.edges, onNodesChange: lab.onNodesChange,
        onEdgesChange: lab.onEdgesChange, onConnect: lab.onConnect, onSelectionChange: lab.setSelection,
        activeEdgeIds: lab.activeEdgeIds, traversedEdgeIds: lab.traversedEdgeIds,
      }),
    );
  }

  const render = (readOnly = false) => act(() => root.render(createElement(Lab, { readOnly })));
  render();
  return {
    get state() { return lab; },
    render,
    paletteButton: (label: string) => findElement((el) => el.tagName === 'BUTTON' && el.textContent === label),
    canvas: () => findElement((el) => el.getAttribute('data-tour-id') === 'canvas-workspace'),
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
  return { dragOver, dropEffect: dataTransfer.dropEffect };
}

describe('Lab node palette drops', () => {
  test('adds the same worker defaults as clicking at the projected canvas position', () => {
    const lab = renderLab();
    const button = lab.paletteButton('Worker');
    act(() => { button.dispatchEvent(new Event('click', { bubbles: true })); });
    const clicked = lab.state.graph.nodes.at(-1);
    assert(clicked);

    const { dragOver, dropEffect } = dragFromPalette(button, lab.canvas());
    const dropped = lab.state.graph.nodes.at(-1);
    expect(dragOver.defaultPrevented).toBe(true);
    expect(dropEffect).toBe('move');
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
    expect(screenToFlowPosition).not.toHaveBeenCalled();

    lab.render(true);
    const { dragOver, dropEffect } = dragFromPalette(lab.paletteButton('Worker'), lab.canvas());
    expect(dragOver.defaultPrevented).toBe(false);
    expect(dropEffect).toBe('none');
    expect(lab.state.graph.nodes).toHaveLength(count);
    expect(screenToFlowPosition).not.toHaveBeenCalled();
  });
});
