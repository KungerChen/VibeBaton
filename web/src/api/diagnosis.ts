// Phase 11 failure diagnosis: the Studio's reading of the server contract, kept in one place so it can be
// aligned with src/vibebaton/diagnosis.py (failure_facts, list_diagnoses, diagnosis_overview), web_diagnosis.py
// and the extended /retry handler in web_server.py.

import type { ExpressionStyle } from '../lib/expressionStyle';
import type { WorkspaceIdentity } from '../lib/workspaceEvents';
import type { SceneTargetOption } from './client';

export type DiagnosisCategory = 'transient' | 'deterministic' | 'undetermined';
export type DiagnosisActionKind = 'retry' | 'retry_with_scope' | 'retry_with_gate_timeout' | 'stop_and_replan' | 'none';
/** A listed diagnosis's state from its started/completed/failed events; skips are reported apart, in `skipped`. */
export type DiagnosisStatus = 'running' | 'completed' | 'failed';
/** `interrupted` is the server's name for a diagnosis left running too long. */
export type DiagnosisFailureReason = 'read_only_violation' | 'isolation_error' | 'provider_error' | 'invalid_output' | 'interrupted';
export type DiagnosisSkipReason = 'limit_reached' | 'disabled' | 'no_read_only_target';

/** The model's proposal after the server's dry-run validation; the server sends `null` for one that failed it. */
export interface DiagnosisRecommendedAction {
  kind: DiagnosisActionKind;
  task_id?: string | null;
  add_paths?: string[] | null;
  gate_timeout_sec?: number | null;
  note?: string | null;
}

/** One entry of `diagnoses` in `GET /api/runs/<id>/diagnosis`. */
export interface RunDiagnosisEntry {
  diagnosis_id: string;
  trigger: 'auto' | 'manual';
  status: DiagnosisStatus;
  category: DiagnosisCategory | null;
  recommended_action: DiagnosisRecommendedAction | null;
  heterogeneous: boolean | null;
  superseded: boolean;
  /** The diagnosing model as `provider:model@effort`. */
  target: string | null;
  created_at: number | string | null;
  completed_at?: number | string | null;
  failure_epoch?: number | null;
  /** The structured `root_cause` (at most 300 characters) for the drawer summary. */
  root_cause?: string | null;
  /** The failed event's `reason`. */
  reason?: DiagnosisFailureReason | string | null;
}

export interface DiagnosisGateReceipt {
  event_id?: number;
  command?: string | null;
  exit_code: number | null;
  duration_sec: number | null;
  output_tail?: string | null;
  created_at?: number | null;
}

/** One model call of a failed task: a `role_invoked` paired with its `role_completed`. */
export interface DiagnosisExecution {
  event_id?: number;
  task_id?: string | null;
  artifact_key?: string;
  role?: string | null;
  /** `provider:model`. */
  model: string | null;
  status?: string | null;
  exit_code?: number | null;
  duration_sec: number | null;
  cost_usd: number | null;
  at?: number | null;
}

/** One FAILED task of the deterministic fact pack. */
export interface DiagnosisFailedTask {
  task_id: string;
  milestone_id?: string | null;
  title?: string | null;
  role?: string | null;
  /** The plan's allowed_paths plus every scope extension a retry added (empty means unrestricted). */
  allowed_paths: string[];
  verify_cmd: string | null;
  attempts: number;
  executions: DiagnosisExecution[];
  gate_receipts: DiagnosisGateReceipt[];
  exec_errors?: { event_id: number; message: string }[];
  last_error: string | null;
  out_of_scope_tests: string[];
}

/** The deterministic fact pack (`diagnosis.failure_facts`); the Studio renders it as is, never through a model. */
export interface DiagnosisFacts {
  run: {
    run_id?: string;
    status: string;
    mode: string | null;
    summary: string | null;
    created_at: number | string | null;
    finished_at: number | string | null;
    has_guided_session: boolean;
  };
  milestones: { milestone_id: string; status: string; branch_name?: string | null; gate_receipts?: DiagnosisGateReceipt[] }[];
  tasks: { task_id: string; milestone_id?: string | null; status: string; attempts?: number }[];
  failed_tasks: DiagnosisFailedTask[];
  limit_state?: unknown;
  /** The gate timeout in force for the run: the latest `gate_timeout_extended`, else 1800 seconds. */
  gate_timeout_sec: number;
  failure_epoch: number;
}

