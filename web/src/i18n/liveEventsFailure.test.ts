import { describe, expect, test } from 'vitest';
import { formatLiveEventMessage, translateEventKind } from './liveEvents';

const CJK = /[一-鿿]/;
const SETTING = 'diagnosis.auto_apply';

// Every Phase 11 event with the payloads of docs/RFC_STUDIO_WORKBENCH_P11_DRAFT.md (M1 and M2).
const EVENTS: readonly { kind: string; message: string; payload: Record<string, unknown> }[] = [
  { kind: 'failure_diagnosis_started', message: 'Failure diagnosis diagnosis_1 started with agy_sub:gemini-4-carbon@medium',
    payload: { diagnosis_id: 'diagnosis_1', trigger: 'auto', target: 'agy_sub:gemini-4-carbon@medium', failure_epoch: 0 } },
  { kind: 'failure_diagnosis_completed', message: 'Failure diagnosis diagnosis_1: deterministic',
    payload: { diagnosis_id: 'diagnosis_1', category: 'deterministic', recommended_action: null, heterogeneous: true,
      report_path: 'diagnosis/diagnosis_1/report.md', failure_epoch: 0 } },
  { kind: 'failure_diagnosis_failed', message: 'Failure diagnosis diagnosis_2 failed: read_only_violation',
    payload: { diagnosis_id: 'diagnosis_2', reason: 'read_only_violation' } },
  { kind: 'failure_diagnosis_skipped', message: 'Failure diagnosis skipped: limit_reached',
    payload: { reason: 'limit_reached', failure_epoch: 0 } },
  { kind: 'failure_chat_turn', message: 'Diagnosis chat turn 2 on diagnosis_1',
    payload: { diagnosis_id: 'diagnosis_1', turn: 2, artifact_key: 'diagnosis_1_chat_2' } },
  { kind: 'task_scope_extended', message: 'Added tests/test_api.py to M1-T1 allowed_paths',
    payload: { task_id: 'M1-T1', added_paths: ['tests/test_api.py'], previous_allowed_paths: ['src/api.py'],
      effective_allowed_paths: ['src/api.py', 'tests/test_api.py'], diagnosis_id: 'diagnosis_1', failure_epoch: 0,
      actor: 'human', source: 'human' } },
  { kind: 'gate_timeout_extended', message: 'Gate timeout extended to 3600s',
    payload: { timeout_sec: 3600, previous_timeout_sec: 1800, task_ids: ['M1-T1'], diagnosis_id: 'diagnosis_1',
      actor: 'human', source: 'human' } },
  { kind: 'failure_auto_apply_skipped', message: 'Automatic action skipped: repeat_after_auto_apply',
    payload: { diagnosis_id: 'diagnosis_2', reason: 'repeat_after_auto_apply' } },
  { kind: 'failure_retried', message: 'Retrying failed run (M1-T1)',
    payload: { task_ids: ['M1-T1'], note: 'Check the key set', note_source: 'human', diagnosis_id: null,
      idempotency_key: 'k-1', source: 'human', applied: null } },
];

const AUTO = (kind: string) => {
  const event = EVENTS.find((item) => item.kind === kind)!;
  return { ...event, payload: { ...event.payload, actor: 'engine', source: 'auto_apply', setting: SETTING } };
};

