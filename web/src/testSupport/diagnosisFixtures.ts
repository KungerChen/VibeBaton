import { vi } from 'vitest';
import type {
  DiagnosisFacts, DiagnosisRecommendedAction, RetryRunRequest, RunDiagnosisEntry, RunDiagnosisResponse,
} from '../api/diagnosis';

export const SCOPE_ACTION: DiagnosisRecommendedAction = {
  kind: 'retry_with_scope', task_id: 'M1-T02', add_paths: ['tests/test_web_server.py'], note: 'Update the pinned key set.',
};

export const TIMEOUT_ACTION: DiagnosisRecommendedAction = {
  kind: 'retry_with_gate_timeout', task_id: 'M1-T02', gate_timeout_sec: 3600, note: null,
};

export function diagnosisFacts(options: {
  exitCodes?: (number | null)[];
  hasSession?: boolean;
  run?: Partial<DiagnosisFacts['run']>;
  task?: Partial<DiagnosisFacts['failed_tasks'][number]>;
  extra?: Partial<DiagnosisFacts>;
} = {}): DiagnosisFacts {
  const { exitCodes = [1, 1, 1], hasSession = false, run = {}, task = {}, extra = {} } = options;
  return {
    run: { status: 'FAILED', mode: 'overnight', summary: 'Milestone M1 failed.', created_at: 1, finished_at: 2, has_guided_session: hasSession, ...run },
    milestones: [{ milestone_id: 'M1', status: 'FAILED' }],
    tasks: [{ task_id: 'M1-T02', status: 'FAILED' }],
    failed_tasks: [{
      task_id: 'M1-T02', allowed_paths: ['src/vibebaton/web_server.py'], verify_cmd: 'python -m unittest tests.test_web_server', attempts: 3,
      executions: [1043.5, 729.6, 476.6].map((duration_sec) => ({ model: 'codex_sub:gpt-6.2-sol@max', duration_sec, cost_usd: null })),
      gate_receipts: exitCodes.map((exit_code) => ({ exit_code, duration_sec: 30, output_tail: 'FAILED (failures=2)' })),
      last_error: 'Gate failed.', out_of_scope_tests: ['tests/test_web_server.py'], ...task,
    }],
    gate_timeout_sec: 1800,
    failure_epoch: 0,
    ...extra,
  };
}

export function diagnosisEntry(extra: Partial<RunDiagnosisEntry> = {}): RunDiagnosisEntry {
  return {
    diagnosis_id: 'd1', trigger: 'auto', status: 'completed', category: 'deterministic', recommended_action: null,
    heterogeneous: true, superseded: false, target: 'agy_sub:gemini-4-carbon@medium', created_at: 3, ...extra,
  };
}

export function diagnosisResponse(current: RunDiagnosisEntry | null, extra: Partial<RunDiagnosisResponse> = {}): RunDiagnosisResponse {
  return {
    facts: diagnosisFacts(),
    signals: { timed_out: false, exec_error: false, out_of_scope_tests: ['tests/test_web_server.py'], repeated_gate_failure: true },
    diagnoses: current ? [current] : [], current_id: current?.diagnosis_id ?? null,
    report_markdown: '## Cause\n\nThe key set is pinned.', chat: [], ...extra,
  };
}

export function fakeDiagnosisClient(data: RunDiagnosisResponse | Error, retriedTasks: string[] = ['M1-T02']) {
  return {
    getRunDiagnosis: vi.fn(async () => { if (data instanceof Error) throw data; return data; }),
    startRunDiagnosis: vi.fn(async () => ({ diagnosis_id: 'd2', status: 'running' as const })),
    sendDiagnosisChat: vi.fn(async () => ({ reply: 'It pins six keys.', turn: 1, responding_model: 'agy_sub:g@medium', facts_at: 9 })),
    retryRun: vi.fn(async (runId: string, _body?: RetryRunRequest) => ({ run_id: runId, status: 'RUNNING', retried_tasks: retriedTasks })),
    getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
  };
}
