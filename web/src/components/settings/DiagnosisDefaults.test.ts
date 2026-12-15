import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../../api/client';
import type { DiagnosisConfigResponse, DiagnosisModelOption, DiagnosisSettings } from '../../api/diagnosis';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, findAncestor, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { BUILTIN_MODEL_CATALOG } from '../guided/GuidedSetupStep';
import { SettingsCentre, type SettingsCentreProps } from './SettingsCentre';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const CONFIG_PATH = '/project/baton.toml';

let root: Root | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mount({
  locale = 'en',
  initial = { auto_on_failure: true, auto_apply: false },
  availableModels,
  failRead = false,
  workspace,
}: {
  locale?: Locale;
  initial?: DiagnosisSettings;
  availableModels?: DiagnosisModelOption[];
  failRead?: boolean;
  workspace?: { path: string; generation: number };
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
  vi.spyOn(client, 'getRolesConfig').mockResolvedValue({
    config_path: CONFIG_PATH, budget_profile: 'balanced', model_catalog: [], providers: {}, roles: {},
  });
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {} } as never);
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'getPricing').mockResolvedValue({
    models: [], custom_path: '',
    cache: { path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24, auto_sync: false, source_url: '' },
  });

  const doc = new TestDocument();
  const win = Object.assign(new EventTarget(), {
    document: doc, HTMLIFrameElement: class {}, localStorage: { getItem: () => locale },
  });
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', win);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const testRoot = createRoot(container as unknown as HTMLElement);
  root = testRoot;
  const onToast = vi.fn();
  const props: SettingsCentreProps = {
    section: 'project', client, mode: 'local', permission: 'default', lineup: null, pricingWrite: { current: null },
    onToast, onNavigate: vi.fn(), onClose: vi.fn(), requestPermission: vi.fn(),
  };
  await act(async () => testRoot.render(createElement(I18nProvider, null, createElement(SettingsCentre, props))));

  const find = (predicate: (el: TestElement) => boolean, label: string) => {
    const [element] = collectElements(container, predicate);
    assert(element, `Missing ${label}`);
    return element;
  };
  const settingSwitch = (key: 'auto_on_failure' | 'auto_apply') =>
    find((el) => el.getAttribute('data-diagnosis-setting') === key, `${key} switch`);
  const modelSelect = () =>
    find((el) => el.getAttribute('data-diagnosis-setting') === 'model', 'model select');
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
  return { doc, container, props, onToast, writes, puts, settingSwitch, modelSelect, confirmDialogs, button, settingsPanel };
}

