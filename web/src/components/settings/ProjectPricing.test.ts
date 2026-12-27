import { act, createElement, type ComponentProps } from 'react';
import { afterEach, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { collectElements, mount, propsOf, unmountAll, type TestDocument, type TestElement } from '../../testSupport/reactDom';
import type { PricingModelEntry, PricingStatusResponse, ProviderQuotaEntry } from '../../types/graph';
import { ProjectPricing } from './ProjectPricing';

type PricingClient = ComponentProps<typeof ProjectPricing>['client'];

function model(name: string): PricingModelEntry {
  return { model: name, source: 'builtin', input_per_1m: 1, cached_input_per_1m: 0.1, output_per_1m: 2 };
}

function mockClient({
  models = [], quotas = [],
}: { models?: PricingModelEntry[]; quotas?: ProviderQuotaEntry[] } = {}) {
  const response: PricingStatusResponse = {
    models, custom_path: '', cache: {
      path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24,
      auto_sync: false, source_url: '',
    },
  };
  return {
    getPricing: vi.fn<PricingClient['getPricing']>().mockResolvedValue(response),
    syncPricing: vi.fn<PricingClient['syncPricing']>(),
    saveCustomPricing: vi.fn<PricingClient['saveCustomPricing']>(),
    cachedQuotas: () => quotas,
  };
}

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mountProjectPricing(client: PricingClient, pending: Promise<void> | null = null, id?: string) {
  const onClose = vi.fn();
  const { container, doc } = await mount(
    createElement(I18nProvider, null, createElement(ProjectPricing, {
      client, pendingChange: { current: pending }, onClose, id,
    })),
    { locale: 'zh' },
  );
  return { container, doc, onClose };
}

function providerRow(doc: TestDocument, provider: string): TestElement | undefined {
  return collectElements(doc.body, (el) => el.tagName === 'LI'
    && el.getAttribute('data-provider') === provider)[0];
}

test('renders metered and subscription labels with provider quota summaries', async () => {
  const nowSec = 1_800_000_000;
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  vi.setSystemTime(nowSec * 1000);
  const client = mockClient({
    models: [model('openai-model'), model('codex-model')],
    quotas: [
      {
        provider: 'openai_http', cooldown_until: nowSec + 300, consecutive_429s: 2, reset_at: null,
        quota_kind: 'transient_429', rate_limit_summary: '429 capacity',
      },
      {
        provider: 'codex_sub', cooldown_until: nowSec + 600, consecutive_429s: 1, reset_at: nowSec + 600,
        quota_kind: 'window_cooldown', rate_limit_summary: 'plan limit',
      },
    ],
  });

  const { container, doc } = await mountProjectPricing(client);

  const metered = providerRow(doc, 'openai_http');
  expect(metered).toBeDefined();
  expect(metered!.getAttribute('data-billing-domain')).toBe('metered');
  expect(metered!.textContent).toContain('按量');
  expect(metered!.textContent).toContain('429 capacity');
  expect(metered!.textContent).not.toContain('套餐');

  const subscription = providerRow(doc, 'codex_sub');
  expect(subscription).toBeDefined();
  expect(subscription!.getAttribute('data-billing-domain')).toBe('subscription');
  expect(subscription!.textContent).toContain('套餐');
  expect(subscription!.textContent).toContain('plan limit');
  expect(subscription!.textContent).not.toContain('按量');

  expect(container.textContent).toContain('openai-model');
  expect(container.textContent).toContain('codex-model');

  act(() => { vi.advanceTimersByTime(300_000); });
  expect(providerRow(doc, 'openai_http')).toBeUndefined();
  expect(doc.body.textContent).not.toContain('429 capacity');
  expect(providerRow(doc, 'codex_sub')?.textContent).toContain('plan limit');
  act(() => { vi.advanceTimersByTime(300_000); });
  expect(providerRow(doc, 'codex_sub')).toBeUndefined();
  expect(doc.body.textContent).not.toContain('plan limit');
});

test('Sheet keeps the landing id and waits for pendingChange before locating pricing rows', async () => {
  let resolve!: () => void;
  const pending = new Promise<void>(done => { resolve = done; });
  const client = mockClient({ models: [model('deep-link-model')] });
  const { container, doc, onClose } = await mountProjectPricing(client, pending, 'settings-pricing');

  const dialog = collectElements(doc.body, (el) => el.tagName === 'DIALOG'
    && (el.getAttribute('class') ?? '').split(/\s+/).includes('sheet'))[0];
  expect(dialog).toBeDefined();
  expect(dialog!.open).toBe(true);
  expect(client.getPricing).not.toHaveBeenCalled();

  const target = collectElements(container, (el) => el.getAttribute('id') === 'settings-pricing')[0];
  expect(target).toBeDefined();
  expect(target!.getAttribute('class')).toContain('pricing-modal');
  expect(target!.textContent).not.toContain('deep-link-model');

  await act(async () => {
    resolve();
    await pending;
  });

  expect(client.getPricing).toHaveBeenCalledTimes(1);
  expect(dialog!.contains(target!)).toBe(true);
  expect(target!.textContent).toContain('deep-link-model');

  const close = collectElements(dialog!, (el) => el.tagName === 'BUTTON'
    && (el.getAttribute('class') ?? '').split(/\s+/).includes('sheet__close'))[0];
  expect(close).toBeDefined();
  await act(async () => {
    close!.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
  expect(onClose).toHaveBeenCalledOnce();
});

const fire = (el: TestElement, handler: string, event: object = {}) =>
  act(async () => (propsOf(el)[handler] as (event: object) => void)(event));

test('headers sort in three steps: names naturally and without case, prices as numbers, custom prices first', async () => {
  const price = (name: string, input: number, source: PricingModelEntry['source'] = 'official_cache') =>
    ({ ...model(name), input_per_1m: input, source });
  const { container } = await mountProjectPricing(mockClient({
    models: [price('gpt-10', 9), price('gpt-5', 0.5, 'custom'), price('GPT-7', 10, 'builtin')],
  }));
  const header = (label: string) => container.find('th', (el) => el.textContent === label)!;
  async function sort(label: string) {
    await fire(header(label).find('button')!, 'onClick');
    const names = container.findAll('th', (el) => el.getAttribute('scope') === 'row').map((el) => el.textContent);
    return [header(label).getAttribute('aria-sort'), ...names];
  }

  expect(await sort('模型')).toEqual(['ascending', 'gpt-5', 'GPT-7', 'gpt-10']);
  expect(await sort('模型')).toEqual(['descending', 'gpt-10', 'GPT-7', 'gpt-5']);
  expect(await sort('模型')).toEqual(['none', 'gpt-10', 'gpt-5', 'GPT-7']);
  expect(await sort('输入')).toEqual(['ascending', 'gpt-5', 'gpt-10', 'GPT-7']);
  expect(await sort('来源')).toEqual(['ascending', 'gpt-5', 'gpt-10', 'GPT-7']);
  expect(header('输入').getAttribute('aria-sort')).toBe('none');
  expect(header('操作').find('button')).toBeUndefined();
});

test('keys keep scrolling after the focused row has left, and a refused save goes to the wrong price', async () => {
  const { container, doc } = await mountProjectPricing(mockClient({
    models: Array.from({ length: 100 }, (_, index) => ({ ...model('model-' + index), source: 'custom' as const })),
  }));
  const view = container.find('div', (el) => el.getAttribute('role') === 'region')! as TestElement & { scrollTop: number };
  const scrollToRow = (index: number) => {
    view.scrollTop = index * 41;
    return fire(view, 'onScroll', { currentTarget: view });
  };
  const button = (label: string) => container.find('button', (el) => el.textContent === label)!;
  // Comparing the elements themselves would print the whole page when they differ.
  const focused = (el: TestElement) => doc.activeElement === el;
  button('编辑').focus();
  await scrollToRow(3);
  expect(focused(button('编辑'))).toBe(true);
  await scrollToRow(50);
  expect(focused(view)).toBe(true);

  Object.assign(view, { querySelector: (selector: string) => view.querySelectorAll(selector)[0] });
  await fire(button('编辑'), 'onClick');
  const [input, cached] = view.findAll('input');
  expect(focused(input)).toBe(true);
  for (let attempt = 0; attempt < 2; attempt++) {
    await fire(cached, 'onChange', { currentTarget: { value: '' } });
    button('保存').focus();
    await fire(button('保存'), 'onClick');
    expect(focused(cached)).toBe(true);
  }
});

test('the second half of a double-click presses none of the buttons that took the place of the first', async () => {
  const client = mockClient({ models: [{ ...model('gpt'), source: 'custom' }] });
  client.saveCustomPricing.mockReturnValue(new Promise(() => {}));
  const { container } = await mountProjectPricing(client);
  const button = (label: string) => container.find('button', (el) => el.textContent === label);
  await fire(button('恢复官方价')!, 'onClick', { detail: 2 });
  expect(client.saveCustomPricing).not.toHaveBeenCalled();
  await fire(button('编辑')!, 'onClick', { detail: 1 });
  await fire(button('取消')!, 'onClick', { detail: 2 });
  expect(button('保存')).toBeDefined();
  await fire(button('取消')!, 'onClick', { detail: 1 });
  await fire(button('编辑')!, 'onClick', { detail: 2 });
  expect(button('保存')).toBeUndefined();
  await fire(button('恢复官方价')!, 'onClick', { detail: 1 });
  expect(client.saveCustomPricing).toHaveBeenCalledExactlyOnceWith({ gpt: null });
});

test('scrolling draws the rows in view, keeps an edit whose row left, and only searching or sorting returns to the top', async () => {
  const models = Array.from({ length: 300 }, (_, index) => model('model-' + String(index).padStart(3, '0')));
  const client = mockClient({ models });
  const { container } = await mountProjectPricing(client);
  const view = container.find('div', (el) => el.getAttribute('role') === 'region')! as TestElement & { scrollTop: number };
  const drawn = () => container.findAll('tr', (el) => el.hasAttribute('aria-rowindex')).slice(1);
  const row = (name: string) => drawn().find((el) => el.textContent.startsWith(name));
  const button = (scope: TestElement, label: string) => scope.find('button', (el) => el.textContent === label)!;
  async function scrollToRow(index: number) {
    view.scrollTop = index * 41;
    await fire(view, 'onScroll', { currentTarget: view });
  }

  for (const top of [0, 1, 5, 6, 7, 150, 289, 300]) {
    await scrollToRow(top);
    const rows = drawn();
    const first = Number(rows[0].getAttribute('aria-rowindex')) - 2;
    expect(rows.map((el) => el.find('code')!.textContent)).toEqual(models.slice(first, first + rows.length).map((entry) => entry.model));
    // The table is at most eleven rows high.
    expect(first).toBeLessThanOrEqual(top);
    expect(first + rows.length).toBeGreaterThanOrEqual(Math.min(300, top + 11));
    const gaps = container.findAll('td', (el) => el.className === 'pricing-modal__gap');
    const gapRows = gaps.reduce((sum, el) => sum + (propsOf(el).style as { height: number }).height / 41, 0);
    expect(gapRows + rows.length).toBe(300);
  }

  await scrollToRow(150);
  await fire(button(row('model-152')!, '编辑'), 'onClick');
  await fire(row('model-152')!.find('input')!, 'onChange', { currentTarget: { value: '7.5' } });
  await scrollToRow(0);
  expect(row('model-152')).toBeUndefined();
  await scrollToRow(150);
  expect(propsOf(row('model-152')!.find('input')!).value).toBe('7.5');

  const { cache, custom_path } = await client.getPricing();
  client.saveCustomPricing.mockResolvedValueOnce({ cache, custom_path, models: models.map((entry) =>
    entry.model === 'model-152' ? { ...entry, input_per_1m: 7.5, source: 'custom' as const } : entry) });
  await fire(button(row('model-152')!, '保存'), 'onClick');
  expect(row('model-152')!.textContent).toContain('$7.50');
  expect(view.scrollTop).toBe(150 * 41);

  await fire(container.find('input', (el) => propsOf(el).type === 'search')!, 'onChange', { currentTarget: { value: 'MODEL-1 ' } });
  expect([view.scrollTop, drawn()[0].textContent.slice(0, 9)]).toEqual([0, 'model-100']);
  await scrollToRow(50);
  await fire(button(container, '输出'), 'onClick');
  expect([view.scrollTop, drawn()[0].getAttribute('aria-rowindex')]).toEqual([0, '2']);
});

test('does not run the live clock for expired cached quotas and stops ticking once active cooldowns expire', async () => {
  const nowSec = 1_800_000_000;
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  vi.setSystemTime(nowSec * 1000);

  await mountProjectPricing(mockClient({
    quotas: [{
      provider: 'openai_http', cooldown_until: nowSec - 10, consecutive_429s: 1, reset_at: null,
      quota_kind: 'transient_429', rate_limit_summary: 'old 429',
    }],
  }));
  expect(vi.getTimerCount()).toBe(0);
  unmountAll();

  await mountProjectPricing(mockClient({
    quotas: [{
      provider: 'codex_sub', cooldown_until: nowSec + 5, consecutive_429s: 1, reset_at: nowSec + 5,
      quota_kind: 'window_cooldown', rate_limit_summary: 'plan limit',
    }],
  }));
  expect(vi.getTimerCount()).toBe(1);

  act(() => { vi.advanceTimersByTime(5_000); });
  expect(vi.getTimerCount()).toBe(0);
});
