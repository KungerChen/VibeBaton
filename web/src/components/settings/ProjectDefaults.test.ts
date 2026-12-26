import { SETTINGS_COPY } from './copy';
import { act, createElement } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { APPROVAL_GATES } from '../../policy/approvalPolicy';
import type { ModelCatalogEntry, ModelCatalogResponse, RolesConfigResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import type { ProviderQuotaEntry } from '../../types/graph';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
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

afterEach(() => {
  unmountAll();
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
    role_defaults: { critical_executor: 'codex_sub:gpt-6.2-sol@max', tactical_planner: 'codex_sub:opus@max' },
    role_providers: { critical_executor: ['codex_sub'], tactical_planner: ['codex_sub'] },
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
  configOverrides?: Partial<RolesConfigResponse>;
}

async function mountProjectDefaults(options: MountOptions = {}) {
  const config = { ...baseConfig(options.subscriptionOnly), ...options.configOverrides };
  const catalog = baseCatalog();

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

  const onToast = vi.fn();
  const onSaved = vi.fn();
  const element = (defaultsVersion?: number) => createElement(I18nProvider, {
    children: createElement(ProjectDefaults, { locale: 'en', client, onToast, onSaved, defaultsVersion }),
  });
  const { container, render: renderMounted, unmount } = await mount(element(), {
    locale: 'en',
    setup: ({ win }) => {
      Object.assign(win, { matchMedia: () => ({ matches: false }) });
      vi.stubGlobal('localStorage', win.localStorage);
    },
  });
  const render = async (defaultsVersion?: number) => {
    await renderMounted(element(defaultsVersion));
    await act(async () => { await Promise.resolve(); });
  };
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
    container, client, cachedQuotas, getRolesConfig, updateRolesConfig, setBudgetProfile, onToast, render, unmount, row, openModelPicker, modelRows,
  };
}

test('a role is offered the tools that can do its work, and keeps the one it was saved with', async () => {
  const { row } = await mountProjectDefaults();
  const offered = (role: string) => {
    const [tools] = collectElements(row(role), (el) => el.getAttribute('name') === 'provider');
    return collectElements(tools, (el) => el.tagName === 'OPTION').map((el) => el.getAttribute('value'));
  };
  expect(offered('critical_executor')).toEqual(['codex_sub']);
  expect(offered('tactical_planner')).toEqual(['codex_sub', 'openai_http']);
});

test('a role goes back to its default as it was shipped, once saved', async () => {
  const mounted = await mountProjectDefaults();
  const restore = (role: string) => collectElements(mounted.container, (el) => el.getAttribute('data-role-restore') === role)[0];
  expect(restore('critical_executor')).toBeUndefined();  // it still has the shipped setting
  await act(async () => { (propsOf(restore('tactical_planner')).onClick as () => void)(); });
  expect(mounted.client.updateRole).not.toHaveBeenCalled();
  expect(restore('tactical_planner')).toBeUndefined();
  const form = collectElements(mounted.container, (el) => el.tagName === 'FORM'
    && collectElements(el, (child) => child.getAttribute('data-role-summary') === 'tactical_planner').length > 0)[0];
  await act(async () => { (propsOf(form).onSubmit as (event: object) => void)({ preventDefault() {} }); });
  // The page itself has no choice that writes "opus": it would send the model it stands for today.
  expect(mounted.client.updateRole).toHaveBeenCalledExactlyOnceWith(
    'tactical_planner', { expected: { provider: 'openai_http', model: 'gpt-http@high' }, provider: 'codex_sub', model: 'opus@max' }, { path: '/repo', generation: 3 });
});

test('shipped defaults containing colons in the model ID match without showing restore and restore without truncation', async () => {
  const mounted = await mountProjectDefaults({
    configOverrides: {
      providers: {
        openrouter: { max_concurrency: 2, command: [] },
        openai_http: { max_concurrency: 2, command: [] },
      },
      roles: {
        critical_executor: { provider: 'openrouter', model: 'deepseek/deepseek-r1:free', fallback: [] },
        tactical_planner: { provider: 'openai_http', model: 'gpt-http@high', fallback: [] },
      },
      role_defaults: {
        critical_executor: 'openrouter:deepseek/deepseek-r1:free',
        tactical_planner: 'openrouter:deepseek/deepseek-r1:free',
      },
      role_providers: {
        critical_executor: ['openrouter'],
        tactical_planner: ['openrouter', 'openai_http'],
      },
    },
  });
  const restore = (role: string) => collectElements(mounted.container, (el) => el.getAttribute('data-role-restore') === role)[0];
  expect(restore('critical_executor')).toBeUndefined();
  expect(restore('tactical_planner')).toBeDefined();

  await act(async () => { (propsOf(restore('tactical_planner')).onClick as () => void)(); });
  expect(restore('tactical_planner')).toBeUndefined();

  const form = collectElements(mounted.container, (el) => el.tagName === 'FORM'
    && collectElements(el, (child) => child.getAttribute('data-role-summary') === 'tactical_planner').length > 0)[0];
  await act(async () => { (propsOf(form).onSubmit as (event: object) => void)({ preventDefault() {} }); });
  expect(mounted.client.updateRole).toHaveBeenCalledExactlyOnceWith(
    'tactical_planner',
    {
      expected: { provider: 'openai_http', model: 'gpt-http@high' },
      provider: 'openrouter',
      model: 'deepseek/deepseek-r1:free',
    },
    { path: '/repo', generation: 3 },
  );
});

test('active cached channel cooldowns mark the cooled provider as cooling in the model picker', async () => {
  const nowSec = Date.now() / 1000;
  const mounted = await mountProjectDefaults({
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
  const mounted = await mountProjectDefaults({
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
  const mounted = await mountProjectDefaults({ subscriptionOnly: true });
  await mounted.openModelPicker('tactical_planner');
  const rows = mounted.modelRows();
  expect(rows.map((row) => row.getAttribute('data-model-picker-option'))).toEqual(['gpt-http']);
  expect(rows[0].textContent).toContain(MESSAGES.en.modelPicker.metered_locked);
});

test('cooling clears when a cached channel cooldown expires without a config change', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  const start = 1_800_000_000;
  vi.setSystemTime(start * 1000);
  const mounted = await mountProjectDefaults({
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
  const mounted = await mountProjectDefaults({ subscriptionOnly: true });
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

test('a budget change between two approval changes keeps both approvals', async () => {
  const { container, updateRolesConfig, setBudgetProfile } = await mountProjectDefaults();
  let answer!: () => void;
  updateRolesConfig.mockImplementationOnce(() => new Promise((resolve) => {
    answer = () => resolve({ policies: { approval_policy: { gates: [], preset: 'custom' } } });
  }));
  const gates = () => collectElements(container, (el) => el.tagName === 'INPUT' && propsOf(el).type === 'checkbox'
    && propsOf(el).disabled === false && APPROVAL_GATES.includes(propsOf(el).value as never) && propsOf(el).checked === false);
  const tick = (el: TestElement) => act(async () => { (propsOf(el).onChange as (e: object) => void)({ currentTarget: { checked: true } }); });
  const [first, second] = gates().map((el) => propsOf(el).value as string);
  await tick(gates()[0]);
  const budget = collectElements(container, (el) => el.attributes.role === 'radio' && el.attributes['aria-checked'] === 'false')[0];
  await act(async () => { (propsOf(budget).onClick as () => void)(); });
  await tick(gates().find((el) => propsOf(el).value === second)!);
  await act(async () => { answer(); });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(setBudgetProfile).toHaveBeenCalledOnce();
  const sent = (updateRolesConfig.mock.calls as unknown as [{ policies: { approval_policy: string[] } }][]).map(([body]) => body.policies.approval_policy);
  expect(sent.at(-1)).toEqual(expect.arrayContaining([first, second]));
});

describe('budget choice', () => {
  afterEach(() => { vi.useRealTimers(); });

  async function openBudget() {
    const mounted = await mountProjectDefaults();
    const group = () => collectElements(mounted.container, (el) => el.attributes.role === 'radiogroup'
      && el.attributes['aria-label'] === SETTINGS_COPY.en.workflow.budget)[0];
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
    expect(onToast).toHaveBeenCalledWith(MESSAGES.en.settings.layout.saved, 'ok', { detail: SETTINGS_COPY.en.workflow.budget });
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
    enter.unmount();

    vi.useRealTimers();
    const blur = await openBudget();
    await blur.press('ArrowRight');
    const wrapper = blur.group().parentNode as TestElement;
    await act(async () => (propsOf(wrapper).onBlurCapture as (event: object) => void)({ currentTarget: wrapper, relatedTarget: null }));
    expect(blur.setBudgetProfile).toHaveBeenCalledOnce();
    await blur.press('ArrowLeft');
    blur.unmount();
    await act(async () => {});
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
