import './CanvasWorkspace.css';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type DragEvent as ReactDragEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from 'react';
import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useStore,
  type AriaLabelConfig,
  type Edge,
  type OnConnect,
  type OnEdgesChange,
  type OnNodesChange,
  type OnSelectionChangeFunc,
  type ReactFlowInstance,
  type XYPosition,
} from '@xyflow/react';
import { useI18n } from '../i18n';
import { formatProviderDisplay } from '../i18n/presets';
import { useTheme } from '../theme';
import { NODE_TYPES, type NodeTimingConfig, type NodeType } from '../types/graph';
import { CanvasCamera, minimapSize, type CanvasFocus } from './CanvasWorkspaceCamera';
import {
  BatonEdge, MAX_FLOWING_EDGES, edgeSemanticTone, type CanvasRunState, type EdgeVisualState,
} from './edges/BatonEdge';
import { BatonNode, type BatonFlowNode, type BatonNodeData } from './nodes/BatonNode';
import { resolveDoctorTarget, type DoctorTargets, type ProviderHealthMap } from './nodes/readiness';

const NODE_TYPES_MAP = { baton: BatonNode };
const EDGE_TYPES_MAP = { baton: BatonEdge };
export const NODE_PALETTE_MIME_TYPE = 'application/vibebaton-node';
export const NODE_PALETTE_DROP_EVENT = 'vibebaton:node-palette-drop';

// The Lab replaces its canvas when adding a node exits replay. The node change
// callback belongs to the Lab draft and survives that remount.
const pendingPaletteDrops = new WeakMap<OnNodesChange<BatonFlowNode>, {
  type: NodeType;
  position: XYPosition;
  previousNodes: BatonFlowNode[];
}>();

type WorkspaceReadiness = {
  providerHealth: ProviderHealthMap;
  doctorTargets?: DoctorTargets;
};

// The Lab inspector and editable canvas share a host snapshot across canvas remounts.
const initialReadiness: WorkspaceReadiness = {
  providerHealth: new Map([['host_native', { provider: 'host_native', ok: true, detail: '' }]]),
};
let labReadiness = initialReadiness;
const readinessListeners = new Set<() => void>();

function subscribeToReadiness(listener: () => void) {
  readinessListeners.add(listener);
  return () => { readinessListeners.delete(listener); };
}

const getLabReadiness = () => labReadiness;
const getInitialReadiness = () => initialReadiness;
const skipReadinessSubscription = () => () => {};

export function useWorkspaceReadiness(enabled = true) {
  return useSyncExternalStore(
    enabled ? subscribeToReadiness : skipReadinessSubscription,
    enabled ? getLabReadiness : getInitialReadiness,
    getInitialReadiness,
  );
}

export function updateWorkspaceReadiness(update?: (current: WorkspaceReadiness) => WorkspaceReadiness) {
  const next = update ? update(labReadiness) : initialReadiness;
  if (labReadiness === next) return;
  labReadiness = next;
  for (const listener of readinessListeners) listener();
}

export type CanvasWorkspaceProps = {
  nodes: BatonFlowNode[];
  edges: Edge[];
  liveTiming?: Pick<BatonNodeData, 'server_now' | 'now_epoch_sec'> & {
    nodeTimings: ReadonlyMap<string, NodeTimingConfig>;
  };
  onNodesChange: OnNodesChange<BatonFlowNode>;
  onEdgesChange: OnEdgesChange;
  onConnect: OnConnect;
  onSelectionChange: (sel: { nodeId: string | null; edgeId: string | null }) => void;
  activeEdgeIds: ReadonlySet<string>;
  traversedEdgeIds: ReadonlySet<string>;
  /** Active edges flow only while running (the default); paused ones turn neutral, ended ones settle. */
  runState?: CanvasRunState;
  /** Edges where the run failed; this wins over every other state. */
  failedEdgeIds?: ReadonlySet<string>;
  /** Called with the clicked node's id (live task nodes are `live-task-<taskId>`). */
  onNodeClick?: (nodeId: string) => void;
  /** Called with the clicked edge's id. */
  onEdgeClick?: (edgeId: string) => void;
  /** Called when empty canvas space is clicked. */
  onPaneClick?: () => void;
  /** No dragging, connecting, selecting or deleting; panning, zooming and clicks still work. */
  readOnly?: boolean;
  /** Read-only canvas: which nodes to keep readable. Without it the whole graph is fitted once. */
  focus?: CanvasFocus;
  /** Read-only canvas: nodes that wait for the user, marked apart from running ones on the minimap. */
  waitingNodeIds?: ReadonlySet<string>;
  children?: ReactNode;
};

