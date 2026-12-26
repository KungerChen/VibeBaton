import type { ReactNode, RefObject } from 'react';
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

export interface SheetProps {
  open: boolean;
  /** Escape、遮罩和关闭按钮只请求关闭，由调用方更新 open。 */
  onClose(): void;
  /** 关闭时回焦，省略时由 overlay 记录打开前的焦点。 */
  triggerRef?: RefObject<HTMLElement | null>;
  title: string;
  nested?: boolean;
  children: ReactNode;
}

export type InspectorPanelProps = {
  title: ReactNode;
  /** 头部操作区，位于标题与关闭按钮之间。 */
  actions?: ReactNode;
  /** 省略时以标题命名。 */
  ariaLabel?: string;
  children: ReactNode;
} & (
  /** 停靠面板：不抢焦点、无遮罩、不注册浮层。省略 onClose 时不显示关闭按钮。 */
  | { modal?: false; onClose?(): void }
  /** 模态面板：挂载即打开，调用方在 onClose 中卸载，返回 false 拒绝关闭。 */
  | { modal: true; onClose(): void | boolean }
);

export interface ActionDockProps {
  summary: ReactNode;
  /** 仅放次级动作，不声明 data-primary。 */
  secondaryActions?: ReactNode;
  /** 阻塞或冷却时保留可聚焦按钮，aria-disabled 点击仅展开原因。 */
  primary: { label: string } & (
    | { onClick(): void; disabled?: boolean; reason?: never }
    | { reason: NonNullable<ReactNode>; onClick?: never; disabled?: never }
  );
  /** 确认层等接管主操作时，底坞按钮移除 data-primary 和主按钮样式。 */
  yieldPrimary?: boolean;
  primaryClassName?: string;
}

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
  assistant?: ReactNode;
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
  id: number | string;
  message: string;
  kind: 'ok' | 'warn' | 'err' | 'busy';
  /** A second, quieter line. */
  detail?: string;
  action?: { label: string; run(): void };
}

/** The id of a toast on screen replaces it in place ("saving" becomes "saved"); empty text takes it away. */
export type ToastOptions = Partial<Pick<ToastItem, 'id' | 'detail' | 'action'>>;

export interface ToastHostProps {
  toasts: readonly ToastItem[];
  onDismiss?(id: ToastItem['id']): void;
}
