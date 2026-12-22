import { act, createElement } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type RolesConfigResponse, type UnattendedClient } from '../../api/client';
import type { DiagnosisConfigResponse, DiagnosisModelOption, DiagnosisSettings } from '../../api/diagnosis';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import type { ProviderQuotaEntry } from '../../types/graph';
import { collectElements, findAncestor, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { BUILTIN_MODEL_CATALOG } from '../guided/GuidedSetupStep';
import { SettingsCentre, type SettingsCentreProps } from './SettingsCentre';
import { clearProjectCache, readProjectCache } from './projectCache';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const CONFIG_PATH = '/project/baton.toml';

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mountSettingsCentre({
  locale = 'en',
  initial = { auto_on_failure: true, auto_apply: false },
  availableModels,
  failRead = false,
  workspace,
  defaults,
  setUnattendedConfig,
  quotas = [],
}: {
  locale?: Locale;
  initial?: DiagnosisSettings;
  availableModels?: DiagnosisModelOption[];
  failRead?: boolean;
  workspace?: { path: string; generation: number };
  defaults?: Partial<RolesConfigResponse>;
  setUnattendedConfig?: UnattendedClient['setUnattendedConfig'];
  quotas?: ProviderQuotaEntry[];
} = {}) {
  let stored = { ...initial };
  const writes: unknown[] = [];
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    if (url !== '/api/config/diagnosis') return Response.json({ error: 'not stubbed' }, { status: 404 });
    if (failRead) return Response.json({ error: 'Cannot read' }, { status: 500 });
    if (init?.method === 'PUT') {
      const body = JSON.parse(String(init.body)) as DiagnosisSettings;
      writes.push(body);
      stored = body;
    }
    const response: DiagnosisConfigResponse = {
      ...stored,
      ...(availableModels && { available_models: availableModels }),
      config_path: CONFIG_PATH,
      ...(workspace && { workspace }),
    };
    return Response.json(response);
  });
  const client = new BatonApiClient('', fetchImpl as unknown as typeof fetch);
  client.mode = 'local';
  Object.assign(client, { setUnattendedConfig });
  vi.spyOn(client, 'cachedQuotas').mockReturnValue(quotas);
  vi.spyOn(client, 'getRolesConfig').mockImplementation(async () => ({
    config_path: CONFIG_PATH, budget_profile: 'balanced', model_catalog: [], providers: {}, roles: {}, ...defaults,
  }));
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {} } as never);
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'getPricing').mockResolvedValue({
    models: [], custom_path: '',
    cache: { path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24, auto_sync: false, source_url: '' },
  });

  const onToast = vi.fn();
  const props: SettingsCentreProps = {
    section: 'project', client, mode: 'local', permission: 'default', lineup: null, pricingWrite: { current: null },
    onToast, onDefaultsSaved: vi.fn(), onNavigate: vi.fn(), onClose: vi.fn(), requestPermission: vi.fn(),
  };
  const element = (defaultsVersion = 0) => createElement(I18nProvider, null,
    createElement(SettingsCentre, { ...props, defaultsVersion }));
  const { doc, container, render: renderMounted } = await mount(element(), { locale });
  const render = (defaultsVersion = 0) => renderMounted(element(defaultsVersion));

  const find = (predicate: (el: TestElement) => boolean, label: string) => {
    const [element] = collectElements(container, predicate);
    assert(element, `Missing ${label}`);
    return element;
  };
  const settingSwitch = (key: 'auto_on_failure' | 'auto_apply') =>
    find((el) => el.getAttribute('data-diagnosis-setting') === key, `${key} switch`);
  const modelSelect = () =>
    find((el) => el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox'
      && (el.getAttribute('id') ?? '').endsWith('-model'), 'model picker');
  const toggleModelPicker = async () => {
    const trigger = modelSelect();
    await act(async () => { (propsOf(trigger).onClick as () => void)(); });
  };
  const modelRows = () => collectElements(container, (el) => el.getAttribute('role') === 'option');
  const chooseModel = async (value: string) => {
    await toggleModelPicker();
    const row = modelRows().find((el) => value === ''
      ? el.getAttribute('data-model-picker-row') === 'auto'
      : el.getAttribute('data-model-picker-option') === value);
    assert(row, `Missing model option ${value || 'auto'}`);
    await act(async () => { (propsOf(row).onClick as () => void)(); });
  };
  const confirmDialogs = () => collectElements(container, (el) => el.tagName === 'DIALOG'
    && collectElements(el, (child) => child.getAttribute('data-diagnosis-auto-apply-confirm') === 'true').length > 0
    && !el.getAttribute('data-settings-centre'));
  const button = (scope: TestElement, text: string) => {
    const [element] = collectElements(scope, (el) => el.tagName === 'BUTTON' && el.textContent === text);
    assert(element, `Missing ${text} button`);
    return element;
  };
  const settingsPanel = find((el) => el.getAttribute('data-diagnosis-defaults') === 'true', 'diagnosis settings');
  const puts = () => fetchImpl.mock.calls.filter(([, init]) => init?.method === 'PUT');
  return {
    doc, container, props, onToast, writes, puts, settingSwitch, modelSelect, toggleModelPicker, modelRows, chooseModel,
    confirmDialogs, button, settingsPanel, render, find,
  };
}

