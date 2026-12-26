import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import type { AssistantApiClient } from './api';
import { createAssistantStore } from './assistantStore';
import { QuotaPopover } from './QuotaPopover';
import type { AssistantQuota } from './types';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

let root: Root | undefined;
const NOW = Date.UTC(2026, 11, 21, 12) / 1000;
const base: AssistantQuota = {
  provider: 'claude_sub', provider_label: 'Claude', remaining_percent: null, reset_at: null,
  cooldown_until: null, requests: null, monthly_cost_usd: null, unlimited: false,
};
const FORBIDDEN = /official|rate_limit_event|stream|ledger|CLI|API|source|官方|接口|来源|台账/i;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function renderQuota(locale: 'en' | 'zh', ...responses: (AssistantQuota | Error)[]) {
  if (root) act(() => root!.unmount());
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(NOW * 1000);
  const { container, root: mounted } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  root = mounted as unknown as Root;
  const fetchQuota = vi.fn<AssistantApiClient['fetchQuota']>();
  for (const response of responses) {
    if (response instanceof Error) fetchQuota.mockRejectedValueOnce(response);
    else fetchQuota.mockResolvedValueOnce(response);
  }
  const startChat = vi.fn() as unknown as AssistantApiClient['startChat'];
  const compactSession = vi.fn<AssistantApiClient['compactSession']>();
  const store = createAssistantStore({ startChat, compactSession, fetchQuota });
  await act(async () => { root!.render(createElement(QuotaPopover, { store, locale, provider: base.provider })); });
  return { container, store, fetchQuota };
}

const bars = (container: TestElement) => collectElements(container, (el) => el.attributes.role === 'progressbar');
const fill = (bar: TestElement) => bar.childNodes[0] as TestElement;
const header = (container: TestElement) => collectElements(container, (el) => el.className.includes('assistant-quota__badge'))[0];
const freshness = (container: TestElement) => (container.childNodes[0] as TestElement).attributes['data-freshness'];
const statusOf = (container: TestElement) => (container.childNodes[0] as TestElement).attributes['data-status'];
const footer = (container: TestElement) => collectElements(container, (el) => el.className.includes('assistant-quota__footer'))[0];

test('renders each group as 5h then weekly meters with a warning color at or below 25%', async () => {
  const { container } = await renderQuota('en', {
    ...base, source: 'official_cli', remaining_percent: 20, reset_at: NOW + 7200,
    groups: [
      { id: 'default', windows: [
        { window: 'weekly', remaining_percent: 64, reset_at: NOW + 3 * 86400 },
        { window: '5h', remaining_percent: 20, reset_at: NOW + 7200 },
      ] },
      { id: 'Gemini Pro', windows: [{ window: '5h', remaining_percent: 90, reset_at: NOW + 1800 }] },
    ],
  });
  const meters = bars(container);
  expect(meters.map((bar) => bar.attributes['aria-label'])).toEqual(['Every 5 hours', 'Weekly', 'Every 5 hours']);
  expect(meters.map((bar) => fill(bar).style.width)).toEqual(['20%', '64%', '90%']);
  expect(fill(meters[0]).attributes['data-low']).toBe('true');
  expect(meters[0].attributes['aria-valuetext']).toBe('Low quota · Remaining 20%');
  expect(fill(meters[1]).attributes['data-low']).toBeUndefined();
  expect(container.textContent).toContain('Remaining 64% · Resets in 3 days');
  expect(container.textContent).toContain('Gemini Pro');
  expect(collectElements(container, (el) => 'data-group' in el.attributes)
    .map((group) => group.childNodes[0].textContent)).toEqual(['default', 'Gemini Pro']);
  expect(header(container).textContent).toBe('');
  expect(container.textContent).not.toMatch(FORBIDDEN);
});

