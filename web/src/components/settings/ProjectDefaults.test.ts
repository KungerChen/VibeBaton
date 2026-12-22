import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { ModelCatalogEntry, ModelCatalogResponse, RolesConfigResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import type { ProviderQuotaEntry } from '../../types/graph';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { BUILTIN_MODEL_CATALOG } from '../guided/GuidedSetupStep';
import { sortModelPickerOptions, type ModelPickerSortContext } from '../ui/modelPickerSort';
import { ProjectDefaults, type ProjectDefaultsProps } from './ProjectDefaults';
import { CHOICE_SETTLE_MS } from './SettingsLayout';

type Client = ProjectDefaultsProps['client'];
const capturedPicker = vi.hoisted(() => ({ sortContexts: [] as unknown[] }));

vi.mock('../ui/ModelPicker', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../ui/ModelPicker')>();
  const { createElement } = await import('react');
  return {
    ...actual,
    ModelPicker: (props: import('../ui/ModelPicker').ModelPickerProps) => {
      capturedPicker.sortContexts.push(props.sortContext);
      return createElement(actual.ModelPicker, props);
    },
  };
});

let root: Root | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  capturedPicker.sortContexts.length = 0;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function baseConfig(subscriptionOnly?: boolean): RolesConfigResponse {
  return {
    config_path: '/repo/.baton/baton.toml',
    workspace: { path: '/repo', generation: 3 },
    budget_profile: 'balanced',
    providers: {
      codex_sub: { max_concurrency: 2, command: ['codex'] },
      openai_http: { max_concurrency: 2, command: [] },
    },
    roles: {
      critical_executor: { provider: 'codex_sub', model: 'gpt-6.2-sol@max', fallback: [] },
      tactical_planner: { provider: 'openai_http', model: 'gpt-http@high', fallback: [] },
    },
    model_catalog: [],
    policies: {
      approval_policy: { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard' },
      ...(subscriptionOnly !== undefined ? { subscription_only: subscriptionOnly } : {}),
    },
  };
}

function catalogEntry(id: string, label: string, provider: string): ModelCatalogEntry {
  const efforts = ['low', 'medium', 'high', 'xhigh', 'max'];
  return {
    id, label, family: provider === 'codex_sub' ? 'openai' : 'http', providers: [provider], status: 'latest',
    cost_tier: 'standard', rank: 1, efforts, default_effort: 'medium',
    provider_efforts: { [provider]: efforts },
  };
}

function baseCatalog(): ModelCatalogResponse {
  return {
    ...BUILTIN_MODEL_CATALOG,
    models: [
      catalogEntry('gpt-6.2-sol', 'GPT-6.2 Sol', 'codex_sub'),
      catalogEntry('gpt-6.3-sol', 'GPT-6.3 Sol', 'codex_sub'),
      catalogEntry('gpt-http', 'GPT HTTP', 'openai_http'),
    ],
    cache: {
      path: '/test/catalog.json', fetched_at: 1, age_sec: 0, stale: false, refreshing: false,
      refresh_interval_hours: 24,
    },
  };
}

interface MountOptions {
  quotas?: ProviderQuotaEntry[];
  subscriptionOnly?: boolean;
}

async function mount(options: MountOptions = {}) {
  const config = baseConfig(options.subscriptionOnly);
  const catalog = baseCatalog();
  const document = new TestDocument();
  const stored = new Map<string, string>([['vibebaton.locale', 'en']]);
  const localStorage = {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => { stored.set(key, value); },
    removeItem: (key: string) => { stored.delete(key); },
  };
  const windowStub = Object.assign(new EventTarget(), {
    document, localStorage, HTMLIFrameElement: class {}, matchMedia: () => ({ matches: false }),
  });
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', windowStub);
  vi.stubGlobal('localStorage', localStorage);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

  const quotas = options.quotas ?? [];
  const cachedQuotas = vi.fn(() => quotas);
  const getRolesConfig = vi.fn(async () => structuredClone(config));
  const getModelCatalog = vi.fn(async () => structuredClone(catalog));
  const updateRole = vi.fn(async (role: string, payload: { provider?: string; model: string }) => ({
    provider: payload.provider ?? config.roles[role]?.provider ?? '',
    model: payload.model,
    fallback: [],
  }));
  const updateRolesConfig = vi.fn(async () => ({
    policies: { approval_policy: { gates: [], preset: 'custom' } },
  }));
  const setBudgetProfile = vi.fn(async (profile: string) => ({
    budget_profile: profile, model_catalog: [],
  }));
  const updateRunLimits = vi.fn(async (limits: Record<string, number>) => ({
    limits: { max_invocations: 0, max_model_minutes: 0, max_reported_cost_usd: 0, ...limits },
    config_path: config.config_path,
  }));
  const client = {
    getRolesConfig, getModelCatalog, updateRole, updateRolesConfig, setBudgetProfile, updateRunLimits, cachedQuotas,
  } as unknown as Client;

  const container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  const onToast = vi.fn();
  const onSaved = vi.fn();
  const render = async (defaultsVersion?: number) => {
    await act(async () => {
      root!.render(createElement(I18nProvider, {
        children: createElement(ProjectDefaults, { locale: 'en', client, onToast, onSaved, defaultsVersion }),
      }));
      await Promise.resolve();
    });
  };
  await render();
  await act(async () => { await Promise.resolve(); });

  const row = (role: string) => {
    const form = collectElements(container, (el) => el.tagName === 'FORM')
      .find((form) => collectElements(form, (el) => el.attributes['data-role-summary'] === role).length > 0);
    assert(form, `Missing role row for ${role}`);
    return form;
  };
  const modelTrigger = (role: string) => {
    const found = collectElements(row(role), (el) =>
      el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox')[0];
    assert(found, `Missing model picker in ${role}`);
    return found;
  };
  const openModelPicker = async (role: string) => {
    await act(async () => { (propsOf(modelTrigger(role)).onClick as () => void)(); });
  };
  const modelRows = (): TestElement[] => collectElements(container.ownerDocument.body, (el) =>
    el.hasAttribute('data-model-picker-option'));
  return {
    container, client, cachedQuotas, getRolesConfig, updateRolesConfig, setBudgetProfile, onToast, render, openModelPicker, modelRows,
  };
}

test('active cached channel cooldowns mark the cooled provider as cooling in the model picker', async () => {
  const nowSec = Date.now() / 1000;
  const mounted = await mount({
    quotas: [{
      provider: 'codex_sub', cooldown_until: nowSec + 600, consecutive_429s: 2, reset_at: null,
      quota_kind: 'window_cooldown', rate_limit_summary: '429 capacity',
    }],
  });
  await mounted.openModelPicker('critical_executor');
  const rows = mounted.modelRows();
  expect(rows.map((row) => row.getAttribute('data-model-picker-option'))).toEqual(['gpt-6.2-sol', 'gpt-6.3-sol']);
  expect(rows.at(-1)?.textContent).toContain(MESSAGES.en.modelPicker.cooldown);
  expect(rows.every((row) => row.textContent?.includes(MESSAGES.en.modelPicker.cooldown))).toBe(true);
  expect(mounted.cachedQuotas).toHaveBeenCalled();
  const sortContext = capturedPicker.sortContexts.at(-1) as ModelPickerSortContext;
  expect(sortContext.cooldownProviders).toContain('codex_sub');
  expect(sortContext.cooldownProviders).not.toContain('openai_http');
  const mixed = [
    { id: 'cooled', provider: 'codex_sub' },
    { id: 'ready', provider: 'openai_http' },
  ];
  expect(sortModelPickerOptions(mixed, sortContext).map((option) => option.id)).toEqual(['ready', 'cooled']);
});

test('expired cached channel cooldowns do not mark the provider as cooling', async () => {
  const nowSec = Date.now() / 1000;
  const mounted = await mount({
    quotas: [{
      provider: 'codex_sub', cooldown_until: nowSec - 60, consecutive_429s: 1, reset_at: null,
      quota_kind: 'window_cooldown', rate_limit_summary: '',
    }],
  });
  await mounted.openModelPicker('critical_executor');
  const rows = mounted.modelRows();
  expect(rows.map((row) => row.getAttribute('data-model-picker-option'))).toEqual(['gpt-6.2-sol', 'gpt-6.3-sol']);
  expect(rows.some((row) => row.textContent?.includes(MESSAGES.en.modelPicker.cooldown))).toBe(false);
});

test('the project subscription-only policy locks metered providers in the model picker', async () => {
  const mounted = await mount({ subscriptionOnly: true });
  await mounted.openModelPicker('tactical_planner');
  const rows = mounted.modelRows();
  expect(rows.map((row) => row.getAttribute('data-model-picker-option'))).toEqual(['gpt-http']);
  expect(rows[0].textContent).toContain(MESSAGES.en.modelPicker.metered_locked);
});

test('cooling clears when a cached channel cooldown expires without a config change', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  const start = 1_800_000_000;
  vi.setSystemTime(start * 1000);
  const mounted = await mount({
    quotas: [{
      provider: 'codex_sub', cooldown_until: start + 3, consecutive_429s: 1, reset_at: null,
      quota_kind: 'window_cooldown', rate_limit_summary: '',
    }],
  });
  await mounted.openModelPicker('critical_executor');
  expect(mounted.modelRows().every((row) => row.textContent?.includes(MESSAGES.en.modelPicker.cooldown))).toBe(true);
  await act(async () => { vi.advanceTimersByTime(4000); });
  const rows = mounted.modelRows();
  expect(rows.map((row) => row.getAttribute('data-model-picker-option'))).toEqual(['gpt-6.2-sol', 'gpt-6.3-sol']);
  expect(rows.some((row) => row.textContent?.includes(MESSAGES.en.modelPicker.cooldown))).toBe(false);
});

test('saving the approval policy keeps the subscription-only lock when the config refresh fails', async () => {
  const mounted = await mount({ subscriptionOnly: true });
  mounted.getRolesConfig.mockRejectedValue(new Error('refresh failed'));
  const approval = collectElements(mounted.container, (el) => el.hasAttribute('data-approval-policy'))[0];
  assert(approval);
  const gate = collectElements(approval, (el) =>
    el.tagName === 'INPUT' && propsOf(el).value === 'milestone_amendment')[0];
  assert(gate);
  await act(async () => {
    (propsOf(gate).onChange as (event: { currentTarget: { checked: boolean } }) => void)(
      { currentTarget: { checked: false } },
    );
    await Promise.resolve();
    await Promise.resolve();
  });
  expect(mounted.updateRolesConfig).toHaveBeenCalledOnce();
  await mounted.render(1);
  expect(mounted.getRolesConfig).toHaveBeenCalledTimes(2);
  await mounted.openModelPicker('tactical_planner');
  const rows = mounted.modelRows();
  expect(rows.map((row) => row.getAttribute('data-model-picker-option'))).toEqual(['gpt-http']);
  expect(rows[0].textContent).toContain(MESSAGES.en.modelPicker.metered_locked);
});

describe('budget choice', () => {
  afterEach(() => { vi.useRealTimers(); });

  async function openBudget() {
    const mounted = await mount();
    const group = () => collectElements(mounted.container, (el) => el.attributes.role === 'radiogroup'
      && el.attributes['aria-label'] === MESSAGES.en.projectDefaults.budget)[0];
    const checked = () => collectElements(group(), (el) => el.attributes['aria-checked'] === 'true')[0].textContent;
    const options = () => collectElements(group(), (el) => el.attributes.role === 'radio');
    const press = async (key: string) => {
      const current = options().findIndex((el) => el.attributes['aria-checked'] === 'true');
      const wrapper = group().parentNode as TestElement;
      await act(async () => {
        (propsOf(wrapper).onKeyDownCapture as (event: object) => void)({ key });
        if (key.startsWith('Arrow')) (propsOf(options()[current]).onKeyDown as (event: object) => void)({ key, preventDefault() {} });
      });
    };
    vi.useFakeTimers();
    return { ...mounted, group, checked, options, press };
  }

  test('a click saves at once and says so', async () => {
    const { options, setBudgetProfile, onToast } = await openBudget();
    await act(async () => (propsOf(options()[2]).onClick as () => void)());
    expect(setBudgetProfile).toHaveBeenCalledOnce();
    expect(setBudgetProfile.mock.calls[0][0]).toBe('max_quality');
    expect(onToast).toHaveBeenCalledWith(MESSAGES.en.settings.layout.saved, 'ok');
  });

  test('arrow keys move the selection and save only where they stop', async () => {
    const { press, checked, setBudgetProfile } = await openBudget();
    await press('ArrowRight');
    expect(checked()).toContain(MESSAGES.en.budgetProfile.options.max_quality.label);
    await press('ArrowRight');
    expect(checked()).toContain(MESSAGES.en.budgetProfile.options.eco.label);
    expect(setBudgetProfile).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(CHOICE_SETTLE_MS); });
    expect(setBudgetProfile).toHaveBeenCalledOnce();
    expect(setBudgetProfile.mock.calls[0][0]).toBe('eco');
  });

  test('Enter, leaving the group and closing Settings each save a waiting choice', async () => {
    const enter = await openBudget();
    await enter.press('ArrowRight');
    await enter.press('Enter');
    expect(enter.setBudgetProfile).toHaveBeenCalledOnce();
    await act(async () => root?.unmount());

    vi.useRealTimers();
    const blur = await openBudget();
    await blur.press('ArrowRight');
    const wrapper = blur.group().parentNode as TestElement;
    await act(async () => (propsOf(wrapper).onBlurCapture as (event: object) => void)({ currentTarget: wrapper, relatedTarget: null }));
    expect(blur.setBudgetProfile).toHaveBeenCalledOnce();
    await blur.press('ArrowLeft');
    await act(async () => root?.unmount());
    expect(blur.setBudgetProfile).toHaveBeenCalledTimes(2);
  });

  test('arrowing away and back saves nothing', async () => {
    const { press, setBudgetProfile } = await openBudget();
    await press('ArrowRight');
    await press('ArrowLeft');
    await act(async () => { await vi.advanceTimersByTimeAsync(CHOICE_SETTLE_MS); });
    expect(setBudgetProfile).not.toHaveBeenCalled();
  });
});
