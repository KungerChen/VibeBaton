import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';
import { BatonApiClient } from '../../api/client';
import { formatLiveEventMessage } from '../../i18n/liveEvents';
import { launchReadiness } from './launchReadiness';
import { ReadinessCapsule, type ReadinessCapsuleProps } from './ReadinessCapsule';
import { QuotaStatusSection, activeProviderQuotas, formatResetClock } from './QuotaStatus';

function capsuleProps(overrides: Partial<ReadinessCapsuleProps> = {}): ReadinessCapsuleProps {
  return {
    locale: 'en',
    readiness: { state: 'ready', reasons: [] },
    failed: false,
    checking: false,
    workspacePath: 'D:\\Projects\\demo',
    expanded: false,
    onToggle: () => {},
    onRefresh: () => {},
    ...overrides,
  };
}

describe('QuotaStatus', () => {
  test('filters expired entries and orders active quotas deterministically', () => {
    const nowSec = 1_800_000_000;
    const result = activeProviderQuotas([
      { provider: 'codex_sub', cooldown_until: nowSec - 5, reset_at: nowSec - 1, quota_kind: 'window_cooldown', rate_limit_summary: 'old' },
      { provider: 'openai_http', cooldown_until: 0, reset_at: 0, updated_at: nowSec - 30, quota_kind: 'billing_exhausted', rate_limit_summary: 'insufficient_quota' },
      { provider: 'claude_sub', cooldown_until: nowSec + 1800, reset_at: nowSec + 1800, quota_kind: 'window_cooldown', rate_limit_summary: '5h cap reached' },
      { provider: 'gemini_sub', cooldown_until: nowSec + 45, reset_at: null, quota_kind: 'transient_429', rate_limit_summary: '429' },
    ], nowSec);

    expect(result.map((item) => [item.provider, item.kind])).toEqual([
      ['claude_sub', 'reset_window'],
      ['gemini_sub', 'cooldown'],
      ['openai_http', 'billing_exhausted'],
    ]);
    expect(result[0]?.remainingSec).toBe(1800);
    expect(result[1]?.remainingSec).toBe(45);
  });

  test('renders active quota reset and billing pills in ReadinessCapsule for EN and ZH', () => {
    const nowSec = 1_800_000_000;
    const resetAt = nowSec + 5400;
    const expectedClock = formatResetClock(resetAt, nowSec);
    const quotas = [
      { provider: 'claude_sub', cooldown_until: resetAt, reset_at: resetAt, quota_kind: 'window_cooldown', rate_limit_summary: "You've hit your limit" },
      { provider: 'openai_http', cooldown_until: nowSec + 3600, reset_at: null, quota_kind: 'billing_exhausted', rate_limit_summary: 'insufficient_quota' },
    ];

    const launchResult = launchReadiness({
      readiness: { state: 'ready', reasons: [] }, failed: false, checking: false,
      quotas, nowSec, requiredProviders: ['claude_sub', 'openai_http'],
    });
    expect(launchResult.state).toBe('cooldown');
    expect(launchResult.pendingCount).toBe(2);

    const enHtml = renderToStaticMarkup(createElement(ReadinessCapsule,
      capsuleProps({ locale: 'en', launchResult, quotas, nowSec })));
    expect(enHtml).toContain('data-state="cooldown"');
    expect(enHtml).toContain('data-pending-count="2"');
    expect(enHtml).toContain(`Claude Code: resets ${expectedClock}`);
    expect(enHtml).toContain('OpenAI API: credit exhausted');
    expect(enHtml).not.toContain('>claude_sub<');

    const zhHtml = renderToStaticMarkup(createElement(ReadinessCapsule,
      capsuleProps({ locale: 'zh', launchResult, quotas, nowSec })));
    expect(zhHtml).toContain(`Claude Code ${expectedClock} 重置`);
    expect(zhHtml).toContain('OpenAI API 额度耗尽');
  });

  test('removes quota entries once their countdown reaches zero', () => {
    const nowSec = 1_800_000_000;
    const quotas = [
      { provider: 'claude_sub', cooldown_until: nowSec + 60, reset_at: nowSec + 60, quota_kind: 'window_cooldown', rate_limit_summary: 'resets soon' },
      { provider: 'gemini_sub', cooldown_until: nowSec + 30, reset_at: null, quota_kind: 'transient_429', rate_limit_summary: '429' },
    ];

    expect(activeProviderQuotas(quotas, nowSec + 29).map((item) => item.provider))
      .toEqual(['claude_sub', 'gemini_sub']);
    expect(activeProviderQuotas(quotas, nowSec + 30).map((item) => item.provider))
      .toEqual(['claude_sub']);
    expect(activeProviderQuotas(quotas, nowSec + 60)).toEqual([]);
    const html = renderToStaticMarkup(createElement(QuotaStatusSection, { locale: 'en', quotas, nowSec: nowSec + 60 }));
    expect(html).toBe('');
  });

  test('renders QuotaStatusSection with live countdown, clock, and billing detail', () => {
    const nowSec = 1_800_000_000;
    const resetAt = nowSec + 3720;
    const expectedClock = formatResetClock(resetAt, nowSec);
    const quotas = [
      { provider: 'claude_sub', cooldown_until: resetAt, reset_at: resetAt, quota_kind: 'window_cooldown', rate_limit_summary: 'resets 6am' },
      { provider: 'openai_http', cooldown_until: 0, last_rate_limit_at: nowSec - 10, reset_at: null, quota_kind: 'billing_exhausted', rate_limit_summary: 'Billing hard limit' },
    ];

    const enHtml = renderToStaticMarkup(createElement(QuotaStatusSection, { locale: 'en', quotas, nowSec }));
    expect(enHtml).toContain('Provider Quotas');
    expect(enHtml).toContain(`Claude Code waiting for quota reset in 1h 02m 00s (at ${expectedClock})`);
    expect(enHtml).toContain('OpenAI API credit or monthly cap exhausted');

    const zhHtml = renderToStaticMarkup(createElement(QuotaStatusSection, { locale: 'zh', quotas, nowSec }));
    expect(zhHtml).toContain('服务商配额');
    expect(zhHtml).toContain(`Claude Code 冷却中，剩余 1小时02分00秒（预计 ${expectedClock} 重置，也可在上方换模型继续）`);
    expect(zhHtml).toContain('OpenAI API 余额或月度硬上限已耗尽');
  });

  test('formats quota_waiting_until_reset and billing quota_rate_limited events in EN and ZH', () => {
    const resetAt = 1_800_005_400;
    const dt = new Date(resetAt * 1000);
    const clock = `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
    const waitPayload = JSON.stringify({ provider: 'claude_sub', wait_sec: 5400, reset_at: resetAt });

    const enWait = formatLiveEventMessage('quota_waiting_until_reset', '', 'en', waitPayload);
    const zhWait = formatLiveEventMessage('quota_waiting_until_reset', '', 'zh', waitPayload);
    expect(enWait.summary).toContain('Claude Code');
    expect(enWait.summary).toContain(clock);
    expect(zhWait.summary).toContain('Claude Code');
    expect(zhWait.summary).toContain(clock);

    const billingPayload = JSON.stringify({ provider: 'openai_http', quota_kind: 'billing_exhausted', wait_sec: 3600 });
    expect(formatLiveEventMessage('quota_rate_limited', '', 'en', billingPayload).summary).toContain('credit or monthly cap exhausted');
    expect(formatLiveEventMessage('quota_rate_limited', '', 'zh', billingPayload).summary).toContain('余额或月度硬上限已耗尽');
  });

  test('BatonApiClient.refreshQuotas parses /api/health quotas in local mode', async () => {
    const client = new BatonApiClient('http://127.0.0.1:7878', async () => new Response(JSON.stringify({
      status: 'ok',
      quotas: [{ provider: 'claude_sub', cooldown_until: 1234, consecutive_429s: 1, last_rate_limit_at: 1000, reset_at: 1234, quota_kind: 'window_cooldown', rate_limit_summary: 'limit' }],
    }), { status: 200 }));
    await client.init();

    const quotas = await client.refreshQuotas();
    expect(quotas).toHaveLength(1);
    expect(quotas[0]?.provider).toBe('claude_sub');
    expect(quotas[0]?.reset_at).toBe(1234);

    const demoClient = new BatonApiClient('http://127.0.0.1:7878', async () => new Response('', { status: 503 }));
    await demoClient.init();
    expect(await demoClient.refreshQuotas()).toEqual([]);
  });
});

test('兼容旧渠道记录，忽略无效供应商和非文本摘要', () => {
  const cooldowns = [
    { provider: 42, cooldown_until: 200 },
    { provider: ' alpha ', cooldown_until: 130, rate_limit_summary: 429 },
  ];
  expect(activeProviderQuotas(cooldowns, 100)).toEqual([{
    provider: 'alpha', displayName: 'alpha', kind: 'cooldown', targetSec: 130, remainingSec: 30, summary: '',
  }]);
});
