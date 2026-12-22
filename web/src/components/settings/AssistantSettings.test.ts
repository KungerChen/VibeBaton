import { act, createElement } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { MESSAGES } from '../../i18n/messages';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import { assistantStore, type AssistantState } from '../assistant/assistantStore';
import type {
  AssistantConfig, AssistantConfigUpdate, AssistantModelOption, AssistantModelsResponse, AssistantProfile,
  AssistantProfileResponse, AssistantUsage, ProbeResponse, ProbeResult,
} from '../assistant/types';
import {
  AssistantSettings, type AssistantSettingsClient, type AssistantSettingsProps,
} from './AssistantSettings';
import type { OpenCodeApiClient } from './OpenCodeApiSettings';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const MASK = '****mask';
const SAVED_MASK = '****saved';
const RAW_KEY = 'sk-fixture-private-key-0123456789';

const CONFIG: AssistantConfig = {
  mode: 'default',
  cli: { provider: '', model: '', effort: null },
  api: {
    source: 'custom', base_url: 'https://model.example/v1', model: 'fixture-model', effort: null, headers: {},
  },
  probes: {},
  advanced: {
    context_window_tokens: 128_000,
    compact_ratio: 0.8,
    tool_call_cap: 50,
    max_message_chars: 100_000,
    session_idle_hours: 24,
    memoryInjectChars: 3_000,
  },
  api_key_masked: MASK,
};

const PROFILE: AssistantProfile = { name: 'Mira', avatar: 'compass', personality: 'warm_companion' };

const PROFILE_RESPONSE: AssistantProfileResponse = {
  profile: PROFILE,
  path_available: true,
  scope: 'local',
};

const MODELS: AssistantModelsResponse = {
  source: 'custom',
  providers: [{
    name: 'workspace_http',
    base_url: 'https://workspace.example/v1',
    models: [{ id: 'workspace-model', label: 'Workspace model', efforts: ['low', 'high'] }],
  }],
  clis: [
    {
      name: 'codex_sub',
      tool: 'codex',
      args: ['exec', '--sandbox', 'read-only'],
      models: [{ id: 'fixture-cli', label: 'Fixture CLI', efforts: ['low', 'high'] }],
    },
    {
      name: 'claude_sub',
      tool: 'claude',
      args: ['-p'],
      models: [{ id: 'claude-model', label: 'Claude model', efforts: ['low'] }],
    },
  ],
  readiness: [],
  models: [{ id: 'custom-model', label: 'Custom model', efforts: ['low'] }],
  allow_manual: false,
};

function windowedModel(
  id: string, label: string,
  extra: { context_window?: number; provider_context_windows?: Record<string, number> } = {},
): AssistantModelOption {
  return { id, label, efforts: [], ...extra } as AssistantModelOption;
}

const USAGE: AssistantUsage = {
  calls: 3,
  tokens: 120,
  reported_cost_usd: 0.25,
  unreported_calls: 1,
};

const PROBE: ProbeResponse = {
  base_url: 'https://model.example/v1',
  model: 'fixture-model',
  probe: {
    plain: true,
    sse_text: false,
    tools: true,
    stream_tools: false,
    timestamp: '2026-12-06T00:00:00Z',
    reason: '',
  },
  tier: 'query_on_demand_typewriter',
  effort_fallback: true,
};

