import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type {
  BatonApiClient, ModelCatalogEntry, ModelCatalogResponse, ModelUpgrade, RolesConfigResponse, UpgradeReply,
} from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { BUILTIN_MODEL_CATALOG } from '../guided/GuidedSetupStep';
import { ProjectDefaults, type ProjectDefaultsProps } from './ProjectDefaults';

type Client = ProjectDefaultsProps['client'];
type QueryUpgrades = NonNullable<Client['queryModelUpgrades']>;

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function baseConfig(): RolesConfigResponse {
  return {
    config_path: '/repo/.baton/baton.toml',
    workspace: { path: '/repo', generation: 3 },
    budget_profile: 'balanced',
    providers: {
      codex_sub: { max_concurrency: 2, command: ['codex'] },
      claude_sub: { max_concurrency: 2, command: ['claude'] },
    },
    roles: {
      critical_executor: { provider: 'codex_sub', model: 'gpt-6.2-sol@max', fallback: [] },
      bulk_worker: { provider: 'codex_sub', model: 'gpt-6.2-astra@high', fallback: [] },
      tactical_planner: { provider: 'claude_sub', model: 'opus-4.6@high', fallback: [] },
    },
    model_catalog: [],
    policies: { approval_policy: { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard' } },
  };
}

function catalogEntry(id: string, label: string, provider: string): ModelCatalogEntry {
  const efforts = ['low', 'medium', 'high', 'xhigh', 'max'];
  return {
    id, label, family: provider === 'claude_sub' ? 'claude' : 'openai', providers: [provider],
    status: 'latest', cost_tier: 'standard', rank: 1, efforts, default_effort: 'medium',
    provider_efforts: { [provider]: efforts },
  };
}

function baseCatalog(): ModelCatalogResponse {
  return {
    ...BUILTIN_MODEL_CATALOG,
    models: [
      catalogEntry('gpt-6.2-sol', 'GPT-6.2 Sol', 'codex_sub'),
      catalogEntry('gpt-6.3-sol', 'GPT-6.3 Sol', 'codex_sub'),
      catalogEntry('gpt-6.2-astra', 'GPT-6.2 Astra', 'codex_sub'),
      catalogEntry('gpt-6.3-astra', 'GPT-6.3 Astra', 'codex_sub'),
      catalogEntry('opus-4.6', 'Opus 4.6', 'claude_sub'),
      catalogEntry('opus-4.7', 'Opus 4.7', 'claude_sub'),
    ],
    cache: {
      path: '/test/catalog.json', fetched_at: 1, age_sec: 0, stale: false, refreshing: false,
      refresh_interval_hours: 24,
    },
  };
}

function upgradeFixtures(): ModelUpgrade[] {
  const price = { input_per_1m: 1, output_per_1m: 2, cached_input_per_1m: 0.5 };
  return [
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol',
      provider: 'codex_sub', from_model: 'gpt-6.2-sol', to_model: 'gpt-6.3-sol',
      from_label: 'GPT-6.2 Sol', to_label: 'GPT-6.3 Sol', availability: 'provider_list',
      price_from: price, price_to: price,
      slots: [
        { kind: 'fallback', id: 'bulk_worker:0', from_spec: 'gpt-6.2-sol@high', to_spec: 'gpt-6.3-sol@medium' },
        { kind: 'role', id: 'critical_executor', from_spec: 'codex_sub:gpt-6.2-sol@max', to_spec: 'codex_sub:gpt-6.3-sol@medium' },
      ],
    },
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-astra->gpt-6.3-astra',
      provider: 'codex_sub', from_model: 'gpt-6.2-astra', to_model: 'gpt-6.3-astra',
      from_label: 'GPT-6.2 Astra', to_label: 'GPT-6.3 Astra', availability: 'provider_list',
      price_from: price, price_to: price,
      slots: [
        { kind: 'fallback', id: 'critical_executor:0', from_spec: 'codex_sub:gpt-6.2-astra@xhigh', to_spec: 'codex_sub:gpt-6.3-astra@high' },
        { kind: 'role', id: 'bulk_worker', from_spec: 'codex_sub:gpt-6.2-astra@max', to_spec: 'codex_sub:gpt-6.3-astra@medium' },
        { kind: 'role', id: 'critical_executor', from_spec: 'codex_sub:gpt-6.2-astra@max', to_spec: 'codex_sub:gpt-6.3-astra@medium' },
      ],
    },
    {
      fingerprint: 'model-upgrade:claude_sub:opus-4.6->opus-4.7',
      provider: 'claude_sub', from_model: 'opus-4.6', to_model: 'opus-4.7',
      from_label: 'Opus 4.6', to_label: 'Opus 4.7', availability: 'feed',
      price_from: null, price_to: null,
      slots: [
        { kind: 'fallback', id: 'tactical_planner:0', from_spec: 'opus-4.6@high', to_spec: 'opus-4.7@medium' },
      ],
    },
  ];
}

