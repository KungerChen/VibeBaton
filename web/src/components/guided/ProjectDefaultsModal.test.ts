import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { BatonApiClient } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import type { BudgetProfile, RoleConfig, RolesConfigResponse } from '../../types/graph';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import { ProjectDefaultsModal } from './ProjectDefaultsModal';

import { TestDocument, type TestElement, collectElements, propsOf, resolveControlLabelText } from '../../testSupport/reactDom';

function buildRolesConfig(budget: BudgetProfile = 'balanced'): RolesConfigResponse {
  return {
    config_path: '/repo/.baton/baton.toml',
    budget_profile: budget,
    providers: {
      claude_sub: { max_concurrency: 2, command: ['claude'] },
      codex_sub: { max_concurrency: 2, command: ['codex'] },
    },
    roles: {
      tactical_planner: { provider: 'claude_sub', model: 'sonnet@high', fallback: [] },
      critical_executor: { provider: 'codex_sub', model: 'gpt-6.2-sol@high', fallback: [] },
    },
    model_catalog: [
      { provider: 'claude_sub', model: 'sonnet@high', efforts: ['medium', 'high'], cost_tier: 'standard', ready: true, detail: '' },
      { provider: 'codex_sub', model: 'gpt-6.2-sol@high', efforts: ['medium', 'high', 'max'], cost_tier: 'flagship', ready: true, detail: '' },
    ],
  };
}

