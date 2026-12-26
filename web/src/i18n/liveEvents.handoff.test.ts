import { describe, expect, test } from 'vitest';
import { formatLiveEventMessage, translateEventKind } from './liveEvents';

const RAW_WITH_PATH = String.raw`Prepared D:\Projects\VibeBaton\.baton\worktrees\abc\handoff-m2 on baton/abc/handoff-m2`;

describe('liveEvents handoff i18n', () => {
  test.each([
    ['handoff_worktree_prepared', 'en', 'Takeover Worktree Ready', 'Prepared takeover worktree for manual edits'],
    ['handoff_worktree_prepared', 'zh', '接手目录已就绪', '已准备人工接手目录'],
    ['manual_handoff_returned', 'en', 'Handed Back', 'Handed back with manual changes'],
    ['manual_handoff_returned', 'zh', '已交还修改', '已交还修改并继续'],
  ] as const)('localizes %s in %s without leaking the worktree path', (kind, locale, label, summary) => {
    expect(translateEventKind(kind, locale)).toBe(label);
    expect(formatLiveEventMessage(kind, RAW_WITH_PATH, locale)).toEqual({ summary });
    expect(formatLiveEventMessage(kind, RAW_WITH_PATH, locale, { worktree_path: String.raw`D:\x\y` })).toEqual({ summary });
    expect(formatLiveEventMessage(kind, '', locale)).toEqual({ summary });
  });

  test('renders failure_retried in handoff mode', () => {
    const payload = { mode: 'handoff', task_ids: ['M2-T1'] };
    expect(formatLiveEventMessage('failure_retried', RAW_WITH_PATH, 'en', payload))
      .toEqual({ summary: 'Handed back with manual changes · Started by you' });
    expect(formatLiveEventMessage('failure_retried', RAW_WITH_PATH, 'zh', JSON.stringify(payload)))
      .toEqual({ summary: '已交还修改并继续 · 手动发起' });
  });

  test('renders failure_retried with retry_model through provider labels', () => {
    const payload = { retry_model: 'dsh_opencode:x' };
    const en = formatLiveEventMessage('failure_retried', 'Retried', 'en', payload).summary;
    const zh = formatLiveEventMessage('failure_retried', 'Retried', 'zh', payload).summary;
    expect(en).toBe('Failed work retried with DeepSeek Harness · OpenCode Go:x · Started by you');
    expect(zh).toBe('已改用 DeepSeek Harness · OpenCode Go:x 重试失败任务 · 手动发起');
    for (const summary of [en, zh]) expect(summary).not.toContain('dsh_opencode');
    expect(formatLiveEventMessage('failure_retried', 'Retried', 'en', { retry_model: 'dsh_opencode:x', task_ids: ['M1-T2'] }).summary)
      .toBe('Failed work retried with DeepSeek Harness · OpenCode Go:x (M1-T2) · Started by you');
    expect(formatLiveEventMessage('failure_retried', 'Retried', 'en', { retry_model: '   ', task_ids: ['M1-T2'] }).summary)
      .toBe('Failed work retried (M1-T2) · Started by you');
  });

  test('keeps plain failure_retried output unchanged', () => {
    expect(formatLiveEventMessage('failure_retried', 'Retried', 'en', { task_ids: ['M1-T2', 'M1-T3'] }))
      .toEqual({ summary: 'Failed work retried (M1-T2, M1-T3) · Started by you' });
    expect(formatLiveEventMessage('failure_retried', 'Retried', 'zh', { task_ids: ['M1-T2', 'M1-T3'] }))
      .toEqual({ summary: '已重试失败任务（M1-T2、M1-T3） · 手动发起' });
    expect(formatLiveEventMessage('failure_retried', 'Retried', 'en', { source: 'auto_apply' }))
      .toEqual({ summary: 'Failed work retried · Applied by the engine under the project setting' });
  });
});
