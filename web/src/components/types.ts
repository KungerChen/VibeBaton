import type { ReactNode } from 'react';
import type { ApiMode, BatonApiClient } from '../api/client';
import type {
  DoctorRoleResult,
  GraphTraceEvent,
  GraphValidationResult,
  NodeType,
  PresetItem,
  Scenario,
  WorkflowGraph,
} from '../types/graph';
import type { ScenarioSupport } from '../engine/scenarioSupport';
import type { DoctorTargets, ModelPinFields } from './nodes/readiness';

export type TransferModalKind = 'import' | 'export-recipe' | 'export-case' | null;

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
  presetName?: string;
  scenarioSupport?: ScenarioSupport;
  onSwitchPresetScenario?(id: string, scenario: Scenario): void;
  replayActive?: boolean;
  onToggleReplay?: () => void;
  onExitReplay?: () => void;
  activeCaseId: string;
  activeCaseTitle: string;
  isCustomCaseActive: boolean;
  replayCaseLabel: string;
  savedCases: Array<{ case_id: string; title: string }>;
  summaryPill?: string | null;
  onSelectReplayCase(caseId: string): void;
  onImportCaseRequest(): void;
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
  /** The current workflow failed validation, so there is nothing to rehearse yet. */
  validationFailed?: boolean;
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

export type NodeDoctorProps = {
  doctorTargets?: DoctorTargets;
  onDoctorResult(result: DoctorRoleResult, sequence: number, fallbackRole?: string): void;
};

export interface HeaderBarProps {
  mode: ApiMode;
  version?: string;
  graphName: string;
  replayActive?: boolean;
  inLab?: boolean;
  inbox?: ReactNode;
  onOpenLab?: () => void;
  onBackToWorkbench?: () => void;
  onOpenSettings?: () => void;
  onOpenPalette?: () => void;
  onOpenGlossary?: () => void;
  onOpenGuide?: () => void;
}

export interface ModalProps {
  open: boolean;
  title: string;
  wide?: boolean;
  /** Opened from inside another overlay (such as Settings), which stays open underneath it. */
  nested?: boolean;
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