function probeRecord(plain: boolean): ProbeResult {
  return {
    plain, sse_text: false, tools: false, stream_tools: false, timestamp: '2026-12-06T00:00:00Z', reason: '',
  };
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

interface MountOptions {
  locale?: Locale;
  client?: AssistantSettingsClient;
  openCodeClient?: OpenCodeApiClient;
  running?: boolean;
  onToast?: AssistantSettingsProps['onToast'];
}

function makeClient(overrides: Partial<AssistantSettingsClient> = {}): AssistantSettingsClient {
  return {
    getConfig: vi.fn(async () => structuredClone(CONFIG)),
    updateConfig: vi.fn(async (update: AssistantConfigUpdate) => ({
      ...structuredClone(CONFIG), ...update,
    }) as AssistantConfig),
    probe: vi.fn(async () => structuredClone(PROBE)),
    getModels: vi.fn(async () => structuredClone(MODELS)),
    getUsage: vi.fn(async () => structuredClone(USAGE)),
    fetchProfile: vi.fn(async () => structuredClone(PROFILE_RESPONSE)),
    putProfile: vi.fn(async (profile: AssistantProfile) => ({
      ...structuredClone(PROFILE_RESPONSE), profile,
    })),
    ...overrides,
  };
}

async function mountAssistant(options: MountOptions = {}) {
  const client = options.client ?? makeClient();
  const { container } = await mount(
    createElement(I18nProvider, null, createElement(AssistantSettings, {
      client,
      openCodeClient: options.openCodeClient,
      running: options.running ?? false,
      onToast: options.onToast,
    })),
    { locale: options.locale },
  );
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  return { container, client };
}

function find(container: TestElement, predicate: (el: TestElement) => boolean, label: string): TestElement {
  const [element] = collectElements(container, predicate);
  assert(element, `Missing ${label}`);
  return element;
}

function modeRadio(container: TestElement, mode: keyof typeof ASSISTANT_STRINGS.en.settings.modes): TestElement {
  return find(container, (el) => el.getAttribute('role') === 'radio'
    && el.textContent === ASSISTANT_STRINGS.en.settings.modes[mode], `${mode} mode`);
}

function byAttribute(container: TestElement, attribute: string, label: string): TestElement {
  return find(container, (el) => el.hasAttribute(attribute), label);
}

function modelControl(container: TestElement, suffix: '-cli-model' | '-model'): TestElement {
  return find(container, (el) => (el.getAttribute('id') ?? '').endsWith(suffix)
    && (el.tagName === 'INPUT' || (el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox')),
  `${suffix} control`);
}

function modelText(container: TestElement, suffix: '-cli-model' | '-model'): string {
  const control = modelControl(container, suffix);
  return control.tagName === 'INPUT' ? String(propsOf(control).value) : control.textContent ?? '';
}

async function chooseModel(container: TestElement, suffix: '-cli-model' | '-model', modelId: string) {
  const trigger = modelControl(container, suffix);
  assert(trigger.tagName === 'BUTTON', 'Expected a model picker trigger');
  await act(async () => { (propsOf(trigger).onClick as () => void)(); });
  const option = find(container.ownerDocument.body,
    (el) => el.getAttribute('data-model-picker-option') === modelId, `model option ${modelId}`);
  await act(async () => { (propsOf(option).onClick as () => void)(); });
}

async function modelWindowChip(container: TestElement, suffix: '-cli-model' | '-model', modelId: string) {
  const trigger = modelControl(container, suffix);
  assert(trigger.tagName === 'BUTTON', 'Expected a model picker trigger');
  await act(async () => { (propsOf(trigger).onClick as () => void)(); });
  const option = find(container.ownerDocument.body,
    (el) => el.getAttribute('data-model-picker-option') === modelId, `model option ${modelId}`);
  const chip = option.querySelectorAll('[data-model-picker-window]')[0];
  await act(async () => { (propsOf(trigger).onClick as () => void)(); });
  return chip?.textContent ?? null;
}

async function change(target: TestElement, value: string) {
  await act(async () => {
    const handler = propsOf(target).onChange as ((event: { currentTarget: { value: string } }) => void) | undefined;
    assert(handler, 'Missing change handler');
    handler({ currentTarget: { value } });
  });
}

async function click(target: TestElement) {
  await act(async () => {
    target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
}

async function focus(target: TestElement) {
  await act(async () => {
    const handler = propsOf(target).onFocus as (() => void) | undefined;
    handler?.();
  });
}

function primaries(container: TestElement): TestElement[] {
  return collectElements(container, (el) => el.getAttribute('data-primary') === 'true');
}

describe('AssistantSettings modes', () => {
  test('renders three modes with the local-only badge and the ready CLI launchers', async () => {
    const { container, client } = await mountAssistant({ running: true });
    const copy = ASSISTANT_STRINGS.en;

    expect(collectElements(container, (el) => el.getAttribute('role') === 'radiogroup'
      && el.getAttribute('aria-label') === copy.settings.connection)).toHaveLength(1);
    expect(collectElements(container, (el) => el.getAttribute('role') === 'radio')).toHaveLength(3);
    // The page uses the same device scope badge as every other settings section.
    expect(byAttribute(container, 'data-scope', 'device scope badge').textContent)
      .toBe(MESSAGES.en.settings.device);
    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-cli'))).toHaveLength(0);
    expect(primaries(container)).toHaveLength(0);

    await click(modeRadio(container, 'cli'));

    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-cli'))).toHaveLength(2);
    expect(byAttribute(container, 'data-assistant-cli-args', 'CLI args').textContent.trim())
      .toBe('exec --sandbox read-only');
    expect(byAttribute(container, 'data-assistant-shared-quota', 'quota hint').textContent)
      .toBe(copy.settings.sharedQuota);
    expect(modelControl(container, '-cli-model').getAttribute('aria-haspopup')).toBe('listbox');
    expect(byAttribute(container, 'data-assistant-cli-effort', 'CLI effort picker')).toBeDefined();
    expect(primaries(container)).toHaveLength(1);

    await click(modeRadio(container, 'api'));

    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-cli'))).toHaveLength(0);
    expect(byAttribute(container, 'data-assistant-base-url', 'endpoint field')).toBeDefined();
    expect(byAttribute(container, 'data-assistant-api-key', 'key field')).toBeDefined();
    expect(byAttribute(container, 'data-assistant-headers', 'header field')).toBeDefined();
    expect(primaries(container)).toHaveLength(1);

    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenCalledWith(expect.objectContaining({
      mode: 'api',
      api: expect.objectContaining({ source: 'custom', base_url: 'https://model.example/v1' }),
    }));
    expect(primaries(container)).toHaveLength(0);
  });

  test('Save is primary only while the form differs from the saved configuration', async () => {
    const { container } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => ({
          ...structuredClone(CONFIG), mode: 'cli' as const,
          cli: { effort: null, model: 'fixture-cli', provider: 'codex_sub' },
        })),
      }),
    });
    const choose = (name: string) => change(find(
      container, (el) => el.getAttribute('data-assistant-cli-choice') === name, name,
    ), name);
    const save = byAttribute(container, 'data-assistant-save', 'save button');
    expect(primaries(container)).toHaveLength(0);
    expect(propsOf(save).disabled).toBe(false);

    await choose('claude_sub');
    expect(primaries(container)).toEqual([save]);
    await choose('codex_sub');
    expect(primaries(container)).toHaveLength(0);

    await click(modeRadio(container, 'api'));
    await click(save);
    expect(primaries(container)).toHaveLength(0);
    const key = byAttribute(container, 'data-assistant-api-key', 'key field');
    await focus(key);
    expect(primaries(container)).toHaveLength(0);
    await change(key, RAW_KEY);
    expect(primaries(container)).toEqual([save]);
    await click(save);
    expect(primaries(container)).toHaveLength(0);
  });

  test('selecting a ready CLI fills the model and effort pickers', async () => {
    const { container } = await mountAssistant({ running: false });

    await click(modeRadio(container, 'cli'));
    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-shared-quota'))).toHaveLength(0);
    expect(modelText(container, '-cli-model')).toContain('Fixture CLI');
    let effortOptions = collectElements(
      byAttribute(container, 'data-assistant-cli-effort', 'CLI effort picker'),
      (el) => el.tagName === 'OPTION',
    );
    expect(effortOptions.map((option) => option.textContent)).toEqual(['Default', 'Low', 'High']);

    await change(find(
      container, (el) => el.getAttribute('data-assistant-cli-choice') === 'claude_sub', 'claude choice',
    ), 'claude_sub');

    expect(modelText(container, '-cli-model')).toContain('Claude model');
    effortOptions = collectElements(
      byAttribute(container, 'data-assistant-cli-effort', 'CLI effort picker'),
      (el) => el.tagName === 'OPTION',
    );
    expect(effortOptions.map((option) => option.textContent)).toEqual(['Default', 'Low']);
    expect(find(
      container, (el) => el.getAttribute('data-assistant-cli-args') === 'claude_sub', 'Claude CLI args',
    ).textContent.trim()).toBe('-p');
  });

  test('API mode can switch from the custom endpoint to a baton.toml provider', async () => {
    const { container } = await mountAssistant();
    await click(modeRadio(container, 'api'));
    await change(byAttribute(container, 'data-assistant-source', 'API source'), 'workspace_http');

    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-base-url'))).toHaveLength(0);
    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-api-key'))).toHaveLength(0);
    expect(modelText(container, '-model')).toContain('Workspace model');
    expect(byAttribute(container, 'data-assistant-destination', 'destination').textContent)
      .toBe('workspace.example');
  });

  test('a CLI without a discovered model keeps a hand-typed model in explicit CLI mode', async () => {
    const models = structuredClone(MODELS);
    models.clis = [
      { ...structuredClone(MODELS.clis![0]), models: [] },
      structuredClone(MODELS.clis![1]),
    ];
    const client = makeClient({ getModels: vi.fn(async () => models) });
    const { container } = await mountAssistant({ client });

    await click(modeRadio(container, 'cli'));
    const picker = modelControl(container, '-cli-model');
    expect(picker.tagName).toBe('INPUT');

    await change(picker, 'typed-model');

    expect(modelText(container, '-cli-model')).toBe('typed-model');
  });

  test('renders the Chinese copy from the shared assistant strings', async () => {
    const { container } = await mountAssistant({ locale: 'zh' });
    expect(container.textContent).toContain(ASSISTANT_STRINGS.zh.settings.localOnly);
    expect(container.textContent).toContain(ASSISTANT_STRINGS.zh.settings.modes.default);
  });
});