async function click(target: TestElement) {
  await act(async () => { target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
}

async function escape(target: TestElement) {
  await act(async () => {
    target.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
  });
}

function primaries(scope: TestElement) {
  return collectElements(scope, (el) => el.getAttribute('data-primary') === 'true');
}

describe('ProjectDefaults unattended settings in SettingsCentre', () => {
  const workspace = { path: '/project', generation: 3 };
  const unattended = { enabled: false, confirm_node_budget: true, use_recommended_limits: false };
  const policies: RolesConfigResponse['policies'] = {
    approval_policy: { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard' },
  };

  test('opens a legacy project and re-enables the switch after saving defaults and refreshing', async () => {
    const wire = { workspace, policies, roles: {}, providers: {}, model_catalog: [], budget_profile: 'balanced' };
    const read = vi.fn<typeof fetch>().mockImplementation(async () => Response.json(wire));
    const client = new BatonApiClient('', read);
    client.mode = 'local';
    const defaults = await client.getRolesConfig();
    expect(defaults.unattended).toEqual(unattended);
    const write = vi.fn<UnattendedClient['setUnattendedConfig']>(async next => next);
    const { find, render } = await mountSettingsCentre({ defaults, setUnattendedConfig: write });
    const master = () => find(el => el.getAttribute('data-unattended-setting') === 'enabled', 'master');
    expect(write).not.toHaveBeenCalled();
    await click(master());
    expect(write).toHaveBeenCalledExactlyOnceWith({ ...unattended, enabled: true }, workspace);
    await click(master());
    expect(write).toHaveBeenLastCalledWith(unattended, workspace);
    Object.assign(defaults, await client.getRolesConfig());
    await render(1);
    expect(master().getAttribute('aria-checked')).toBe('false');
    await click(master());
    expect(write).toHaveBeenLastCalledWith({ ...unattended, enabled: true }, workspace);
    expect(write).toHaveBeenCalledTimes(3);
  });

  test.each(['en', 'zh'] as const)('persists only unattended values and refreshes custom status (%s)', async (locale) => {
    const defaults: Partial<RolesConfigResponse> = { workspace, unattended, policies };
    const write = vi.fn<UnattendedClient['setUnattendedConfig']>(async (next) => {
      defaults.unattended = next;
      return next;
    });
    const { props, container, find, settingSwitch, puts, render, button } = await mountSettingsCentre({
      locale, defaults, setUnattendedConfig: write, initial: { auto_on_failure: true, auto_apply: true },
    });
    const { unattended: copy, approvalPolicy } = MESSAGES[locale];
    const toggle = (key: string) => find((el) => el.getAttribute('data-unattended-setting') === key, key);
    const group = find((el) => el.getAttribute('aria-label') === copy.title, copy.title);
    expect(group.textContent).toContain(copy.description);
    expect(group.textContent).toContain(copy.confirmNodeBudget);
    expect(group.textContent).toContain(copy.useRecommended);
    expect(group.textContent).not.toContain(approvalPolicy.presets.custom);
    expect(toggle('enabled').getAttribute('aria-checked')).toBe('false');
    expect(toggle('confirm_node_budget').hasAttribute('disabled')).toBe(true);
    await click(toggle('enabled'));
    expect(write).toHaveBeenCalledExactlyOnceWith({ ...unattended, enabled: true }, workspace);
    expect(toggle('confirm_node_budget').hasAttribute('disabled')).toBe(false);
    await click(toggle('confirm_node_budget'));
    expect(group.textContent).toContain(approvalPolicy.presets.custom);
    await click(toggle('confirm_node_budget'));
    expect(group.textContent).not.toContain(approvalPolicy.presets.custom);
    await click(toggle('use_recommended_limits'));
    expect(group.textContent).toContain(approvalPolicy.presets.custom);
    await click(toggle('enabled'));
    expect(write).toHaveBeenLastCalledWith({ ...unattended, use_recommended_limits: true }, workspace);
    expect(props.onDefaultsSaved).toHaveBeenCalledTimes(5);
    expect(readProjectCache(props.client).rolesConfig?.unattended).toEqual(defaults.unattended);
    expect(settingSwitch('auto_apply').getAttribute('aria-checked')).toBe('true');
    expect(puts()).toHaveLength(0);

    defaults.unattended = { ...unattended, enabled: true };
    await render(1);
    expect(toggle('enabled').getAttribute('aria-checked')).toBe('true');
    expect(group.textContent).not.toContain(approvalPolicy.presets.custom);
    const gate = (value: string) => find((el) => el.tagName === 'INPUT' && propsOf(el).value === value, value);
    expect(gate('final_merge').checked).toBe(true);
    expect(gate('final_merge').hasAttribute('disabled')).toBe(true);
    const save = vi.spyOn(props.client, 'updateRolesConfig').mockResolvedValue({
      policies: { approval_policy: { gates: ['final_merge'], preset: 'final_gate_only' } },
    });
    const change = propsOf(gate('milestone_amendment')).onChange as (e: { currentTarget: { checked: boolean } }) => void;
    await act(async () => change({ currentTarget: { checked: false } }));
    expect(group.textContent).toContain(approvalPolicy.presets.custom);
    await click(button(container, approvalPolicy.save));
    expect(save).toHaveBeenCalledExactlyOnceWith({ policies: { approval_policy: ['final_merge'] } }, workspace);
    expect(group.textContent).toContain(approvalPolicy.presets.custom);
    expect(write).toHaveBeenCalledTimes(5);
  });

  test('a rejected save keeps the previous setting and a late save cannot overwrite a new generation', async () => {
    const defaults = { workspace, unattended };
    let finish!: () => void;
    const write = vi.fn<UnattendedClient['setUnattendedConfig']>()
      .mockRejectedValueOnce(new Error('workspace changed'))
      .mockImplementation((next) => new Promise((resolve) => { finish = () => resolve(next); }));
    const { props, find, render, onToast } = await mountSettingsCentre({ defaults, setUnattendedConfig: write });
    const master = find((el) => el.getAttribute('data-unattended-setting') === 'enabled', 'master switch');
    await click(master);
    expect(onToast).toHaveBeenCalledWith('workspace changed', 'err');
    expect(master.getAttribute('aria-checked')).toBe('false');
    expect(props.onDefaultsSaved).not.toHaveBeenCalled();
    await click(master);
    clearProjectCache(props.client);
    defaults.workspace = { ...workspace, generation: 4 };
    await render(1);
    await act(async () => finish());
    expect(readProjectCache(props.client).rolesConfig).toMatchObject(defaults);
    expect(master.getAttribute('aria-checked')).toBe('false');
  });

  test.each([
    ['write capability', { workspace, unattended }, undefined],
    ['workspace identity', { unattended }, vi.fn<UnattendedClient['setUnattendedConfig']>()],
    ['server settings', { workspace }, vi.fn<UnattendedClient['setUnattendedConfig']>()],
  ] as const)('without %s the existing settings remain usable', async (_, defaults, setUnattendedConfig) => {
    const { container, settingSwitch } = await mountSettingsCentre({ defaults, setUnattendedConfig });
    expect(collectElements(container, (el) => el.hasAttribute('data-unattended-setting'))).toHaveLength(0);
    if (setUnattendedConfig) expect(setUnattendedConfig).not.toHaveBeenCalled();
    expect(settingSwitch('auto_on_failure').hasAttribute('disabled')).toBe(false);
  });
});

describe('DiagnosisDefaults in the project settings', () => {
  test('两次独立的 Escape 依次关闭自动应用确认框和设置窗口', async () => {
    const { props, settingSwitch, confirmDialogs, button, puts } = await mountSettingsCentre();
    const control = settingSwitch('auto_apply');
    control.focus();
    await click(control);
    const cancel = button(confirmDialogs()[0], 'Cancel');
    cancel.focus();
    await escape(cancel);
    expect(confirmDialogs()).toHaveLength(0);
    expect(props.onClose).not.toHaveBeenCalled();
    await escape(control);
    expect(props.onClose).toHaveBeenCalledTimes(1);
    expect(puts()).toHaveLength(0);
  });

  test('shows both switches with the project scope and the server values', async () => {
    const { settingSwitch, settingsPanel } = await mountSettingsCentre();
    const copy = MESSAGES.en.settings.diagnosis;
    for (const [key, label, checked] of [
      ['auto_on_failure', copy.autoDiagnose, 'true'], ['auto_apply', copy.autoApply, 'false'],
    ] as const) {
      const control = settingSwitch(key);
      expect(control.getAttribute('role')).toBe('switch');
      expect(control.getAttribute('aria-checked')).toBe(checked);
      const row = findAncestor(control, (el) => el.getAttribute('class') === 'settings-item');
      assert(row);
      expect(row.textContent).toContain(label);
    }
    // The project scope is shown once, on the group that holds both switches.
    const group = findAncestor(settingSwitch('auto_on_failure'), (el) => el.getAttribute('class') === 'settings-group');
    assert(group);
    expect(collectElements(group, (el) => el.getAttribute('data-scope') === 'project')).toHaveLength(1);
    expect(primaries(settingsPanel)).toHaveLength(0);
  });

  test('turning on auto apply warns first and writes nothing until Enable anyway', async () => {
    const { doc, props, settingSwitch, confirmDialogs, button, puts, writes, settingsPanel } = await mountSettingsCentre();
    const control = settingSwitch('auto_apply');
    control.focus();
    await click(control);

    const [dialog] = confirmDialogs();
    assert(dialog?.open, 'The warning opens');
    expect(collectElements(dialog, (el) => el.getAttribute('data-confirm-open') === 'true')).toHaveLength(1);
    expect(props.onClose).not.toHaveBeenCalled();
    expect(puts()).toHaveLength(0);
    const copy = MESSAGES.en.settings.diagnosis.confirm;
    for (const text of [copy.title, copy.consequence, copy.oncePerFailure, copy.replanNeedsYou, copy.mergeNeedsYou]) {
      expect(dialog.textContent).toContain(text);
    }
    expect(primaries(dialog).map((el) => el.textContent)).toEqual(['Enable anyway']);
    expect(button(dialog, 'Cancel').hasAttribute('data-primary')).toBe(false);
    // The warning renders inside the settings panel; together they still hold one primary action.
    expect(primaries(settingsPanel)).toHaveLength(1);

    await click(button(dialog, 'Enable anyway'));
    expect(writes).toEqual([{ auto_on_failure: true, auto_apply: true }]);
    expect(confirmDialogs()).toHaveLength(0);
    expect(collectElements(doc.body, (el) => el.hasAttribute('data-confirm-open'))).toHaveLength(0);
    expect(settingSwitch('auto_apply').getAttribute('aria-checked')).toBe('true');
    expect(doc.activeElement === settingSwitch('auto_apply'), 'Focus returns to the switch').toBe(true);
    expect(props.onClose).not.toHaveBeenCalled();
  });

  test.each([
    ['Cancel', (dialog: TestElement, button: (scope: TestElement, text: string) => TestElement) => click(button(dialog, 'Cancel'))],
    ['Escape', (dialog: TestElement) => escape(dialog)],
    ['the backdrop', (dialog: TestElement) => click(dialog)],
  ] as const)('%s keeps auto apply off, writes nothing and restores focus', async (_route, dismiss) => {
    const { doc, props, settingSwitch, confirmDialogs, button, puts } = await mountSettingsCentre();
    const control = settingSwitch('auto_apply');
    control.focus();
    await click(control);
    const [dialog] = confirmDialogs();
    assert(dialog);
    button(dialog, 'Cancel').focus();

    await dismiss(dialog, button);

    expect(confirmDialogs()).toHaveLength(0);
    expect(puts()).toHaveLength(0);
    expect(settingSwitch('auto_apply').getAttribute('aria-checked')).toBe('false');
    expect(doc.activeElement === control, 'Focus returns to the switch').toBe(true);
    expect(props.onClose).not.toHaveBeenCalled();
  });

  test('turning auto apply off and switching auto diagnosis need no confirmation', async () => {
    const { settingSwitch, confirmDialogs, writes } = await mountSettingsCentre({ initial: { auto_on_failure: true, auto_apply: true } });
    await click(settingSwitch('auto_apply'));
    expect(confirmDialogs()).toHaveLength(0);
    await click(settingSwitch('auto_on_failure'));
    expect(confirmDialogs()).toHaveLength(0);
    expect(writes).toEqual([
      { auto_on_failure: true, auto_apply: false },
      { auto_on_failure: false, auto_apply: false },
    ]);
    expect(settingSwitch('auto_on_failure').getAttribute('aria-checked')).toBe('false');
  });

  test('a save echoes the workspace the page read, so it cannot land in a project switched to since', async () => {
    const workspace = { path: '/project', generation: 3 };
    const { settingSwitch, writes } = await mountSettingsCentre({ workspace });
    await click(settingSwitch('auto_on_failure'));
    expect(writes).toEqual([{ auto_on_failure: false, auto_apply: false, expected_workspace: workspace }]);
  });

  test.each(['en', 'zh'] as const)('with automatic diagnosis off, auto apply says it has no effect and stays operable (%s)', async (locale) => {
    const { settingSwitch, settingsPanel, writes } = await mountSettingsCentre({ locale, initial: { auto_on_failure: false, auto_apply: true } });
    const copy = MESSAGES[locale].settings.diagnosis;
    const toggle = settingSwitch('auto_apply');
    const help = collectElements(settingsPanel, (el) => el.getAttribute('id') === toggle.getAttribute('aria-describedby'))[0];
    expect(help?.textContent).toBe(copy.autoApplyNeedsAuto);
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    expect(toggle.hasAttribute('disabled')).toBe(false);
    await click(toggle);
    expect(writes).toEqual([{ auto_on_failure: false, auto_apply: false }]);
    expect(settingSwitch('auto_apply').hasAttribute('disabled')).toBe(false);
  });

  test('the Chinese warning names the same consequences and one primary action', async () => {
    const { settingSwitch, confirmDialogs, button } = await mountSettingsCentre({ locale: 'zh' });
    await click(settingSwitch('auto_apply'));
    const [dialog] = confirmDialogs();
    assert(dialog);
    expect(dialog.textContent).toContain('无人值守时，系统可能按建议自动放宽路径白名单、延长门禁超时并重试');
    expect(primaries(dialog).map((el) => el.textContent)).toEqual(['仍要开启']);
    expect(button(dialog, '取消').hasAttribute('data-primary')).toBe(false);
  });

  test('a failed read leaves the switches out and says so', async () => {
    const { container, puts } = await mountSettingsCentre({ failRead: true });
    expect(container.textContent).toContain(MESSAGES.en.settings.diagnosis.loadFailed);
    expect(collectElements(container, (el) => el.hasAttribute('data-diagnosis-setting'))).toHaveLength(0);
    expect(puts()).toHaveLength(0);
  });

  test('selects automatic or a specific diagnosis model, preserves it across switch toggles, and resets to null', async () => {
    const availableModels: DiagnosisModelOption[] = [
      { provider: 'claude_sub', model: 'opus', effort: 'high', spec: 'claude_sub:opus@high', label: 'Claude Opus' },
      { provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'max', spec: 'codex_sub:gpt-6.2-sol@max', label: 'GPT 6.2 Sol' },
    ];
    const { modelSelect, toggleModelPicker, modelRows, chooseModel, settingSwitch, writes } = await mountSettingsCentre({
      initial: { auto_on_failure: true, auto_apply: false, model: null },
      availableModels,
    });
    const copy = MESSAGES.en.settings.diagnosis;
    expect(modelSelect().textContent).toContain(copy.modelAuto);
    await toggleModelPicker();
    const rows = modelRows();
    expect(rows[0].getAttribute('data-model-picker-row')).toBe('auto');
    expect(rows[0].textContent).toBe(copy.modelAuto);
    expect(rows.slice(1).map((el) => el.getAttribute('data-model-picker-option')))
      .toEqual(['claude_sub:opus@high', 'codex_sub:gpt-6.2-sol@max']);
    await toggleModelPicker();

    await chooseModel('claude_sub:opus@high');
    expect(writes).toEqual([{ auto_on_failure: true, auto_apply: false, model: 'claude_sub:opus@high' }]);
    expect(modelSelect().textContent).toContain('Claude Opus');

    await click(settingSwitch('auto_on_failure'));
    expect(writes[1]).toEqual({ auto_on_failure: false, auto_apply: false, model: 'claude_sub:opus@high' });

    await chooseModel('');
    expect(writes[2]).toEqual({ auto_on_failure: false, auto_apply: false, model: null });
    expect(modelSelect().textContent).toContain(copy.modelAuto);
  });

  test('shows a custom configured model even if not in available_models', async () => {
    const { container, modelSelect, toggleModelPicker, modelRows } = await mountSettingsCentre({
      initial: { auto_on_failure: true, auto_apply: false, model: 'custom_http:my-model' },
      availableModels: [],
    });
    expect(modelSelect().textContent).toContain('custom_http:my-model');
    await toggleModelPicker();
    expect(modelRows().filter((el) => el.getAttribute('data-model-picker-option'))
      .map((el) => el.getAttribute('data-model-picker-option'))).toEqual(['custom_http:my-model']);
    const groups = collectElements(container, (el) =>
      (el.getAttribute('class') ?? '').split(/\s+/).includes('model-picker__group'));
    expect(groups.map((el) => el.textContent)).toEqual(['custom_http']);
  });

  test('shows a recognized provider for a custom configured model in its display group', async () => {
    const { container, modelSelect, toggleModelPicker, modelRows } = await mountSettingsCentre({
      initial: { auto_on_failure: true, auto_apply: false, model: 'claude_sub:claude-custom@high' },
      availableModels: [],
    });
    expect(modelSelect().textContent).toContain('claude_sub:claude-custom@high');
    await toggleModelPicker();
    expect(modelRows().filter((el) => el.getAttribute('data-model-picker-option'))
      .map((el) => el.getAttribute('data-model-picker-option'))).toEqual(['claude_sub:claude-custom@high']);
    const groups = collectElements(container, (el) =>
      (el.getAttribute('class') ?? '').split(/\s+/).includes('model-picker__group'));
    expect(groups.map((el) => el.textContent)).toEqual(['Claude Code']);
  });

  test('groups available models by provider display name with non-dsh providers before dsh providers', async () => {
    const availableModels: DiagnosisModelOption[] = [
      { provider: 'dsh_qianwen', model: 'qwen-max', effort: '', spec: 'dsh_qianwen:qwen-max', label: 'Qwen Max' },
      { provider: 'claude_sub', model: 'opus', effort: 'high', spec: 'claude_sub:opus@high', label: 'Claude Opus' },
      { provider: 'dsh_qianwen', model: 'qwen-plus', effort: '', spec: 'dsh_qianwen:qwen-plus', label: 'Qwen Plus' },
      { provider: 'agy_sub', model: 'gemini-4-neon', effort: 'medium', spec: 'agy_sub:gemini-4-neon@medium', label: 'Gemini 4 Neon' },
    ];
    const { container, toggleModelPicker, modelRows, writes } = await mountSettingsCentre({
      initial: { auto_on_failure: true, auto_apply: false, model: null },
      availableModels,
    });
    await toggleModelPicker();
    const groups = collectElements(container, (el) =>
      (el.getAttribute('class') ?? '').split(/\s+/).includes('model-picker__group'));
    expect(groups.map((el) => el.textContent)).toEqual(['Claude Code', 'Antigravity CLI', 'DeepSeek Harness · qianwen']);
    const rows = modelRows().filter((el) => el.getAttribute('data-model-picker-option'));
    expect(rows.map((el) => el.getAttribute('data-model-picker-option'))).toEqual([
      'claude_sub:opus@high', 'agy_sub:gemini-4-neon@medium', 'dsh_qianwen:qwen-max', 'dsh_qianwen:qwen-plus',
    ]);
    const dshRow = rows.find((el) => el.getAttribute('data-model-picker-option') === 'dsh_qianwen:qwen-max');
    assert(dshRow);
    await act(async () => { (propsOf(dshRow).onClick as () => void)(); });
    expect(writes).toEqual([{ auto_on_failure: true, auto_apply: false, model: 'dsh_qianwen:qwen-max' }]);
  });

  test('cached channel cooldowns sort that provider after the others', async () => {
    const availableModels: DiagnosisModelOption[] = [
      { provider: 'claude_sub', model: 'opus', effort: 'high', spec: 'claude_sub:opus@high', label: 'Claude Opus' },
      { provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'max', spec: 'codex_sub:gpt-6.2-sol@max', label: 'GPT 6.2 Sol' },
    ];
    const { toggleModelPicker, modelRows } = await mountSettingsCentre({
      initial: { auto_on_failure: true, auto_apply: false, model: null },
      availableModels,
      quotas: [{
        provider: 'claude_sub', cooldown_until: Date.now() / 1000 + 600, consecutive_429s: 1,
        reset_at: null, quota_kind: 'window_cooldown', rate_limit_summary: '',
      }],
    });
    await toggleModelPicker();
    const options = modelRows().filter((el) => el.getAttribute('data-model-picker-option'));
    expect(options.map((el) => el.getAttribute('data-model-picker-option')))
      .toEqual(['codex_sub:gpt-6.2-sol@max', 'claude_sub:opus@high']);
    expect(options.at(-1)?.textContent).toContain(MESSAGES.en.modelPicker.cooldown);
    expect(options[0].textContent).not.toContain(MESSAGES.en.modelPicker.cooldown);
  });
});

test('the client sends exactly the two keys and reads the flat response', async () => {
  const fetchImpl = vi.fn(async () => Response.json({ auto_on_failure: false, auto_apply: true, config_path: CONFIG_PATH }));
  const client = new BatonApiClient('', fetchImpl as unknown as typeof fetch);
  client.mode = 'local';
  const extra = { auto_on_failure: false, auto_apply: true, config_path: 'ignored' };
  await expect(client.setDiagnosisConfig(extra)).resolves.toEqual({ auto_on_failure: false, auto_apply: true, config_path: CONFIG_PATH });
  expect(fetchImpl).toHaveBeenCalledWith('/api/config/diagnosis', expect.objectContaining({
    method: 'PUT', body: JSON.stringify({ auto_on_failure: false, auto_apply: true }),
  }));
  await client.getDiagnosisConfig();
  expect((fetchImpl.mock.calls as unknown as [string, RequestInit | undefined][])[1][0]).toBe('/api/config/diagnosis');
});

test('the demo client keeps the defaults: diagnosis on, auto apply off', async () => {
  const client = new BatonApiClient();
  await expect(client.getDiagnosisConfig()).resolves.toMatchObject({ auto_on_failure: true, auto_apply: false });
});

test('the styles stack at 375px and avoid gradients, shadows and the passed colour', () => {
  const css = readFileSync(new URL('./DiagnosisDefaults.css', import.meta.url), 'utf8');
  expect(css).toMatch(/@media \(max-width: 375px\)\s*\{[\s\S]*grid-template-columns: minmax\(0, 1fr\);[\s\S]*flex-direction: column;/);
  expect(css).not.toMatch(/gradient\(|(?:box|text)-shadow\s*:|drop-shadow\(|--status-passed|animation/i);
});
