// Phase 11 failure diagnosis: the Studio's reading of the server contract, kept in one place so it can be
// aligned with src/vibebaton/web_diagnosis.py and the extended /retry handler once they land.
// Fields marked "assumed" are not spelled out in docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md.

import type { ExpressionStyle } from '../lib/expressionStyle';

export type DiagnosisCategory = 'transient' | 'deterministic' | 'undetermined';
export type DiagnosisActionKind = 'retry' | 'retry_with_scope' | 'retry_with_gate_timeout' | 'stop_and_replan' | 'none';
/** Assumed: one status per listed diagnosis, derived from its started/completed/failed/skipped events. */
export type DiagnosisStatus = 'running' | 'completed' | 'failed' | 'skipped';
export type DiagnosisFailureReason = 'read_only_violation' | 'isolation_error' | 'provider_error' | 'invalid_output';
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
  /** Assumed: the structured `root_cause` (at most 300 characters) for the drawer summary. */
  root_cause?: string | null;
  /** Assumed: the failed or skipped event's `reason`. */
  reason?: DiagnosisFailureReason | DiagnosisSkipReason | string | null;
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

/** Assumed field names for one FAILED task of the deterministic fact pack. */
export interface DiagnosisFailedTask {
  task_id: string;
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
    /** Assumed name for "whether the run has a guided session". */
    has_session: boolean;
  };
  milestones: { id: string; status: string }[];
  tasks: { id: string; status: string }[];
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

/** Error codes these endpoints return with 409. */
export type DiagnosisConflictCode = 'RUN_NOT_FAILED' | 'DIAGNOSIS_IN_PROGRESS' | 'DIAGNOSIS_STALE' | 'RUN_LIMIT_REACHED';