describe('AssistantSettings default destination', () => {
  test('follows the HTTP candidate chat would choose instead of the first retained probe', async () => {
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'default',
      api: {
        source: 'workspace_http',
        base_url: 'https://workspace.example/v1',
        model: 'workspace-model',
        effort: null,
        headers: {},
      },
      probes: {
        'https://retired.example/v1': { 'retired-model': probeRecord(true) },
        'https://workspace.example/v1': { 'workspace-model': probeRecord(true) },
      },
    };
    const client = makeClient({ getConfig: vi.fn(async () => structuredClone(config)) });

    const { container } = await mountAssistant({ client });

    expect(byAttribute(container, 'data-assistant-destination', 'destination').textContent)
      .toBe('workspace.example');
  });

  test('falls back to the CLI chat would choose when no current HTTP candidate was probed', async () => {
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'default',
      api: {
        source: 'workspace_http',
        base_url: 'https://workspace.example/v1',
        model: 'workspace-model',
        effort: null,
        headers: {},
      },
      probes: { 'https://retired.example/v1': { 'retired-model': probeRecord(true) } },
    };
    const client = makeClient({ getConfig: vi.fn(async () => structuredClone(config)) });

    const { container } = await mountAssistant({ client });

    expect(byAttribute(container, 'data-assistant-destination', 'destination').textContent).toBe('codex');
  });

  test('skips a ready CLI chat cannot target and names the first CLI it would run', async () => {
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'default',
      cli: { provider: '', model: '', effort: null },
      probes: {},
    };
    const models = structuredClone(MODELS);
    models.clis = [
      { ...structuredClone(MODELS.clis![0]), models: [] },
      structuredClone(MODELS.clis![1]),
    ];
    const client = makeClient({
      getConfig: vi.fn(async () => structuredClone(config)),
      getModels: vi.fn(async () => models),
    });

    const { container } = await mountAssistant({ client });

    expect(byAttribute(container, 'data-assistant-destination', 'destination').textContent).toBe('claude');
  });

  test('keeps a CLI chat targets through its saved model without a discovered list', async () => {
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'default',
      cli: { provider: 'codex_sub', model: 'saved-codex', effort: 'high' },
      probes: {},
    };
    const models = structuredClone(MODELS);
    models.clis = [
      { ...structuredClone(MODELS.clis![0]), models: [] },
      structuredClone(MODELS.clis![1]),
    ];
    const client = makeClient({
      getConfig: vi.fn(async () => structuredClone(config)),
      getModels: vi.fn(async () => models),
    });

    const { container } = await mountAssistant({ client });

    expect(byAttribute(container, 'data-assistant-destination', 'destination').textContent).toBe('codex');
  });
});

describe('AssistantSettings endpoint edits', () => {
  test('an edited custom address unlocks the model input until its own list arrives', async () => {
    const getModels = vi.fn()
      .mockResolvedValueOnce(structuredClone(MODELS))
      .mockResolvedValueOnce({
        ...structuredClone(MODELS),
        models: [{ id: 'only-on-b', label: 'Only B', efforts: [] }],
      });
    const client = makeClient({ getModels });
    const { container } = await mountAssistant({ client });

    await click(modeRadio(container, 'api'));
    expect(modelControl(container, '-model').tagName).toBe('BUTTON');
    expect(modelControl(container, '-model').getAttribute('aria-haspopup')).toBe('listbox');

    await change(byAttribute(container, 'data-assistant-base-url', 'base url'), 'https://other.example/v1');
    const manual = modelControl(container, '-model');
    expect(manual.tagName).toBe('INPUT');
    await change(manual, 'only-on-b');

    await click(byAttribute(container, 'data-assistant-save', 'save button'));

    expect(client.updateConfig).toHaveBeenCalledWith(expect.objectContaining({
      api: expect.objectContaining({ base_url: 'https://other.example/v1', model: 'only-on-b' }),
    }));
    expect(getModels).toHaveBeenCalledTimes(2);
    expect(modelControl(container, '-model').tagName).toBe('BUTTON');
    expect(modelText(container, '-model')).toContain('Only B');
  });
});