test('colors each window by its own value even when the summary is low', async () => {
  const { container } = await renderQuota('en', {
    ...base, remaining_percent: 20,
    groups: [
      { id: 'default', windows: [{ window: '5h', remaining_percent: 20, reset_at: null },
        { window: 'weekly', remaining_percent: 25, reset_at: null }] },
      { id: 'Pro', windows: [{ window: '5h', remaining_percent: 26, reset_at: null },
        { window: 'weekly', remaining_percent: 64, reset_at: null }] },
    ],
  });
  expect((container.childNodes[0] as TestElement).attributes['data-status']).toBe('low');
  expect(bars(container).map((bar) => fill(bar).attributes['data-low'])).toEqual([
    'true', 'true', undefined, undefined,
  ]);
  // The stylesheet must not repaint every meter from the popover's summary status.
  const css = readFileSync(new URL('./assistantMetrics.css', import.meta.url), 'utf8');
  const warningRules = css.split('}').filter((rule) => rule.includes('var(--warning)') && rule.includes('quota-meter'));
  expect(warningRules.map((rule) => rule.split('{')[0].trim())).toEqual(['.assistant-quota-meter__fill[data-low]']);
});

test('omits the countdown for a full window without a reset time', async () => {
  const { container } = await renderQuota('zh', {
    ...base, remaining_percent: 100,
    groups: [{ id: 'default', windows: [{ window: '5h', remaining_percent: 100, reset_at: null }] }],
  });
  const row = bars(container)[0].parentNode!;
  expect(row.textContent).toBe('每 5 小时剩余 100%');
  expect(container.textContent).not.toContain('重置');
  expect(container.textContent).not.toContain('default');
});

test('falls back to the three-column local usage, then to the empty message', async () => {
  const ledger = { calls: 6, tokens: 84_000, estimated_cost_usd: 0.28, period: '7d' };
  const { container, store } = await renderQuota('zh', { ...base, source: 'local_ledger', local_ledger: ledger },
    { ...base, source: 'none', local_ledger: { ...ledger, calls: 0, tokens: 0, estimated_cost_usd: 0 } });
  const grid = collectElements(container, (el) => 'data-ledger' in el.attributes)[0];
  expect(grid.childNodes.map((cell) => cell.textContent)).toEqual(['调用次数6', 'Tokens8.4万', '估算费用$0.28']);
  expect(header(container).textContent).toBe('本地用量');
  expect(bars(container)).toHaveLength(0);
  expect(container.textContent).not.toMatch(FORBIDDEN);

  await act(async () => { await store.refreshQuota(base.provider, true); });
  expect(collectElements(container, (el) => 'data-ledger' in el.attributes)).toHaveLength(0);
  expect(container.textContent).toContain('暂无额度详情');
  expect(header(container).textContent).toBe('');
});

test('keeps local usage beside a live cooldown and after it ends', async () => {
  const ledger = { calls: 3, tokens: 1_200, estimated_cost_usd: 0.05, period: '7d' };
  const { container, store } = await renderQuota('en', {
    ...base, source: 'local_ledger', cooldown_until: NOW + 120, local_ledger: ledger,
  });
  const grid = () => collectElements(container, (el) => 'data-ledger' in el.attributes);
  expect(grid()).toHaveLength(1);
  expect(container.textContent).toContain('Calls');
  expect(container.textContent).toContain('Rate limited for');
  expect(header(container).textContent).toBe('Local usage');
  expect((container.childNodes[0] as TestElement).attributes['data-status']).toBe('cooldown');

  vi.setSystemTime((NOW + 121) * 1000);
  act(() => { root!.render(createElement(QuotaPopover, { store, locale: 'en', provider: base.provider })); });
  expect((container.childNodes[0] as TestElement).attributes['data-status']).toBe('normal');
  expect(header(container).textContent).toBe('Local usage');
  expect(grid()).toHaveLength(1);
  expect(container.textContent).not.toContain('Quota details unavailable');
});

