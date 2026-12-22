import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import type { CredentialStatus } from '../../types/graph';
import {
  OpenCodeApiSettings,
  type OpenCodeApiClient,
  type OpenCodeModelItem,
  type OpenCodeModelsResponse,
  type OpenCodeApiSettingsProps,
  type OpenCodeStatusResponse,
  type OpenCodeUsageResponse,
} from './OpenCodeApiSettings';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const STATUS: OpenCodeStatusResponse = {
  configured: true,
  api_key_masked: '****6789',
  use_go: true,
  me: {
    workspace: { id: 'ws_1', name: 'Acme Dev' },
    credential: { type: 'personal', name: 'All access' },
    effective_role: 'owner',
    scopes: ['models:read', 'models:request', 'usage:read', 'budgets:read'],
  },
  me_error: '',
  models_count: 2,
  models_cached_at: 1797265876,
};

const GO_MODELS: OpenCodeModelsResponse = {
  use_go: true,
  provider_bucket: 'opencode-go',
  source: 'console',
  cached_at: 1797265876,
  models: [
    {
      id: 'deepseek-v4.1-flash',
      name: 'DeepSeek V4.1 Flash 1214',
      provider_bucket: 'opencode-go',
      recommended_api: 'chat-completions',
      base_url: 'https://opencode.ai/inference/go/openai/v1',
      efforts: ['low', 'high', 'max'],
      context_window: 1_000_000,
      go_monthly_usage: { go: 15, 'go-plus': 60, 'go-teams': 20 },
    },
  ],
};

function openCodeModel(
  model: OpenCodeModelItem,
  extra: { provider_context_windows?: Record<string, number> } = {},
): OpenCodeModelItem {
  return { ...model, ...extra } as OpenCodeModelItem;
}

const STD_MODELS: OpenCodeModelsResponse = {
  use_go: false,
  provider_bucket: 'opencode',
  source: 'console',
  cached_at: 1797265877,
  models: [
    {
      id: 'gpt-6.1-sol',
      name: 'GPT-6.1 Sol',
      provider_bucket: 'opencode',
      recommended_api: 'responses',
      base_url: 'https://opencode.ai/inference/openai/v1',
      efforts: ['low', 'medium', 'high'],
      context_window: 400_000,
      cost_input: 1.5,
      cost_output: 6,
    },
  ],
};

const USAGE: OpenCodeUsageResponse = {
  configured: true,
  range: '30d',
  usage: {
    range: '30d',
    totals: {
      requests: 12,
      input_tokens: 1400,
      output_tokens: 300,
      cache_read_tokens: 500,
      cache_write_tokens: 50,
      cost_usd: 1.25,
    },
    by_provider: [{ provider: 'opencode-go', requests: 10, cost_usd: 0 }],
    by_model: [
      {
        provider: 'opencode-go',
        model: 'deepseek-v4.1-flash',
        requests: 10,
        input_tokens: 1000,
        output_tokens: 200,
        cache_read_tokens: 500,
        cost_usd: 0,
      },
    ],
    by_day: [{ day: '2026-12-14', requests: 12, cost_usd: 1.25 }],
  },
  usage_error: '',
  budget_policies: [
    { id: 'pol_1', name: 'Workspace Monthly', rules: [{ period: 'monthly', limitCents: 5000 }] },
  ],
  budget_error: '',
};

let roots: Root[] = [];