async function selectValue(target: TestElement, value: string) {
  await act(async () => {
    const onChange = propsOf(target).onChange as ((event: { currentTarget: { value: string } }) => void) | undefined;
    assert(onChange, 'Missing select onChange handler');
    onChange({ currentTarget: { value } });
  });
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

describe('DiagnosisDefaults in the project settings', () => {
  test('shows both switches with the project scope and the server values', async () => {
    const { settingSwitch, settingsPanel } = await mount();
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
    const { doc, props, settingSwitch, confirmDialogs, button, puts, writes, settingsPanel } = await mount();
    const control = settingSwitch('auto_apply');
    control.focus();
    await click(control);

    const [dialog] = confirmDialogs();
    assert(dialog?.open, 'The warning opens');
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
    expect(settingSwitch('auto_apply').getAttribute('aria-checked')).toBe('true');
    expect(doc.activeElement === settingSwitch('auto_apply'), 'Focus returns to the switch').toBe(true);
    expect(props.onClose).not.toHaveBeenCalled();
  });

  test.each([
    ['Cancel', (dialog: TestElement, button: (scope: TestElement, text: string) => TestElement) => click(button(dialog, 'Cancel'))],
    ['Escape', (dialog: TestElement) => escape(dialog)],
    ['the backdrop', (dialog: TestElement) => click(dialog)],
  ] as const)('%s keeps auto apply off, writes nothing and restores focus', async (_route, dismiss) => {
    const { doc, props, settingSwitch, confirmDialogs, button, puts } = await mount();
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
    const { settingSwitch, confirmDialogs, writes } = await mount({ initial: { auto_on_failure: true, auto_apply: true } });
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
    const { settingSwitch, writes } = await mount({ workspace });
    await click(settingSwitch('auto_on_failure'));
    expect(writes).toEqual([{ auto_on_failure: false, auto_apply: false, expected_workspace: workspace }]);
  });

  test.each(['en', 'zh'] as const)('with automatic diagnosis off, auto apply says it has no effect and stays operable (%s)', async (locale) => {
    const { settingSwitch, settingsPanel, writes } = await mount({ locale, initial: { auto_on_failure: false, auto_apply: true } });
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
    const { settingSwitch, confirmDialogs, button } = await mount({ locale: 'zh' });
    await click(settingSwitch('auto_apply'));
    const [dialog] = confirmDialogs();
    assert(dialog);
    expect(dialog.textContent).toContain('无人值守时，系统可能按建议自动放宽路径白名单、延长门禁超时并重试');
    expect(primaries(dialog).map((el) => el.textContent)).toEqual(['仍要开启']);
    expect(button(dialog, '取消').hasAttribute('data-primary')).toBe(false);
  });

  test('a failed read leaves the switches out and says so', async () => {
    const { container, puts } = await mount({ failRead: true });
    expect(container.textContent).toContain(MESSAGES.en.settings.diagnosis.loadFailed);
    expect(collectElements(container, (el) => el.hasAttribute('data-diagnosis-setting'))).toHaveLength(0);
    expect(puts()).toHaveLength(0);
  });

  test('selects automatic or a specific diagnosis model, preserves it across switch toggles, and resets to null', async () => {
    const availableModels: DiagnosisModelOption[] = [
      { provider: 'claude_sub', model: 'opus', effort: 'high', spec: 'claude_sub:opus@high', label: 'Claude Opus' },
      { provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'max', spec: 'codex_sub:gpt-6.2-sol@max', label: 'GPT 6.2 Sol' },
    ];
    const { modelSelect, settingSwitch, writes } = await mount({
      initial: { auto_on_failure: true, auto_apply: false, model: null },
      availableModels,
    });
    const select = modelSelect();
    expect(propsOf(select).value).toBe('');
    const optionValues = collectElements(select, (el) => el.tagName === 'OPTION').map((el) => propsOf(el).value);
    expect(optionValues).toEqual(['', 'claude_sub:opus@high', 'codex_sub:gpt-6.2-sol@max']);

    await selectValue(select, 'claude_sub:opus@high');
    expect(writes).toEqual([{ auto_on_failure: true, auto_apply: false, model: 'claude_sub:opus@high' }]);
    expect(propsOf(modelSelect()).value).toBe('claude_sub:opus@high');

    await click(settingSwitch('auto_on_failure'));
    expect(writes[1]).toEqual({ auto_on_failure: false, auto_apply: false, model: 'claude_sub:opus@high' });

    await selectValue(modelSelect(), '');
    expect(writes[2]).toEqual({ auto_on_failure: false, auto_apply: false, model: null });
    expect(propsOf(modelSelect()).value).toBe('');
  });

  test('shows a custom configured model even if not in available_models', async () => {
    const { modelSelect } = await mount({
      initial: { auto_on_failure: true, auto_apply: false, model: 'custom_http:my-model' },
      availableModels: [],
    });
    const select = modelSelect();
    expect(propsOf(select).value).toBe('custom_http:my-model');
    const optionValues = collectElements(select, (el) => el.tagName === 'OPTION').map((el) => propsOf(el).value);
    expect(optionValues).toEqual(['', 'custom_http:my-model']);
  });

  test('groups available models by provider with non-dsh providers before dsh providers', async () => {
    const availableModels: DiagnosisModelOption[] = [
      { provider: 'dsh_qianwen', model: 'qwen-max', effort: '', spec: 'dsh_qianwen:qwen-max', label: 'Qwen Max' },
      { provider: 'claude_sub', model: 'opus', effort: 'high', spec: 'claude_sub:opus@high', label: 'Claude Opus' },
      { provider: 'dsh_qianwen', model: 'qwen-plus', effort: '', spec: 'dsh_qianwen:qwen-plus', label: 'Qwen Plus' },
      { provider: 'agy_sub', model: 'gemini-4-neon', effort: 'medium', spec: 'agy_sub:gemini-4-neon@medium', label: 'Gemini 4 Neon' },
    ];
    const { modelSelect, writes } = await mount({
      initial: { auto_on_failure: true, auto_apply: false, model: null },
      availableModels,
    });
    const select = modelSelect();
    const groups = collectElements(select, (el) => el.tagName === 'OPTGROUP');
    expect(groups.map((el) => propsOf(el).label)).toEqual(['claude_sub', 'agy_sub', 'dsh_qianwen']);
    expect(collectElements(groups[2], (el) => el.tagName === 'OPTION').map((el) => propsOf(el).value)).toEqual([
      'dsh_qianwen:qwen-max',
      'dsh_qianwen:qwen-plus',
    ]);
    await selectValue(select, 'dsh_qianwen:qwen-max');
    expect(writes).toEqual([{ auto_on_failure: true, auto_apply: false, model: 'dsh_qianwen:qwen-max' }]);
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
