import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import type { AssistantApiClient } from './api';
import { createAssistantStore } from './assistantStore';
import { CompactBanner } from './CompactBanner';
import { ContextPopover } from './ContextPopover';
import { QuotaPopover } from './QuotaPopover';
import type { AssistantCompactResult, AssistantQuota, AssistantTelemetry } from './types';

let root: Root | undefined;
const connection = {
  channel: 'api', provider: 'original-provider', model: 'original-model', tierDecision: 'page_only',
  dataDestination: 'fixture.invalid', window_tokens: 100_000,
} as const;

function mount() {
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', { document, HTMLIFrameElement: class HTMLIFrameElement {} });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div') as TestElement;
  root = createRoot(container as unknown as HTMLElement);
  return container;
}

function createFixture(telemetry: AssistantTelemetry = {}) {
  const compactSession = vi.fn<AssistantApiClient['compactSession']>();
  const fetchQuota = vi.fn<AssistantApiClient['fetchQuota']>();
  const startChat: AssistantApiClient['startChat'] = (_request, emit) => ({
    finished: Promise.resolve().then(() => emit({
      type: 'done', session_id: 'session', text: 'Done', tier: 'page_only', stopped: false, references: [],
      usage: null, reported_cost_usd: null, telemetry,
    })),
    stop: async () => null,
  });
  return { store: createAssistantStore({ startChat, compactSession, fetchQuota }), compactSession, fetchQuota };
}

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test('shows 0% for an empty chat and scales estimated segments to measured context with separate cost sources', async () => {
  const container = mount();
  const { store } = createFixture({
    context_prompt_tokens: 60_000, window_tokens: 100_000, total_input_tokens: 120_000,
    context_parts: { messages: 10_000, tools: 5000, system: 0, memory: 0 },
    turn_cost_usd: 0.08, cost_source: 'billed', session_cost_usd: 0.1, session_cost_source: 'api_estimate',
    total_cost_usd: 0.15, total_cost_source: 'api_estimate', cache_savings_usd: 0.02, cached_tokens: 60_000,
  });
  await act(async () => root!.render(createElement(ContextPopover, { store, locale: 'en' })));
  expect(container.textContent).toContain('0%');
  await act(async () => store.send('Analyze this'));
  const meter = collectElements(container, (el) => el.attributes.role === 'progressbar')[0];
  expect(meter.attributes['aria-valuenow']).toBe('60');
  const parts = collectElements(meter, (el) => !!el.attributes['data-part']);
  expect(parts.map((el) => el.style.width)).toEqual(['40%', '20%', '0%', '0%']);
  expect(collectElements(container, (el) => el.attributes.title === 'Estimated breakdown')).toHaveLength(1);
  expect(container.textContent).toContain('40K');
  expect(container.textContent).toContain('20K');
  expect(container.textContent).toContain('$0.08');
  expect(container.textContent).toContain('$0.10');
  expect(container.textContent).toContain('$0.15');
  expect(container.textContent).toContain('Reported cost (This turn) · API-equivalent estimate (This session, Total cost)');
  expect(container.textContent).toContain('Hit 50%');
  const detailsToggle = collectElements(container, (el) => el.tagName === 'BUTTON' && 'aria-controls' in el.attributes)[0];
  expect(detailsToggle.attributes['aria-expanded']).toBe('false');
  act(() => { (propsOf(detailsToggle).onClick as () => void)(); });
  expect(detailsToggle.attributes['aria-expanded']).toBe('true');
  expect(collectElements(container, (el) => el.attributes.id === detailsToggle.attributes['aria-controls'])[0]
    .attributes['aria-hidden']).toBe('false');

  const aggregated = createFixture({
    turn_cost_usd: 0.08, cost_source: 'api_estimate', session_cost_usd: 0.1, session_cost_source: 'api_estimate',
    total_cost_usd: 0.15, total_cost_source: 'api_estimate', cache_savings_usd: 0.02,
  });
  await act(async () => {
    root!.render(createElement(ContextPopover, { store: aggregated.store, locale: 'en' }));
    await aggregated.store.send('Compare the totals');
  });
  expect(container.textContent.match(/API-equivalent estimate/g)).toHaveLength(1);
  expect(container.textContent).toContain('API-equivalent estimate · Cache saved ~$0.02');
});