describe('AssistantSettings probe freshness', () => {
  test('changing the endpoint clears a completed probe result', async () => {
    const { container } = await mountAssistant();
    await click(modeRadio(container, 'api'));
    await click(byAttribute(container, 'data-assistant-probe', 'probe button'));
    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-probe-result'))).toHaveLength(1);

    await change(byAttribute(container, 'data-assistant-base-url', 'base url'), 'https://other.example/v1');

    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-probe-result'))).toHaveLength(0);
  });

  test('a late response for the previous endpoint is discarded', async () => {
    let finish!: (value: ProbeResponse) => void;
    const client = makeClient({
      probe: vi.fn(() => new Promise<ProbeResponse>((resolve) => { finish = resolve; })),
    });
    const { container } = await mountAssistant({ client });
    await click(modeRadio(container, 'api'));
    await click(byAttribute(container, 'data-assistant-probe', 'probe button'));

    await change(byAttribute(container, 'data-assistant-base-url', 'base url'), 'https://other.example/v1');
    await act(async () => {
      finish(structuredClone(PROBE));
      await Promise.resolve();
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-probe-result'))).toHaveLength(0);
  });

  test('a late save response for the previous endpoint cannot reset the newer form or probe', async () => {
    let finishFirstSave!: (value: AssistantConfig) => void;
    let saves = 0;
    const savedAs = (baseUrl: string): AssistantConfig => ({
      ...structuredClone(CONFIG),
      mode: 'api',
      api: { ...structuredClone(CONFIG.api), base_url: baseUrl },
      api_key_masked: SAVED_MASK,
    });
    const client = makeClient({
      updateConfig: vi.fn((update: AssistantConfigUpdate) => {
        saves += 1;
        if (saves === 1) return new Promise<AssistantConfig>((resolve) => { finishFirstSave = resolve; });
        return Promise.resolve(savedAs(update.api?.base_url ?? ''));
      }),
      probe: vi.fn(async () => ({
        ...structuredClone(PROBE),
        base_url: 'https://other.example/v1',
        tier: 'page_only' as const,
      })),
    });
    const { container } = await mountAssistant({ client });

    await click(modeRadio(container, 'api'));
    await click(byAttribute(container, 'data-assistant-probe', 'probe button'));
    await change(byAttribute(container, 'data-assistant-base-url', 'base url'), 'https://other.example/v1');
    await click(byAttribute(container, 'data-assistant-probe', 'probe button'));

    expect(byAttribute(container, 'data-assistant-tier', 'tier label').textContent)
      .toBe(ASSISTANT_STRINGS.en.tierLabels.page_only);

    await act(async () => {
      finishFirstSave(savedAs('https://model.example/v1'));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(propsOf(byAttribute(container, 'data-assistant-base-url', 'base url')).value)
      .toBe('https://other.example/v1');
    expect(byAttribute(container, 'data-assistant-tier', 'tier label').textContent)
      .toBe(ASSISTANT_STRINGS.en.tierLabels.page_only);
    expect(client.updateConfig).toHaveBeenCalledTimes(2);
  });

  test('a late save response does not clear a key typed while it was in flight', async () => {
    let finishSave!: (value: AssistantConfig) => void;
    const client = makeClient({
      updateConfig: vi.fn(() => new Promise<AssistantConfig>((resolve) => { finishSave = resolve; })),
    });
    const { container } = await mountAssistant({ client });
    await click(modeRadio(container, 'api'));
    await click(byAttribute(container, 'data-assistant-save', 'save button'));

    const key = byAttribute(container, 'data-assistant-api-key', 'key field');
    await focus(key);
    await change(key, RAW_KEY);

    await act(async () => {
      finishSave({ ...structuredClone(CONFIG), mode: 'api', api_key_masked: SAVED_MASK });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    const displayed = byAttribute(container, 'data-assistant-api-key', 'key field');
    expect(propsOf(displayed).value).toBe(RAW_KEY);
    expect(propsOf(displayed).type).toBe('password');
    expect(container.textContent).not.toContain(RAW_KEY);
  });
});

describe('AssistantSettings model discovery failures', () => {
  test('keeps the ready CLIs and workspace providers selectable and reports the error', async () => {
    const failure = new ApiError(502, 'Model listing failed (HTTP 401)', {
      source: 'custom',
      providers: structuredClone(MODELS.providers),
      clis: structuredClone(MODELS.clis),
      models: [],
      allow_manual: true,
      error: 'Model listing failed (HTTP 401)',
    });
    const client = makeClient({ getModels: vi.fn(async () => { throw failure; }) });

    const { container } = await mountAssistant({ client });
    await click(modeRadio(container, 'api'));

    expect(byAttribute(container, 'data-assistant-models-error', 'model discovery error').textContent)
      .toBe('Model listing failed (HTTP 401)');
    expect(modelControl(container, '-model').tagName).toBe('INPUT');

    await click(modeRadio(container, 'cli'));
    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-cli'))).toHaveLength(2);

    await click(modeRadio(container, 'api'));
    await change(byAttribute(container, 'data-assistant-source', 'API source'), 'workspace_http');
    const picker = modelControl(container, '-model');
    expect(picker.tagName).toBe('BUTTON');
    expect(modelText(container, '-model')).toContain('Workspace model');
  });
});

describe('AssistantSettings masked key', () => {
  test('never echoes a typed key after saving for the probe', async () => {
    const updates: AssistantConfigUpdate[] = [];
    const client = makeClient({
      updateConfig: vi.fn(async (update: AssistantConfigUpdate) => {
        updates.push(update);
        return { ...structuredClone(CONFIG), mode: 'api', api_key_masked: SAVED_MASK, ...update } as AssistantConfig;
      }),
    });
    const { container } = await mountAssistant({ client });

    await click(modeRadio(container, 'api'));
    const key = byAttribute(container, 'data-assistant-api-key', 'key field');
    expect(propsOf(key).value).toBe(MASK);
    expect(propsOf(key).type).toBe('text');
    expect(container.textContent).not.toContain(RAW_KEY);

    await focus(key);
    expect(propsOf(key).value).toBe('');
    await change(key, RAW_KEY);
    expect(propsOf(key).value).toBe(RAW_KEY);
    expect(propsOf(key).type).toBe('password');

    await click(byAttribute(container, 'data-assistant-probe', 'probe button'));

    expect(updates[0]).toMatchObject({
      mode: 'api',
      api_key: RAW_KEY,
      api: { source: 'custom', base_url: 'https://model.example/v1', model: 'fixture-model', headers: {} },
    });
    const displayed = byAttribute(container, 'data-assistant-api-key', 'key field');
    expect(propsOf(displayed).value).toBe(SAVED_MASK);
    expect(propsOf(displayed).type).toBe('text');
    expect(container.textContent).not.toContain(RAW_KEY);
  });
});

describe('AssistantSettings probe and usage', () => {
  test('the probe renders four itemised results, the decided tier and the effort fallback', async () => {
    const { container } = await mountAssistant();
    const copy = ASSISTANT_STRINGS.en;

    await click(modeRadio(container, 'api'));
    await click(byAttribute(container, 'data-assistant-probe', 'probe button'));

    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-probe-check'))).toHaveLength(4);
    for (const [check, supported] of [
      ['plain', 'true'],
      ['sse_text', 'false'],
      ['tools', 'true'],
      ['stream_tools', 'false'],
    ] as const) {
      const row = find(
        container, (el) => el.getAttribute('data-assistant-probe-check') === check, `${check} result`,
      );
      expect(row.getAttribute('data-supported')).toBe(supported);
      expect(row.textContent).toContain(supported === 'true' ? copy.settings.supported : copy.settings.unavailable);
    }
    expect(byAttribute(container, 'data-assistant-tier', 'tier label').textContent)
      .toBe(copy.tierLabels.query_on_demand);
    expect(container.textContent).toContain(copy.settings.effortFallback);
    // Probing saves the form first, so nothing is left to save.
    expect(primaries(container)).toHaveLength(0);
  });

  test('the footer shows the data destination and the usage totals with unreported calls apart', async () => {
    const client = makeClient({
      getConfig: vi.fn(async () => ({ ...structuredClone(CONFIG), mode: 'api' as const })),
    });
    const { container } = await mountAssistant({ client });

    expect(byAttribute(container, 'data-assistant-destination', 'destination').textContent)
      .toBe('model.example');
    expect(find(container, (el) => el.getAttribute('data-assistant-usage') === 'calls', 'calls').textContent)
      .toBe('3');
    expect(find(container, (el) => el.getAttribute('data-assistant-usage') === 'tokens', 'tokens').textContent)
      .toBe('120');
    expect(find(
      container, (el) => el.getAttribute('data-assistant-usage') === 'reportedCost', 'reported cost',
    ).textContent).toBe('$0.25');
    expect(find(
      container,
      (el) => el.getAttribute('data-assistant-usage') === 'unreportedCalls',
      'unreported calls',
    ).textContent).toBe('1');
    expect(container.textContent).toContain(ASSISTANT_STRINGS.en.settings.unreportedCalls);

    await click(modeRadio(container, 'cli'));
    await change(find(
      container, (el) => el.getAttribute('data-assistant-cli-choice') === 'codex_sub', 'codex choice',
    ), 'codex_sub');
    expect(byAttribute(container, 'data-assistant-destination', 'destination').textContent).toBe('codex');
  });

  test('advanced is collapsed and starts at the documented defaults, which saving preserves', async () => {
    const { container, client } = await mountAssistant();
    const details = byAttribute(container, 'data-assistant-advanced', 'advanced block');
    expect(details.hasAttribute('open')).toBe(false);

    for (const [field, value] of [
      ['context_window_tokens', '128000'],
      ['compact_ratio', '80'],
      ['tool_call_cap', '50'],
      ['max_message_chars', '100000'],
      ['session_idle_hours', '24'],
      ['memory_inject_chars', '3000'],
    ] as const) {
      const input = find(
        container, (el) => el.getAttribute('data-assistant-advanced-field') === field, field,
      );
      expect(propsOf(input).value).toBe(value);
    }

    await change(find(
      container, (el) => el.getAttribute('data-assistant-advanced-field') === 'compact_ratio', 'compact ratio',
    ), '70');
    await click(byAttribute(container, 'data-assistant-save', 'save button'));

    expect(client.updateConfig).toHaveBeenCalledWith(expect.objectContaining({
      mode: 'default',
      advanced: {
        context_window_tokens: 128_000,
        compact_ratio: 0.7,
        tool_call_cap: 50,
        max_message_chars: 100_000,
        session_idle_hours: 24,
        memoryInjectChars: 3_000,
      },
    }));
  });

  test('saves the memory injection limit including zero and blocks an out-of-range value', async () => {
    const onToast = vi.fn();
    const { container, client } = await mountAssistant({ onToast });
    const field = () => find(
      container, (el) => el.getAttribute('data-assistant-advanced-field') === 'memory_inject_chars',
      'memory injection field',
    );

    expect(propsOf(field()).value).toBe('3000');
    expect(propsOf(field()).min).toBe(0);
    expect(propsOf(field()).max).toBe(20_000);
    expect(container.textContent).toContain(ASSISTANT_STRINGS.en.settings.memoryInjectCharsHint);

    await change(field(), '20001');
    expect(propsOf(field())['aria-invalid']).toBe(true);
    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(byAttribute(container, 'data-assistant-field-error', 'memory limit error').textContent)
      .toContain(ASSISTANT_STRINGS.en.settings.fieldOutOfRange);
    expect(propsOf(field()).value).toBe('20001');
    expect(client.updateConfig).not.toHaveBeenCalled();
    expect(onToast).not.toHaveBeenCalled();

    await change(field(), '0');
    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-field-error'))).toHaveLength(0);
    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenCalledWith(expect.objectContaining({
      advanced: expect.objectContaining({ memoryInjectChars: 0 }),
    }));
    expect(onToast).toHaveBeenCalledWith(ASSISTANT_STRINGS.en.settings.saved, 'ok');
  });

  test.each([
    ['context_window_tokens', '10000001', 'fieldOutOfRange'],
    ['compact_ratio', '100', 'fieldOutOfRange'],
    ['tool_call_cap', '0', 'fieldOutOfRange'],
    ['max_message_chars', '', 'fieldEmpty'],
    ['session_idle_hours', '1.5', 'fieldNotWhole'],
  ] as const)('%s = "%s" is explained beside the field and cannot be saved', async (name, value, reason) => {
    const onToast = vi.fn();
    const { container, client } = await mountAssistant({ onToast });
    const copy = ASSISTANT_STRINGS.en.settings;
    const field = () => find(container, (el) => el.getAttribute('data-assistant-advanced-field') === name, name);
    const help = () => find(container, (el) => el.getAttribute('id') === field().getAttribute('aria-describedby'), 'field help');
    expect(help().textContent).toContain(name === 'compact_ratio' ? copy.rangePercent : copy.rangeWhole.replace('{min}', '1').replace('{max}', Number(propsOf(field()).max).toLocaleString('en')));

    await change(field(), value);
    expect(field().getAttribute('aria-invalid')).toBe('true');
    expect(help().textContent).toContain(copy[reason]);
    const save = byAttribute(container, 'data-assistant-save', 'save button');
    expect(save.hasAttribute('disabled')).toBe(true);
    expect(container.textContent).toContain(copy.advancedInvalid.replace('{count}', '1'));
    await click(save);
    expect(client.updateConfig).not.toHaveBeenCalled();
    expect(onToast).not.toHaveBeenCalled();
  });

  test('the thinking switch saves by itself and leaves unsaved edits alone', async () => {
    const onToast = vi.fn();
    const { container, client } = await mountAssistant({ onToast });
    const cap = () => find(container, (el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap', 'cap');
    await change(cap(), '7');
    await click(byAttribute(container, 'data-assistant-show-thinking', 'thinking switch'));
    expect(client.updateConfig).toHaveBeenCalledExactlyOnceWith({ show_thinking: true });
    expect(propsOf(cap()).value).toBe('7');
    expect(onToast).toHaveBeenCalledExactlyOnceWith(MESSAGES.en.settings.layout.saved, 'ok');
  });

  test('mounts the local persona form without adding a second primary action', async () => {
    const { container } = await mountAssistant();
    expect(byAttribute(container, 'data-persona-settings', 'persona block')).toBeDefined();
    expect(primaries(container)).toHaveLength(0);
    // The switch saves by itself; only an edit that waits for Save turns the button primary.
    await click(byAttribute(container, 'data-assistant-show-thinking', 'show thinking switch'));
    expect(primaries(container)).toHaveLength(0);
    await change(find(container, (el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap', 'cap'), '7');
    expect(primaries(container)).toHaveLength(1);
  });

  test('renders and persists the show_thinking toggle', async () => {
    const { container, client } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => ({ ...structuredClone(CONFIG), show_thinking: false })),
      }),
    });
    const toggle = byAttribute(container, 'data-assistant-show-thinking', 'show thinking switch');
    expect(propsOf(toggle)['aria-checked']).toBe(false);

    await click(toggle);
    expect(propsOf(toggle)['aria-checked']).toBe(true);

    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenCalledWith(expect.objectContaining({
      show_thinking: true,
    }));
  });

  test('auto-selects a configured HTTP provider when switching to API mode without a custom endpoint', async () => {
    const models: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [
        {
          name: 'openai_http',
          base_url: 'https://api.openai.com/v1',
          configured: true,
          models: [{ id: 'gpt-5', label: 'GPT-5', efforts: ['low', 'high'] }],
        },
        {
          name: 'opencode_http',
          base_url: 'https://opencode.ai/inference',
          configured: false,
          models: [{ id: 'deepseek-v4.1-flash', label: 'DeepSeek V4.1 Flash', efforts: [] }],
        },
      ],
    };
    const emptyCustomConfig: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'default',
      api: { source: 'custom', base_url: '', model: '', effort: null, headers: {} },
      api_key_masked: '',
    };
    const { container } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(emptyCustomConfig)),
        getModels: vi.fn(async () => structuredClone(models)),
      }),
    });

    await click(modeRadio(container, 'api'));

    const sourceSelect = byAttribute(container, 'data-assistant-source', 'API source');
    expect(propsOf(sourceSelect).value).toBe('openai_http');
    expect(modelText(container, '-model')).toContain('GPT-5');

    const options = collectElements(sourceSelect, (el) => el.tagName === 'OPTION');
    const openaiOption = options.find((el) => propsOf(el).value === 'openai_http');
    const opencodeOption = options.find((el) => propsOf(el).value === 'opencode_http');
    expect(openaiOption?.textContent).toContain(ASSISTANT_STRINGS.en.settings.configuredSuffix);
    expect(opencodeOption?.textContent).not.toContain(ASSISTANT_STRINGS.en.settings.configuredSuffix);

    // Explicitly switching back to custom stays on custom without being overridden.
    await change(sourceSelect, 'custom');
    expect(propsOf(byAttribute(container, 'data-assistant-source', 'API source')).value).toBe('custom');
    expect(byAttribute(container, 'data-assistant-base-url', 'endpoint field')).toBeDefined();
  });

  test('does not override an already saved custom endpoint when entering API mode', async () => {
    const models: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [
        {
          name: 'openai_http',
          base_url: 'https://api.openai.com/v1',
          configured: true,
          models: [{ id: 'gpt-5', label: 'GPT-5', efforts: [] }],
        },
      ],
    };
    const { container } = await mountAssistant({
      client: makeClient({
        getModels: vi.fn(async () => structuredClone(models)),
      }),
    });

    await click(modeRadio(container, 'api'));

    expect(propsOf(byAttribute(container, 'data-assistant-source', 'API source')).value).toBe('custom');
    expect(propsOf(byAttribute(container, 'data-assistant-base-url', 'endpoint field')).value)
      .toBe('https://model.example/v1');
  });

  test('auto-populates context_window_tokens from active model metadata and updates on switch unless edited', async () => {
    const models: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [
        {
          name: 'opencode_http',
          base_url: 'https://opencode.ai/inference',
          configured: true,
          models: [
            { id: 'deepseek-v4.1-flash', label: 'DeepSeek V4.1 Flash', efforts: ['low', 'high'], context_window: 1_000_000 },
            { id: 'gpt-6.1-sol', label: 'GPT-6.1 Sol', efforts: ['high'], context_window: 400_000 },
          ],
        },
      ],
    };
    const defaultConfig: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'api',
      api: { source: 'opencode_http', base_url: 'https://opencode.ai/inference', model: 'deepseek-v4.1-flash', effort: 'high', headers: {} },
      advanced: { ...structuredClone(CONFIG.advanced), context_window_tokens: 128_000 },
    };
    const { container, client } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(defaultConfig)),
        getModels: vi.fn(async () => structuredClone(models)),
      }),
    });

    const cwField = () => find(
      container, (el) => el.getAttribute('data-assistant-advanced-field') === 'context_window_tokens',
      'context window field',
    );

    // 1. Initial load auto-fills from active model (1_000_000) when still at default 128_000.
    expect(propsOf(cwField()).value).toBe('1000000');

    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      advanced: expect.objectContaining({ context_window_tokens: 1_000_000 }),
    }));

    // 2. Switching to another model updates context_window_tokens to that model's window.
    await chooseModel(container, '-model', 'gpt-6.1-sol');
    expect(propsOf(cwField()).value).toBe('400000');

    // 3. Manually editing context_window_tokens preserves the custom value on save.
    await change(cwField(), '256000');
    expect(propsOf(cwField()).value).toBe('256000');
    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      advanced: expect.objectContaining({ context_window_tokens: 256_000 }),
    }));
  });

  test('reconciles selected model and base_url when toggling OpenCode Go subscription on', async () => {
    let useGo = false;
    const zenModels: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [
        {
          name: 'opencode_http',
          base_url: 'https://opencode.ai/zen/v1',
          configured: true,
          models: [
            { id: 'deepseek-v4.1-flash-fast', label: 'DeepSeek V4.1 Flash Fast', efforts: ['low'], context_window: 128_000 },
          ],
        },
      ],
    };
    const goModels: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [
        {
          name: 'opencode_http',
          base_url: 'https://opencode.ai/zen/go/v1',
          configured: true,
          models: [
            { id: 'kimi-k2.5', label: 'Kimi K2.5', efforts: ['medium'], context_window: 256_000 },
          ],
        },
      ],
    };
    const initialConfig: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'api',
      api: {
        source: 'opencode_http',
        base_url: 'https://opencode.ai/zen/v1',
        model: 'deepseek-v4.1-flash-fast',
        effort: 'low',
        headers: {},
      },
      advanced: { ...structuredClone(CONFIG.advanced), context_window_tokens: 128_000 },
    };
    const openCodeClient: OpenCodeApiClient = {
      getStatus: vi.fn(async () => ({
        configured: true,
        api_key_masked: '****oc',
        use_go: useGo,
        me: null,
        me_error: '',
        models_count: 1,
        models_cached_at: 1,
      })),
      updateSettings: vi.fn(async (patch) => {
        if (typeof patch.use_go === 'boolean') useGo = patch.use_go;
        return {
          configured: true,
          api_key_masked: '****oc',
          use_go: useGo,
          me: null,
          me_error: '',
          models_count: 1,
          models_cached_at: 2,
        };
      }),
      getModels: vi.fn(async () => ({
        use_go: useGo,
        provider_bucket: useGo ? 'go' : 'zen',
        source: 'live',
        cached_at: 2,
        models: [],
      })),
      getUsage: vi.fn(async () => ({
        configured: true, range: '30d' as const, usage: null, usage_error: '', budget_policies: [], budget_error: '',
      })),
    };

    const { container, client } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(initialConfig)),
        getModels: vi.fn(async () => structuredClone(useGo ? goModels : zenModels)),
      }),
      openCodeClient,
    });

    const modelPicker = () => modelText(container, '-model');
    expect(modelPicker()).toContain('DeepSeek V4.1 Flash Fast');

    await click(byAttribute(container, 'data-assistant-opencode-go', 'OpenCode Go switch'));

    expect(openCodeClient.updateSettings).toHaveBeenCalledWith({ use_go: true });
    expect(openCodeClient.getModels).toHaveBeenCalledWith({ useGo: true, refresh: true });
    expect(modelPicker()).toContain('Kimi K2.5');
    expect(propsOf(byAttribute(container, 'data-assistant-api-effort', 'API effort picker')).value).toBe('');

    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      api: expect.objectContaining({
        source: 'opencode_http',
        base_url: 'https://opencode.ai/zen/go/v1',
        model: 'kimi-k2.5',
        effort: null,
      }),
      advanced: expect.objectContaining({ context_window_tokens: 256_000 }),
    }));
  });
});

