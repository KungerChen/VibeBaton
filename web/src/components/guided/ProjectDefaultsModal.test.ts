import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { BatonApiClient, RolesConfigResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import { APPROVAL_GATES } from '../../policy/approvalPolicy';
import { TestDocument, type TestElement, collectElements, propsOf, resolveControlLabelText } from '../../testSupport/reactDom';
import type { BudgetProfile, RoleConfig } from '../../types/graph';
import { ProjectDefaults, type ProjectDefaultsProps } from '../settings/ProjectDefaults';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';

const workspace = { path: '/repo', generation: 7 };

function buildRolesConfig(budget: BudgetProfile = 'balanced'): RolesConfigResponse {
  return {
    config_path: '/repo/.baton/baton.toml',
    workspace,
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
    policies: { approval_policy: { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard' } },
  };
}

/** The settings group (titled card) that contains `node`; scope badges are shown once per group. */
function enclosingGroup<T extends { tagName?: string; attributes: Record<string, string | undefined>; parentNode: unknown }>(node: T): T | undefined {
  let current: T | undefined = node;
  while (current && !(current.tagName === 'SECTION' && (current.attributes.class ?? '').split(/\s+/).includes('settings-group'))) {
    current = current.parentNode as T | undefined;
  }
  return current;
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
    locale = 'en' as Locale,
    config = buildRolesConfig(),
    getModelCatalog,
  }: { locale?: Locale; config?: RolesConfigResponse; getModelCatalog?: BatonApiClient['getModelCatalog'] } = {}) {
    const document = new TestDocument();
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', {
      document,
      HTMLIFrameElement: class HTMLIFrameElement {},
      localStorage: { getItem: () => locale },
      addEventListener: () => {}, removeEventListener: () => {},
      innerWidth: 1024, innerHeight: 768,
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
    const updateRolesConfig = vi.fn<BatonApiClient['updateRolesConfig']>().mockResolvedValue({
      policies: { approval_policy: { gates: ['milestone_amendment', 'milestone_signoff', 'final_merge'], preset: 'custom' } },
    });

    const client = {
      getRolesConfig,
      setBudgetProfile,
      updateRunLimits: vi.fn<BatonApiClient['updateRunLimits']>(),
      updateRole,
      updateRolesConfig,
      getModelCatalog,
    } satisfies ProjectDefaultsProps['client'];

    const onSaved = vi.fn();
    const onToast = vi.fn();

    container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);

    await act(async () => {
      root!.render(
        createElement(I18nProvider, {
          children: createElement(ProjectDefaults, {
            client,
            onSaved,
            onToast,
          }),
        }),
      );
    });

    return { client, getRolesConfig, setBudgetProfile, updateRole, updateRolesConfig, onSaved, onToast };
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

  test.each(['en', 'zh'] as const)('shows project approval presets and a custom gate selection in %s', async (locale) => {
    await mountModal({ locale });
    const copy = MESSAGES[locale].approvalPolicy;
    const approval = collectElements(container, (el) => 'data-approval-policy' in el.attributes)[0];
    assert(approval, 'Expected the default approval policy section');
    expect(approval.textContent).toContain(copy.projectTitle);
    const approvalGroup = enclosingGroup(approval);
    assert(approvalGroup, 'Expected the approval policy inside a settings group');
    const scope = collectElements(approvalGroup, (el) => el.attributes['data-scope'] === 'project')[0];
    expect(scope?.textContent).toBe(MESSAGES[locale].settings.projectDefault);

    const radios = collectElements(approval, (el) => el.tagName === 'INPUT' && propsOf(el).type === 'radio');
    expect(radios.map((el) => propsOf(el).value)).toEqual(['step_by_step', 'smart_guard', 'final_gate_only']);
    expect(radios.filter((el) => propsOf(el).checked).map((el) => propsOf(el).value)).toEqual(['smart_guard']);
    expect(resolveControlLabelText(radios[1], approval)).toContain(copy.recommended);

    const status = collectElements(approval, (el) => el.attributes.role === 'status')[0];
    assert(status, 'Expected the selected preset indicator');
    expect(status.textContent).toContain(copy.presets.smart_guard);

    const details = collectElements(approval, (el) => el.tagName === 'DETAILS')[0];
    assert(details, 'Expected expandable approval gates');
    expect(collectElements(details, (el) => el.tagName === 'SUMMARY')[0]?.textContent).toContain(copy.gates);
    const gates = collectElements(details, (el) => el.tagName === 'INPUT' && propsOf(el).type === 'checkbox');
    expect(gates.map((el) => propsOf(el).value)).toEqual([...APPROVAL_GATES]);
    expect(propsOf(gates[3]).disabled).toBe(true);
    expect(propsOf(gates[3]).checked).toBe(true);

    await act(async () => {
      (propsOf(gates[2]).onChange as (event: { currentTarget: { checked: boolean } }) => void)({ currentTarget: { checked: true } });
    });
    expect(status.textContent).toContain(copy.presets.custom);
  });

  test('the project approval picker links its one-line purpose to the radio group', async () => {
    await mountModal();
    const approval = collectElements(container, (el) => 'data-approval-policy' in el.attributes)[0];
    assert(approval, 'Expected the default approval policy section');
    const group = collectElements(approval, (el) => el.attributes.role === 'radiogroup')[0];
    assert(group, 'Expected the preset radio group');
    const description = collectElements(approval, (el) => el.attributes.id === group.attributes['aria-describedby'])[0];
    expect(description?.textContent).toBe(MESSAGES.en.projectDefaults.policyHelp);
  });

  test('roles fold to a summary that matches the fields and open only when the user clicks', async () => {
    const { updateRole } = await mountModal();
    const toggles = collectElements(container, (el) => el.tagName === 'BUTTON' && el.attributes.class === 'settings-role__toggle');
    expect(toggles).toHaveLength(2);
    const [planner] = toggles;
    const fields = () => collectElements(container, (el) => el.attributes.id === planner.attributes['aria-controls'])[0];
    expect(planner.attributes['aria-expanded']).toBe('false');
    expect('hidden' in fields()!.attributes).toBe(true);
    const summary = collectElements(planner, (el) => el.attributes['data-role-summary'] === 'tactical_planner')[0];
    expect(summary?.textContent).toBe(['Claude Code', 'sonnet', MESSAGES.en.settings.effortNames.high].join(' · '));

    const clickToggle = () => act(async () => (propsOf(planner).onClick as () => void)());
    await clickToggle();
    expect(planner.attributes['aria-expanded']).toBe('true');
    expect('hidden' in fields()!.attributes).toBe(false);

    // An edit keeps the save button in the header, and folding is still the user's choice.
    const effort = collectElements(fields()!, (el) => el.tagName === 'SELECT' && propsOf(el).name === 'effort')[0];
    assert(effort, 'Expected the effort select');
    await act(async () => (propsOf(effort).onChange as (event: unknown) => void)({ currentTarget: { value: 'medium' } }));
    expect(summary?.textContent).toContain(MESSAGES.en.settings.effortNames.medium);
    await clickToggle();
    expect(planner.attributes['aria-expanded']).toBe('false');
    const save = collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.projectDefaults.save)[0];
    assert(save, 'Expected the role save button while folded');
    await clickToggle();
    await act(async () => {
      const form = collectElements(container, (el) => el.tagName === 'FORM' && collectElements(el, (child) => child === planner).length > 0)[0];
      (propsOf(form!).onSubmit as (event: unknown) => void)({ preventDefault() {} });
    });
    expect(updateRole).toHaveBeenCalledWith('tactical_planner', { model: 'sonnet@medium' }, workspace);
    expect(planner.attributes['aria-expanded']).toBe('true');
  });

  test('keeps a custom approval policy draft on save failure and reports a successful retry', async () => {
    const { updateRolesConfig, onSaved, onToast } = await mountModal();
    updateRolesConfig.mockRejectedValueOnce(new Error('Policy save failed'));
    const copy = MESSAGES.en.approvalPolicy;
    const approval = collectElements(container, (el) => 'data-approval-policy' in el.attributes)[0];
    assert(approval, 'Expected the default approval policy section');
    const gates = collectElements(approval, (el) => el.tagName === 'INPUT' && propsOf(el).type === 'checkbox');
    const signOff = gates.find((el) => propsOf(el).value === 'milestone_signoff');
    assert(signOff, 'Expected the milestone sign-off gate');
    await act(async () => {
      (propsOf(signOff).onChange as (event: { currentTarget: { checked: boolean } }) => void)({ currentTarget: { checked: true } });
    });

    const save = collectElements(approval, (el) => el.tagName === 'BUTTON' && el.textContent === copy.save)[0];
    assert(save, 'Expected the approval policy save button');
    const clickSave = () => act(async () => (propsOf(save).onClick as () => void)());
    await clickSave();
    expect(onToast).toHaveBeenCalledWith('Policy save failed', 'err');
    expect(onSaved).not.toHaveBeenCalled();
    const status = collectElements(approval, (el) => el.attributes.role === 'status')[0];
    expect(status?.textContent).toContain(copy.presets.custom);

    await clickSave();
    expect(updateRolesConfig).toHaveBeenLastCalledWith({
      policies: { approval_policy: ['milestone_amendment', 'milestone_signoff', 'final_merge'] },
    }, workspace);
    expect(updateRolesConfig).toHaveBeenCalledTimes(2);
    expect(onSaved).toHaveBeenCalledOnce();
    expect(onToast).toHaveBeenCalledWith(copy.saved, 'ok');
    expect(collectElements(container, (el) => el.tagName === 'BUTTON' && el.attributes['data-primary'] === 'true').length).toBeLessThanOrEqual(1);
  });

  test('shows approval policy as unavailable when roles config has no policy', async () => {
    const config = buildRolesConfig();
    delete config.policies;
    await mountModal({ config });
    const approval = collectElements(container, (el) => 'data-approval-policy' in el.attributes)[0];
    assert(approval, 'Expected the default approval policy section');
    expect(approval.textContent).toContain(MESSAGES.en.approvalPolicy.unavailable);
    expect(collectElements(approval, (el) => el.tagName === 'INPUT' || el.tagName === 'BUTTON')).toHaveLength(0);
  });

  test.each(['en', 'zh'] as const)('labels every budget, limit and role control with projectDefaults.scope in %s', async (locale) => {
    await mountModal({ locale });
    const scope = MESSAGES[locale].projectDefaults.scope;
    const picker = collectElements(container, (el) =>
      el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox')[0];
    assert(picker, 'Expected a model picker');
    expect(picker.getAttribute('aria-label')).toContain(scope);
    const controls = collectElements(
      container,
      (el) => (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA')
        && !el.closest('[data-approval-policy]'),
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
  const pickerIn = (scope: TestElement) => collectElements(scope, (el) =>
    el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox')[0];
  const openPickerRows = async (scope: TestElement) => {
    const picker = pickerIn(scope);
    assert(picker, 'Expected a model picker');
    await act(async () => { (propsOf(picker).onClick as () => void)(); });
    const rows = collectElements(container.ownerDocument.body, (el) => el.hasAttribute('data-model-picker-option'));
    await act(async () => { (propsOf(picker).onClick as () => void)(); });
    return rows;
  };
  const chooseModel = async (scope: TestElement, modelId: string) => {
    const picker = pickerIn(scope);
    assert(picker, 'Expected a model picker');
    await act(async () => { (propsOf(picker).onClick as () => void)(); });
    const row = collectElements(container.ownerDocument.body, (el) =>
      el.getAttribute('data-model-picker-option') === modelId)[0];
    assert(row, `Missing model option ${modelId}`);
    await act(async () => { (propsOf(row).onClick as () => void)(); });
  };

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
    expect(pickerIn(row).textContent).toContain('GPT-6.2 Sol');
    expect((await openPickerRows(row)).map((el) => el.getAttribute('data-model-picker-option')))
      .toEqual(['gpt-6.2-astra', 'gpt-6.2-sol']);
    expect(options('effort')).toEqual(['low', 'high', 'max']);
    await chooseModel(row, 'gpt-6.2-astra');
    expect(propsOf(select('effort')).value).toBe('high');
    expect(row.textContent).toContain(MESSAGES.en.guided.setup.effortUnverified);
    await changeControl(select('effort'), 'low');
    await act(async () => { (propsOf(row).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
    expect(updateRole).toHaveBeenLastCalledWith('critical_executor', { model: 'gpt-6.2-astra@low' }, workspace);
    await changeControl(select('provider'), 'claude_sub');
    expect(pickerIn(row).textContent).toContain('Claude Fable 5.2');
    expect(select('effort')).toBeUndefined();
    expect(row.textContent).toContain(MESSAGES.en.guided.setup.effortUnsupported);
    await act(async () => { (propsOf(row).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
    expect(updateRole).toHaveBeenLastCalledWith('critical_executor', { provider: 'claude_sub', model: 'claude-fable-5-2' }, workspace);
  });

  test('shows the fast switch only for a model whose tool offers it, and keeps it across effort changes', async () => {
    const config = buildRolesConfig();
    config.roles.critical_executor.model = 'gpt-6.2-sol@max';
    const getModelCatalog = vi.fn<BatonApiClient['getModelCatalog']>().mockResolvedValue({
      ...BUILTIN_MODEL_CATALOG,
      models: [
        { ...BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'gpt-6.2-sol')!,
          provider_efforts: { codex_sub: ['low', 'high', 'max'] }, provider_speeds: { codex_sub: ['fast'] } },
        { ...BUILTIN_MODEL_CATALOG.models.find((entry) => entry.id === 'gpt-6.2-astra')!,
          provider_efforts: { codex_sub: ['low', 'high'] }, provider_speeds: { codex_sub: [] } },
      ],
      cache: { path: '/test/catalog.json', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24 },
    });
    const { updateRole } = await mountModal({ config, getModelCatalog });
    const row = () => collectElements(container, (el) => el.tagName === 'FORM')
      .find((form) => form.textContent.includes(translateRole('critical_executor', 'en')))!;
    const select = (name: string) => collectElements(row(), (el) => el.tagName === 'SELECT' && propsOf(el).name === name)[0];
    const fastSwitch = () => collectElements(row(), (el) => el.attributes.role === 'switch' || propsOf(el).role === 'switch')[0];
    const submit = () => act(async () => { (propsOf(row()).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });

    expect(fastSwitch()).toBeDefined();
    expect(propsOf(fastSwitch())['aria-checked']).toBe(false);
    await act(async () => { (propsOf(fastSwitch()).onClick as () => void)(); });
    expect(propsOf(fastSwitch())['aria-checked']).toBe(true);
    await changeControl(select('effort'), 'high');
    await submit();
    expect(updateRole).toHaveBeenLastCalledWith('critical_executor', { model: 'gpt-6.2-sol@high+fast' }, workspace);
    await chooseModel(row(), 'gpt-6.2-astra');
    expect(fastSwitch()).toBeUndefined();
    await submit();
    expect(updateRole).toHaveBeenLastCalledWith('critical_executor', { model: 'gpt-6.2-astra@high' }, workspace);
  });

  test('offers a bundled model catalog and preserves a typed custom spec and its custom effort', async () => {
    const { updateRole } = await mountModal();
    const row = collectElements(container, (el) => el.tagName === 'FORM')
      .find((form) => form.textContent.includes(translateRole('tactical_planner', 'en')))!;
    const picker = pickerIn(row);
    expect(picker.textContent).toContain('sonnet (Custom)');
    await act(async () => { (propsOf(picker).onClick as () => void)(); });
    const rows = collectElements(container.ownerDocument.body, (el) => el.hasAttribute('data-model-picker-option'));
    expect(rows.map((el) => el.textContent)).toEqual(expect.arrayContaining([
      expect.stringContaining('Claude Opus 5.5'),
      expect.stringContaining('sonnet (Custom)'),
    ]));
    const search = collectElements(container.ownerDocument.body, (el) => el.getAttribute('role') === 'combobox')[0];
    assert(search, 'Expected the model picker search field');
    await act(async () => {
      (propsOf(search).onChange as (event: { target: { value: string } }) => void)({
        target: { value: 'local/custom@provider-specific' },
      });
    });
    const custom = collectElements(container.ownerDocument.body, (el) =>
      el.getAttribute('data-model-picker-row') === 'custom')[0];
    assert(custom, 'Expected a custom model row');
    await act(async () => { (propsOf(custom).onClick as () => void)(); });
    const effort = collectElements(row, (el) => el.tagName === 'SELECT' && propsOf(el).name === 'effort')[0];
    expect(propsOf(effort).value).toBe('provider-specific');
    await act(async () => { (propsOf(row).onSubmit as (event: unknown) => void)({ preventDefault() {} }); });
    expect(updateRole).toHaveBeenCalledWith('tactical_planner', {
      model: 'local/custom@provider-specific',
    }, workspace);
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

    expect(setBudgetProfile).toHaveBeenCalledWith('max_quality', workspace);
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
      model: 'gpt-6.2-sol@medium',
    }, workspace);
    expect(onSaved).toHaveBeenCalled();
    expect(onToast).toHaveBeenCalled();
  });
});