test('shows cooldown with an immediate switch action, then renders the low and unlimited meters by provider', async () => {
  vi.useFakeTimers();
  const container = mount();
  const { store, fetchQuota } = createFixture();
  const onSwitchModel = vi.fn();
  const quota: AssistantQuota = {
    provider: connection.provider, provider_label: 'Original Provider', remaining_percent: 22,
    cooldown_until: Date.now() / 1000 + 2, reset_at: null, requests: 42, monthly_cost_usd: null, unlimited: false,
  };
  fetchQuota.mockResolvedValueOnce(quota)
    .mockResolvedValueOnce({ ...quota, provider: 'second', cooldown_until: null, monthly_cost_usd: 14, unlimited: true });
  const render = (provider: string) => root!.render(createElement(QuotaPopover, { store, provider, locale: 'en', onSwitchModel }));
  await act(async () => { render(connection.provider); });
  expect(container.textContent).toContain('Original Provider');
  expect(container.textContent).toContain('Rate limited for 0:02');
  const switchButton = collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === 'Switch model')[0];
  act(() => { (propsOf(switchButton).onClick as () => void)(); });
  expect(onSwitchModel).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(container.textContent).toContain('Rate limited for 0:01');
  await act(async () => { render('second'); });
  expect(container.textContent).toContain('Used $14.00 this month');
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); render(connection.provider); });
  expect(container.textContent).toContain('Remaining 22%');
  expect(collectElements(container, (el) => el.attributes.role === 'progressbar')[0]
    .attributes['aria-valuetext']).toBe('Low quota · Remaining 22%');
});

test('recalculates the compacted comparison for the chosen window and pauses dismissal during focus', async () => {
  vi.useFakeTimers();
  const container = mount();
  const { store, compactSession } = createFixture({ context_prompt_tokens: 76_000, window_tokens: 100_000 });
  let finish!: (value: AssistantCompactResult) => void;
  compactSession.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  const onLocate = vi.fn();
  const render = (windowTokens?: number) => root!.render(createElement(CompactBanner, { store, locale: 'en', onLocate, windowTokens }));
  await act(async () => { render(); await store.send('Analyze this'); });
  expect(container.textContent).toContain('Context is 76% full');
  const compactButton = collectElements(container, (el) => el.tagName === 'BUTTON')[0];
  act(() => { (propsOf(compactButton).onClick as () => void)(); });
  expect(container.textContent).toContain('Compacting');
  await act(async () => { finish({
    divider: { kind: 'compacted', archived_messages: [], note: '' },
    before_tokens: 76_000, after_tokens: 46_000, released_tokens: 30_000,
  }); });
  expect(container.textContent).toContain('Freed 30K, from 76% to 46%');
  await act(async () => { render(200_000); await vi.advanceTimersByTimeAsync(1000); });
  expect(container.textContent).toContain('Freed 30K, from 38% to 23%');
  const banner = collectElements(container, (el) => el.attributes['data-status'] === 'done')[0];
  const locate = collectElements(banner, (el) => el.textContent === 'View' && el.tagName === 'BUTTON')[0];
  act(() => {
    (propsOf(banner).onFocus as () => void)();
    (propsOf(locate).onClick as () => void)();
  });
  expect(onLocate).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(banner.attributes['data-status']).toBe('done');
  act(() => { (propsOf(banner).onBlur as (event: object) => void)({ currentTarget: banner, relatedTarget: null }); });
  await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
  expect(banner.attributes['data-status']).toBe('closed');
  expect(banner.attributes['aria-hidden']).toBe('true');
});
