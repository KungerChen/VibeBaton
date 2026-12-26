import { act, createElement } from 'react';
import type { ChangeEvent, ComponentProps, MouseEvent } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { PricingModelEntry, PricingStatusResponse, PricingSyncResponse } from '../../types/graph';
import { formatUnitPrice } from './billingFormat';
import { ProjectPricing } from '../settings/ProjectPricing';

type PricingClient = ComponentProps<typeof ProjectPricing>['client'];

const custom: PricingModelEntry = {
  model: 'custom-model',
  source: 'custom',
  input_per_1m: 0.3,
  cached_input_per_1m: 0.006,
  output_per_1m: 1.2,
};

const official: PricingModelEntry = {
  model: 'official-model',
  source: 'official_cache',
  input_per_1m: 3,
  cached_input_per_1m: 0.3,
  output_per_1m: 15,
};

const builtin: PricingModelEntry = {
  model: 'builtin-model',
  source: 'builtin',
  input_per_1m: 2.5,
  cached_input_per_1m: 1.25,
  output_per_1m: 10,
};

const catalog: PricingStatusResponse = {
  models: [custom, official, builtin],
  cache: {
    path: 'pricing-cache.json',
    fetched_at: null,
    age_sec: null,
    stale: true,
    refresh_interval_hours: 24,
    auto_sync: true,
    source_url: 'https://example.test/pricing.json',
  },
  custom_path: 'custom-pricing.json',
};

const fetchedAt = '2026-11-22T09:00:00Z';
const synced: PricingSyncResponse = {
  ok: true,
  fetched: true,
  skipped_fresh: false,
  model_count: 3,
  error: null,
  catalog: { ...catalog, cache: { ...catalog.cache, fetched_at: fetchedAt, age_sec: 0, stale: false } },
};