/** Editing props for React Flow; without `readOnly` they are exactly what the editable canvas always used. */
export function canvasEditingProps(readOnly = false) {
  return readOnly
    ? { nodesDraggable: false, nodesConnectable: false, elementsSelectable: false, edgesFocusable: false, deleteKeyCode: null }
    : { deleteKeyCode: ['Backspace', 'Delete'] };
}

const MINIMAP_STATE_COLORS: Record<BatonNodeData['state'], string> = {
  idle: 'var(--status-idle-border)',
  active: 'var(--status-progress)',
  retrying: 'var(--status-progress)',
  escalated: 'var(--status-progress)',
  // Done is copper here as on the nodes themselves: green is kept for verified evidence.
  passed: 'var(--decor-tier)',
  failed: 'var(--status-failed)',
};

/** The live graph's minimap: node states in their status colours, smaller on a narrow canvas. */
function RunMiniMap({ waitingNodeIds }: { waitingNodeIds?: ReadonlySet<string> }) {
  const width = useStore((state) => state.width);
  return (
    <MiniMap<BatonFlowNode>
      nodeColor={(node) => waitingNodeIds?.has(node.id) ? 'var(--status-waiting)' : MINIMAP_STATE_COLORS[node.data.state]}
      nodeBorderRadius={8}
      // Steps outside the visible part keep their colour; the outline shows what is visible.
      maskColor="color-mix(in srgb, var(--canvas-bg) 40%, transparent)"
      maskStrokeColor="var(--muted-foreground)"
      maskStrokeWidth={1}
      style={minimapSize(width)}
      pannable
    />
  );
}

type KeyActivateTarget = {
  tagName?: string;
  getAttribute?: (name: string) => string | null;
  closest?: (selector: string) => unknown;
};