export interface DiagnosisSignals {
  timed_out: boolean;
  /** The task and milestone IDs whose latest gate receipt timed out. */
  timed_out_targets?: string[];
  exec_error: boolean;
  out_of_scope_tests: string[];
  repeated_gate_failure: boolean;
  /** Failed milestone IDs rejected at least once in the current failure. */
  milestone_review_rejected?: string[];
  /** Failed milestone IDs whose last fix round died with a stalled or timed-out CLI. */
  remediation_stalled?: string[];
}

/** One line of `chat.jsonl`. */
export interface DiagnosisChatTurn {
  role: 'user' | 'assistant';
  content: string;
  model?: string | null;
  at?: number | string | null;
}

export interface RunDiagnosisResponse {
  run_id?: string;
  facts: DiagnosisFacts;
  signals: DiagnosisSignals;
  diagnoses: RunDiagnosisEntry[];
  /** The latest diagnosis of the current failure, else the latest one. */
  current_id: string | null;
  /** The diagnosis whose report and chat follow: `?diagnosis_id=` when given, else `current_id`. */
  selected_id?: string | null;
  /** The selected diagnosis's `report.md`, once it has completed. */
  report_markdown: string | null;
  /** The selected diagnosis's conversation, oldest first. */
  chat: DiagnosisChatTurn[];
  /** The latest skip in the current failure, unless a diagnosis started after it. */
  skipped?: { reason: DiagnosisSkipReason | string | null; trigger?: string | null; created_at?: number | string | null } | null;
}

export type DiagnosisLocale = 'zh' | 'en';

export interface StartRunDiagnosisRequest {
  /** `provider:model@effort`; left out, the server picks the target. */
  model?: string;
  locale: DiagnosisLocale;
  expression_style?: ExpressionStyle;
}

/** `202` from `POST /api/runs/<id>/diagnosis`; completion arrives through the run event stream. */
export interface StartRunDiagnosisResult {
  run_id?: string;
  diagnosis_id: string;
  status: 'running';
  target?: string;
  heterogeneous?: boolean;
}

export interface DiagnosisChatRequest {
  diagnosis_id: string;
  message: string;
  locale: DiagnosisLocale;
  expression_style?: ExpressionStyle;
}

export interface DiagnosisChatResult {
  reply: string;
  turn: number;
  responding_model: string | null;
  facts_at: number | string | null;
}

/**
 * Optional `/retry` fields; an empty body keeps today's behaviour. The server answers 400 for any other key, an
 * empty `task_id`, a `gate_timeout_sec` that is not a whole number above the timeout in force, or a `diagnosis` note
 * without its `diagnosis_id`, so a field with nothing to say is left out rather than sent empty.
 */
export interface RetryRunRequest {
  note?: string;
  note_source?: 'human' | 'diagnosis';
  diagnosis_id?: string;
  idempotency_key?: string;
  scope_extension?: { task_id: string; add_paths: string[] };
  gate_timeout_sec?: number;
  /** One retry only, as `provider:model` or `provider:model@effort[+speed]`. */
  retry_model?: string;
  /**
   * Retry only these failed tasks of the failed milestone (repair-contract runs). Non-empty, no duplicates,
   * dependencies met; `retry_model` then applies to them alone. Absent keeps the old retry of every failure.
   */
  retry_task_ids?: string[];
}

/**
 * `200` from `/retry`. A fresh retry answers `RUNNING` with the daemon's PID; a replay of a used `idempotency_key`
 * writes nothing, starts nothing and answers the run's current status with `replayed: true` and no `daemon_pid`.
 */
export interface RetryRunResult {
  run_id: string;
  status: string;
  retried_tasks: string[];
  daemon_pid?: number;
  applied?: {
    scope_extension_event_id: number | null;
    gate_timeout_event_id: number | null;
    note: string | null;
    retry_model?: string | null;
    handoff_sha?: string | null;
  } | null;
  replayed?: boolean;
}