test('shows a short header word only for failed refreshes, keeping stale meters', async () => {
  const quota = { ...base, groups: [{ id: 'default', windows: [{ window: '5h' as const, remaining_percent: 50, reset_at: null }] }] };
  const { container, store } = await renderQuota('zh', quota, new Error('offline'));
  expect(freshness(container)).toBe('ok_data');
  expect(header(container).textContent).toBe('');

  await act(async () => { await store.refreshQuota(base.provider, true); });
  expect(freshness(container)).toBe('failed_stale');
  expect(header(container).textContent).toBe('刷新失败');
  expect(bars(container)).toHaveLength(1);

  const failed = await renderQuota('zh', new Error('offline'));
  expect(freshness(failed.container)).toBe('failed_empty');
  expect(header(failed.container).textContent).toBe('刷新失败');
  expect(failed.container.textContent).toContain('暂无额度详情');

  const empty = await renderQuota('en', { ...base });
  expect(freshness(empty.container)).toBe('ok_empty');
  expect(header(empty.container).textContent).toBe('');
  expect(empty.container.textContent).toContain('Quota details unavailable');
});

test('keeps the footer on one line with a flat icon refresh button', async () => {
  const { container, fetchQuota } = await renderQuota('en', { ...base, remaining_percent: 80 }, { ...base, remaining_percent: 70 });
  const row = footer(container);
  expect(row.className.split(' ')).toContain('whitespace-nowrap');
  expect(collectElements(row, (el) => el.tagName === 'A')).toHaveLength(0);
  const [button] = collectElements(row, (el) => el.tagName === 'BUTTON');
  expect(button.attributes.type).toBe('button');
  expect(button.attributes['aria-label']).toBe('Sync quota');
  expect(button.className).toContain('assistant-metrics__flat');
  expect(button.textContent).toBe('');
  expect(collectElements(button, (el) => el.tagName.toLowerCase() === 'svg')).toHaveLength(1);
  await act(async () => { (propsOf(button).onClick as () => void)(); });
  expect(fetchQuota).toHaveBeenLastCalledWith(base.provider, true);
  expect(bars(container)[0].attributes['aria-valuenow']).toBe('70');
});

test('keeps local ledger visible alongside billing_exhausted 0%, cooldown, and sync failure priority', async () => {
  const ledger = { calls: 4, tokens: 12000, estimated_cost_usd: 0.35, period: '7d' };
  const exhausted = await renderQuota('zh', {
    ...base,
    source: 'local_ledger',
    remaining_percent: 0,
    unlimited: false,
    groups: [],
    local_ledger: ledger,
  });
  expect(statusOf(exhausted.container)).toBe('low');
  expect(header(exhausted.container).textContent).toBe('本地用量');
  expect(bars(exhausted.container)).toHaveLength(1);
  expect(bars(exhausted.container)[0].attributes['aria-valuenow']).toBe('0');
  expect(collectElements(exhausted.container, (el) => el.attributes['data-ledger'] != null)).toHaveLength(1);

  const cooling = await renderQuota('zh', {
    ...base,
    source: 'local_ledger',
    remaining_percent: 0,
    unlimited: false,
    groups: [],
    cooldown_until: NOW + 600,
    local_ledger: ledger,
  });
  expect(statusOf(cooling.container)).toBe('cooldown');
  expect(header(cooling.container).textContent).toBe('本地用量');
  expect(collectElements(cooling.container, (el) => el.attributes['data-ledger'] != null)).toHaveLength(1);

  const failed = await renderQuota('zh', {
    ...base,
    source: 'local_ledger',
    remaining_percent: 0,
    unlimited: false,
    groups: [],
    sync_failed: true,
    local_ledger: ledger,
  });
  expect(freshness(failed.container)).toBe('failed_stale');
  expect(header(failed.container).textContent).toBe('刷新失败');
  expect(collectElements(failed.container, (el) => el.attributes['data-ledger'] != null)).toHaveLength(1);

  const opencode = await renderQuota('zh', {
    ...base,
    source: 'official_api',
    remaining_percent: 0,
    unlimited: false,
    groups: [],
    local_ledger: ledger,
  });
  expect(bars(opencode.container)).toHaveLength(1);
  expect(collectElements(opencode.container, (el) => el.attributes['data-ledger'] != null)).toHaveLength(0);
});