/** Node ID activated when Enter or Space is pressed directly on a focused `.react-flow__node`. */
export function resolveActivatedNodeId(event: {
  key: string;
  defaultPrevented?: boolean;
  altKey?: boolean;
  ctrlKey?: boolean;
  metaKey?: boolean;
  target: unknown;
}): string | null {
  if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return null;
  if (event.key !== 'Enter' && event.key !== ' ') return null;
  const target = event.target as KeyActivateTarget | null;
  if (!target || target.closest?.('.react-flow__node') !== target) return null;
  if (['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'A'].includes((target.tagName ?? '').toUpperCase())) return null;
  const nodeId = target.getAttribute?.('data-id');
  return nodeId?.trim() ? nodeId : null;
}

export function useReadinessTime(providerHealth: ProviderHealthMap | undefined) {
  const [readinessTime, setReadinessTime] = useState(Date.now);

  useEffect(() => {
    if (!providerHealth) return;
    const health = providerHealth;
    let timer: ReturnType<typeof setTimeout> | undefined;

    function updateTime() {
      const now = Date.now();
      setReadinessTime(now);
      let nextExpiry = Infinity;
      for (const { cooldown_until = 0 } of health.values()) {
        const expiry = cooldown_until * 1000;
        if (expiry > now) nextExpiry = Math.min(nextExpiry, expiry);
      }
      if (nextExpiry !== Infinity) {
        timer = setTimeout(updateTime, Math.min(Math.ceil(nextExpiry - now), 2_147_483_647));
      }
    }

    updateTime();
    return () => clearTimeout(timer);
  }, [providerHealth]);

  return readinessTime;
}

/** Compares plain objects and arrays by content, and everything else (functions, sets, ...) by identity. */
function sameContent(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (typeof a !== 'object' || typeof b !== 'object' || !a || !b) return false;
  const prototype = Object.getPrototypeOf(a);
  if (prototype !== Object.getPrototypeOf(b) || ![Object.prototype, Array.prototype].includes(prototype)) return false;
  const keys = Reflect.ownKeys(a);
  return keys.length === Reflect.ownKeys(b).length
    && keys.every((key) => Object.hasOwn(b, key) && sameContent(Reflect.get(a, key), Reflect.get(b, key)));
}

/** Keeps the elements last committed whose content is unchanged, because React Flow redraws every new object. */
function useUnchanged<T extends { id: string }>(next: T[], enabled: boolean): T[] {
  const committed = useRef<T[]>([]);
  const shown = useMemo(() => {
    if (!enabled) return next;
    const previous = new Map(committed.current.map((item) => [item.id, item]));
    const items = next.map((item) => sameContent(previous.get(item.id), item) ? previous.get(item.id)! : item);
    return sameContent(committed.current, items) ? committed.current : items;
  }, [next, enabled]);
  useLayoutEffect(() => { committed.current = shown; }, [shown]);
  return shown;
}

const clickHandler = (onClick?: (id: string) => void) => onClick && ((_event: unknown, { id }: { id: string }) => onClick(id));

export function CanvasWorkspace({
  nodes,
  edges,
  liveTiming,
  onNodesChange,
  onEdgesChange,
  onConnect,
  onSelectionChange,
  activeEdgeIds,
  traversedEdgeIds,
  runState = 'running',
  failedEdgeIds,
  onNodeClick,
  onEdgeClick,
  onPaneClick,
  readOnly,
  focus,
  waitingNodeIds,
  children,
}: CanvasWorkspaceProps) {
  const { theme } = useTheme();
  const { messages } = useI18n();
  const ariaLabels = useMemo<Partial<AriaLabelConfig>>(() => {
    const { nodeHelp, ...labels } = messages.canvas;
    return {
      'controls.ariaLabel': labels.controls,
      'controls.zoomIn.ariaLabel': labels.zoomIn,
      'controls.zoomOut.ariaLabel': labels.zoomOut,
      'controls.fitView.ariaLabel': labels.fitView,
      'controls.interactive.ariaLabel': labels.interactive,
      'minimap.ariaLabel': labels.minimap,
      ...(readOnly ? { 'node.a11yDescription.default': nodeHelp, 'node.a11yDescription.keyboardDisabled': nodeHelp } : {}),
    };
  }, [messages, readOnly]);
  // 用户拖动、缩放或用键盘走过节点之后，镜头不再自己移动。
  const cameraHeld = useRef(false);
  const holdCamera = focus ? () => { cameraHeld.current = true; } : undefined;
  const { providerHealth, doctorTargets } = useWorkspaceReadiness(!readOnly);
  const readinessTime = useReadinessTime(readOnly ? undefined : providerHealth);
  const reactFlowInstance = useRef<ReactFlowInstance<BatonFlowNode> | null>(null);
  // React Flow drops a size its controlled nodes do not carry; a focused canvas keeps it for the camera and minimap.
  const [sizes, setSizes] = useState<ReadonlyMap<string, BatonFlowNode['measured']>>(() => new Map());
  const keepSizes = useCallback<OnNodesChange<BatonFlowNode>>((changes) => {
    onNodesChange(changes);
    const measured = changes.flatMap((change) => change.type === 'dimensions' ? [[change.id, change.dimensions] as const] : []);
    if (measured.length) setSizes((current) => new Map([...current, ...measured]));
  }, [onNodesChange]);

  const styledNodes = useUnchanged(useMemo(() => nodes.map((node) => {
    const timing = liveTiming?.nodeTimings.get(node.id);
    return {
      ...node,
      measured: sizes.get(node.id) ?? node.measured,
      data: {
        ...node.data,
        ...(timing && { ...timing, server_now: liveTiming?.server_now, now_epoch_sec: liveTiming?.now_epoch_sec }),
        showReadiness: !readOnly,
        ...(!readOnly
          && { providerHealth, readinessTime, readinessProvider: resolveDoctorTarget(node.data, doctorTargets).provider }),
        // Names can be registered after a card was drawn; carrying them makes the next snapshot redraw that card.
        providerNames: [node.data.provider, node.data.reviewer_provider].map((id) => id && formatProviderDisplay(id)),
      },
    };
  }), [nodes, sizes, liveTiming, readOnly, providerHealth, doctorTargets, readinessTime]), Boolean(readOnly && focus));

  useLayoutEffect(() => {
    const drop = pendingPaletteDrops.get(onNodesChange);
    if (!drop || drop.previousNodes === nodes) return;
    pendingPaletteDrops.delete(onNodesChange);
    const added = nodes.at(-1);
    if (!readOnly && added?.data.nodeType === drop.type) {
      onNodesChange([{ type: 'position', id: added.id, position: drop.position }]);
    }
  }, [nodes, onNodesChange, readOnly]);

  const styledEdges = useUnchanged(useMemo(() => {
    let flowing = 0;
    return edges.map((edge) => {
      const active = activeEdgeIds.has(edge.id);
      let visualState: EdgeVisualState = 'static';
      if (failedEdgeIds?.has(edge.id)) visualState = 'failed';
      else if (active && runState === 'paused') visualState = 'paused';
      else if (active && runState === 'running') visualState = flowing++ < MAX_FLOWING_EDGES ? 'flowing' : 'active';
      return {
        ...edge,
        type: 'baton',
        animated: false,
        data: {
          ...edge.data,
          active,
          traversed: traversedEdgeIds.has(edge.id),
          semanticTone: edgeSemanticTone(edge.sourceHandle),
          visualState,
        },
      };
    });
  }, [edges, activeEdgeIds, traversedEdgeIds, runState, failedEdgeIds]), Boolean(readOnly && focus));

  const handleConnect = useCallback<OnConnect>((connection) => {
    const { source, sourceHandle, target, targetHandle } = connection;
    const edge = {
      ...connection,
      id: `e_${source}_${sourceHandle ?? 'out'}_${target}`,
      targetHandle: targetHandle ?? 'in',
    };
    onConnect(edge);
  }, [onConnect]);

  const handleSelectionChange = useCallback<OnSelectionChangeFunc<BatonFlowNode>>(({ nodes, edges }) => {
    onSelectionChange({ nodeId: nodes[0]?.id ?? null, edgeId: edges[0]?.id ?? null });
  }, [onSelectionChange]);

  const handleNodeClick = useMemo(() => clickHandler(onNodeClick), [onNodeClick]);
  const handleEdgeClick = useMemo(() => clickHandler(onEdgeClick), [onEdgeClick]);

  const handleCanvasKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    const nodeId = resolveActivatedNodeId(event);
    if (!nodeId || !onNodeClick) return;
    event.preventDefault();
    onNodeClick(nodeId);
  }, [onNodeClick]);

  const handleInit = useCallback((instance: ReactFlowInstance<BatonFlowNode>) => {
    reactFlowInstance.current = instance;
  }, []);

  function handleDragOver(event: ReactDragEvent<HTMLDivElement>) {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
  }

  function handleDrop(event: ReactDragEvent<HTMLDivElement>) {
    event.preventDefault();
    const payload = event.dataTransfer.getData(NODE_PALETTE_MIME_TYPE);
    const type = NODE_TYPES.find((nodeType) => nodeType === payload);
    const lab = event.currentTarget.closest('.lab-host');
    if (!type || !lab) return;

    const point = { x: event.clientX, y: event.clientY };
    const position = reactFlowInstance.current?.screenToFlowPosition(point) ?? point;
    pendingPaletteDrops.set(onNodesChange, { type, position, previousNodes: nodes });
    // The sidebar handles this with the same add action as a palette click.
    const handled = !lab.dispatchEvent(new CustomEvent<NodeType>(NODE_PALETTE_DROP_EVENT, {
      detail: type,
      cancelable: true,
    }));
    if (!handled) pendingPaletteDrops.delete(onNodesChange);
  }

  return (
    <ReactFlowProvider>
      <div
        className="canvas-workspace"
        data-tour-id="canvas-workspace"
        onKeyDown={onNodeClick ? handleCanvasKeyDown : undefined}
        onFocus={holdCamera && ((event) => {
          if (event.target.matches('.react-flow__node:focus-visible')) holdCamera();
        })}
        onPointerDown={holdCamera && ((event) => {
          if ((event.target as Element).closest('.react-flow__minimap')) holdCamera();
        })}
        onDragOver={readOnly ? undefined : handleDragOver}
        onDrop={readOnly ? undefined : handleDrop}
      >
        <ReactFlow<BatonFlowNode>
          nodes={styledNodes}
          edges={styledEdges}
          nodeTypes={NODE_TYPES_MAP}
          edgeTypes={EDGE_TYPES_MAP}
          colorMode={theme}
          // A long plan in a narrow window needs less than 0.2 to be shown whole.
          minZoom={focus ? 0.05 : 0.2}
          fitView={!focus}
          fitViewOptions={{ padding: 0.22, minZoom: 0.2 }}
          ariaLabelConfig={ariaLabels}
          // Moves made by the camera and the control buttons carry no event.
          onMoveStart={holdCamera && ((event) => { if (event) holdCamera(); })}
          {...canvasEditingProps(readOnly)}
          onInit={handleInit}
          onNodesChange={focus ? keepSizes : onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={handleConnect}
          onSelectionChange={handleSelectionChange}
          onNodeClick={handleNodeClick}
          onEdgeClick={handleEdgeClick}
          onPaneClick={onPaneClick}
        >
          <Background variant={BackgroundVariant.Dots} gap={22} size={1.5} color="var(--canvas-dot)" />
          <Controls showInteractive={!readOnly} onZoomIn={holdCamera} onZoomOut={holdCamera} onFitView={holdCamera}
            fitViewOptions={focus ? { padding: 0.06 } : undefined}>
            {focus ? <CanvasCamera focus={focus} held={cameraHeld} /> : null}
          </Controls>
          {readOnly ? <RunMiniMap waitingNodeIds={waitingNodeIds} /> : (
            <MiniMap<BatonFlowNode>
              nodeColor={({ data }) => data.state === 'idle' ? 'var(--muted-foreground)' : MINIMAP_STATE_COLORS[data.state]}
              nodeBorderRadius={8}
            />
          )}
          {children}
        </ReactFlow>
      </div>
    </ReactFlowProvider>
  );
}