/** The failed milestone's branch and takeover worktree, as observed by the server. */
export interface RunHandoffInfo {
  milestone_id: string;
  branch_name: string;
  worktree_path: string;
  worktree_exists: boolean;
  baseline_sha: string;
  head_sha: string;
  ahead_commits: number;
  dirty: boolean;
  dirty_files: string[];
  valid_base: boolean;
  can_return: boolean;
  failed_task_ids: string[];
  pending_task_ids: string[];
}

export type RetryModelOption = SceneTargetOption;

export interface RunHandoffResponse {
  run_id: string;
  handoff: RunHandoffInfo | null;
  failed_models: string[];
  retry_models: RetryModelOption[];
}

export interface PostRunHandoffRequest {
  action: 'prepare' | 'return';
  note?: string;
  idempotency_key?: string;
  /**
   * `return` only. True reimplements every failed task of the milestone (list them before confirming); false
   * skips reimplementation but never verification. Absent keeps the zero-test rerun rule.
   */
  rerun_failed_tasks?: boolean;
}

export interface HandoffApplied {
  handoff_sha: string | null;
  note: string | null;
  rerun_failed_tasks?: boolean;
}

export type HandoffGroup = 'rerun' | 'verify' | 'untouched';

/** What one failed task owes after a handoff: reimplement, verify on the handed-back commit, or nothing yet. */
export interface HandoffObligation {
  task_id: string;
  group: HandoffGroup;
  paths: string[];
  issue_ids: string[];
  test_only: boolean;
}

/** The impact frozen when a handoff is returned (`handoff_plan` of `manual_handoff_returned`). */
export interface HandoffImpact {
  baseline_sha: string;
  handoff_sha: string;
  changed_paths: string[];
  operations: Record<string, string>;
  affected_paths: Record<string, string[]>;
  integration: { path: string; issue_id: string; operation: string }[];
  obligations: HandoffObligation[];
  rerun_task_ids: string[];
  verify_task_ids: string[];
  untouched_task_ids: string[];
  /** Passed tasks the commit changed; the milestone review rechecks their clauses. */
  affected_passed_task_ids: string[];
}

/** Prepare returns worktree status. Return starts a daemon or replays a previous return. */
export type PostRunHandoffResult =
  | { run_id: string; handoff: RunHandoffInfo }
  | (Omit<RetryRunResult, 'applied'> & {
      status: 'RUNNING';
      milestone_id: string;
      handoff_sha: string;
      daemon_pid: number;
      applied?: HandoffApplied | null;
      replayed?: never;
    })
  | (Omit<RetryRunResult, 'applied'> & {
      applied?: HandoffApplied | null;
      replayed: true;
      daemon_pid?: never;
    });

/** One read-only model option selectable as the default failure diagnosis model. */
export interface DiagnosisModelOption {
  provider: string;
  model: string;
  effort: string;
  spec: string;
  label: string;
}

/** The project's `[diagnosis]` table; `PUT /api/config/diagnosis` accepts `auto_on_failure`, `auto_apply`, and optional `model`. */
export interface DiagnosisSettings {
  auto_on_failure: boolean;
  auto_apply: boolean;
  model?: string | null;
}

/** `GET/PUT /api/config/diagnosis`; a missing table reads as on, off, and automatic model. */
export interface DiagnosisConfigResponse extends DiagnosisSettings {
  available_models?: DiagnosisModelOption[];
  config_path: string;
  /** The local server's workspace identity; a save echoes it so it cannot land in another project. */
  workspace?: WorkspaceIdentity;
}

/**
 * Error codes of these endpoints and of `/retry`: 409, except PROVIDER_ERROR (502) and UNKNOWN_DIAGNOSIS (404).
 * `/retry` adds RUN_BUSY; its 400s (a rejected option) carry only `error`, no code.
 */
export type DiagnosisErrorCode =
  | 'RUN_NOT_FAILED' | 'DIAGNOSIS_IN_PROGRESS' | 'DIAGNOSIS_STALE' | 'RUN_LIMIT_REACHED' | 'NO_READ_ONLY_TARGET' | 'PROVIDER_ERROR'
  | 'UNKNOWN_DIAGNOSIS' | 'RUN_BUSY';
