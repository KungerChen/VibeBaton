import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, expect, test, vi } from 'vitest';
import { BatonApiClient, type LineupProfilesResponse, type RolesConfigResponse, type RolesConfigUpdateResult } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import type { PricingStatusResponse } from '../../types/graph';
import { BUILTIN_MODEL_CATALOG } from '../guided/GuidedSetupStep';
import { SettingsCentre, type SettingsCentreProps } from './SettingsCentre';
import { clearProjectCache, readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';

const initial: RolesConfigResponse = {
  config_path: '/test/baton.toml', budget_profile: 'balanced', model_catalog: [],
  providers: { codex_sub: { command: ['codex'], max_concurrency: 1 } },
  roles: { critical_executor: { provider: 'codex_sub', model: 'gpt-6.2-sol', fallback: [] } },
  limits: { max_invocations: 10, max_model_minutes: 0, max_reported_cost_usd: 0 },
  policies: { approval_policy: { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard' } },
};

const profile = (id: string, name: string): LineupProfilesResponse => ({
  profiles: [{ id, name, roles: { critical_executor: 'codex_sub' }, model_overrides: {},
    updated_at: 1 }], last_used: null,
});

const pricing: PricingStatusResponse = {
  models: [{ model: 'round2-pricing-model', source: 'builtin', input_per_1m: 1, cached_input_per_1m: 0.1, output_per_1m: 2 }],
  cache: { path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24, auto_sync: false, source_url: '' },
  custom_path: '',
};

let root: Root | undefined;
afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function setup() {
  const { container, root: mounted } = stubTestDom(createRoot, { locale: 'en', stubGlobal: vi.stubGlobal });
  root = mounted as unknown as Root;
  const client = new BatonApiClient();
  const config = vi.spyOn(client, 'getRolesConfig').mockResolvedValue(initial);
  const catalogs = vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {} } as never);
  const lineups = vi.spyOn(client, 'getLineupProfiles').mockResolvedValue(profile('profile-1', 'First lineup'));
  vi.spyOn(client, 'queryModelUpgrades').mockResolvedValue({ upgrades: [], refreshing: false });
  const prices = vi.spyOn(client, 'getPricing').mockResolvedValue(pricing);
  // Keep independent Preferences and Project reads off the approval policy fetch spy.
  vi.spyOn(client, 'getRegressionSettings').mockResolvedValue({ platform: 'windows', enabled: true, can_disable: true });
  vi.spyOn(client, 'getPtyQuotaSettings').mockResolvedValue({ enabled: false, auto_probe: false, interval_minutes: 30 });
  vi.spyOn(client, 'getDiagnosisConfig').mockResolvedValue({
    auto_on_failure: true, auto_apply: false, config_path: '.baton/baton.toml',
  });
  vi.spyOn(client, 'getWorktreePresets').mockResolvedValue({
    workspace: { path: '/test', generation: 1 },
    config_path: '.baton/baton.toml',
    explicit: false,
    shared_dirs: [],
    copy_files: [],
    effective_shared_dirs: [],
    candidates: { shared_dirs: [], copy_files: [] },
    missing_shared_dirs: [],
    missing_copy_files: [],
    editable_venv_warnings: [],
  });
  const settings: SettingsCentreProps = {
    section: 'workflow', client, mode: 'local', permission: 'default', lineup: null,
    pricingWrite: { current: null }, onToast: vi.fn(), onNavigate: vi.fn(), onClose: vi.fn(), requestPermission: vi.fn(),
  };
  const render = (section?: SettingsCentreProps['section']) => act(async () => root!.render(
    section ? createElement(I18nProvider, { children: createElement(SettingsCentre, { ...settings, section }) }) : null,
  ));
  function find(predicate: (element: TestElement) => boolean) {
    const match = collectElements(container, predicate)[0];
    assert(match, 'Expected a visible settings control');
    return match;
  }
  const refreshPending = () => {
    config.mockImplementation(() => new Promise(() => {}));
    catalogs.mockImplementation(() => new Promise(() => {}));
    lineups.mockImplementation(() => new Promise(() => {}));
    prices.mockImplementation(() => new Promise(() => {}));
  };
  // Saved lineups and model pricing live on the roles page; pricing opens as a dialog there, loaded on first use.
  const openPricing = async () => {
    await act(async () => (propsOf(find((element) => 'data-open-pricing' in element.attributes)).onClick as () => void)());
    await act(async () => { await vi.dynamicImportSettled(); });
  };
  return { client, config, catalogs, lineups, prices, container, find, render, refreshPending, openPricing };
}

test('opening Preferences warms all four resources and Project paints from cache while refresh is pending', async () => {
  const fixture = setup();
  await fixture.render('preferences');
  for (const request of [fixture.config, fixture.catalogs, fixture.lineups, fixture.prices]) {
    expect(request).toHaveBeenCalledOnce();
  }
  fixture.refreshPending();
  await fixture.render('workflow');
  const budgetOption = (profileKey: 'eco' | 'balanced' | 'max_quality') => fixture.find((element) =>
    element.attributes.role === 'radio'
    && element.textContent.includes(MESSAGES.en.budgetProfile.options[profileKey].label));
  budgetOption('balanced');
  const policyStatus = fixture.find((element) => element.attributes.role === 'status' && Boolean(element.closest('[data-approval-policy]')));
  expect(policyStatus.textContent).toContain(MESSAGES.en.approvalPolicy.presets.smart_guard);
  await fixture.render('workflow');
  expect(fixture.container.textContent).toContain('First lineup');
  await fixture.openPricing();
  expect(fixture.container.textContent).toContain('round2-pricing-model');

  await fixture.render();
  await fixture.render('workflow');
  fixture.find((element) => element.attributes['data-limit-field'] === 'max_invocations');
  await fixture.render('workflow');
  expect(fixture.container.textContent).toContain('First lineup');
  await fixture.openPricing();
  expect(fixture.container.textContent).toContain('round2-pricing-model');
});

test('saved budget, limits, role, lineup and pricing are rendered on reopen before the server can answer', async () => {
  const { client, config, find, container, render, refreshPending, openPricing } = setup();
  vi.spyOn(client, 'setBudgetProfile').mockResolvedValue({ budget_profile: 'eco', model_catalog: [] });
  vi.spyOn(client, 'updateRunLimits').mockResolvedValue({ config_path: initial.config_path, limits: { ...initial.limits!, max_invocations: 27 } });
  vi.spyOn(client, 'updateRole').mockResolvedValue({ provider: 'codex_sub', model: 'saved-role-model', fallback: [] });
  vi.spyOn(client, 'deleteLineupProfile').mockResolvedValue(profile('profile-2', 'Saved lineup'));
  vi.spyOn(client, 'saveCustomPricing').mockResolvedValue({
    ...pricing, models: [{ ...pricing.models[0], model: 'saved-price-model', source: 'custom' }],
  });
  await render('workflow');
  await render();
  refreshPending();
  let deliverOldConfig!: (value: RolesConfigResponse) => void;
  config.mockImplementationOnce(() => new Promise((resolve) => { deliverOldConfig = resolve; }));
  await render('workflow');

  const trigger = (element: TestElement, handler: string, event: unknown = {}) => act(async () => {
    (propsOf(element)[handler] as (event?: unknown) => void)(event);
  });
  const button = (label: string) => find((element) => element.tagName === 'BUTTON' && element.textContent === label);
  const submission = { preventDefault() {} };
  const budgetOption = (profileKey: 'eco' | 'balanced' | 'max_quality') => find((element) =>
    element.attributes.role === 'radio'
    && element.textContent.includes(MESSAGES.en.budgetProfile.options[profileKey].label));
  await trigger(budgetOption('eco'), 'onClick');
  await trigger(find((element) => element.attributes['data-limit-field'] === 'max_invocations'), 'onChange', {
    currentTarget: { value: '27' },
  });
  await trigger(find((element) => 'data-run-limits' in element.attributes), 'onSubmit', submission);
  await act(async () => deliverOldConfig(initial));
  expect(budgetOption('eco').attributes['aria-checked']).toBe('true');
  config.mockImplementationOnce(() => new Promise((resolve) => { deliverOldConfig = resolve; }));
  await render('workflow');
  const provider = find((element) => element.tagName === 'SELECT' && element.attributes.name === 'provider');
  let roleForm = provider.parentNode;
  while (roleForm && (roleForm as TestElement).tagName !== 'FORM') roleForm = roleForm.parentNode;
  assert(roleForm);
  const modelTrigger = collectElements(roleForm as TestElement, (element) =>
    element.tagName === 'BUTTON' && element.getAttribute('aria-haspopup') === 'listbox')[0];
  assert(modelTrigger);
  await trigger(modelTrigger, 'onClick');
  const search = collectElements(container.ownerDocument.body, (element) =>
    element.getAttribute('role') === 'combobox')[0];
  assert(search);
  await trigger(search, 'onChange', { target: { value: 'saved-role-model' } });
  const customModel = collectElements(container.ownerDocument.body, (element) =>
    element.getAttribute('data-model-picker-row') === 'custom')[0];
  assert(customModel);
  await trigger(customModel, 'onClick');
  await trigger(roleForm as TestElement, 'onSubmit', submission);
  await act(async () => deliverOldConfig(initial));
  await trigger(find((element) => element.attributes['aria-label'] === MESSAGES.en.guided.setup.deleteProfileAria('First lineup')), 'onClick');
  await openPricing();
  await trigger(button(MESSAGES.en.pricing.edit), 'onClick');
  await trigger(button(MESSAGES.en.pricing.save), 'onClick');

  refreshPending();
  await render();
  await render('workflow');
  expect(budgetOption('eco').attributes['aria-checked']).toBe('true');
  expect(propsOf(find((element) => element.attributes['data-limit-field'] === 'max_invocations')).value).toBe('27');
  await render('workflow');
  expect(container.textContent).toContain('saved-role-model');
  expect(container.textContent).toContain('Saved lineup');
  await openPricing();
  expect(container.textContent).toContain('saved-price-model');
});

test('saving the approval policy posts the gates and retains the saved policy after a stale refresh and reopen', async () => {
  const { client, config, find, render, refreshPending } = setup();
  const copy = MESSAGES.en.approvalPolicy;
  const saved: RolesConfigUpdateResult = {
    policies: { approval_policy: { gates: ['milestone_amendment', 'milestone_signoff', 'final_merge'], preset: 'custom' } },
  };
  client.mode = 'local';
  const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(async () => Response.json(saved));
  vi.stubGlobal('fetch', fetch);

  await render('preferences');
  refreshPending();
  let deliverOldConfig!: (value: RolesConfigResponse) => void;
  config.mockImplementationOnce(() => new Promise((resolve) => { deliverOldConfig = resolve; }));
  await render('workflow');

  const signOff = () => find((element) => element.tagName === 'INPUT' && propsOf(element).value === 'milestone_signoff');
  expect(propsOf(signOff()).checked).toBe(false);
  await act(async () => {
    (propsOf(signOff()).onChange as (event: { currentTarget: { checked: boolean } }) => void)({ currentTarget: { checked: true } });
  });
  expect(fetch.mock.calls.filter(([url]) => url === '/api/config/roles')).toEqual([['/api/config/roles', expect.objectContaining({
    method: 'POST',
    body: JSON.stringify({ policies: { approval_policy: ['milestone_amendment', 'milestone_signoff', 'final_merge'] } }),
  })]]);

  await act(async () => deliverOldConfig(initial));
  expect(readProjectCache(client).rolesConfig).toEqual({ ...initial, policies: saved.policies });
  await render();
  await render('workflow');
  expect(propsOf(signOff()).checked).toBe(true);
  const policyStatus = find((element) => element.attributes.role === 'status' && Boolean(element.closest('[data-approval-policy]')));
  expect(policyStatus.textContent).toContain(copy.presets.custom);
});

test('a workspace change discards late responses from the previous project for the same client', async () => {
  const client = {};
  const previous = readProjectCache(client);
  let deliverOldConfig!: (value: RolesConfigResponse) => void;
  const refresh = refreshProjectCache(client, 'rolesConfig', () => new Promise((resolve) => { deliverOldConfig = resolve; }));
  await Promise.resolve();

  clearProjectCache(client);
  const current = readProjectCache(client);
  const next = { ...initial, config_path: '/new/baton.toml' };
  expect(writeProjectCache(client, current, 'rolesConfig', next)).toBe(true);
  expect(writeProjectCache(client, previous, 'rolesConfig', initial)).toBe(false);
  deliverOldConfig(initial);
  await refresh;
  expect(readProjectCache(client).rolesConfig).toEqual(next);
});

test('revalidating a cached form in another workspace drops the old project edits', async () => {
  const { config, find, render } = setup();
  const alpha = { ...initial, workspace: { path: '/alpha', generation: 1 } };
  const beta = { ...initial, workspace: { path: '/beta', generation: 2 } };
  config.mockResolvedValue(alpha);
  await render('preferences');

  let finishRead!: (value: RolesConfigResponse) => void;
  config.mockReturnValueOnce(new Promise((resolve) => { finishRead = resolve; }));
  await render('workflow');
  const limit = () => find((element) => element.attributes['data-limit-field'] === 'max_invocations');
  const gate = () => find((element) => element.tagName === 'INPUT' && propsOf(element).value === 'milestone_signoff');
  const effort = () => find((element) => element.tagName === 'SELECT' && propsOf(element).name === 'effort');
  const trigger = (element: TestElement, currentTarget: object) => act(async () => {
    (propsOf(element).onChange as (event: unknown) => void)({ currentTarget });
  });

  await trigger(limit(), { value: '31' });
  // Arrowing through the policy leaves the choice waiting; a mouse or space press would have saved it already.
  const policy = find((element) => element.hasAttribute('data-approval-policy'));
  (propsOf(policy).onKeyDownCapture as (event: object) => void)({ key: 'ArrowDown' });
  await trigger(gate(), { checked: true });
  expect(propsOf(limit()).value).toBe('31');
  expect(propsOf(gate()).checked).toBe(true);

  await act(async () => finishRead(beta));
  expect(propsOf(limit()).value).toBe('10');
  expect(propsOf(gate()).checked).toBe(false);

  await render('preferences');
  config.mockReturnValueOnce(new Promise((resolve) => { finishRead = resolve; }));
  await render('workflow');
  await trigger(effort(), { value: 'high' });
  expect(propsOf(effort()).value).toBe('high');
  await act(async () => finishRead(alpha));
  expect(propsOf(effort()).value).toBe('');
});

test('the first pricing paint bounds price rows while scrolling and search reach the entire catalog', async () => {
  const { container, find, prices, render, openPricing } = setup();
  const models = Array.from({ length: 200 }, (_, index) => ({
    ...pricing.models[0], model: 'fixture-model-' + String(index).padStart(3, '0'),
  }));
  prices.mockResolvedValue({ ...pricing, models });
  await render('workflow');
  await openPricing();

  const rows = () => collectElements(container, (element) => element.tagName === 'TH' && element.attributes.scope === 'row');
  expect(rows().length).toBeGreaterThan(0);
  expect(rows().length).toBeLessThanOrEqual(50);
  const table = find((element) => element.tagName === 'TABLE' && element.className === 'pricing-modal__table');
  expect(table.getAttribute('aria-rowcount')).toBe('201');
  const view = Object.assign(table.parentNode as TestElement, { scrollTop: 200 * 41 });
  await act(async () => (propsOf(view).onScroll as (event: object) => void)({ currentTarget: view }));
  expect(rows().at(-1)!.textContent).toBe('fixture-model-199');

  const search = find((element) => propsOf(element).type === 'search' && !element.hasAttribute('data-settings-search'));
  await act(async () => {
    (propsOf(search).onChange as (event: { currentTarget: { value: string } }) => void)({
      currentTarget: { value: 'fixture-model-199' },
    });
  });
  expect(rows().map((element) => element.textContent)).toEqual(['fixture-model-199']);
});