describe('ProjectDefaultsModal', () => {
  let root: Root | undefined;
  let container: TestElement;

  afterEach(() => {
    act(() => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
  });

  async function mountModal({
    open = true,
    locale = 'en' as Locale,
    config = buildRolesConfig(),
    getModelCatalog,
  }: { open?: boolean; locale?: Locale; config?: RolesConfigResponse; getModelCatalog?: BatonApiClient['getModelCatalog'] } = {}) {
    const document = new TestDocument();
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', {
      document,
      HTMLIFrameElement: class HTMLIFrameElement {},
      localStorage: { getItem: () => locale },
    });

    const getRolesConfig = vi.fn(async () => structuredClone(config));
    const setBudgetProfile = vi.fn(async (profile: BudgetProfile) => ({
      budget_profile: profile,
      model_catalog: structuredClone(config.model_catalog),
    }));
    const updateRole = vi.fn(async (role: string, payload: { provider?: string; model: string }): Promise<RoleConfig> => ({
      provider: payload.provider ?? config.roles[role]?.provider ?? 'codex_sub',
      model: payload.model,
      fallback: [],
    }));

    const client = {
      getRolesConfig,
      setBudgetProfile,
      updateRole,
      getModelCatalog,
    } as unknown as Pick<BatonApiClient, 'getRolesConfig' | 'setBudgetProfile' | 'updateRole'>;

    const onClose = vi.fn();
    const onSaved = vi.fn();
    const onToast = vi.fn();

    container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);

    await act(async () => {
      root!.render(
        createElement(I18nProvider, {
          children: createElement(ProjectDefaultsModal, {
            open,
            onClose,
            client: client as BatonApiClient,
            onSaved,
            onToast,
          }),
        }),
      );
    });

    return { client, getRolesConfig, setBudgetProfile, updateRole, onClose, onSaved, onToast };
  }

  test('loads roles config on open and renders budget choices and role rows', async () => {
    const { getRolesConfig } = await mountModal();
    expect(getRolesConfig).toHaveBeenCalledOnce();

    const text = container.textContent;
    expect(text).toContain(MESSAGES.en.projectDefaults.title);
    expect(text).toContain(MESSAGES.en.budgetProfile.options.eco.label);
    expect(text).toContain(MESSAGES.en.budgetProfile.options.balanced.label);
    expect(text).toContain(MESSAGES.en.budgetProfile.options.max_quality.label);

    expect(
      text.includes('tactical_planner') || text.includes(translateRole('tactical_planner', 'en')),
    ).toBe(true);
    expect(
      text.includes('critical_executor') || text.includes(translateRole('critical_executor', 'en')),
    ).toBe(true);
  });

  test.each(['en', 'zh'] as const)('labels every interactive form control with projectDefaults.scope in %s', async (locale) => {
    await mountModal({ locale });
    const model = collectElements(container, (el) => el.tagName === 'SELECT' && propsOf(el).name === 'model')[0];
    assert(model, 'Expected a model selector');
    await changeControl(model, '__custom__');
    const scope = MESSAGES[locale].projectDefaults.scope;
    const controls = collectElements(
      container,
      (el) => el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA',
    );
    expect(controls.length).toBeGreaterThanOrEqual(3);

    for (const control of controls) {
      const labelText = resolveControlLabelText(control, container);
      expect(
        labelText,
        `Control <${control.tagName.toLowerCase()}> missing scope "${scope}" in label "${labelText}"`,
      ).toContain(scope);
    }
  });

  const changeControl = (control: TestElement, value: string) => act(async () => {
    (propsOf(control).onChange as (event: { currentTarget: { value: string } }) => void)({ currentTarget: { value } });
  });

  test('switches the ranked model choices and keeps the closest effort from each model', async () => {
    const config = buildRolesConfig();
    config.roles.critical_executor.model = 'gpt-6.2-sol@max';
    const getModelCatalog = vi.fn<BatonApiClient['getModelCatalog']>().mockResolvedValue({
      ...BUILTIN_MODEL_CATALOG,
      models: [
        { ...BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'gpt-6.2-sol')!,
          provider_efforts: { codex_sub: ['low', 'high', 'max'] } },
        { ...BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'gpt-6.2-astra')!,
          provider_efforts: { codex_sub: ['low', 'high'] }, effort_sources: { codex_sub: 'default' } },
        { ...BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'claude-fable-5-2')!,
          provider_efforts: { claude_sub: [] } },
      ],
      cache: { path: '/test/catalog.json', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24 },
    });
    const { updateRole } = await mountModal({ config, getModelCatalog });
    const forms = collectElements(container, (el) => el.tagName === 'FORM');
    const row = forms.find((form) => form.textContent.includes(translateRole('critical_executor', 'en')))!;
    const select = (name: string) => collectElements(row, (el) => el.tagName === 'SELECT' && propsOf(el).name === name)[0];
    const options = (name: string) => collectElements(select(name), (el) => el.tagName === 'OPTION').map((el) => propsOf(el).value);

    expect(getModelCatalog).toHaveBeenCalledOnce();
    expect(propsOf(select('model')).value).toBe('gpt-6.2-sol');
    expect(options('model')).toEqual(['gpt-6.2-astra', 'gpt-6.2-sol', '__custom__']);
    expect(options('effort')).toEqual(['low', 'high', 'max']);
    await changeControl(select('model'), 'gpt-6.2-astra');
    expect(propsOf(select('effort')).value).toBe('high');
    expect(row.textContent).toContain(MESSAGES.en.guided.setup.effortUnverified);
    await changeControl(select('effort'), 'low');
    await act(async () => { (propsOf(row).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
    expect(updateRole).toHaveBeenLastCalledWith('critical_executor', { provider: 'codex_sub', model: 'gpt-6.2-astra@low' });
    await changeControl(select('provider'), 'claude_sub');
    expect(propsOf(select('model')).value).toBe('claude-fable-5-2');
    expect(select('effort')).toBeUndefined();
    expect(row.textContent).toContain(MESSAGES.en.guided.setup.effortUnsupported);
    await act(async () => { (propsOf(row).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
    expect(updateRole).toHaveBeenLastCalledWith('critical_executor', { provider: 'claude_sub', model: 'claude-fable-5-2' });
  });

  test('offers a bundled model catalog and preserves a typed custom spec and its custom effort', async () => {
    const { updateRole } = await mountModal();
    const row = collectElements(container, (el) => el.tagName === 'FORM')
      .find((form) => form.textContent.includes(translateRole('tactical_planner', 'en')))!;
    const model = collectElements(row, (el) => el.tagName === 'SELECT' && propsOf(el).name === 'model')[0];
    const options = collectElements(model, (el) => el.tagName === 'OPTION');
    expect(options.some((option) => propsOf(option).value === 'claude-opus-5-5')).toBe(true);
    expect(options.find((option) => propsOf(option).value === 'sonnet')?.textContent).toBe('sonnet (Custom)');
    await changeControl(model, '__custom__');
    const input = collectElements(row, (el) => el.tagName === 'INPUT' && propsOf(el).name === 'customModel')[0];
    await changeControl(input, 'local/custom@provider-specific');
    const effort = collectElements(row, (el) => el.tagName === 'SELECT' && propsOf(el).name === 'effort')[0];
    expect(propsOf(effort).value).toBe('provider-specific');
    await act(async () => { (propsOf(row).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
    expect(updateRole).toHaveBeenCalledWith('tactical_planner', {
      provider: 'claude_sub', model: 'local/custom@provider-specific',
    });
  });

  test('changing budget profile calls client.setBudgetProfile and invokes onSaved', async () => {
    const { setBudgetProfile, onSaved } = await mountModal();

    const maxQualityRadio = collectElements(
      container,
      (el) => el.tagName === 'INPUT' && (el.attributes.value === 'max_quality' || propsOf(el).value === 'max_quality'),
    )[0];

    const budgetSelect = collectElements(
      container,
      (el) => el.tagName === 'SELECT' && el.options.some((opt) => (opt.attributes.value ?? propsOf(opt).value) === 'max_quality'),
    )[0];

    const maxQualityBtn = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent.includes(MESSAGES.en.budgetProfile.options.max_quality.label),
    )[0];

    if (maxQualityRadio) {
      const onChange = propsOf(maxQualityRadio).onChange as ((event: unknown) => void) | undefined;
      assert(onChange, 'Expected onChange on max_quality radio');
      await act(async () => {
        onChange({ currentTarget: { value: 'max_quality', checked: true }, target: { value: 'max_quality', checked: true } });
      });
    } else if (budgetSelect) {
      const onChange = propsOf(budgetSelect).onChange as ((event: unknown) => void) | undefined;
      assert(onChange, 'Expected onChange on budget select');
      await act(async () => {
        onChange({ currentTarget: { value: 'max_quality' }, target: { value: 'max_quality' } });
      });
    } else {
      assert(maxQualityBtn, 'Expected a budget control for max_quality');
      const onClick = propsOf(maxQualityBtn).onClick as (() => void) | undefined;
      assert(onClick, 'Expected onClick on max_quality button');
      await act(async () => { onClick(); });
    }

    expect(setBudgetProfile).toHaveBeenCalledWith('max_quality');
    expect(onSaved).toHaveBeenCalled();
  });

  test('saving a role row calls client.updateRole(role, { provider, model }) and invokes onSaved + onToast', async () => {
    const { updateRole, onSaved, onToast } = await mountModal();
    const row = collectElements(container, (el) => el.tagName === 'FORM')
      .find((form) => form.textContent.includes(translateRole('critical_executor', 'en')));
    assert(row, 'Expected the critical executor form');
    const [effort] = collectElements(row, (el) => el.tagName === 'SELECT' && propsOf(el).name === 'effort');
    assert(effort, 'Expected the critical executor effort selector');
    await changeControl(effort, 'medium');
    await act(async () => { (propsOf(row).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
    expect(updateRole).toHaveBeenCalledWith('critical_executor', {
      provider: 'codex_sub',
      model: 'gpt-6.2-sol@medium',
    });
    expect(onSaved).toHaveBeenCalled();
    expect(onToast).toHaveBeenCalled();
  });
});
