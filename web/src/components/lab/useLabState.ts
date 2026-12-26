import { useCallback, useEffect, useEffectEvent, useMemo, useReducer, useRef, useState } from 'react';
import { addEdge, useEdgesState, useNodesState, type OnConnect } from '@xyflow/react';
import type { BatonApiClient, ApiMode, GraphValidateReviewSeparation } from '../../api/client';
import { starter_2tier } from '../../data/presets';
import { buildOfficialStage1Case, caseSummaryPill, OFFICIAL_STAGE1_CASE_ID, SAVED_CASES_KEY, readSavedCases, writeSavedCases } from '../../engine/caseReplay';
import { caseReplayReducer, createCaseReplayState } from '../../engine/caseReplayState';
import { flowToGraph, graphToFlow } from '../../engine/flowAdapter';
import { deriveStates, stepIntervalMs } from '../../engine/playback';
import { detectScenarioSupport } from '../../engine/scenarioSupport';
import { decodeRecipeHash } from '../../engine/shareUrl';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { translatePresetText } from '../../i18n/presets';
import type { BatonCaseBundle, GraphTraceEvent, GraphValidationResult, NodeType, PresetItem, Scenario, WorkflowGraph, WorkflowNode } from '../../types/graph';
import type { QuickStartStepId } from '../QuickStartModal';
import { readPaneWidths, writePaneWidths } from '../splitPane';
import { resolveAvailableTourSteps, tourSelector, type TourStep } from '../tour/tourSteps';
import type { EdgePatch, NodePatch } from '../types';

export type LabClient = Pick<BatonApiClient,
  'mode' | 'health' | 'listPresets' | 'getPreset' | 'validate' | 'simulate' | 'getRoles' | 'doctorRole'>;

export type LabReviewSeparation = GraphValidateReviewSeparation | { evaluated: false };

const NODE_REVIEW_SEPARATION = Symbol('vibebaton.reviewSeparation');

type ReviewSeparationNode = WorkflowNode & {
  [NODE_REVIEW_SEPARATION]?: LabReviewSeparation;
};

/** Attach display-only evaluation state to node copies without changing serialized graph data. */
function withNodeReviewSeparation(graph: WorkflowGraph, reviewSeparation: LabReviewSeparation): WorkflowGraph {
  return {
    ...graph,
    nodes: graph.nodes.map((node) => {
      const displayNode = { ...node };
      Object.defineProperty(displayNode, NODE_REVIEW_SEPARATION, {
        value: reviewSeparation,
        enumerable: false,
        configurable: true,
      });
      return displayNode;
    }),
  };
}

/** Read the evaluation state carried by a node from useLabState's returned graph. */
export function reviewSeparationForNode(node: WorkflowNode): LabReviewSeparation | undefined {
  return (node as ReviewSeparationNode)[NODE_REVIEW_SEPARATION];
}

