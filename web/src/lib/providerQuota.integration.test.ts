import { act, createElement as h, type ComponentProps } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { createAssistantStore } from '../components/assistant/assistantStore';
import { QuotaPopover } from '../components/assistant/QuotaPopover';
import type { AssistantQuota } from '../components/assistant/types';
import { QuotaStatusSection } from '../components/guided/QuotaStatus';
import { ProjectPricing } from '../components/settings/ProjectPricing';
import { I18nProvider } from '../i18n';
import { collectElements, stubTestDom } from '../testSupport/reactDom';
import type { ProviderQuotaEntry } from '../types/graph';

const start = 1_800_000_000.5;
const alpha: ProviderQuotaEntry = {
  provider: 'alpha', cooldown_until: start + 61, consecutive_429s: 2,
  reset_at: null, quota_kind: 'transient_429', rate_limit_summary: '',
};
const beta = { ...alpha, provider: 'beta', cooldown_until: start + 120 };
const ledger = { calls: 2, tokens: 48, estimated_cost_usd: 0.01, period: '7d' };
let root: ReturnType<typeof stubTestDom>['root'];

afterEach(() => {
  act(() => root?.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function mount(quotas: ProviderQuotaEntry[], remaining: number | null = 40, locale: 'zh' | 'en' = 'zh') {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  vi.setSystemTime(start * 1000);
  const dom = stubTestDom(createRoot, { locale, stubGlobal: vi.stubGlobal });
  root = dom.root;
  const client: ComponentProps<typeof ProjectPricing>['client'] = {
    cachedQuotas: () => quotas, syncPricing: vi.fn(), saveCustomPricing: vi.fn(),
    getPricing: async () => ({
      models: [], custom_path: '', cache: {
        path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24,
        auto_sync: false, source_url: '',
      },
    }),
  };
  const store = createAssistantStore({
    startChat: vi.fn(), compactSession: vi.fn(),
    fetchQuota: async (provider): Promise<AssistantQuota> => ({
      provider, source: 'official_cli', remaining_percent: remaining, reset_at: null,
      cooldown_until: quotas.find(row => row.provider === provider)?.cooldown_until ?? null,
      local_ledger: ledger, requests: null, monthly_cost_usd: null, unlimited: false,
    }),
  });
  if (quotas.includes(beta)) await store.reopenQuota('beta');
  const render = () => root.render(h(I18nProvider, null,
    h(QuotaStatusSection, { locale, quotas, nowSec: Date.now() / 1000 }),
    h(QuotaPopover, { locale, provider: 'alpha', store }),
    h(ProjectPricing, { client, pendingChange: { current: null } }),
  ));
  await act(async () => { render(); });
  const find = (name: string, provider?: string) => collectElements(dom.doc.body, el =>
    el.className.split(' ').includes(name) && (!provider || el.attributes['data-provider'] === provider))[0];
  const rows = (provider: string) => [
    find('context-drawer__quota-row', provider), find('pricing-modal__quota-row', provider),
  ];
  const popover = () => find('assistant-metrics--quota');
  return {
    rows, popover,
    advance(seconds: number) {
      act(() => { vi.advanceTimersByTime(seconds * 1000); render(); });
    },
    expectCountdown(text: string) {
      for (const el of [...rows('alpha'), popover()]) {
        expect(el.textContent).toContain(text);
      }
      expect(popover().attributes['data-status']).toBe('cooldown');
    },
  };
}

test('三处显示同一渠道的倒计时，归零时同步恢复并保留账户和台账', async () => {
  const view = await mount([alpha]);
  view.expectCountdown('alpha 冷却剩余 1分01秒');
  view.advance(60);
  view.expectCountdown('alpha 冷却剩余 1秒');
  view.advance(1);
  expect(view.rows('alpha')).toEqual([undefined, undefined]);
  expect(view.popover().attributes['data-status']).toBe('normal');
  expect(view.popover().textContent).not.toContain('冷却');
  expect(view.popover().textContent).toContain('40%');
  expect(view.popover().textContent).toContain('$0.01');
});

test('另一供应商仍在冷却时当前供应商独立恢复', async () => {
  const view = await mount([beta, alpha]);
  view.expectCountdown('alpha 冷却剩余 1分01秒');
  view.advance(61);
  for (const row of view.rows('beta')) expect(row.textContent).toContain('beta 冷却剩余 59秒');
  expect(view.rows('alpha')).toEqual([undefined, undefined]);
  expect(view.popover().attributes['data-status']).toBe('normal');
  expect(view.popover().textContent).not.toContain('beta');
});

test('缺少账户快照时渠道冷却和本机用量仍可见', async () => {
  const view = await mount([alpha], null);
  view.expectCountdown('alpha 冷却剩余 1分01秒');
  expect(collectElements(view.popover(), el => el.attributes.role === 'progressbar')).toHaveLength(0);
  expect(view.popover().textContent).toContain('$0.01');
});

test('英文状态正文使用相同的供应商名称和分秒时钟', async () => {
  const view = await mount([alpha], 40, 'en');
  view.expectCountdown('alpha: Rate limited for 1:01');
  view.advance(60);
  view.expectCountdown('alpha: Rate limited for 0:01');
});