afterEach(async () => {
  for (const r of roots) await act(async () => r.unmount());
  roots = [];
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mount(client: OpenCodeApiClient, options: Pick<OpenCodeApiSettingsProps, 'credentials' | 'onToast'> = {}) {
  const doc = new TestDocument();
  const win = Object.assign(new EventTarget(), {
    document: doc,
    HTMLIFrameElement: class {},
    localStorage: { getItem: () => 'en' },
  });
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', win);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const root = createRoot(container as unknown as HTMLElement);
  roots.push(root);
  const onModelsChanged = vi.fn();
  await act(async () => {
    root.render(createElement(I18nProvider, null, createElement(OpenCodeApiSettings, {
      client,
      onModelsChanged,
      ...options,
    })));
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  return { container, onModelsChanged };
}

function byAttr(container: TestElement, attr: string): TestElement {
  const [found] = collectElements(container, (el) => el.hasAttribute(attr));
  assert(found, `Missing element with ${attr}`);
  return found;
}

describe('OpenCodeApiSettings', () => {
  test('renders as collapsible details with collapsible sub-menus and toggles Go mode', async () => {
    const unexpectedRequest = vi.fn<typeof fetch>();
    vi.stubGlobal('fetch', unexpectedRequest);
    const client: OpenCodeApiClient = {
      getStatus: vi.fn(async () => structuredClone(STATUS)),
      updateSettings: vi.fn(async (patch) => ({ ...structuredClone(STATUS), use_go: patch.use_go ?? true })),
      getModels: vi.fn(async (opts) => structuredClone(opts?.useGo === false ? STD_MODELS : GO_MODELS)),
      getUsage: vi.fn(async () => structuredClone(USAGE)),
    };

    const { container, onModelsChanged } = await mount(client);

    const rootDetails = byAttr(container, 'data-opencode-settings');
    expect(rootDetails.tagName).toBe('DETAILS');
    expect(rootDetails.hasAttribute('open')).toBe(false);

    for (const section of ['key', 'workspace', 'models', 'usage']) {
      const sub = collectElements(container, (el) => el.getAttribute('data-opencode-section') === section)[0];
      assert(sub, `Missing collapsible sub-menu ${section}`);
      expect(sub.tagName).toBe('DETAILS');
      expect(sub.hasAttribute('open')).toBe(false);
    }

    expect(byAttr(container, 'data-opencode-me').textContent).toContain('Acme Dev');
    expect(byAttr(container, 'data-opencode-models').textContent).toContain('DeepSeek V4.1 Flash 1214');
    expect(byAttr(container, 'data-opencode-models').textContent).toContain('go: $15');
    expect(byAttr(container, 'data-opencode-usage').textContent).toContain('$1.25');
    expect(byAttr(container, 'data-opencode-budgets').textContent).toContain('Workspace Monthly: monthly $50.00');
    expect(byAttr(container, 'data-opencode-window-summary').textContent).toBe('1 models · 1M');
    expect(collectElements(container, (el) => el.attributes['data-state'] === 'doctorOk')[0]?.textContent).toBe('Check passed');

    const toggle = byAttr(container, 'data-opencode-use-go');
    expect(propsOf(toggle)['aria-checked']).toBe(true);

    await act(async () => {
      await (propsOf(toggle).onClick as () => void)();
    });

    expect(client.updateSettings).toHaveBeenCalledWith({ use_go: false });
    expect(client.getModels).toHaveBeenCalledWith({ useGo: false, refresh: false });
    expect(onModelsChanged).toHaveBeenCalledTimes(1);
    expect(byAttr(container, 'data-opencode-models').textContent).toContain('GPT-6.1 Sol');
    expect(unexpectedRequest).not.toHaveBeenCalled();
  });

  test('uses the same write-only credentials editor when mounted alone and refreshes status after save and clear', async () => {
    let stored: CredentialStatus = {
      provider_key: 'OPENCODE_API_KEY', configured: true, source: 'local_file', masked: '****6789',
    };
    const credentialClient = {
      listCredentials: vi.fn(async () => [stored]),
      saveCredentials: vi.fn(async ({ OPENCODE_API_KEY }: Record<string, string>) => {
        stored = {
          ...stored, configured: !!OPENCODE_API_KEY, source: OPENCODE_API_KEY ? 'local_file' : 'none',
          masked: OPENCODE_API_KEY ? '****new' : '',
        };
        return [stored];
      }),
    };
    const client: OpenCodeApiClient = {
      getStatus: vi.fn(async () => ({ ...STATUS, configured: stored.configured, api_key_masked: stored.masked })),
      updateSettings: vi.fn(),
      getModels: vi.fn(async () => GO_MODELS),
      getUsage: vi.fn(async () => USAGE),
    };
    const onToast = vi.fn();
    const { container, onModelsChanged } = await mount(client, { credentials: { client: credentialClient }, onToast });
    const keySection = collectElements(container, (el) => el.getAttribute('data-opencode-section') === 'key')[0];
    expect(keySection.textContent).toContain('****6789');
    const keyValue = 'oc_sk_synthetic-input';
    const click = async (button: TestElement) => act(async () => (propsOf(button).onClick as () => void)());
    await click(byAttr(keySection, 'data-credential-edit'));
    const input = byAttr(keySection, 'data-credential-input');
    expect(propsOf(input)).toMatchObject({ type: 'password', autoComplete: 'off', value: '' });
    const submit = async (value: string) => {
      await act(async () => (propsOf(byAttr(keySection, 'data-credential-input')).onChange as (event: object) => void)({
        currentTarget: { value },
      }));
      const form = collectElements(keySection, (el) => el.tagName === 'FORM')[0];
      await act(async () => (propsOf(form).onSubmit as (event: object) => void)({ preventDefault() {} }));
    };

    credentialClient.saveCredentials.mockRejectedValueOnce(new Error('LOCAL_DESKTOP_ONLY'));
    await submit(keyValue);
    expect(onToast).toHaveBeenLastCalledWith('LOCAL_DESKTOP_ONLY', 'err');
    expect(propsOf(byAttr(keySection, 'data-credential-input')).value).toBe('');
    expect(onModelsChanged).not.toHaveBeenCalled();

    await submit(` ${keyValue} `);
    expect(credentialClient.saveCredentials).toHaveBeenLastCalledWith({ OPENCODE_API_KEY: keyValue });
    expect(client.updateSettings).not.toHaveBeenCalled();
    expect(client.getModels).toHaveBeenLastCalledWith({ useGo: true, refresh: true });
    expect(client.getUsage).toHaveBeenCalledTimes(2);
    expect(onModelsChanged).toHaveBeenCalledTimes(1);
    expect(keySection.textContent).toContain('****new');
    expect(container.textContent).not.toContain(keyValue);
    expect(collectElements(keySection, (el) => el.hasAttribute('data-credential-input'))).toHaveLength(0);

    await click(byAttr(keySection, 'data-credential-clear'));
    await click(byAttr(keySection, 'data-confirm-action'));
    expect(credentialClient.saveCredentials).toHaveBeenLastCalledWith({ OPENCODE_API_KEY: '' });
    expect(onModelsChanged).toHaveBeenCalledTimes(2);
    expect(client.getUsage).toHaveBeenCalledTimes(2);
    expect(keySection.textContent).toContain('Not configured');
    expect(keySection.textContent).not.toContain('****new');
  });

  test('shows the opencode_http channel window for every subscription bucket before context_window', async () => {
    const models: OpenCodeModelsResponse = {
      ...structuredClone(GO_MODELS),
      models: [
        openCodeModel({
          id: 'shared-model',
          name: 'Shared model',
          provider_bucket: 'opencode-go',
          recommended_api: 'chat-completions',
          base_url: 'https://opencode.ai/inference/go/openai/v1',
          efforts: ['low'],
          context_window: 128_000,
        }, { provider_context_windows: { opencode_http: 1_000_000, 'opencode-go': 512_000 } }),
        openCodeModel({
          id: 'other-channel-model',
          name: 'Other channel model',
          provider_bucket: 'opencode-go',
          recommended_api: 'chat-completions',
          base_url: 'https://opencode.ai/inference/go/openai/v1',
          efforts: [],
          context_window: 128_000,
        }, { provider_context_windows: { other_http: 256_000 } }),
        openCodeModel({
          id: 'fallback-model',
          name: 'Fallback model',
          provider_bucket: 'opencode-go',
          recommended_api: 'chat-completions',
          base_url: 'https://opencode.ai/inference/go/openai/v1',
          efforts: [],
          context_window: 400_000,
        }),
        openCodeModel({
          id: 'standard-bucket-model',
          name: 'Standard bucket model',
          provider_bucket: 'opencode',
          recommended_api: 'chat-completions',
          base_url: 'https://opencode.ai/inference/openai/v1',
          efforts: [],
          context_window: 128_000,
        }, { provider_context_windows: { opencode_http: 200_000, opencode: 64_000 } }),
        openCodeModel({
          id: 'plain-model',
          name: 'Plain model',
          provider_bucket: 'opencode-go',
          recommended_api: 'chat-completions',
          base_url: 'https://opencode.ai/inference/go/openai/v1',
          efforts: [],
        }),
      ],
    };
    const client: OpenCodeApiClient = {
      getStatus: vi.fn(async () => structuredClone(STATUS)),
      updateSettings: vi.fn(async () => structuredClone(STATUS)),
      getModels: vi.fn(async () => structuredClone(models)),
      getUsage: vi.fn(async () => structuredClone(USAGE)),
    };

    const { container } = await mount(client);
    const contextCell = (id: string) => {
      const [row] = collectElements(container, (el) => el.getAttribute('data-opencode-model-row') === id);
      assert(row, `Missing model row ${id}`);
      const cells = collectElements(row, (el) => el.tagName === 'TD');
      return cells[3].textContent;
    };

    expect(contextCell('shared-model')).toBe('1M');
    expect(contextCell('other-channel-model')).toBe('128K');
    expect(contextCell('fallback-model')).toBe('400K');
    expect(contextCell('standard-bucket-model')).toBe('200K');
    expect(contextCell('plain-model')).toBe('—');
    expect(byAttr(container, 'data-opencode-window-summary').textContent).toBe('5 models · 128K-1M');
  });

  test('CSS avoids gradients, shadows, animations, and status tokens', () => {
    const css = readFileSync(new URL('./OpenCodeApiSettings.css', import.meta.url), 'utf8');
    expect(css).not.toMatch(/gradient\(|(?:box|text)-shadow\s*:|drop-shadow\(|--status-|animation/i);
  });
});
