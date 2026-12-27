import { describe, expect, test } from 'vitest';
import type { RunLimitReached, RunLimits, RunLimitState } from '../types/graph';
import { formatLimitAmount, limitUsageRows, resumeAllowanceLabel } from './runLimits';

describe('runLimits runtime guards', () => {
  test('formatLimitAmount returns an em-dash for non-finite values', () => {
    for (const bad of [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, undefined as unknown as number]) {
      expect(formatLimitAmount('max_invocations', bad, 'en')).toBe('—');
      expect(formatLimitAmount('max_model_minutes', bad, 'en')).toBe('—');
      expect(formatLimitAmount('max_reported_cost_usd', bad, 'zh')).toBe('—');
    }
  });

  test('limitUsageRows guards missing or partial usage without throwing', () => {
    const missingUsage = {
      limits: { max_invocations: 10, max_model_minutes: 30, max_reported_cost_usd: 5 },
    } as unknown as RunLimitState;
    expect(limitUsageRows(missingUsage, 'en')).toEqual([]);

    const partialUsage = {
      limits: { max_invocations: 10, max_model_minutes: 30, max_reported_cost_usd: 5 },
      usage: { invocations: 2 },
    } as unknown as RunLimitState;
    const rows = limitUsageRows(partialUsage, 'en');
    expect(rows).toEqual([
      { key: 'max_invocations', text: '2 of 10 invocations' },
      { key: 'max_model_minutes', text: '— of 30 model minutes' },
      { key: 'max_reported_cost_usd', text: '— of $5.00 reported cost' },
    ]);
  });

  test('resumeAllowanceLabel falls back cleanly when projectLimits omits the paused key', () => {
    const pause: RunLimitReached = {
      limit: 'max_model_minutes',
      limit_value: 12.5,
      measured_value: 12.5,
      unit: 'minutes',
    };
    const partialProjectLimits = { max_invocations: 20 } as unknown as RunLimits;
    expect(resumeAllowanceLabel(pause, partialProjectLimits, 'en')).toBe('Resume and allow 12.5 more model minutes');
    expect(resumeAllowanceLabel(pause, partialProjectLimits, 'zh')).toBe('继续运行并再允许 12.5 分钟模型工作时间');

    const badPause: RunLimitReached = {
      limit: 'max_model_minutes',
      limit_value: Number.NaN,
      measured_value: 12.5,
      unit: 'minutes',
    };
    expect(resumeAllowanceLabel(badPause, partialProjectLimits, 'en')).toBe('Resume (limit removed)');
  });
});
