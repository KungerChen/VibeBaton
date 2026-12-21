import { act, createElement, type ComponentProps, type RefObject } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { collectElements, stubTestDom, type TestDocument, type TestElement } from '../../testSupport/reactDom';
import type { PricingModelEntry, PricingStatusResponse, ProviderQuotaEntry } from '../../types/graph';
import { ProjectPricing } from './ProjectPricing';

type PricingClient = ComponentProps<typeof ProjectPricing>['client'];

function model(name: string): PricingModelEntry {
  return { model: name, source: 'builtin', input_per_1m: 1, cached_input_per_1m: 0.1, output_per_1m: 2 };
}

function catalog(models: PricingModelEntry[]): PricingStatusResponse {
  return {
    models,
    cache: {
      path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24,
      auto_sync: false, source_url: '',
    },
    custom_path: '',
  };
}

function mockClient({
  models = [], quotas = [],
}: { models?: PricingModelEntry[]; quotas?: ProviderQuotaEntry[] } = {}) {
  const response = catalog(models);
  return {
    getPricing: vi.fn<PricingClient['getPricing']>().mockResolvedValue(response),
    syncPricing: vi.fn<PricingClient['syncPricing']>().mockResolvedValue({
      ok: true, fetched: false, skipped_fresh: true, model_count: models.length, error: null, catalog: response,
    }),
    saveCustomPricing: vi.fn<PricingClient['saveCustomPricing']>().mockResolvedValue(response),
    cachedQuotas: vi.fn<NonNullable<PricingClient['cachedQuotas']>>().mockReturnValue(quotas),
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

let root: Root | undefined;

afterEach(async () => {
  if (root) await act(async () => root?.unmount());
  root = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mount({
  client = mockClient(),
  pendingChange = { current: null },
  onClose = vi.fn(),
  id,
  locale = 'zh',
}: {
  client?: PricingClient;
  pendingChange?: RefObject<Promise<void> | null>;
  onClose?: () => void;
  id?: string;
  locale?: Locale;
} = {}) {
  const { container, doc, root: mounted } = stubTestDom(createRoot, { locale, stubGlobal: vi.stubGlobal });
  const testRoot = mounted as unknown as Root;
  root = testRoot;
  await act(async () => {
    testRoot.render(createElement(I18nProvider, null, createElement(ProjectPricing, {
      client, pendingChange, onClose, id,
    })));
  });
  await settle();
  return { client, container, doc, onClose };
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

  const { container, doc } = await mount({ client });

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
});

test('Sheet keeps the landing id and waits for pendingChange before locating pricing rows', async () => {
  const pending = deferred<void>();
  const pendingChange: RefObject<Promise<void> | null> = { current: pending.promise };
  const client = mockClient({ models: [model('deep-link-model')] });
  const onClose = vi.fn();

  const { container, doc } = await mount({ client, pendingChange, onClose, id: 'settings-pricing' });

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
    pending.resolve();
    await pending.promise;
  });
  await settle();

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

test('hides a provider quota summary once its cooldown reaches zero', async () => {
  const nowSec = 1_800_000_000;
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  vi.setSystemTime(nowSec * 1000);
  const client = mockClient({
    quotas: [{
      provider: 'openai_http', cooldown_until: nowSec + 5, consecutive_429s: 2, reset_at: null,
      quota_kind: 'transient_429', rate_limit_summary: '429 capacity',
    }],
  });

  const { doc } = await mount({ client });
  expect(providerRow(doc, 'openai_http')?.textContent).toContain('429 capacity');

  await act(async () => {
    vi.advanceTimersByTime(10_000);
    await Promise.resolve();
  });

  expect(providerRow(doc, 'openai_http')).toBeUndefined();
  expect(doc.body.textContent).not.toContain('429 capacity');
});