export interface LabStateOptions {
  client: LabClient;
  active: boolean;
  locale: Locale;
  apiMode: ApiMode | null;
  sharedRecipeHash?: string | null;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

type TransferModalKind = 'import' | 'export-recipe' | null;
const starter = graphToFlow(starter_2tier);
const initialCanvasJson = JSON.stringify(flowToGraph(starter_2tier, starter.nodes, starter.edges));
const emptySelection: { nodeId: string | null; edgeId: string | null } = { nodeId: null, edgeId: null };
const emptyTrace: GraphTraceEvent[] = [];
const GUIDE_DISMISSED_KEY = 'vibebaton.quickstartDismissed';
type WorkspacePane = 'canvas' | 'sidebar' | 'inspector';

function readGuideDismissed(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    return window.localStorage.getItem(GUIDE_DISMISSED_KEY) === '1';
  } catch {
    return false;
  }
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

function newWorkflowNode(type: NodeType, nodes: WorkflowNode[], defaultLabel?: string): WorkflowNode {
  const idPrefix = type.replace('_node', '');
  const label = defaultLabel ?? idPrefix;
  const count = nodes.length;
  const ids = new Set(nodes.map(({ id }) => id));
  let number = count + 1;
  while (ids.has(`${idPrefix}_${number}`)) number += 1;

  const config: NonNullable<WorkflowNode['config']> = {};
  if (type === 'gate_node' || type === 'reviewer_node') config.max_loops = 2;
  if (type === 'worker_node' || type === 'planner_node') {
    const { provider, model } = nodes.find((node) => node.type === type)?.config ?? {};
    if (typeof provider === 'string') config.provider = provider;
    if (typeof model === 'string') config.model = model;
  }

  const offset = 120 + 40 * count;
  return { id: `${idPrefix}_${number}`, type, label, position: { x: offset, y: offset }, config };
}

export function useLabState({ client, apiMode, active, locale, sharedRecipeHash, onToast }: LabStateOptions) {
  const messages = MESSAGES[locale];
  const latestPresetRequest = useRef(0);
  const [presets, setPresets] = useState<PresetItem[]>([]);
  const [baseGraph, setBaseGraph] = useState<WorkflowGraph>(starter_2tier);
  const [nodes, setNodes, onNodesChange] = useNodesState(starter.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(starter.edges);
  const [selection, setSelection] = useState(emptySelection);
  const [pane, setPane] = useState<WorkspacePane>('canvas');
  const [paneWidths, setPaneWidths] = useState(readPaneWidths);
  const [canvasKey, setCanvasKey] = useState(0);
  const [scenario, setScenario] = useState<Scenario>('happy_path');
  const [transferModal, setTransferModal] = useState<TransferModalKind>(null);
  const closeTransfer = useCallback(() => setTransferModal(null), []);
  const [caseReplay, dispatchCaseReplay] = useReducer(
    caseReplayReducer, undefined, () => createCaseReplayState(readSavedCases()),
  );
  const { activeCaseId, savedCases, replayActive } = caseReplay;
  const savedCase = savedCases.find(({ case_id }) => case_id === activeCaseId);
  const activeCase = useMemo(() => savedCase ?? buildOfficialStage1Case(locale), [savedCase, locale]);
  const lastSavedCases = useRef(savedCases);
  useEffect(() => {
    const reload = (event: StorageEvent) => {
      if (event.key !== SAVED_CASES_KEY) return;
      const cases = readSavedCases();
      lastSavedCases.current = cases;
      dispatchCaseReplay({ type: 'saved_cases_changed', cases });
    };
    window.addEventListener?.('storage', reload);
    return () => window.removeEventListener?.('storage', reload);
  }, []);
  const canvasBeforeReplay = useRef<WorkflowGraph | null>(null);
  const pendingAutoPlayRef = useRef(false);
  const [dontShowGuide, setDontShowGuide] = useState(readGuideDismissed);
  const [guideOpen, setGuideOpen] = useState<boolean>(
    () => !sharedRecipeHash && !dontShowGuide,
  );
  const [tourState, setTourState] = useState<{ open: boolean; stepIndex: number; steps: TourStep[] }>({
    open: false,
    stepIndex: 0,
    steps: [],
  });
  const [completedGuideSteps, setCompletedGuideSteps] = useState<Set<QuickStartStepId>>(() => new Set());
  const [playbackRunning, setPlaybackRunning] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [checkedGraph, setCheckedGraph] = useState<{
    structure: string;
    result: GraphValidationResult;
  } | null>(null);
  const [reviewSeparation, setReviewSeparation] = useState<LabReviewSeparation>({ evaluated: false });
  const [simulation, setSimulation] = useState<{
    validation: GraphValidationResult;
    scenario: Scenario;
    trace: GraphTraceEvent[];
  } | null>(null);
  const graph = useMemo(() => flowToGraph(baseGraph, nodes, edges), [baseGraph, nodes, edges]);
  const displayGraph = useMemo(
    () => withNodeReviewSeparation(graph, reviewSeparation),
    [graph, reviewSeparation],
  );
  const scenarioSupport = useMemo(() => detectScenarioSupport(graph), [graph]);
  const canvasDirty = transferModal === 'import'
    && JSON.stringify(canvasBeforeReplay.current ?? graph) !== initialCanvasJson;
  const isCustomCaseActive = activeCaseId !== OFFICIAL_STAGE1_CASE_ID;
  const replayCaseLabel = isCustomCaseActive
    ? `${messages.transfer.playback.startPrefix}${activeCase.title}`
    : messages.playback.replayButton;
  const summaryPill = caseSummaryPill(activeCase, locale);
  // Only workflow changes invalidate playback. Layout edits still go into exports.
  const structure = useMemo(() => JSON.stringify({
    ...graph,
    nodes: graph.nodes.map(({ position, ...node }) => node),
  }), [graph]);
  const getGraph = useEffectEvent(() => graph);
  const validation = checkedGraph?.structure === structure ? checkedGraph.result : null;
  const trace = replayActive ? activeCase.trace
    : simulation?.validation === validation && simulation.scenario === scenario ? simulation.trace : emptyTrace;
  const stepCount = trace.length;
  const stepIndex = Math.min(caseReplay.stepIndex, stepCount);
  const playing = active && playbackRunning && stepIndex < stepCount;
  const resetPlayback = useCallback(() => {
    dispatchCaseReplay({ type: 'set_step', stepIndex: 0 });
    setPlaybackRunning(false);
  }, []);

  useEffect(() => {
    dispatchCaseReplay({ type: 'locale_changed', locale });
  }, [locale]);

  useEffect(() => {
    if (lastSavedCases.current === savedCases) return;
    writeSavedCases(savedCases);
    lastSavedCases.current = savedCases;
  }, [savedCases]);

  useEffect(() => {
    writePaneWidths(paneWidths);
  }, [paneWidths]);

  useEffect(() => {
    if (apiMode === null) return;
    let current = true;
    void client.listPresets().then(
      (items) => { if (current) setPresets(items); },
      (error) => { if (current) onToast(errorMessage(error), 'err'); },
    );
    return () => { current = false; };
  }, [client, apiMode, onToast]);

  useEffect(() => {
    if (apiMode === null) return;
    let active = true;
    setCheckedGraph(null);
    setReviewSeparation({ evaluated: false });
    const timer = setTimeout(async () => {
      try {
        const result = apiMode === 'demo'
          ? await client.validate(getGraph())
          : await client.validate(getGraph(), true);
        if (!active) return;
        setCheckedGraph({ structure, result });
        setReviewSeparation(apiMode === 'demo'
          ? { evaluated: false }
          : result.review_separation ?? { evaluated: false });
      } catch (error) {
        if (active) onToast(errorMessage(error), 'err');
      }
    }, 300);

    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [client, apiMode, onToast, structure]);

  const lastRecipeHash = useRef<string | null>(null);
  const loadSharedHash = useEffectEvent(() => {
    if (!active || lastRecipeHash.current === sharedRecipeHash) return;
    lastRecipeHash.current = sharedRecipeHash ?? null;
    if (!sharedRecipeHash) return;
    const decoded = decodeRecipeHash(sharedRecipeHash);
    if (!decoded) return;
    if ('error' in decoded) {
      onToast(decoded.broken ? messages.transfer.importModal.errors.brokenLink : messages.toasts.invalidShared(decoded.error), 'err');
      return;
    }
    latestPresetRequest.current += 1;
    setGuideOpen(false);
    leaveReplay(decoded.graph);
    onToast(messages.toasts.loadedShared(translatePresetText(decoded.graph.name, locale)));
  });

  useEffect(() => {
    loadSharedHash();
  }, [active, sharedRecipeHash]);

  useEffect(() => {
    setSimulation(null);
    if (replayActive) return;
    resetPlayback();
    if (!validation?.valid) return;
    let active = true;
    const validGraph = validation;

    async function simulate() {
      try {
        const result = await client.simulate(getGraph(), scenario);
        if (!active) return;
        setSimulation({ validation: validGraph, scenario, trace: result.trace });
        if (pendingAutoPlayRef.current) {
          pendingAutoPlayRef.current = false;
          dispatchCaseReplay({ type: 'set_step', stepIndex: result.trace.length > 0 ? 1 : 0 });
          setPlaybackRunning(result.trace.length > 0);
        }
      } catch (error) {
        if (active) onToast(errorMessage(error), 'err');
      }
    }

    void simulate();
    return () => { active = false; };
  }, [client, onToast, replayActive, resetPlayback, scenario, validation]);

  const advancePlayback = useEffectEvent(() => {
    if (!playing) return;
    const next = stepIndex + 1;
    dispatchCaseReplay({ type: 'set_step', stepIndex: next });
    if (next === stepCount) setPlaybackRunning(false);
  });

  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(() => advancePlayback(), stepIntervalMs(speed));
    return () => clearInterval(timer);
  }, [canvasKey, playing, speed, stepCount]);

  const simDerived = useMemo(
    () => deriveStates(graph, trace, trace[stepIndex - 1]?.seq ?? -1),
    [graph, trace, stepIndex],
  );
  const { nodeStates, activeEdgeIds, traversedEdgeIds, currentEvent } = simDerived;

  useEffect(() => {
    setNodes((current) => {
      let changed = false;
      const next = current.map((node) => {
        const state = nodeStates[node.id] ?? 'idle';
        if (node.data.state === state) return node;
        changed = true;
        return { ...node, data: { ...node.data, state } };
      });
      return changed ? next : current;
    });
  }, [nodeStates, setNodes]);

  function replaceGraph(nextGraph: WorkflowGraph) {
    const flow = graphToFlow(nextGraph);
    setBaseGraph(nextGraph);
    setNodes(flow.nodes);
    setEdges(flow.edges);
    setSelection(emptySelection);
    setCanvasKey((key) => key + 1);
  }

  function leaveReplay(nextGraph = canvasBeforeReplay.current) {
    canvasBeforeReplay.current = null;
    pendingAutoPlayRef.current = false;
    dispatchCaseReplay({ type: 'stop_replay' });
    setPlaybackRunning(false);
    if (nextGraph) replaceGraph(nextGraph);
  }

  function showReplayCase(bundle: BatonCaseBundle) {
    latestPresetRequest.current += 1;
    pendingAutoPlayRef.current = false;
    canvasBeforeReplay.current ??= graph;
    replaceGraph(bundle.graph);
    setPlaybackRunning(true);
    setPane('canvas');
  }

  function handleLoadCase(bundle: BatonCaseBundle) {
    if (bundle.case_id === OFFICIAL_STAGE1_CASE_ID) {
      handleSelectReplayCase(OFFICIAL_STAGE1_CASE_ID);
      return;
    }
    showReplayCase(bundle);
    dispatchCaseReplay({ type: 'load_case', bundle });
  }

  function handleSelectReplayCase(caseId: string) {
    const bundle = caseId === OFFICIAL_STAGE1_CASE_ID
      ? (isCustomCaseActive ? buildOfficialStage1Case(locale) : activeCase)
      : savedCases.find(({ case_id }) => case_id === caseId);
    if (!bundle) return;
    showReplayCase(bundle);
    dispatchCaseReplay({ type: 'select_case', caseId });
  }

  async function onSelectPreset(id: string, previewScenario?: Scenario) {
    const request = ++latestPresetRequest.current;
    try {
      const preset = await client.getPreset(id);
      if (request !== latestPresetRequest.current) return;
      leaveReplay(preset);
      if (previewScenario) {
        pendingAutoPlayRef.current = true;
        setScenario(previewScenario);
        setPane('canvas');
      }
    } catch (error) {
      if (request === latestPresetRequest.current) onToast(errorMessage(error), 'err');
    }
  }

  function onAddNode(type: NodeType) {
    const editableGraph = canvasBeforeReplay.current ?? graph;
    const node = newWorkflowNode(type, editableGraph.nodes, messages.nodeTypes[type]);
    const nextGraph = { ...editableGraph, nodes: [...editableGraph.nodes, node] };

    if (replayActive) {
      leaveReplay(nextGraph);
      return;
    }
    const flow = graphToFlow({ ...graph, nodes: [node], edges: [] });
    setBaseGraph(nextGraph);
    setNodes((current) => [...current, ...flow.nodes]);
  }

  function handleApplyRecipe(imported: WorkflowGraph) {
    latestPresetRequest.current += 1;
    leaveReplay(imported);
    onToast(messages.toasts.imported(translatePresetText(imported.name, locale)));
  }

  function onScenarioSelect(nextScenario: Scenario) {
    leaveReplay();
    setScenario(nextScenario);
  }

  function onToggleReplay() {
    if (replayActive) {
      leaveReplay();
      return;
    }
    showReplayCase(activeCase);
    dispatchCaseReplay({ type: 'start_replay' });
    if (!isCustomCaseActive) onToast(messages.toasts.replayLoaded);
  }

  function onUpdateNode(id: string, patch: NodePatch) {
    setNodes((current) => current.map((node) => node.id === id
      ? { ...node, data: { ...node.data, ...patch, label: patch.label ?? node.data.label } }
      : node));
  }

  function onUpdateEdge(id: string, patch: EdgePatch) {
    const { max_loops, ...handles } = patch;
    setEdges((current) => current.map((edge) => {
      if (edge.id !== id) return edge;
      const updated = { ...edge, ...handles };
      if ('max_loops' in patch) updated.data = { ...edge.data, max_loops };
      const { sourceHandle } = updated;
      updated.label = sourceHandle === 'out' || sourceHandle === 'dag' ? undefined : sourceHandle;
      return updated;
    }));
  }

  const onConnect = useCallback<OnConnect>((connection) => {
    setEdges((current) => {
      // The workspace ID is shared by connections that only differ by target handle.
      if ('id' in connection && current.some(({ id }) => id === connection.id)) return current;
      return addEdge(connection, current);
    });
  }, [setEdges]);

  function onPlayPause() {
    if (!playing && stepIndex >= stepCount) dispatchCaseReplay({ type: 'set_step', stepIndex: 0 });
    setPlaybackRunning(!playing && stepCount > 0);
  }

  function onJumpToStep(index: number) {
    dispatchCaseReplay({ type: 'set_step', stepIndex: Math.min(Math.max(index, 0), stepCount) });
    setPlaybackRunning(false);
  }

  const handleGlobalKeyDown = useEffectEvent((event: KeyboardEvent) => {
    if (!active || stepCount === 0 || tourState.open) return;
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    if (document.querySelector('dialog[open]')) return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest('input, textarea, select, [contenteditable="true"]')) return;

    if (event.key === ' ') {
      if (target?.closest('button, a, [role="button"], [role="tab"], [role="switch"]')) return;
      event.preventDefault();
      onPlayPause();
    } else if (event.key === 'ArrowRight') {
      if (target?.closest('[role="tablist"], .react-flow__node.selected')) return;
      if (stepIndex < stepCount) {
        event.preventDefault();
        onJumpToStep(stepIndex + 1);
      }
    } else if (event.key === 'ArrowLeft') {
      if (target?.closest('[role="tablist"], .react-flow__node.selected')) return;
      if (stepIndex > 0) {
        event.preventDefault();
        onJumpToStep(stepIndex - 1);
      }
    }
  });