describe('Phase 11 failure events', () => {
  test.each(EVENTS)('$kind has a label and a payload summary in both languages', ({ kind, message, payload }) => {
    const en = translateEventKind(kind, 'en');
    const zh = translateEventKind(kind, 'zh');
    expect(en).not.toBe(kind.replace(/_/g, ' '));
    expect(en).toMatch(/^[A-Z][\x20-\x7E]*$/);
    expect(zh).toMatch(CJK);
    const english = formatLiveEventMessage(kind, message, 'en', payload);
    const chinese = formatLiveEventMessage(kind, message, 'zh', JSON.stringify(payload));
    expect(english.summary).toMatch(/^[A-Z][\x20-\x7E·]*$/);
    expect(chinese.summary).toMatch(CJK);
    expect(english.rawDetail).toBeUndefined();
    expect(chinese.rawDetail).toBeUndefined();
  });

  test('summaries carry the payload facts', () => {
    const summary = (kind: string, locale: 'en' | 'zh') => {
      const event = EVENTS.find((item) => item.kind === kind)!;
      return formatLiveEventMessage(kind, event.message, locale, event.payload).summary;
    };
    expect(summary('failure_diagnosis_started', 'en'))
      .toBe('Automatic read-only diagnosis started with agy_sub:gemini-4-carbon@medium');
    expect(summary('failure_diagnosis_completed', 'en')).toBe('Failure diagnosis completed: Repeats every time');
    expect(summary('failure_diagnosis_failed', 'zh')).toContain('结果已作废');
    expect(summary('failure_chat_turn', 'zh')).toBe('第 2 轮诊断追问已回复');
    expect(summary('task_scope_extended', 'en')).toBe('Added 1 file to the allowed paths of M1-T1: tests/test_api.py');
    expect(summary('gate_timeout_extended', 'zh')).toBe('门禁超时已延长到 3600 秒');
    expect(summary('failure_auto_apply_skipped', 'en'))
      .toBe('The suggested action was not applied automatically: the same task failed again after an automatic action');
    expect(summary('failure_retried', 'en')).toBe('Failed work retried (M1-T1) · Started by you');
    expect(summary('failure_retried', 'zh')).toBe('已重试失败的工作（M1-T1） · 由你发起');
  });

  test.each(['task_scope_extended', 'gate_timeout_extended', 'failure_retried'])(
    'an automatic %s names the engine and the project setting, never an approval',
    (kind) => {
      const event = AUTO(kind);
      const en = formatLiveEventMessage(kind, event.message, 'en', event.payload).summary;
      const zh = formatLiveEventMessage(kind, event.message, 'zh', event.payload).summary;
      expect(en).toContain('Applied by the engine under the project setting');
      expect(zh).toContain('引擎按项目设置执行');
      expect(en).not.toMatch(/approv|by you|owner/i);
      expect(zh).not.toMatch(/批准|由你/);
    },
  );

  test('a person\'s extension carries no attribution suffix', () => {
    const event = EVENTS.find((item) => item.kind === 'gate_timeout_extended')!;
    expect(formatLiveEventMessage(event.kind, event.message, 'en', event.payload).summary)
      .toBe('Gate timeout extended to 3600 seconds');
  });

  test('without a payload the briefing still shows a localized summary', () => {
    for (const { kind, message } of EVENTS) {
      expect(formatLiveEventMessage(kind, message, 'en').summary).toBe(message);
      const zh = formatLiveEventMessage(kind, message, 'zh');
      expect(zh.summary).toMatch(CJK);
      expect(zh.rawDetail).toBe(message);
    }
  });

  // Every reason the engine records: auto_apply_plan in diagnosis.py, then retry_rejected and already_applied in
  // OrchestrationEngine's auto-apply step (engine.py).
  test.each([
    'repeat_after_auto_apply', 'auto_apply_chain_limit', 'limit_reached', 'no_diagnosis', 'superseded', 'undetermined',
    'no_action', 'requires_confirmation', 'category_mismatch', 'path_not_in_out_of_scope_tests', 'not_timed_out',
    'retry_rejected', 'already_applied',
  ])('the automatic-action skip reason %s reads in both languages', (reason) => {
    const head = { en: 'The suggested action was not applied automatically: ', zh: '建议的处置未自动执行：' };
    const en = formatLiveEventMessage('failure_auto_apply_skipped', '', 'en', { diagnosis_id: 'diagnosis_1', reason }).summary;
    const zh = formatLiveEventMessage('failure_auto_apply_skipped', '', 'zh', { diagnosis_id: 'diagnosis_1', reason }).summary;
    expect(en.startsWith(head.en)).toBe(true);
    expect(zh.startsWith(head.zh)).toBe(true);
    expect(en.slice(head.en.length)).not.toBe(reason);
    expect(en.slice(head.en.length)).toMatch(/^[a-z][\x20-\x7E]*$/);
    expect(zh.slice(head.zh.length)).toMatch(CJK);
  });

  test('unknown reasons are shown as recorded', () => {
    expect(formatLiveEventMessage('failure_auto_apply_skipped', '', 'en', { reason: 'brand_new_reason' }).summary)
      .toBe('The suggested action was not applied automatically: brand_new_reason');
  });
});
