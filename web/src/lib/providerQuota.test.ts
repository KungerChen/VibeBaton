import { expect, expectTypeOf, test } from 'vitest';
import type { QuotaRowInput } from '../components/guided/QuotaStatus';
import type { ProviderQuotaEntry } from '../types/graph';
import {
  activeCooldowns, buildProviderQuotaView, cooldownProviderSet, formatCooldownText, formatRemainingPercent, formatResetClock,
  normalizeAccountQuota, normalizeAssistantLocal, normalizeChannelCooldown,
} from './providerQuota';

const channel: ProviderQuotaEntry = {
  provider: 'alpha', cooldown_until: 161, consecutive_429s: 2, reset_at: null,
  quota_kind: 'transient_429', rate_limit_summary: ' 429 ',
};
const account = {
  provider: 'alpha', source: 'official_cli', remaining_percent: 0, reset_at: 200,
  groups: [
    { id: 'a', windows: [{ window: '5h', remaining_percent: 0, reset_at: 200 }] },
    { id: 'b', windows: [{ window: 'weekly', remaining_percent: 100, reset_at: null }] },
  ],
};
const ledger = { calls: 2, tokens: 48, estimated_cost_usd: 0.01 };

test('三域按供应商合并，冷却到期只移除对应渠道状态', () => {
  const input = {
    cooldowns: [channel], accounts: [account, { ...account, provider: 'beta' }],
    ledgers: { alpha: ledger, gamma: ledger },
  };
  const view = buildProviderQuotaView({ ...input, nowSec: 100 });
  const alpha = view.byProvider.get('alpha');
  expect(alpha).toEqual({
    account: {
      domain: 'account_quota', provider: 'alpha', source: 'official_cli',
      windows: [
        { window: '5h', remainingPercent: 0, resetAt: 200 },
        { window: 'weekly', remainingPercent: 100, resetAt: null },
      ],
    },
    cooldown: {
      domain: 'channel_cooldown', provider: 'alpha', kind: 'cooldown',
      until: 161, consecutive429s: 2, summary: '429',
    },
    local: { domain: 'assistant_local', provider: 'alpha', calls: 2, tokens: 48, estimatedCostUsd: 0.01 },
  });
  expect(view.byProvider.get('beta')).toEqual({ account: { ...alpha!.account, provider: 'beta' } });
  expect(view.byProvider.get('gamma')).toEqual({ local: { ...alpha!.local, provider: 'gamma' } });
  expect(activeCooldowns(view)).toEqual([alpha!.cooldown]);
  const recovered = buildProviderQuotaView({ ...input, nowSec: 161 });
  expect(activeCooldowns(recovered)).toEqual([]);
  expect(recovered.byProvider.get('alpha')).toEqual({ account: alpha!.account, local: alpha!.local });
  expect(normalizeChannelCooldown(channel, 162)).toBeNull();
});

test('cooldownProviderSet 只保留有效冷却渠道，忽略空值、非法字段与过期记录', () => {
  const cases: Array<[string, readonly QuotaRowInput[] | null | undefined, number, string[]]> = [
    ['空数组', [], 100, []],
    ['null', null, 100, []],
    ['undefined', undefined, 100, []],
    ['字段类型不合法', [
      { provider: 123, cooldown_until: 161 },
      { provider: 'alpha', cooldown_until: '161' },
      { provider: '', cooldown_until: 161 },
    ], 100, []],
    ['已过期冷却', [
      { provider: 'alpha', cooldown_until: 100 },
      { provider: 'beta', cooldown_until: 99 },
    ], 100, []],
    ['有效冷却', [
      { provider: 'beta', cooldown_until: 161 },
      { provider: 'alpha', cooldown_until: 200 },
    ], 100, ['alpha', 'beta']],
  ];
  for (const [name, quotas, nowSec, expected] of cases) {
    expect([...cooldownProviderSet(quotas, nowSec)], name).toEqual(expected);
  }
});

test('缺少明细时采用账户摘要，忽略本机台账附带的余额标记', () => {
  expect(normalizeAccountQuota({ ...account, groups: [] })?.windows)
    .toEqual([{ window: 'overall', remainingPercent: 0, resetAt: 200 }]);
  expect(normalizeAccountQuota({ ...account, groups: [], source: 'local_ledger' })).toBeNull();
});

test('空数据和无效数字不产生默认域', () => {
  const empty = { provider: 'alpha', groups: [null, { windows: [false] }], remaining_percent: NaN };
  expect(normalizeAccountQuota(null)).toBeNull();
  expect(normalizeAccountQuota(empty)).toBeNull();
  expect(normalizeAssistantLocal(null)).toBeNull();
  expect(normalizeAssistantLocal({ provider: 'alpha', calls: 0, tokens: 0, estimated_cost_usd: 0 })).toBeNull();
  expect(normalizeChannelCooldown({ ...channel, cooldown_until: NaN }, 100)).toBeNull();
  expect(buildProviderQuotaView({ accounts: [empty], nowSec: 100 }).byProvider.size).toBe(0);
});

test('核心冷却接口只接收完整渠道记录', () => {
  expectTypeOf(normalizeChannelCooldown).parameter(0).toEqualTypeOf<ProviderQuotaEntry>();
  expectTypeOf<Parameters<typeof buildProviderQuotaView>[0]['cooldowns']>().toEqualTypeOf<readonly ProviderQuotaEntry[] | undefined>();
});

test('重置时间优先，余额告警不显示倒计时', () => {
  const reset = normalizeChannelCooldown({ ...channel, reset_at: 200 }, 100)!;
  expect(reset).toMatchObject({ kind: 'reset_window', until: 200 });
  expect(formatCooldownText(reset, 'en', 100)).toBe('alpha: resets ' + formatResetClock(200, 100));
  const billing = { ...channel, quota_kind: 'billing_exhausted', cooldown_until: 0, updated_at: 90 };
  expect(formatCooldownText(normalizeChannelCooldown(billing, 100)!, 'zh', 100)).toBe('alpha 额度耗尽');
  expect(normalizeChannelCooldown(billing, 90 + 86_400)).toBeNull();
});

test('本地时钟仅在跨日且超过十二小时时显示日期', () => {
  const target = new Date(2026, 0, 3, 8, 5).getTime() / 1000;
  expect(formatResetClock(target)).toBe('08:05');
  expect(formatResetClock(target, target - 43_200)).toBe('08:05');
  expect(formatResetClock(target, target - 43_201)).toBe('01-03 08:05');
  expect(formatResetClock(target + 13 * 3600, target)).toBe('21:05');
});

test('倒计时按秒向上取整，未知百分比与零分开显示', () => {
  const active = normalizeChannelCooldown(channel, 100)!;
  expect(formatCooldownText(active, 'en', 100.5)).toBe('alpha: cooldown 1m 01s');
  expect(formatCooldownText(active, 'zh', 160)).toBe('alpha 冷却剩余 1秒');
  expect(formatCooldownText(active, 'en', 161)).toBe('');
  expect([null, NaN, 0, 24.6, 101].map(formatRemainingPercent)).toEqual(['—', '—', '0%', '25%', '100%']);
});