function mockClient() {
  return {
    getPricing: vi.fn<PricingClient['getPricing']>().mockResolvedValue(catalog),
    syncPricing: vi.fn<PricingClient['syncPricing']>().mockResolvedValue(synced),
    saveCustomPricing: vi.fn<PricingClient['saveCustomPricing']>().mockResolvedValue(catalog),
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function button(node: TestElement, label: string) {
  const match = collectElements(node, (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
  if (!match) throw new Error(`Missing button: ${label}`);
  return propsOf(match) as unknown as ComponentProps<'button'>;
}

function input(node: TestElement, label: string) {
  const match = collectElements(node, (el) => el.tagName === 'INPUT' && propsOf(el)['aria-label'] === label)[0];
  if (!match) throw new Error(`Missing input: ${label}`);
  return propsOf(match) as unknown as ComponentProps<'input'>;
}

function numberInputs(node: TestElement) {
  return collectElements(node, (el) => el.tagName === 'INPUT' && propsOf(el).type === 'number');
}

async function click(props: ComponentProps<'button'>) {
  expect(props.disabled).not.toBe(true);
  await act(async () => props.onClick?.({} as MouseEvent<HTMLButtonElement>));
}

async function enterRate(node: TestElement, label: string, value: string) {
  const props = input(node, label);
  expect(props).toMatchObject({ type: 'number', min: 0, step: 'any' });
  await act(async () => props.onChange?.({ currentTarget: { value } } as ChangeEvent<HTMLInputElement>));
}

describe('PricingModal', () => {
  const copy = MESSAGES.en.pricing;

  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
  });

  async function mountPricing(
    client: PricingClient,
    { locale = 'en', open = true }: { locale?: Locale; open?: boolean } = {},
  ) {
    const onClose = vi.fn();
    const pendingChange = { current: null };
    const element = (next: boolean) => createElement(I18nProvider, {
      children: next ? createElement(ProjectPricing, { pendingChange, onClose, client }) : null,
    });
    const { container, render } = await mount(element(open), { locale });
    async function setOpen(next: boolean) {
      await render(element(next));
    }
    function dialog() {
      const match = collectElements(container, (el) => el.tagName === 'DIALOG')[0];
      if (!match) throw new Error('Missing pricing dialog');
      return match;
    }
    function row(model: string) {
      const match = collectElements(dialog(), (el) => el.tagName === 'TR'
        && collectElements(el, (child) => child.tagName === 'CODE' && child.textContent === model).length > 0)[0];
      if (!match) throw new Error(`Missing pricing row: ${model}`);
      return match;
    }
    return { container, dialog, row, setOpen, onClose };
  }

  test.each(['en', 'zh'] as const)('renders the localized pricing catalog in %s', async (locale) => {
    const localized = MESSAGES[locale].pricing;
    const { dialog, row, onClose } = await mountPricing(mockClient(), { locale });
    expect(collectElements(dialog(), (el) => el.tagName === 'H2')[0]?.textContent).toBe(localized.title);
    const text = dialog().textContent;
    expect(text).toContain(localized.unit);
    expect(text).toContain(localized.neverSynced);
    expect(text).toContain(localized.autoSyncEvery24h);
    expect(text).toContain(localized.stale);
    expect(text).not.toMatch(/opencode/i);
    for (const [entry, source] of [
      [custom, localized.sourceCustom],
      [official, localized.sourceOfficialCache],
      [builtin, localized.sourceBuiltin],
    ] as const) {
      const rowText = row(entry.model).textContent;
      expect(rowText).toContain(source);
      expect(rowText).toContain(formatUnitPrice(entry.input_per_1m, locale));
      expect(rowText).toContain(formatUnitPrice(entry.cached_input_per_1m, locale));
      expect(rowText).toContain(formatUnitPrice(entry.output_per_1m, locale));
    }
    await click(button(dialog(), localized.close));
    expect(onClose).toHaveBeenCalledOnce();
  });

  test('forces sync, marks it pending, and updates the date and stale badge', async () => {
    const client = mockClient();
    const pending = deferred<PricingSyncResponse>();
    client.syncPricing.mockReturnValueOnce(pending.promise);
    const { dialog, row } = await mountPricing(client);
    await click(button(dialog(), copy.syncButton));

    expect(client.syncPricing).toHaveBeenCalledExactlyOnceWith(true);
    expect(button(dialog(), copy.syncing)).toMatchObject({ disabled: true, 'aria-busy': true });
    expect(button(row(builtin.model), copy.edit).disabled).toBe(true);

    await act(async () => pending.resolve(synced));
    const text = dialog().textContent;
    expect(text).toContain(copy.lastSynced);
    expect(collectElements(dialog(), (el) => el.tagName === 'TIME').map((el) => propsOf(el).dateTime)).toEqual([fetchedAt]);
    expect(text).toContain(new Date(fetchedAt).toLocaleString('en', { dateStyle: 'medium', timeStyle: 'short' }));
    expect(text).not.toContain(copy.neverSynced);
    expect(text).not.toContain(copy.stale);
    expect(button(dialog(), copy.syncButton).disabled).toBe(false);
  });

  test('reports an unsuccessful sync and keeps the returned catalog available', async () => {
    const client = mockClient();
    client.syncPricing.mockResolvedValueOnce({ ...synced, ok: false, catalog });
    const { dialog, row } = await mountPricing(client);
    await click(button(dialog(), copy.syncButton));

    expect(dialog().textContent).toContain(copy.syncFailed);
    expect(row(official.model).textContent).toContain(copy.sourceOfficialCache);
    expect(button(dialog(), copy.syncButton).disabled).toBe(false);
  });

  test('can retry through sync when the initial catalog load fails', async () => {
    const client = mockClient();
    client.getPricing.mockRejectedValueOnce(new Error('offline'));
    const { dialog } = await mountPricing(client);
    expect(dialog().textContent).toContain(copy.syncFailed);

    await click(button(dialog(), copy.syncButton));
    expect(dialog().textContent).toContain(copy.lastSynced);
    expect(dialog().textContent).not.toContain(copy.syncFailed);
  });

  test('omits the 24-hour label when auto-sync is off', async () => {
    const client = mockClient();
    client.getPricing.mockResolvedValueOnce({ ...catalog, cache: { ...catalog.cache, auto_sync: false } });
    const { dialog } = await mountPricing(client);
    expect(dialog().textContent).not.toContain(copy.autoSyncEvery24h);
  });

  test.each([
    { column: 'input', value: '' },
    { column: 'cached', value: '-1' },
    { column: 'output', value: '1e309' },
  ] as const)('rejects an invalid $column rate ($value) and explains it outside the fixed-height row', async ({ column, value }) => {
    const client = mockClient();
    const { dialog, row } = await mountPricing(client);
    const model = builtin.model;
    const label = `${copy.columns[column]} ${model}`;
    await click(button(row(model), copy.edit));
    await enterRate(row(model), label, value);
    await click(button(row(model), copy.save));

    expect(client.saveCustomPricing).not.toHaveBeenCalled();
    const field = input(row(model), label);
    expect(field['aria-invalid']).toBe(true);
    const [note] = collectElements(dialog(), (el) => el.getAttribute('role') === 'alert');
    expect(note.textContent).toContain(model);
    expect(row(model).contains(note)).toBe(false);
    expect(field['aria-describedby']?.split(' ')).toContain(note.getAttribute('id'));
  });

  test('saves decimal and zero rates and displays the returned custom price', async () => {
    const client = mockClient();
    const rates = { input_per_1m: 1.5, cached_input_per_1m: 0, output_per_1m: 6.25 };
    client.saveCustomPricing.mockResolvedValueOnce({
      ...catalog,
      models: [custom, official, { ...builtin, ...rates, source: 'custom' }],
    });
    const { dialog, row } = await mountPricing(client);
    const model = builtin.model;
    await click(button(row(model), copy.edit));
    await enterRate(row(model), `${copy.columns.input} ${model}`, '1.5');
    await enterRate(row(model), `${copy.columns.cached} ${model}`, '0');
    await enterRate(row(model), `${copy.columns.output} ${model}`, '6.25');
    await click(button(row(model), copy.save));

    expect(client.saveCustomPricing).toHaveBeenCalledExactlyOnceWith({ [model]: rates });
    const rowElement = row(model);
    expect(rowElement.textContent).toContain(copy.sourceCustom);
    expect(rowElement.textContent).toContain(formatUnitPrice(rates.input_per_1m, 'en'));
    expect(numberInputs(rowElement)).toHaveLength(0);
    // Beside the last sync: a line of its own would push the table down.
    expect(dialog().querySelectorAll('.pricing-modal__sync')[0].textContent).toContain(copy.saved);
  });

  test('cancels edits without writing rates', async () => {
    const client = mockClient();
    const { row } = await mountPricing(client);
    const model = builtin.model;
    await click(button(row(model), copy.edit));
    await enterRate(row(model), `${copy.columns.input} ${model}`, '25');
    await click(button(row(model), copy.cancel));

    expect(client.saveCustomPricing).not.toHaveBeenCalled();
    expect(row(model).textContent).toContain(formatUnitPrice(builtin.input_per_1m, 'en'));
    expect(numberInputs(row(model))).toHaveLength(0);
  });

  test('resets only a custom row by sending a null override', async () => {
    const client = mockClient();
    client.saveCustomPricing.mockResolvedValueOnce({
      ...catalog,
      models: [{ ...custom, source: 'builtin' }, official, builtin],
    });
    const { row } = await mountPricing(client);
    expect(row(official.model).textContent).not.toContain(copy.resetToOfficial);
    expect(row(builtin.model).textContent).not.toContain(copy.resetToOfficial);
    // Edit is the last button of every row, below the heading.
    for (const { model } of [custom, official, builtin]) expect(row(model).findAll('button', () => true).at(-1)!.textContent).toBe(copy.edit);
    await click(button(row(custom.model), copy.resetToOfficial));

    expect(client.saveCustomPricing).toHaveBeenCalledExactlyOnceWith({ [custom.model]: null });
    expect(row(custom.model).textContent).toContain(copy.sourceBuiltin);
    expect(row(custom.model).textContent).not.toContain(copy.resetToOfficial);
  });

  test('loads on open and waits for a pending update before reloading', async () => {
    const client = mockClient();
    const pending = deferred<PricingStatusResponse>();
    client.saveCustomPricing.mockReturnValueOnce(pending.promise);
    const { container, dialog, row, setOpen } = await mountPricing(client, { open: false });
    expect(client.getPricing).not.toHaveBeenCalled();
    expect(collectElements(container, (el) => el.tagName === 'DIALOG')).toHaveLength(0);

    await setOpen(true);
    expect(client.getPricing).toHaveBeenCalledTimes(1);
    await click(button(row(custom.model), copy.resetToOfficial));
    expect(button(dialog(), copy.syncButton).disabled).toBe(true);

    await setOpen(false);
    await setOpen(true);
    expect(client.getPricing).toHaveBeenCalledTimes(1);
    client.getPricing.mockResolvedValueOnce(synced.catalog);
    await act(async () => pending.resolve(catalog));
    expect(client.getPricing).toHaveBeenCalledTimes(2);
    expect(dialog().textContent).toContain(copy.lastSynced);
  });

  test('surfaces an inline alert when saving custom prices fails', async () => {
    const client = mockClient();
    client.saveCustomPricing.mockRejectedValueOnce(new Error('disk full'));
    const { dialog, row } = await mountPricing(client);
    const model = builtin.model;
    await click(button(row(model), copy.edit));
    await enterRate(row(model), `${copy.columns.input} ${model}`, '2.0');
    await click(button(row(model), copy.save));

    expect(dialog().textContent).toContain(copy.saveFailed);
    // Below the table, so that Save is still under the mouse for another try.
    const [table, alert] = collectElements(dialog(), (el) => el.tagName === 'TABLE' || propsOf(el).role === 'alert');
    expect([table.tagName, alert.textContent]).toEqual(['TABLE', copy.saveFailed]);
  });

  test('filters models by search query, shows count badge, clears search, and displays empty state', async () => {
    const client = mockClient();
    const { dialog } = await mountPricing(client);
    expect(dialog().textContent).toContain(copy.searchCount(3, 3));

    const searchProps = input(dialog(), copy.searchLabel);
    await act(async () => searchProps.onChange?.({ currentTarget: { value: 'OFFI' } } as ChangeEvent<HTMLInputElement>));

    const filteredText = dialog().textContent;
    expect(filteredText).toContain(official.model);
    expect(filteredText).not.toContain(custom.model);
    expect(filteredText).not.toContain(builtin.model);
    expect(filteredText).toContain(copy.searchCount(1, 3));

    const missingProps = input(dialog(), copy.searchLabel);
    await act(async () => missingProps.onChange?.({ currentTarget: { value: 'nonexistent-model-xyz' } } as ChangeEvent<HTMLInputElement>));
    const emptyText = dialog().textContent;
    expect(emptyText).toContain(copy.noMatches);
    expect(emptyText).toContain(copy.searchCount(0, 3));

    await click(button(dialog(), copy.clearSearch));
    const resetText = dialog().textContent;
    expect(resetText).toContain(custom.model);
    expect(resetText).toContain(official.model);
    expect(resetText).toContain(builtin.model);
  });
});
