// Phase 11 failure diagnosis: the Studio's reading of the server contract, kept in one place so it can be
// aligned with src/vibebaton/diagnosis.py (diagnosis_overview), web_diagnosis.py and the extended /retry handler.
// Fields marked "assumed" are not spelled out in docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md.

import type { ExpressionStyle } from '../lib/expressionStyle';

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
  /** Assumed: the structured `root_cause` (at most 300 characters) for the drawer summary. */
  root_cause?: string | null;
  /** The failed event's `reason`. */
  reason?: DiagnosisFailureReason | string | null;
}

export interface DiagnosisGateReceipt {
  exit_code: number | null;
  duration_sec: number | null;
  output_tail?: string | null;
}

/** Assumed shape of one model call of a failed task, from its `role_completed` events. */
export interface DiagnosisExecution {
  model: string | null;
  duration_sec: number | null;
  cost_usd: number | null;
}

/** One FAILED task of the deterministic fact pack. */
export interface DiagnosisFailedTask {
  task_id: string;
  milestone_id?: string | null;
  title?: string | null;
  allowed_paths: string[];
  verify_cmd: string | null;
  attempts: number;
  executions: DiagnosisExecution[];
  gate_receipts: DiagnosisGateReceipt[];
  last_error: string | null;
  out_of_scope_tests: string[];
}

/** The deterministic fact pack (`diagnosis.failure_facts`); the Studio renders it as is, never through a model. */
export interface DiagnosisFacts {
  run: {
    status: string;
    mode: string | null;
    summary: string | null;
    created_at: number | string | null;
    finished_at: number | string | null;
    has_guided_session: boolean;
  };
  milestones: { milestone_id: string; status: string }[];
  tasks: { task_id: string; status: string; attempts?: number }[];
  failed_tasks: DiagnosisFailedTask[];
  limit_state?: unknown;
  failure_epoch: number;
}

export interface DiagnosisSignals {
  timed_out: boolean;
  exec_error: boolean;
  out_of_scope_tests: string[];
  repeated_gate_failure: boolean;
}

/** One line of `chat.jsonl`. */
export interface DiagnosisChatTurn {
  role: 'user' | 'assistant';
  content: string;
  model?: string | null;
  at?: number | string | null;
}

export interface RunDiagnosisResponse {
  facts: DiagnosisFacts;
  signals: DiagnosisSignals;
  diagnoses: RunDiagnosisEntry[];
  current_id: string | null;
  /** The current diagnosis's `report.md`. */
  report_markdown: string | null;
  /** The current diagnosis's conversation, oldest first. */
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

/** M2's optional `/retry` fields; an empty body keeps today's behaviour. */
export interface RetryRunRequest {
  note?: string;
  note_source?: 'human' | 'diagnosis';
  diagnosis_id?: string;
  idempotency_key?: string;
  scope_extension?: { task_id: string; add_paths: string[] };
  gate_timeout_sec?: number;
}

export interface RetryRunResult {
  run_id: string;
  status: string;
  retried_tasks: string[];
  daemon_pid?: number;
  applied?: {
    scope_extension_event_id: number | null;
    gate_timeout_event_id: number | null;
    note: string | null;
  };
}

/** The project's `[diagnosis]` table; `PUT /api/config/diagnosis` takes exactly these two keys. */
export interface DiagnosisSettings {
  auto_on_failure: boolean;
  auto_apply: boolean;
}

/** `GET/PUT /api/config/diagnosis`; a missing table reads as on and off. */
export interface DiagnosisConfigResponse extends DiagnosisSettings {
  config_path: string;
}

/** Error codes of these endpoints: 409, except PROVIDER_ERROR (502); the last two come from the server, not the RFC. */
export type DiagnosisErrorCode =
  | 'RUN_NOT_FAILED' | 'DIAGNOSIS_IN_PROGRESS' | 'DIAGNOSIS_STALE' | 'RUN_LIMIT_REACHED' | 'NO_READ_ONLY_TARGET' | 'PROVIDER_ERROR';