  useEffect(() => {
    if (!active || typeof window === 'undefined') return;
    window.addEventListener?.('keydown', handleGlobalKeyDown);
    return () => window.removeEventListener?.('keydown', handleGlobalKeyDown);
  }, [active]);

  function onDontShowGuideChange(next: boolean) {
    setDontShowGuide(next);
    if (typeof window !== 'undefined') {
      try {
        if (next) {
          window.localStorage.setItem(GUIDE_DISMISSED_KEY, '1');
        } else {
          window.localStorage.removeItem(GUIDE_DISMISSED_KEY);
        }
      } catch {
        // Ignore storage errors in restricted contexts.
      }
    }
  }

  function markGuideStep(step: QuickStartStepId) {
    setCompletedGuideSteps((current) => {
      if (current.has(step)) return current;
      const next = new Set(current);
      next.add(step);
      return next;
    });
  }

  function onStartTour() {
    const steps = resolveAvailableTourSteps(
      apiMode ?? 'demo',
      false,
      (id) => document.querySelector(tourSelector(id)) !== null,
    );
    setGuideOpen(false);
    setTourState({ open: steps.length > 0, stepIndex: 0, steps });
  }

  function onRequirePane(requiredPane: TourStep['requiredPane'], tab: TourStep['requiredInspectorTab']) {
    if (requiredPane) setPane(requiredPane);
    if (tab === 'live') {
      // RightInspector owns the tab state, so use the same selection path as a user click.
      const liveTab = document.querySelector<HTMLButtonElement>(tourSelector('inspector-live-tab'));
      if (liveTab?.getAttribute('aria-selected') === 'false') liveTab.click();
    }
  }