describe('AssistantSettings provider context windows', () => {
  test('prefers provider_context_windows for the active provider across API and CLI channels', async () => {
    const sharedWindows = {
      alpha_http: 200_000,
      beta_http: 600_000,
      codex_sub: 300_000,
      claude_sub: 500_000,
    };
    const models: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [
        {
          name: 'alpha_http',
          base_url: 'https://alpha.example/v1',
          configured: true,
          models: [windowedModel('shared-model', 'Shared model', {
            context_window: 128_000, provider_context_windows: sharedWindows,
          })],
        },
        {
          name: 'beta_http',
          base_url: 'https://beta.example/v1',
          configured: true,
          models: [windowedModel('shared-model', 'Shared model', {
            context_window: 128_000, provider_context_windows: sharedWindows,
          })],
        },
      ],
      clis: [
        {
          name: 'codex_sub',
          tool: 'codex',
          args: [],
          models: [windowedModel('shared-cli', 'Shared CLI', {
            context_window: 128_000, provider_context_windows: sharedWindows,
          })],
        },
        {
          name: 'claude_sub',
          tool: 'claude',
          args: ['-p'],
          models: [windowedModel('shared-cli', 'Shared CLI', {
            context_window: 128_000, provider_context_windows: sharedWindows,
          })],
        },
      ],
    };
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'api',
      api: {
        source: 'alpha_http',
        base_url: 'https://alpha.example/v1',
        model: 'shared-model',
        effort: null,
        headers: {},
      },
      advanced: { ...structuredClone(CONFIG.advanced), context_window_tokens: 128_000 },
    };
    const { container } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(config)),
        getModels: vi.fn(async () => structuredClone(models)),
      }),
    });
    const cwField = () => find(
      container,
      (el) => el.getAttribute('data-assistant-advanced-field') === 'context_window_tokens',
      'context window field',
    );

    expect(propsOf(cwField()).value).toBe('200000');
    expect(await modelWindowChip(container, '-model', 'shared-model')).toBe('200K');
    // C-B1: automatic context window backfill from default 128_000 must not light up primary Save.
    expect(collectElements(container, (el) => el.getAttribute('data-primary') === 'true')).toHaveLength(0);

    await change(byAttribute(container, 'data-assistant-source', 'API source'), 'beta_http');
    expect(propsOf(cwField()).value).toBe('600000');
    expect(collectElements(container, (el) => el.getAttribute('data-primary') === 'true')).toHaveLength(1);
    expect(await modelWindowChip(container, '-model', 'shared-model')).toBe('600K');

    await click(modeRadio(container, 'cli'));
    expect(propsOf(cwField()).value).toBe('300000');
    expect(await modelWindowChip(container, '-cli-model', 'shared-cli')).toBe('300K');

    await change(find(
      container, (el) => el.getAttribute('data-assistant-cli-choice') === 'claude_sub', 'claude choice',
    ), 'claude_sub');
    expect(propsOf(cwField()).value).toBe('500000');
    expect(await modelWindowChip(container, '-cli-model', 'shared-cli')).toBe('500K');

    // X-B3: switching default -> cli -> default with no effective change returns to 0 primary buttons.
    const autoCfg: AssistantConfig = { ...structuredClone(CONFIG), mode: 'default', cli: { provider: '', model: '', effort: null } };
    const { container: autoBox } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(autoCfg)),
        getModels: vi.fn(async () => structuredClone(models)),
      }),
    });
    expect(collectElements(autoBox, (el) => el.getAttribute('data-primary') === 'true')).toHaveLength(0);
    await click(modeRadio(autoBox, 'cli'));
    expect(collectElements(autoBox, (el) => el.getAttribute('data-primary') === 'true')).toHaveLength(1);
    await click(modeRadio(autoBox, 'default'));
    expect(collectElements(autoBox, (el) => el.getAttribute('data-primary') === 'true')).toHaveLength(0);
  });

  test('falls back to context_window when provider_context_windows lacks the active provider', async () => {
    const models: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [
        {
          name: 'fallback_http',
          base_url: 'https://fallback.example/v1',
          configured: true,
          models: [windowedModel('fallback-model', 'Fallback model', { context_window: 256_000 })],
        },
        {
          name: 'narrow_http',
          base_url: 'https://narrow.example/v1',
          configured: true,
          models: [windowedModel('shared-model', 'Shared model', {
            context_window: 192_000,
            provider_context_windows: { other_http: 999_000 },
          })],
        },
      ],
    };
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'api',
      api: {
        source: 'fallback_http',
        base_url: 'https://fallback.example/v1',
        model: 'fallback-model',
        effort: null,
        headers: {},
      },
      advanced: { ...structuredClone(CONFIG.advanced), context_window_tokens: 128_000 },
    };
    const { container } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(config)),
        getModels: vi.fn(async () => structuredClone(models)),
      }),
    });
    const cwField = () => find(
      container,
      (el) => el.getAttribute('data-assistant-advanced-field') === 'context_window_tokens',
      'context window field',
    );

    expect(propsOf(cwField()).value).toBe('256000');
    expect(await modelWindowChip(container, '-model', 'fallback-model')).toBe('256K');

    await change(byAttribute(container, 'data-assistant-source', 'API source'), 'narrow_http');
    expect(propsOf(cwField()).value).toBe('192000');
    expect(await modelWindowChip(container, '-model', 'shared-model')).toBe('192K');
  });

  test('keeps the default context window when both fields are absent', async () => {
    const models: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [{
        name: 'plain_http',
        base_url: 'https://plain.example/v1',
        configured: true,
        models: [{ id: 'plain-model', label: 'Plain model', efforts: [] }],
      }],
    };
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'api',
      api: {
        source: 'plain_http',
        base_url: 'https://plain.example/v1',
        model: 'plain-model',
        effort: null,
        headers: {},
      },
      advanced: { ...structuredClone(CONFIG.advanced), context_window_tokens: 128_000 },
    };
    const { container } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(config)),
        getModels: vi.fn(async () => structuredClone(models)),
      }),
    });

    expect(propsOf(find(
      container,
      (el) => el.getAttribute('data-assistant-advanced-field') === 'context_window_tokens',
      'context window field',
    )).value).toBe('128000');
  });

  test('does not overwrite a hand-edited window when provider metadata arrives later', async () => {
    let finishModels!: (value: AssistantModelsResponse) => void;
    const models: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [{
        name: 'alpha_http',
        base_url: 'https://alpha.example/v1',
        configured: true,
        models: [windowedModel('shared-model', 'Shared model', {
          context_window: 128_000,
          provider_context_windows: { alpha_http: 1_000_000 },
        })],
      }],
    };
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'api',
      api: {
        source: 'alpha_http',
        base_url: 'https://alpha.example/v1',
        model: 'shared-model',
        effort: null,
        headers: {},
      },
      advanced: { ...structuredClone(CONFIG.advanced), context_window_tokens: 128_000 },
    };
    const { container, client } = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(config)),
        getModels: vi.fn(() => new Promise<AssistantModelsResponse>((resolve) => { finishModels = resolve; })),
      }),
    });
    const cwField = () => find(
      container,
      (el) => el.getAttribute('data-assistant-advanced-field') === 'context_window_tokens',
      'context window field',
    );

    expect(propsOf(cwField()).value).toBe('128000');
    await change(cwField(), '333000');
    await act(async () => {
      finishModels(structuredClone(models));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(propsOf(cwField()).value).toBe('333000');
    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      advanced: expect.objectContaining({ context_window_tokens: 333_000 }),
    }));
  });

  const ZEN_URL = 'https://opencode.ai/zen/v1';
  const GO_URL = 'https://opencode.ai/zen/go/v1';

  function openCodeStub(state: { useGo: boolean }): OpenCodeApiClient {
    const status = () => ({
      configured: true,
      api_key_masked: '****oc',
      use_go: state.useGo,
      me: null,
      me_error: '',
      models_count: 1,
      models_cached_at: 1,
    });
    return {
      getStatus: vi.fn(async () => status()),
      updateSettings: vi.fn(async (patch) => {
        if (typeof patch.use_go === 'boolean') state.useGo = patch.use_go;
        return status();
      }),
      getModels: vi.fn(async () => ({
        use_go: state.useGo,
        provider_bucket: state.useGo ? 'opencode-go' : 'opencode',
        source: 'live',
        cached_at: 2,
        models: [],
      })),
      getUsage: vi.fn(async () => ({
        configured: true, range: '30d' as const, usage: null, usage_error: '', budget_policies: [], budget_error: '',
      })),
    };
  }

  function openCodeModel(id: string, channelWindow: number, efforts: string[] = ['high']): AssistantModelOption {
    return {
      ...windowedModel(id, id, {
        context_window: 128_000, provider_context_windows: { opencode_http: channelWindow },
      }),
      efforts,
    };
  }

  function openCodeCatalog(baseUrl: string, models: AssistantModelOption[]): AssistantModelsResponse {
    return {
      ...structuredClone(MODELS),
      providers: [{ name: 'opencode_http', base_url: baseUrl, configured: true, models }],
    };
  }

  async function mountOpenCode(
    zen: AssistantModelsResponse, go: AssistantModelsResponse, refreshed?: AssistantModelsResponse,
  ) {
    const state = { useGo: false };
    let useRefreshed = false;
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'api',
      api: { source: 'opencode_http', base_url: ZEN_URL, model: 'shared-model', effort: 'high', headers: {} },
      advanced: { ...structuredClone(CONFIG.advanced), context_window_tokens: 128_000 },
    };
    const mounted = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(config)),
        getModels: vi.fn(async () => structuredClone(
          useRefreshed && refreshed ? refreshed : (state.useGo ? go : zen),
        )),
      }),
      openCodeClient: openCodeStub(state),
    });
    const cwField = () => find(
      mounted.container,
      (el) => el.getAttribute('data-assistant-advanced-field') === 'context_window_tokens',
      'context window field',
    );
    return { ...mounted, cwField, serveRefreshed: () => { useRefreshed = true; } };
  }

  test('keeps a hand-edited window when a same-model refresh drops the selected effort', async () => {
    const { container, client, cwField, serveRefreshed } = await mountOpenCode(
      openCodeCatalog(ZEN_URL, [openCodeModel('shared-model', 200_000)]),
      openCodeCatalog(GO_URL, []),
      openCodeCatalog(ZEN_URL, [openCodeModel('shared-model', 1_000_000, ['low'])]),
    );

    expect(propsOf(cwField()).value).toBe('200000');
    await change(cwField(), '333000');
    serveRefreshed();
    await click(byAttribute(container, 'data-assistant-opencode-refresh', 'OpenCode refresh'));

    expect(propsOf(byAttribute(container, 'data-assistant-api-effort', 'API effort picker')).value).toBe('');
    expect(propsOf(cwField()).value).toBe('333000');
    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      api: expect.objectContaining({ base_url: ZEN_URL, model: 'shared-model', effort: null }),
      advanced: expect.objectContaining({ context_window_tokens: 333_000 }),
    }));
  });

  test('keeps a hand-edited window when a same-model refresh changes base_url', async () => {
    const { container, client, cwField } = await mountOpenCode(
      openCodeCatalog(ZEN_URL, [openCodeModel('shared-model', 200_000)]),
      openCodeCatalog(GO_URL, [openCodeModel('shared-model', 1_000_000)]),
    );

    expect(propsOf(cwField()).value).toBe('200000');
    await change(cwField(), '333000');
    await click(byAttribute(container, 'data-assistant-opencode-go', 'OpenCode Go switch'));

    expect(propsOf(cwField()).value).toBe('333000');
    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      api: expect.objectContaining({ base_url: GO_URL, model: 'shared-model', effort: 'high' }),
      advanced: expect.objectContaining({ context_window_tokens: 333_000 }),
    }));
  });

  test('a refresh that switches the model still applies the new channel window over a hand edit', async () => {
    const { container, client, cwField } = await mountOpenCode(
      openCodeCatalog(ZEN_URL, [openCodeModel('shared-model', 200_000)]),
      openCodeCatalog(GO_URL, [openCodeModel('go-model', 1_000_000)]),
    );

    await change(cwField(), '333000');
    await click(byAttribute(container, 'data-assistant-opencode-go', 'OpenCode Go switch'));

    expect(modelText(container, '-model')).toContain('go-model');
    expect(propsOf(cwField()).value).toBe('1000000');
    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      api: expect.objectContaining({ model: 'go-model' }),
      advanced: expect.objectContaining({ context_window_tokens: 1_000_000 }),
    }));
  });

  async function mountEmptyCustom() {
    let finishModels!: (value: AssistantModelsResponse) => void;
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'api',
      api: { source: 'custom', base_url: '', model: '', effort: null, headers: {} },
      advanced: { ...structuredClone(CONFIG.advanced), context_window_tokens: 128_000 },
      api_key_masked: '',
    };
    const models: AssistantModelsResponse = {
      ...structuredClone(MODELS),
      providers: [{
        name: 'alpha_http',
        base_url: 'https://alpha.example/v1',
        configured: true,
        models: [windowedModel('alpha-model', 'Alpha model', {
          context_window: 128_000, provider_context_windows: { alpha_http: 1_000_000 },
        })],
      }],
    };
    const mounted = await mountAssistant({
      client: makeClient({
        getConfig: vi.fn(async () => structuredClone(config)),
        getModels: vi.fn(() => new Promise<AssistantModelsResponse>((resolve) => { finishModels = resolve; })),
      }),
    });
    const cwField = () => find(
      mounted.container,
      (el) => el.getAttribute('data-assistant-advanced-field') === 'context_window_tokens',
      'context window field',
    );
    const finish = async () => {
      await act(async () => {
        finishModels(structuredClone(models));
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    };
    return { ...mounted, cwField, finish };
  }

  test('an automatic provider pick keeps a window typed before the model list arrived', async () => {
    const { container, client, cwField, finish } = await mountEmptyCustom();

    expect(propsOf(cwField()).value).toBe('128000');
    await change(cwField(), '333000');
    await finish();

    expect(propsOf(byAttribute(container, 'data-assistant-source', 'API source')).value).toBe('alpha_http');
    expect(propsOf(cwField()).value).toBe('333000');
    await click(byAttribute(container, 'data-assistant-save', 'save button'));
    expect(client.updateConfig).toHaveBeenLastCalledWith(expect.objectContaining({
      api: expect.objectContaining({
        source: 'alpha_http', base_url: 'https://alpha.example/v1', model: 'alpha-model',
      }),
      advanced: expect.objectContaining({ context_window_tokens: 333_000 }),
    }));
  });

  test('an automatic provider pick fills the channel window when none was typed', async () => {
    const { container, cwField, finish } = await mountEmptyCustom();

    await finish();

    expect(propsOf(byAttribute(container, 'data-assistant-source', 'API source')).value).toBe('alpha_http');
    expect(propsOf(cwField()).value).toBe('1000000');
  });
});

