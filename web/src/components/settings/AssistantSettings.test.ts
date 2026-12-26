import { act, createElement } from 'react';
import { afterEach, assert, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { assistantStore, type AssistantState } from '../assistant/assistantStore';
import type { AssistantConfig, AssistantConfigUpdate, AssistantModelsResponse, AssistantUsage, ProbeResponse } from '../assistant/types';
import { AssistantSettings, type AssistantSettingsClient } from './AssistantSettings';
import { DateFields, rangeSeconds, type DayRangePickerProps } from './AssistantUsageGroup';
import { SETTINGS_COPY } from './copy';
import { SettingsDraftsProvider, SettingsSaveBar, useSettingsDrafts } from './settingsDrafts';

// The calendar itself needs a real page. This one offers the two days the tests choose.
const DAYS = { from: new Date(2026, 11, 8), to: new Date(2026, 11, 17) };
vi.mock('./UsageCalendar', () => ({
  default: ({ onPick }: DayRangePickerProps) => ['', 'stay'].map((pick) => createElement('button', { key: pick, 'data-pick': pick, onClick: () => onPick(DAYS, !!pick) })),
}));

const copy = SETTINGS_COPY.en.model;
const CONFIG: AssistantConfig = {
  mode: 'default', cli: { provider: '', model: '', effort: null },
  api: { source: 'custom', base_url: '', model: '', effort: null, headers: {} },
  probes: {}, api_key_masked: '',
  advanced: { context_window_tokens: 128_000, compact_ratio: 0.8, tool_call_cap: 50, max_message_chars: 100_000, session_idle_hours: 24, memoryInjectChars: 3_000 },
};
const TEAM = 'https://team.example/v1';
const MODELS: AssistantModelsResponse = {
  source: 'custom', readiness: [], models: [], allow_manual: false,
  providers: [
    { name: 'team_http', base_url: TEAM, configured: true, models: [{ id: 'team-model', label: 'Team model', efforts: ['low', 'high'] }] },
    { name: 'gemini_http', base_url: 'https://gemini.example/v1', configured: false, models: [{ id: 'gemini-x', label: 'Gemini X', efforts: [] }] },
  ],
  clis: [{ name: 'codex_sub', tool: 'codex', args: [], models: [{ id: 'gpt-6', label: 'GPT-6', efforts: ['low'] }] }],
};
const PROBE: ProbeResponse = {
  base_url: TEAM, model: 'team-model', tier: 'query_on_demand_stream', effort_fallback: false,
  probe: { plain: true, sse_text: true, tools: true, stream_tools: true, timestamp: '2026-12-22T00:00:00Z', reason: '' },
};

afterEach(() => { unmountAll(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function makeClient(overrides: Partial<AssistantSettingsClient> = {}): AssistantSettingsClient {
  let config = structuredClone(CONFIG);
  return {
    getConfig: vi.fn(async () => structuredClone(config)),
    updateConfig: vi.fn(async (update: AssistantConfigUpdate) => {
      config = { ...config, ...update, cli: { ...config.cli, ...update.cli }, api: { ...config.api, ...update.api },
        advanced: { ...config.advanced, ...update.advanced } } as AssistantConfig;
      return structuredClone(config);
    }),
    // The server keeps the result with the settings.
    probe: vi.fn(async () => { config.probes = { [TEAM]: { 'team-model': PROBE.probe } }; return structuredClone(PROBE); }),
    getModels: vi.fn(async () => structuredClone(MODELS)),
    getUsage: vi.fn(async () => ({ calls: 3, tokens: 120, reported_cost_usd: 0.25, unreported_calls: 1, models: [
      { provider: 'codex_sub', model: 'gpt-6', calls: 1, input_tokens: 80, output_tokens: 20, reported_cost_usd: 0, unreported_calls: 1 },
      { provider: 'team_http', model: 'team-model', calls: 2, input_tokens: 15, output_tokens: 5, reported_cost_usd: 0.25, unreported_calls: 0 },
    ] })),
    fetchProfile: vi.fn(async () => ({ profile: { name: 'Mira', avatar: 'compass' as const, personality: 'warm_companion' }, path_available: true, scope: 'local' as const })),
    putProfile: vi.fn(),
    previewProfile: vi.fn(async () => ({ text: 'A real reply.', provider: 'team_http', model: 'team-model' })),
    ...overrides,
  };
}

async function open(client = makeClient(), onOpenProviders = vi.fn()) {
  const { container } = await mount(createElement(I18nProvider, null, createElement(AssistantSettings, { client, onOpenProviders })));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const all = (test: (el: TestElement) => boolean) => collectElements(container, test);
  const get = (name: string) => { const [el] = all((node) => node.hasAttribute(name)); assert(el, `Missing ${name}`); return el; };
  const trigger = () => { const [el] = all((node) => node.getAttribute('aria-haspopup') === 'listbox'); assert(el, 'Missing the model picker'); return el; };
  const press = (el: TestElement) => act(async () => {
    el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  const rows = () => collectElements(container.ownerDocument.body, (el) => el.getAttribute('role') === 'option');
  const pick = async (label: string) => {
    await press(trigger());
    const row = rows().find((el) => el.textContent.includes(label));
    assert(row, `Missing option ${label}`);
    await press(row);
  };
  return { container, client, all, get, trigger, press, rows, pick, onOpenProviders };
}

test('offers only the models of configured providers, and no place to type a key or an address', async () => {
  const { container, trigger, press, rows, all } = await open();
  await press(trigger());
  const text = rows().map((row) => row.textContent).join('\n');
  expect(text).toContain(copy.auto);
  expect(text).toContain('Team model');
  expect(text).toContain('GPT-6');
  expect(text).not.toContain('Gemini X');
  expect(all((el) => ['password', 'url'].includes(String(el.getAttribute('type'))))).toHaveLength(0);
  expect(container.textContent).not.toMatch(/API key|Endpoint URL/);
});

test('choosing an HTTP model saves it, checks it once and says what it can do', async () => {
  const { client, pick, get, container } = await open();
  await pick('Team model');
  expect(client.updateConfig).toHaveBeenCalledExactlyOnceWith({ mode: 'api', api: { source: 'team_http', model: 'team-model', effort: null } });
  expect(client.probe).toHaveBeenCalledOnce();
  expect(get('data-assistant-status').textContent).toBe(copy.readyTools);
  expect(container.textContent).toContain(copy.destination.replace('{name}', 'team.example'));
  const effort = get('data-assistant-effort');
  await act(async () => { await (propsOf(effort).onChange as (event: object) => void)({ currentTarget: { value: 'high' } }); });
  expect(client.updateConfig).toHaveBeenLastCalledWith({ mode: 'api', api: { source: 'team_http', model: 'team-model', effort: 'high' } });
  // It already answered, so a new effort does not send another billed check.
  expect(client.probe).toHaveBeenCalledOnce();
});

test('a command-line model needs no check, and Automatic hands the choice back', async () => {
  const { client, pick, get } = await open();
  await pick('GPT-6');
  expect(client.updateConfig).toHaveBeenLastCalledWith({ mode: 'cli', cli: { provider: 'codex_sub', model: 'gpt-6', effort: null } });
  expect(client.probe).not.toHaveBeenCalled();
  expect(get('data-assistant-status').textContent).toBe(copy.readyPage);
  await pick(copy.auto);
  expect(client.updateConfig).toHaveBeenLastCalledWith({ mode: 'default' });
});

test('a failed check shows the reason and can be repeated', async () => {
  const client = makeClient({ probe: vi.fn(async () => ({ ...PROBE, probe: { ...PROBE.probe, plain: false, reason: 'HTTP 401' } })) });
  const { pick, get, container, press } = await open(client);
  await pick('Team model');
  expect(get('data-assistant-status').textContent).toBe(copy.failed);
  expect(container.textContent).toContain('HTTP 401');
  await press(get('data-assistant-probe'));
  expect(client.probe).toHaveBeenCalledTimes(2);
});

test('without a configured provider it points to Providers', async () => {
  const { get, press, onOpenProviders, container } = await open(makeClient({
    getModels: vi.fn(async () => ({ ...structuredClone(MODELS), clis: [], providers: [MODELS.providers[1]] })) }));
  expect(container.textContent).toContain(copy.none);
  await press(get('data-open-providers'));
  expect(onOpenProviders).toHaveBeenCalledOnce();
});

test('a saved model whose provider is gone stays visible until another one is chosen', async () => {
  const { trigger } = await open(makeClient({
    getConfig: vi.fn(async () => ({ ...structuredClone(CONFIG), mode: 'cli' as const, cli: { provider: 'old_cli', model: 'old-model', effort: null } })) }));
  expect(trigger().textContent).toContain('old-model');
});

test('a provider in cooldown is marked in the model list', async () => {
  const state = assistantStore.getSnapshot();
  vi.spyOn(assistantStore, 'getSnapshot').mockReturnValue({ ...state, quotas: {
    codex_sub: { quota: { provider: 'codex_sub', cooldown_until: Date.now() / 1000 + 600 } },
  } } as unknown as AssistantState);
  const { trigger, press, rows } = await open();
  await press(trigger());
  const row = rows().find((el) => el.textContent.includes('GPT-6'));
  expect(row?.textContent).toMatch(/cool/i);
});

test('an advanced value out of range says so; the thinking switch saves by itself', async () => {
  const { all, get, client, press, container } = await open();
  const cap = all((el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap')[0];
  await act(async () => { (propsOf(cap).onChange as (event: object) => void)({ currentTarget: { value: '99999' } }); });
  expect(cap.getAttribute('aria-invalid')).toBe('true');
  expect(all((el) => el.getAttribute('data-assistant-field-error') === 'tool_call_cap')).toHaveLength(1);
  await press(get('data-assistant-show-thinking'));
  expect(client.updateConfig).toHaveBeenCalledExactlyOnceWith({ show_thinking: true });
  expect(container.textContent).toContain('$0.25');
});

test('the persona stays reachable when the model settings cannot be read', async () => {
  const { all } = await open(makeClient({ getConfig: vi.fn(async () => { throw new Error('offline'); }) }));
  expect(all((el) => el.getAttribute('id') === 'settings-persona')).toHaveLength(1);
});

test('usage lists every model with its own calls, tokens and cost, for the chosen period', async () => {
  const { container, client, all, press } = await open();
  const rows = () => all((el) => el.hasAttribute('data-usage-model')).map((el) => [el.getAttribute('data-usage-model'), el.childNodes.slice(1).map((cell) => cell.textContent)]);
  expect(client.getUsage).toHaveBeenLastCalledWith(30);
  // A model that never reported a cost shows a dash, not zero.
  expect(rows()).toEqual([['gpt-6', ['1', '80', '20', '\u2014']], ['team-model', ['2', '15', '5', '$0.25']]]);
  await press(all((el) => el.tagName === 'BUTTON' && el.textContent === SETTINGS_COPY.en.usage.ranges.all)[0]);
  expect(client.getUsage).toHaveBeenLastCalledWith(undefined);
  expect(container.textContent).toContain(SETTINGS_COPY.en.usage.note);
});

test('chosen dates replace the period until a period is chosen again', async () => {
  const { container, client, all, press } = await open();
  const labels = SETTINGS_COPY.en.usage.ranges;
  const periods = () => all((el) => el.getAttribute('role') === 'radio' && Object.values(labels).includes(el.textContent));
  const dates = () => all((el) => el.className.includes('usage-period__dates'))[0];
  const calendar = () => collectElements(container.ownerDocument.body, (el) => el.hasAttribute('data-pick'));
  expect(dates().textContent).toBe('Custom');
  const card = dates().closest('.settings-card')! as unknown as HTMLElement;
  Object.assign(card, { offsetHeight: 420 });
  await press(dates());
  // With fewer models the table is shorter, and the end of the page would come up with the calendar.
  expect(card.style.minHeight).toBe('420px');
  await act(async () => { await vi.dynamicImportSettled(); });
  await press(calendar()[1]);
  expect(client.getUsage).toHaveBeenLastCalledWith(rangeSeconds(DAYS));
  // The calendar stands below this button, and a longer text would move both.
  expect([calendar().length, dates().textContent]).toEqual([2, 'Custom']);
  await press(calendar()[0]);
  expect(calendar()).toHaveLength(0);
  expect(card.style.minHeight).toBe('');
  expect(client.getUsage).toHaveBeenLastCalledWith(rangeSeconds(DAYS));
  expect(dates().textContent).toMatch(/Dec 8.+17, 2026/);
  expect(periods().map((el) => el.getAttribute('aria-checked'))).toEqual(['false', 'false', 'false']);
  await press(periods()[0]);
  expect(client.getUsage).toHaveBeenLastCalledWith(7);
  expect(dates().textContent).toBe('Custom');
  expect(periods().map((el) => el.getAttribute('aria-checked'))).toEqual(['true', 'false', 'false']);
});

test('a range runs from midnight to midnight, also over the days the clocks change', () => {
  const own = Intl.DateTimeFormat().resolvedOptions().timeZone;
  vi.stubEnv('TZ', 'America/New_York');
  try {
    const day = (month: number, date: number) => new Date(2026, month - 1, date);
    const hours = (from: Date, to: Date) => { const { since, until } = rangeSeconds({ from, to }); return (Number(until) - Number(since)) / 3600; };
    expect(rangeSeconds({ from: day(12, 8), to: day(12, 17) })).toEqual({ since: '1796706000', until: '1797570000' });
    expect([hours(day(12, 8), day(12, 8)), hours(day(3, 8), day(3, 8)), hours(day(11, 1), day(11, 1)), hours(day(10, 31), day(11, 2))]).toEqual([24, 23, 25, 73]);
  } finally { vi.stubEnv('TZ', own); }
});

test('without the calendar two date fields take the days in either order', async () => {
  const onPick = vi.fn();
  const { container } = await mount(createElement(I18nProvider, null, createElement(DateFields, { format: String, onPick })));
  const fields = () => collectElements(container, (el) => el.tagName === 'INPUT');
  for (const [index, value] of ['2026-12-17', '2026-12-08'].entries()) {
    await act(async () => { (propsOf(fields()[index]).onChange as (event: object) => void)({ currentTarget: { value } }); });
  }
  const [form] = collectElements(container, (el) => el.tagName === 'FORM');
  await act(async () => { (propsOf(form).onSubmit as (event: object) => void)({ preventDefault() {} }); });
  expect(onPick).toHaveBeenCalledExactlyOnceWith(DAYS);
});

test('the totals always belong to the chosen period: a late answer is dropped, a failed one clears them', async () => {
  const waiting: { resolve(usage: AssistantUsage): void; reject(cause: Error): void }[] = [];
  const { all, press } = await open(makeClient({
    getUsage: vi.fn(() => new Promise<AssistantUsage>((resolve, reject) => { waiting.push({ resolve, reject }); })) }));
  const calls = () => all((el) => el.getAttribute('data-assistant-usage') === 'calls')[0].textContent;
  const choose = (period: 'all' | '7') => press(all((el) => el.tagName === 'BUTTON' && el.textContent === SETTINGS_COPY.en.usage.ranges[period])[0]);
  const usage = (count: number) => ({ calls: count, tokens: 0, reported_cost_usd: 0, unreported_calls: 0, models: [] });
  await choose('all');
  await act(async () => { waiting[1].resolve(usage(9)); });
  await act(async () => { waiting[0].resolve(usage(3)); });
  expect(calls()).toBe('9');
  await choose('7');
  await act(async () => { waiting[2].reject(new Error('offline')); });
  expect(calls()).toBe('\u2014');
  await press(all((el) => el.hasAttribute('data-settings-retry'))[0]);
  await act(async () => { waiting[3].resolve(usage(2)); });
  expect(calls()).toBe('2');
});

test('changed limits are counted next to the folded title and can go back to the defaults', async () => {
  const { container, get, all, press } = await open(makeClient({
    getConfig: vi.fn(async () => ({ ...structuredClone(CONFIG), advanced: { ...CONFIG.advanced, tool_call_cap: 7 } })) }));
  const field = () => all((el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap')[0];
  expect(propsOf(field()).value).toBe('7');
  expect(container.textContent).toMatch(/\d changed/);
  await press(get('data-advanced-reset'));
  expect(propsOf(field()).value).toBe('50');
  expect(container.textContent).toContain(copy.advancedDefault);
});

test('saving advanced settings during a probe keeps the probe locked and preserves both results', async () => {
  const probes: { resolve(res: ProbeResponse): void; reject(err: Error): void }[] = [];
  const client = makeClient({
    probe: vi.fn(() => new Promise<ProbeResponse>((resolve, reject) => { probes.push({ resolve, reject }); })),
  });
  function Harness() {
    const state = useSettingsDrafts('assistant');
    return createElement(SettingsDraftsProvider, { value: state.drafts },
      createElement(AssistantSettings, { client }),
      createElement(SettingsSaveBar, { state }),
    );
  }
  const { container } = await mount(createElement(I18nProvider, null, createElement(Harness)));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const all = (predicate: (el: TestElement) => boolean) => collectElements(container, predicate);
  const get = (name: string) => { const [el] = all((node) => node.hasAttribute(name)); assert(el, `Missing ${name}`); return el; };
  const trigger = () => { const [el] = all((node) => node.getAttribute('aria-haspopup') === 'listbox'); assert(el, 'Missing the model picker'); return el; };
  const press = (el: TestElement) => act(async () => {
    el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  const rows = () => collectElements(container.ownerDocument.body, (el) => el.getAttribute('role') === 'option');

  // Edit an advanced field so the shared SettingsSaveBar appears.
  const cap = all((el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap')[0];
  await act(async () => { (propsOf(cap).onChange as (event: object) => void)({ currentTarget: { value: '42' } }); });
  expect(all((el) => el.hasAttribute('data-settings-save'))).toHaveLength(1);

  // Pick HTTP model A -> triggers updateConfig and starts an in-flight probe.
  await press(trigger());
  const teamRow = rows().find((el) => el.textContent.includes('Team model'));
  assert(teamRow, 'Missing Team model option');
  await press(teamRow);
  expect(probes).toHaveLength(1);
  expect(get('data-assistant-status').textContent).toBe(copy.checking);
  expect(propsOf(trigger()).disabled).toBe(true);

  // Save advanced settings via the shared save bar while probe(A) is still pending.
  await press(get('data-settings-save'));
  // write({ advanced }) completed, but probe(A) is still running: controls must remain locked and status checking.
  expect(get('data-assistant-status').textContent).toBe(copy.checking);
  expect(propsOf(trigger()).disabled).toBe(true);

  // Once probe(A) finishes, status becomes ready, picker unlocks, and the saved advanced value stays intact.
  await act(async () => { probes[0].resolve(structuredClone(PROBE)); });
  expect(get('data-assistant-status').textContent).toBe(copy.readyTools);
  expect(propsOf(trigger()).disabled).toBe(false);
  expect(propsOf(all((el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap')[0]).value).toBe('42');
});

test('concurrent writes ignore out-of-order stale responses', async () => {
  const pendingWrites: { update: AssistantConfigUpdate; resolve(cfg: AssistantConfig): void }[] = [];
  let latestConfig = structuredClone(CONFIG);
  const client = makeClient({
    updateConfig: vi.fn((update: AssistantConfigUpdate) => new Promise<AssistantConfig>((resolve) => {
      latestConfig = {
        ...latestConfig, ...update,
        cli: { ...latestConfig.cli, ...update.cli },
        api: { ...latestConfig.api, ...update.api },
        advanced: { ...latestConfig.advanced, ...update.advanced },
      } as AssistantConfig;
      pendingWrites.push({ update, resolve });
    })),
  });
  function Harness() {
    const state = useSettingsDrafts('assistant');
    return createElement(SettingsDraftsProvider, { value: state.drafts },
      createElement(AssistantSettings, { client }),
      createElement(SettingsSaveBar, { state }),
    );
  }
  const { container } = await mount(createElement(I18nProvider, null, createElement(Harness)));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const all = (predicate: (el: TestElement) => boolean) => collectElements(container, predicate);
  const get = (name: string) => { const [el] = all((node) => node.hasAttribute(name)); assert(el, `Missing ${name}`); return el; };
  const press = (el: TestElement) => act(async () => {
    el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

  // Make advanced dirty, then start write #1 (show_thinking) and write #2 (advanced) before #1 resolves.
  const cap = all((el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap')[0];
  await act(async () => { (propsOf(cap).onChange as (event: object) => void)({ currentTarget: { value: '42' } }); });

  const staleSnapshot = { ...structuredClone(CONFIG), show_thinking: true };
  const freshSnapshot = { ...structuredClone(CONFIG), show_thinking: true, advanced: { ...CONFIG.advanced, tool_call_cap: 42 } };

  await press(get('data-assistant-show-thinking'));
  await press(get('data-settings-save'));
  expect(pendingWrites).toHaveLength(2);

  // Newer write #2 resolves first, older write #1 resolves second with stale tool_call_cap=50.
  await act(async () => { pendingWrites[1].resolve(freshSnapshot); });
  await act(async () => { pendingWrites[0].resolve(staleSnapshot); });

  expect(propsOf(all((el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap')[0]).value).toBe('42');
});