  const onCloseTour = useCallback(() => {
    setTourState((current) => ({ ...current, open: false }));
  }, []);

  function onGuideTryStarter() {
    markGuideStep('starter');
    latestPresetRequest.current += 1;
    setScenario('happy_path');
    setGuideOpen(false);
    const editableGraph = canvasBeforeReplay.current ?? graph;
    if (replayActive || editableGraph.id !== starter_2tier.id) {
      leaveReplay(editableGraph.id === starter_2tier.id ? editableGraph : starter_2tier);
      pendingAutoPlayRef.current = true;
      return;
    }
    if (simulation?.scenario === 'happy_path' && simulation.trace.length > 0) {
      dispatchCaseReplay({ type: 'set_step', stepIndex: 1 });
      setPlaybackRunning(true);
    } else {
      pendingAutoPlayRef.current = true;
    }
  }

  function onGuideWatchReplay() {
    markGuideStep('replay');
    setGuideOpen(false);
    if (!replayActive || isCustomCaseActive) {
      handleSelectReplayCase(OFFICIAL_STAGE1_CASE_ID);
      onToast(messages.toasts.replayLoaded);
    }
    dispatchCaseReplay({ type: 'start_replay' });
    setPlaybackRunning(true);
  }

  function onGuideInspectWorker() {
    markGuideStep('inspect');
    setGuideOpen(false);
    const targetNode = nodes.find((node) => node.data.nodeType === 'worker_node') ?? nodes[0];
    if (!targetNode) return;
    setNodes((current) => current.map((node) => ({ ...node, selected: node.id === targetNode.id })));
    setSelection({ nodeId: targetNode.id, edgeId: null });
    setPane('inspector');
  }

  return {
    graph: displayGraph, presets, nodes, edges, onNodesChange, onEdgesChange, onConnect, onSelectPreset, onAddNode,
    selection, setSelection, pane, setPane, paneWidths, setPaneWidths, canvasKey, onUpdateNode, onUpdateEdge,
    activeEdgeIds, traversedEdgeIds, currentEvent, validation, reviewSeparation, trace, scenario, onScenarioSelect,
    scenarioSupport, onSwitchPresetScenario: onSelectPreset,
    replayActive, onToggleReplay, leaveReplay, activeCaseId, activeCase, savedCases, isCustomCaseActive,
    replayCaseLabel, summaryPill, handleSelectReplayCase, handleLoadCase,
    playing, onPlayPause, stepIndex, stepCount, onJumpToStep, resetPlayback, speed, setSpeed,
    transferModal, setTransferModal, closeTransfer, handleApplyRecipe, canvasDirty,
    guideOpen, setGuideOpen, completedGuideSteps, dontShowGuide, onDontShowGuideChange,
    onGuideTryStarter, onGuideWatchReplay, onGuideInspectWorker, onStartTour, tourState, setTourState, onCloseTour, onRequirePane,
  };
}