describe('AssistantSettings model picker cooldowns', () => {
  test('cached assistant channel cooldowns mark the provider as cooling in the model picker', async () => {
    const config: AssistantConfig = {
      ...structuredClone(CONFIG),
      mode: 'cli',
      cli: { provider: 'codex_sub', model: 'fixture-cli', effort: 'low' },
    };
    const quotas: AssistantState['quotas'] = {
      codex_sub: {
        quota: {
          provider: 'codex_sub', remaining_percent: null, reset_at: null,
          cooldown_until: Date.now() / 1000 + 600, requests: null, monthly_cost_usd: null, unlimited: false,
        },
        loading: false, error: false,
      },
    };
    const base = assistantStore.getSnapshot();
    vi.spyOn(assistantStore, 'getSnapshot').mockReturnValue({ ...base, quotas });
    const { container } = await mountAssistant({
      client: makeClient({ getConfig: vi.fn(async () => structuredClone(config)) }),
    });
    const trigger = modelControl(container, '-cli-model');
    assert(trigger.tagName === 'BUTTON', 'Expected a model picker trigger');
    await act(async () => { (propsOf(trigger).onClick as () => void)(); });
    const option = find(container.ownerDocument.body,
      (el) => el.getAttribute('data-model-picker-option') === 'fixture-cli', 'model option fixture-cli');
    expect(option.textContent).toContain('Cooling down');
  });
});

test('the styles stack at 375px and avoid gradients, shadows, animations and status tokens', () => {
  const css = readFileSync(new URL('./AssistantSettings.css', import.meta.url), 'utf8');
  expect(css).toMatch(/@media \(max-width: 375px\)\s*\{[\s\S]*grid-template-columns: minmax\(0, 1fr\);/);
  expect(css).toMatch(/font-size: var\(--fs-(?:badge|meta|body|title|stage)\)/);
  expect(css).not.toMatch(/gradient\(|(?:box|text)-shadow\s*:|drop-shadow\(|--status-|animation/i);
});