let root: Root | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

interface MountOptions {
  locale?: Locale;
  config?: RolesConfigResponse;
  catalog?: ModelCatalogResponse;
  queryModelUpgrades?: QueryUpgrades | null;
}

async function mount(options: MountOptions = {}) {
  const locale = options.locale ?? 'en';
  const config = options.config ?? baseConfig();
  const catalog = options.catalog ?? baseCatalog();
  const document = new TestDocument();
  const stored = new Map<string, string>([['vibebaton.locale', locale]]);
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
  const setBudgetProfile = vi.fn(async (profile: string) => ({ budget_profile: profile, model_catalog: [] }));
  const updateRunLimits = vi.fn(async (limits: Record<string, number>) => ({
    limits: { max_invocations: 0, max_model_minutes: 0, max_reported_cost_usd: 0, ...limits },
    config_path: config.config_path,
  }));
  const query = options.queryModelUpgrades === null
    ? undefined
    : options.queryModelUpgrades
      ?? vi.fn<QueryUpgrades>(async () => ({ upgrades: upgradeFixtures(), refreshing: false }));
  const untouched = {
    applyRoleModelUpgrades: vi.fn<BatonApiClient['applyRoleModelUpgrades']>(),
    updateSceneMode: vi.fn<BatonApiClient['updateSceneMode']>(),
    saveLineupProfile: vi.fn<BatonApiClient['saveLineupProfile']>(),
    deleteLineupProfile: vi.fn<BatonApiClient['deleteLineupProfile']>(),
    saveLastUsedLineup: vi.fn<BatonApiClient['saveLastUsedLineup']>(),
    saveGuidedSession: vi.fn<BatonApiClient['saveGuidedSession']>(),
    getLineupProfiles: vi.fn<BatonApiClient['getLineupProfiles']>(),
    getGuidedSession: vi.fn<BatonApiClient['getGuidedSession']>(),
  };
  const client = {
    getRolesConfig, updateRole, updateRolesConfig, setBudgetProfile, updateRunLimits, getModelCatalog,
    ...(query ? { queryModelUpgrades: query } : {}),
    ...untouched,
  } as unknown as Client;
  const container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  const onToast = vi.fn();
  const onSaved = vi.fn();
  await act(async () => {
    root!.render(createElement(I18nProvider, {
      children: createElement(ProjectDefaults, {
        locale, client, onToast, onSaved,
      }),
    }));
  });
  await act(async () => { await Promise.resolve(); });

  const row = (role: string) => {
    const form = collectElements(container, (el) => el.tagName === 'FORM')
      .find((form) => collectElements(form, (el) => el.attributes['data-role-summary'] === role).length > 0);
    assert(form, `Missing role row for ${role}`);
    return form;
  };
  const control = (role: string, name: string) => {
    const found = collectElements(row(role), (el) =>
      (el.tagName === 'SELECT' || el.tagName === 'INPUT') && propsOf(el).name === name)[0];
    assert(found, `Missing ${name} control in ${role}`);
    return found;
  };
  const modelTrigger = (role: string) => {
    const found = collectElements(row(role), (el) =>
      el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox')[0];
    assert(found, `Missing model picker in ${role}`);
    return found;
  };
  const modelText = (role: string) => modelTrigger(role).textContent ?? '';
  const modelRows = () => collectElements(container.ownerDocument.body, (el) =>
    el.hasAttribute('data-model-picker-option'));
  const openModelPicker = async (role: string) => {
    await click(modelTrigger(role));
  };
  const pickModel = async (role: string, modelId: string) => {
    await openModelPicker(role);
    const option = modelRows().find((el) => el.getAttribute('data-model-picker-option') === modelId);
    assert(option, `Missing model option ${modelId}`);
    await click(option);
  };
  const upgradeButton = (role: string) => {
    const found = collectElements(row(role), (el) =>
      el.tagName === 'BUTTON' && el.attributes['data-role-upgrade'] === role)[0];
    assert(found, `Missing upgrade hint in ${role}`);
    return found;
  };
  const change = async (element: TestElement, value: string) => {
    await act(async () => {
      (propsOf(element).onChange as (event: { currentTarget: { value: string } }) => void)({ currentTarget: { value } });
    });
  };
  const click = async (element: TestElement) => {
    await act(async () => {
      (propsOf(element).onClick as () => void)();
    });
  };
  const submit = async (role: string) => {
    await act(async () => {
      (propsOf(row(role)).onSubmit as (event: { preventDefault(): void }) => void)({ preventDefault() {} });
    });
  };
  return {
    container, client, config, query, untouched, onToast, onSaved,
    row, control, modelTrigger, modelText, modelRows, openModelPicker, pickModel, upgradeButton, change, click, submit,
  };
}

describe('ProjectDefaults model upgrade hints', () => {
  test.each(['en', 'zh'] as const)(
    'queries saved role primaries and shows only each row own successor (%s)',
    async (locale) => {
      const mounted = await mount({ locale });
      expect(mounted.query).toHaveBeenCalledTimes(1);
      expect(mounted.query).toHaveBeenCalledWith({
        lineup: {
          roles: {
            critical_executor: 'codex_sub',
            bulk_worker: 'codex_sub',
            tactical_planner: 'claude_sub',
          },
          model_overrides: {
            critical_executor: 'codex_sub:gpt-6.2-sol@max',
            bulk_worker: 'codex_sub:gpt-6.2-astra@high',
            tactical_planner: 'claude_sub:opus-4.6@high',
          },
        },
      });
      const copy = MESSAGES[locale].guided.m3.lineup.firstUse.newModel;
      const separator = locale === 'zh' ? '：' : ': ';
      expect(mounted.upgradeButton('critical_executor').textContent)
        .toBe(`${copy}${separator}GPT-6.3 Sol`);
      expect(mounted.upgradeButton('bulk_worker').textContent)
        .toBe(`${copy}${separator}GPT-6.3 Astra`);
      expect(collectElements(mounted.row('critical_executor'), (el) => 'data-role-upgrade' in el.attributes))
        .toHaveLength(1);
      expect(collectElements(mounted.row('bulk_worker'), (el) => 'data-role-upgrade' in el.attributes))
        .toHaveLength(1);
      expect(collectElements(mounted.row('tactical_planner'), (el) => 'data-role-upgrade' in el.attributes))
        .toHaveLength(0);
      expect(mounted.row('tactical_planner').textContent).not.toContain(copy);
      expect(collectElements(mounted.container, (el) => el.tagName === 'BUTTON'
        && el.attributes['data-role-upgrade'] !== undefined && el.attributes['data-primary'] === 'true')).toHaveLength(0);
    },
  );

  test('clicking a hint updates only that row draft and dropdowns, then the existing save writes it', async () => {
    const mounted = await mount();
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.2 Sol');
    expect(propsOf(mounted.control('critical_executor', 'effort')).value).toBe('max');
    expect(mounted.modelText('bulk_worker')).toContain('GPT-6.2 Astra');

    await mounted.click(mounted.upgradeButton('critical_executor'));
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.3 Sol');
    expect(propsOf(mounted.control('critical_executor', 'effort')).value).toBe('medium');
    await mounted.openModelPicker('critical_executor');
    expect(mounted.modelRows().map((el) => el.getAttribute('data-model-picker-option'))).toContain('gpt-6.3-sol');
    await mounted.click(mounted.modelTrigger('critical_executor'));
    expect(mounted.modelText('bulk_worker')).toContain('GPT-6.2 Astra');
    expect(collectElements(mounted.row('critical_executor'), (el) => el.attributes['data-role-upgrade'] === 'critical_executor'))
      .toHaveLength(0);
    const save = collectElements(mounted.row('critical_executor'), (el) =>
      el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.projectDefaults.save)[0];
    assert(save, 'Expected the row save button after the hint edit');

    expect(mounted.client.updateRole).not.toHaveBeenCalled();
    expect(mounted.client.updateRolesConfig).not.toHaveBeenCalled();
    expect(mounted.client.setBudgetProfile).not.toHaveBeenCalled();
    expect(mounted.client.updateRunLimits).not.toHaveBeenCalled();
    for (const spy of Object.values(mounted.untouched)) expect(spy).not.toHaveBeenCalled();

    await mounted.submit('critical_executor');
    expect(mounted.client.updateRole).toHaveBeenCalledWith(
      'critical_executor',
      { model: 'gpt-6.3-sol@medium' },
      mounted.config.workspace,
    );
    expect(mounted.onSaved).toHaveBeenCalledOnce();
    expect(mounted.onToast).toHaveBeenCalledWith(
      MESSAGES.en.toasts.savedRole('critical_executor', 'gpt-6.3-sol@medium'),
      'ok',
    );
    expect(mounted.client.updateRolesConfig).not.toHaveBeenCalled();
    for (const spy of Object.values(mounted.untouched)) expect(spy).not.toHaveBeenCalled();
  });

  const unusableReplies: readonly (readonly [string, QueryUpgrades])[] = [
    ['empty reply', async () => ({ upgrades: [], refreshing: false })],
    ['failed query', async () => { throw new Error('catalog offline'); }],
  ];
  test.each(unusableReplies)('keeps normal editing when the query has no usable result (%s)', async (_label, reply) => {
    const mounted = await mount({ queryModelUpgrades: vi.fn<QueryUpgrades>(reply) });
    expect(collectElements(mounted.container, (el) => 'data-role-upgrade' in el.attributes)).toHaveLength(0);
    await mounted.pickModel('critical_executor', 'gpt-6.2-astra');
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.2 Astra');
    const save = collectElements(mounted.row('critical_executor'), (el) =>
      el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.projectDefaults.save)[0];
    assert(save, 'Expected normal editing to still show the row save button');
    await mounted.submit('critical_executor');
    expect(mounted.client.updateRole).toHaveBeenCalledWith(
      'critical_executor',
      { model: 'gpt-6.2-astra@max' },
      mounted.config.workspace,
    );
  });

  test('a stale response does not overwrite a selection changed while the query was in flight', async () => {
    const reply = deferred<UpgradeReply>();
    const mounted = await mount({
      queryModelUpgrades: vi.fn<QueryUpgrades>(() => reply.promise),
    });
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.2 Sol');
    await mounted.pickModel('critical_executor', 'gpt-6.2-astra');
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.2 Astra');

    await act(async () => {
      reply.resolve({ upgrades: upgradeFixtures(), refreshing: false });
      await reply.promise;
    });
    expect(collectElements(mounted.row('critical_executor'), (el) =>
      el.tagName === 'BUTTON' && 'data-role-upgrade' in el.attributes)).toHaveLength(0);
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.2 Astra');
    await mounted.submit('critical_executor');
    expect(mounted.client.updateRole).toHaveBeenCalledWith(
      'critical_executor',
      { model: 'gpt-6.2-astra@max' },
      mounted.config.workspace,
    );
  });

  test('an older query response cannot replace the current roster selection', async () => {
    const first = deferred<UpgradeReply>();
    const second = deferred<UpgradeReply>();
    const query = vi.fn<QueryUpgrades>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const mounted = await mount({ queryModelUpgrades: query });
    expect(query).toHaveBeenCalledTimes(1);
    await mounted.pickModel('critical_executor', 'gpt-6.2-astra');
    await mounted.submit('critical_executor');
    expect(query).toHaveBeenCalledTimes(2);
    expect(query.mock.calls[1][0].lineup.model_overrides.critical_executor).toBe('codex_sub:gpt-6.2-astra@max');
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.2 Astra');

    await act(async () => {
      second.resolve({ upgrades: upgradeFixtures(), refreshing: false });
      await second.promise;
    });
    expect(mounted.upgradeButton('critical_executor').textContent).toContain('GPT-6.3 Astra');
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.2 Astra');

    await act(async () => {
      first.resolve({
        upgrades: [upgradeFixtures()[0]],
        refreshing: false,
      });
      await first.promise;
    });
    expect(mounted.upgradeButton('critical_executor').textContent).toContain('GPT-6.3 Astra');
    expect(mounted.upgradeButton('critical_executor').textContent).not.toContain('GPT-6.3 Sol');
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.2 Astra');

    await mounted.click(mounted.upgradeButton('critical_executor'));
    expect(mounted.modelText('critical_executor')).toContain('GPT-6.3 Astra');
    expect(propsOf(mounted.control('critical_executor', 'effort')).value).toBe('medium');
    expect(mounted.client.updateRole).toHaveBeenCalledTimes(1);
  });

  test('omitting the optional query method leaves editing and saving intact', async () => {
    const mounted = await mount({ queryModelUpgrades: null });
    expect(collectElements(mounted.container, (el) => 'data-role-upgrade' in el.attributes)).toHaveLength(0);
    await mounted.pickModel('critical_executor', 'gpt-6.2-astra');
    await mounted.submit('critical_executor');
    expect(mounted.client.updateRole).toHaveBeenCalledWith(
      'critical_executor',
      { model: 'gpt-6.2-astra@max' },
      mounted.config.workspace,
    );
  });

  test('shows channel-resolved context windows in the model picker', async () => {
    const catalog = baseCatalog();
    catalog.models = catalog.models.map((entry) => entry.id === 'gpt-6.2-sol'
      ? { ...entry, context_window: 128_000, provider_context_windows: { codex_sub: 400_000 } }
      : entry.id === 'gpt-6.2-astra' ? { ...entry, context_window: 200_000 } : entry);
    const mounted = await mount({ catalog });
    await mounted.openModelPicker('critical_executor');
    const rows = mounted.modelRows();
    const solWindow = rows.find((el) => el.getAttribute('data-model-picker-option') === 'gpt-6.2-sol')
      ?.querySelectorAll('[data-model-picker-window]')[0]?.textContent;
    const astraWindow = rows.find((el) => el.getAttribute('data-model-picker-option') === 'gpt-6.2-astra')
      ?.querySelectorAll('[data-model-picker-window]')[0]?.textContent;
    expect(solWindow).toBe('400K');
    expect(astraWindow).toBe('200K');
  });
});
