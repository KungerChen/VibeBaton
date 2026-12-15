import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import {
  OpenCodeApiSettings,
  type OpenCodeApiClient,
  type OpenCodeModelsResponse,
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

async function mount(client: OpenCodeApiClient, onModelsChanged = vi.fn()) {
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
  await act(async () => {
    root.render(createElement(I18nProvider, null, createElement(OpenCodeApiSettings, {
      client,
      onModelsChanged,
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

    const toggle = byAttr(container, 'data-opencode-use-go');
    expect(propsOf(toggle)['aria-checked']).toBe(true);

    await act(async () => {
      await (propsOf(toggle).onClick as () => void)();
    });

    expect(client.updateSettings).toHaveBeenCalledWith({ use_go: false });
    expect(client.getModels).toHaveBeenCalledWith({ useGo: false, refresh: false });
    expect(onModelsChanged).toHaveBeenCalledTimes(1);
    expect(byAttr(container, 'data-opencode-models').textContent).toContain('GPT-6.1 Sol');
  });

  test('CSS avoids gradients, shadows, animations, and status tokens', () => {
    const css = readFileSync(new URL('./OpenCodeApiSettings.css', import.meta.url), 'utf8');
    expect(css).not.toMatch(/gradient\(|(?:box|text)-shadow\s*:|drop-shadow\(|--status-|animation/i);
  });
});