test('shows pty_probe windows like any other meter source', async () => {
  const { container } = await renderQuota('en', {
    ...base, source: 'pty_probe', remaining_percent: 40, reset_at: NOW + 3600, fetched_at: NOW,
    groups: [{ id: 'default', windows: [
      { window: 'weekly', remaining_percent: 70, reset_at: NOW + 2 * 86400 },
      { window: '5h', remaining_percent: 40, reset_at: NOW + 3600 },
    ] }],
  });
  expect(bars(container).map((bar) => bar.attributes['aria-label'])).toEqual(['Every 5 hours', 'Weekly']);
  expect(bars(container).map((bar) => bar.attributes['aria-valuenow'])).toEqual(['40', '70']);
  expect(header(container).textContent).toBe('');
  expect(container.textContent).not.toMatch(FORBIDDEN);
});

test.each([['en', 'Probe timed out'], ['zh', '探测超时']] as const)(
  'a probe timeout shows only a short header word and keeps a one-line footer (%s)', async (locale, word) => {
    const { container } = await renderQuota(locale, {
      ...base, source: 'stream_event', remaining_percent: 55, probe_timeout: true,
      groups: [{ id: 'default', windows: [{ window: '5h', remaining_percent: 55, reset_at: null }] }],
    });
    expect(header(container).textContent).toBe(word);
    expect(header(container).attributes['data-tone']).toBe('error');
    expect(bars(container)).toHaveLength(1);
    expect(container.textContent.split(word)).toHaveLength(2);
    expect(footer(container).className.split(' ')).toContain('whitespace-nowrap');
    expect(container.textContent).not.toMatch(FORBIDDEN);

    const failed = await renderQuota(locale, { ...base, probe_timeout: true }, new Error('offline'));
    await act(async () => { await failed.store.refreshQuota(base.provider, true); });
    expect(header(failed.container).textContent).not.toBe(word);
  });

test('renders account quota, channel cooldown and assistant local usage from independent domains', async () => {
  const ledger = { calls: 5, tokens: 2_400, estimated_cost_usd: 0.42, period: '7d' };
  const { container } = await renderQuota('en', {
    ...base,
    source: 'official_cli',
    groups: [{ id: 'default', windows: [
      { window: '5h', remaining_percent: 40, reset_at: NOW + 3600 },
      { window: 'weekly', remaining_percent: 70, reset_at: NOW + 3 * 86400 },
    ] }],
    cooldown_until: NOW + 90,
    local_ledger: ledger,
  });
  expect(bars(container).map((bar) => bar.attributes['aria-valuenow'])).toEqual(['40', '70']);
  expect(container.textContent).toContain('Rate limited for 1:30');
  expect(container.textContent).toContain('Calls');
  expect(container.textContent).toContain('2.4K');
  expect(container.textContent).toContain('$0.42');
  expect(collectElements(container, (el) => el.attributes['data-ledger'] != null)).toHaveLength(1);
  expect(statusOf(container)).toBe('cooldown');
  expect(header(container).textContent).toBe('Local usage');
});

test('drops the channel cooldown block when it reaches zero while keeping account quota', async () => {
  const ledger = { calls: 2, tokens: 900, estimated_cost_usd: 0.1, period: '7d' };
  const { container, store } = await renderQuota('en', {
    ...base,
    source: 'official_cli',
    groups: [{ id: 'default', windows: [{ window: '5h', remaining_percent: 40, reset_at: NOW + 3600 }] }],
    cooldown_until: NOW + 60,
    local_ledger: ledger,
  });
  expect(container.textContent).toContain('Rate limited for 1:00');
  expect(bars(container).map((bar) => bar.attributes['aria-valuenow'])).toEqual(['40']);
  expect(statusOf(container)).toBe('cooldown');

  vi.setSystemTime((NOW + 61) * 1000);
  act(() => { root!.render(createElement(QuotaPopover, { store, locale: 'en', provider: base.provider })); });
  expect(container.textContent).not.toContain('Rate limited for');
  expect(statusOf(container)).toBe('normal');
  expect(bars(container).map((bar) => bar.attributes['aria-valuenow'])).toEqual(['40']);
  expect(container.textContent).toContain('Remaining 40%');
  expect(collectElements(container, (el) => el.attributes['data-ledger'] != null)).toHaveLength(1);
});
