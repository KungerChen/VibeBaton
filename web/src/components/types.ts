import type { ReactNode } from 'react';
import type { ApiMode, BatonApiClient } from '../api/client';
import type {
  DoctorRoleResult,
  GraphTraceEvent,
  GraphValidationResult,
  LiveRunSnapshot,
  NodeType,
  PresetItem,
  RunListItem,
  Scenario,
  WorkflowGraph,
} from '../types/graph';
import type { DoctorTargets, ModelPinFields } from './nodes/readiness';
import type { TransferModalKind } from './RecipeTransferModals';

export interface LeftSidebarProps {
  presets: PresetItem[];
  currentGraphId: string;
  onSelectPreset(id: string): void;
  onAddNode(type: NodeType): void;
  onOpenTransfer(kind: TransferModalKind): void;
  caseExportAvailable: boolean;
  validation: GraphValidationResult | null;
}

export interface PlaybackBarProps {
  scenario: Scenario;
  onScenarioChange(s: Scenario): void;
  replayActive?: boolean;
  onToggleReplay?: () => void;
  onExitReplay?: () => void;
  liveViewActive?: boolean;
  liveRunId?: string | null;
  onExitLiveView?: () => void;
  activeCaseId: string;
  activeCaseTitle: string;
  isCustomCaseActive: boolean;
  replayCaseLabel: string;
  savedCases: Array<{ case_id: string; title: string }>;
  summaryPill?: string | null;
  onSelectReplayCase(caseId: string): void;
  onImportCaseRequest(): void;
  onResetTutorialCase(): void;
  playing: boolean;
  onPlayPause(): void;
  onStepBack?(): void;
  onStep(): void;
  onReset(): void;
  speed: number;
  onSpeedChange(s: number): void;
  stepIndex: number;
  stepCount: number;
  currentEvent: GraphTraceEvent | null;
  disabled?: boolean;
}

export type NodePatch = ModelPinFields & {
  label?: string;
  role?: string;
  provider?: string;
  model?: string;
  max_loops?: number;
};

export type EdgePatch = {
  sourceHandle?: string;
  targetHandle?: string;
  max_loops?: number;
};

export interface LabInspectorProps {
  mode: ApiMode;
  client: Pick<BatonApiClient, 'health' | 'listPresets' | 'getRoles' | 'doctorRole'>;
  graph: WorkflowGraph;
  selectedNodeId: string | null;
  selectedEdgeId: string | null;
  onUpdateNode(id: string, patch: NodePatch): void;
  onUpdateEdge(id: string, patch: EdgePatch): void;
  trace: GraphTraceEvent[];
  stepIndex: number;
  onJumpToStep(i: number): void;
  onToast(msg: string, kind?: 'ok' | 'err'): void;
}

/** The retained LiveRunPanel imports this type by its original name until Milestone 5. */
export interface RightInspectorProps extends Omit<LabInspectorProps, 'client'> {
  client: BatonApiClient;
  liveSnapshot?: LiveRunSnapshot | null;
  recentRuns?: RunListItem[];
  selectedRunId?: string | null;
  runSynced?: boolean;
  runSyncStatus?: 'synced' | 'loading' | 'error';
  liveReconnecting?: boolean;
  onSelectRunId?: (runId: string) => void;
  onRefreshLiveRun?: () => Promise<void> | void;
  onOpenStartRun?: () => void;
  openBattleReportToken?: number;
}

export type NodeDoctorProps = {
  doctorTargets?: DoctorTargets;
  onDoctorResult(result: DoctorRoleResult, sequence: number, fallbackRole?: string): void;
};

export interface HeaderBarProps {
  mode: ApiMode;
  version?: string;
  graphName: string;
  replayActive?: boolean;
  liveViewActive?: boolean;
  inLab?: boolean;
  inbox?: ReactNode;
  onOpenLab?: () => void;
  onBackToWorkbench?: () => void;
  onOpenProjectDefaults?: () => void;
  onOpenGlossary?: () => void;
  onOpenGuide?: () => void;
  onEnableDesktopAlerts?: () => void;
}

export interface ModalProps {
  open: boolean;
  title: string;
  wide?: boolean;
  onClose(): void;
  children: ReactNode;
}

export interface ToastItem {
  id: number;
  message: string;
  kind: 'ok' | 'err';
}

export interface ToastHostProps {
  toasts: readonly ToastItem[];
}
