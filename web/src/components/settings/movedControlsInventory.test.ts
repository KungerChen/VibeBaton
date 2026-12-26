/** Red-first moved-controls inventory and settings-centre contract tests (Phase 4, Milestone 2). */
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type NotificationsTestResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import App from '../../App';
import { assistantApi } from '../assistant/api';
import { assistantStore } from '../assistant/assistantStore';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import { BUILTIN_MODEL_CATALOG } from '../guided/GuidedSetupStep';
import { SETTINGS_COPY } from './copy';
import { defaultOpenCodeApiClient as openCode, OpenCodeApiSettings } from './OpenCodeApiSettings';
import { SettingsCentre, type SettingsCentreProps } from './SettingsCentre';
import { TestDocument, type TestElement, collectElements, propsOf } from '../../testSupport/reactDom';
import { markTermKnown, getKnownTermIds } from '../term/termStore';
import { readStoredTheme } from '../../theme';
import { readStoredSoundEnabled, readStoredSoundVolume } from '../../liquid-theme';
import { SAVED_CASES_KEY } from '../../engine/caseReplay';
import goldenCase from '../../engine/__fixtures__/goldenCase.json';
import { MESSAGES } from '../../i18n/messages';
import { formatRoute, parseHash } from '../../lib/hashRoute';

const sources = import.meta.glob<string>('../../**/*.{ts,tsx}', {
  query: '?raw',
  import: 'default',
  eager: true,
});

const productionSources = Object.entries(sources).filter(
  ([path]) => !/\.test\.tsx?$/.test(path),
);

const settingsFiles = productionSources.filter(([path]) => path.startsWith('./'));
const settingsBundle = settingsFiles.map(([, source]) => source).join('\n');

function sectionSource(section: string): string {
  const dedicated = settingsFiles
    .filter(([path]) => new RegExp(section, 'i').test(path))
    .map(([, source]) => source)
    .join('\n');
  return dedicated || settingsBundle;
}

function resolveRelativeImports(fromPath: string, source: string): string[] {
  const fromDir = fromPath.slice(0, fromPath.lastIndexOf('/'));
  const results: string[] = [];
  const pattern = /from\s+['"](\.[^'"]+)['"]/g;
  for (const match of source.matchAll(pattern)) {
    const spec = match[1];
    const parts = `${fromDir}/${spec}`.split('/');
    const stack: string[] = [];
    for (const part of parts) {
      if (!part || part === '.') continue;
      if (part === '..') {
        if (stack.length && stack[stack.length - 1] !== '..') stack.pop();
        else stack.push('..');
      } else {
        stack.push(part);
      }
    }
    const normalized = (stack[0] === '..' ? '' : './') + stack.join('/');
    results.push(normalized.replace(/\.(tsx?|jsx?)$/, ''));
  }
  return results;
}

const SETTINGS_SECTIONS = ['preferences', 'appearance', 'providers', 'assistant', 'personalization', 'workflow', 'notifications', 'remote', 'data'] as const;

describe('settings hash routes (#/settings/<section>)', () => {
  test('parses and formats all settings sections', () => {
    for (const section of SETTINGS_SECTIONS) {
      const hash = `#/settings/${section}`;
      expect(parseHash(hash) as unknown).toEqual({ view: 'settings', section });
      expect(formatRoute({ view: 'settings', section } as unknown as Parameters<typeof formatRoute>[0])).toBe(hash);
    }
  });

  test('normalizes bare #/settings and unknown sections to preferences', () => {
    expect(parseHash('#/settings') as unknown).toEqual({ view: 'settings', section: 'preferences' });
    expect(parseHash('#/settings/unknown-tab') as unknown).toEqual({ view: 'settings', section: 'preferences' });
  });
});

describe('HeaderBar cleanup', () => {
  const headerBar = sources['../HeaderBar.tsx'] ?? '';

  test('removes scattered theme, locale, and sound controls from HeaderBar', () => {
    expect(headerBar).not.toMatch(/\btoggleTheme\b/);
    expect(headerBar).not.toMatch(/\bsetLocale\b/);
    expect(headerBar).not.toMatch(/\bsetSoundEnabled\b/);
    expect(headerBar).not.toMatch(/\bsetSoundVolume\b/);
  });

  test('exposes the Settings trigger and Term Lens switch in HeaderBar', () => {
    expect(headerBar).toMatch(/\bonOpenSettings\b/);
    expect(headerBar).toContain('header-bar__settings-btn');
    expect(headerBar).toContain('data-term-lens-toggle');
  });
});

describe('Settings Centre sections, scope labels, and moved-controls inventory', () => {
  test('SettingsCentre.tsx exists and declares all settings sections', () => {
    expect(Object.keys(sources)).toContain('./SettingsCentre.tsx');
    const centre = sources['./SettingsCentre.tsx'] ?? '';
    for (const section of SETTINGS_SECTIONS) {
      expect(centre, `missing section ${section}`).toContain(section);
    }
  });

  test('personal controls are split over General, Appearance and Personalization', () => {
    const allProd = productionSources.map(([, source]) => source).join('\n');
    expect(JSON.stringify(MESSAGES)).toContain('This device only');
    expect(sources['./General.tsx']).toMatch(/\bsetLocale\b[\s\S]*\bsetSoundEnabled\b[\s\S]*\bsetSoundVolume\b/);
    expect(sources['./General.tsx']).toMatch(/\bdefault_workspace\b[\s\S]*\bdata_dir\b/);
    expect(sources['./Appearance.tsx']).toMatch(/\bsetMotionPreference\b[\s\S]*\bsetTypewriterOn\b/);
    expect(sources['./Personalization.tsx']).toMatch(/\bsetExpressionStyle\b[\s\S]*\bsetTermLensOn\b[\s\S]*\bMemoryDrawer\b/);
    for (const key of ['vibebaton.motion', 'vibebaton.termLens', 'vibebaton.termLens.known']) expect(allProd).toContain(key);
  });

  test('notifications section hosts browser permission and channel test; the sound preview lives with the sound setting', () => {
    const notifs = sectionSource('notifications');
    expect(notifs).toMatch(/Notification|requestPermission/);
    expect(notifs).not.toMatch(/\bpreviewSound\b/);
    expect(sources['./General.tsx']).toMatch(/\bpreviewSound\b/);
    expect(notifs).toMatch(/\btestNotifications\b|\/api\/notifications\/test/);
  });

  test('providers section shares provider tools component with GuidedSetupStep, runs doctorRole, and shows read-only env status', () => {
    const providers = sectionSource('providers');
    const setupSource = sources['../guided/GuidedSetupStep.tsx'] ?? '';

    const setupImports = new Set(resolveRelativeImports('../guided/GuidedSetupStep.tsx', setupSource));
    const settingsImports = new Set(
      settingsFiles.flatMap(([path, src]) => resolveRelativeImports(path, src)),
    );
    const sharedModules = [...settingsImports].filter(
      (mod) =>
        setupImports.has(mod) &&
        !mod.startsWith('./ui/') &&
        !mod.startsWith('../ui/') &&
        !mod.startsWith('../../i18n') &&
        !mod.startsWith('../../api/'),
    );
    const importsSetupDirectly = settingsImports.has('../guided/GuidedSetupStep');
    const setupImportsSettingsProvider = [...setupImports].some((mod) => mod.startsWith('../settings/'));

    expect(sharedModules.length > 0 || importsSetupDirectly || setupImportsSettingsProvider).toBe(true);
    expect(providers).toMatch(/\bdoctorRole\b/);
    expect(providers).toMatch(/\b(listCredentials|configured)\b/);
    // Keys are entered only through the write-only credentials editor.
    expect(providers).toMatch(/CredentialSettings/);
    // The editor shows only the server's masked status, never a value it was given.
    expect(sources['./CredentialSettings.tsx'] ?? '').not.toMatch(/value=\{status/);
  });

  test('project section hosts budget, role defaults, saved lineups, and API pricing with project scope label', () => {
    const project = sectionSource('project');
    const serializedMessages = JSON.stringify(MESSAGES);

    expect(serializedMessages).toContain('Project default');
    expect(serializedMessages).toContain('项目默认');

    expect(project).toMatch(/\b(setBudgetProfile|updateBudgetProfile)\b/);
    expect(project).toMatch(/\b(updateRole|updateRolesConfig)\b/);
    expect(project).toMatch(/scope|projectDefault|Project default|项目默认/);
    expect(project).toMatch(/\bsaveLineupProfile\b/);
    expect(project).toMatch(/\bdeleteLineupProfile\b/);
    expect(project).toMatch(/\bsaveLastUsedLineup\b/);
    expect(project).toMatch(/\bpanel_auto_team\b/);
    expect(project).toMatch(/\bgetPricing\b/);
    expect(project).toMatch(/\bsyncPricing\b/);
    expect(project).toMatch(/\bsaveCustomPricing\b/);
  });

  test('data section hosts imported cases and version/connection/workspace info; the blueprint owns its own reset', () => {
    const data = sectionSource('data');
    expect(data).toMatch(/vibebaton\.importedCases\.v1|SAVED_CASES_KEY/);
    expect(data).not.toMatch(/\bresetGuidedSession\b/);
    expect(sources['../guided/GuidedWorkbench.tsx']).toMatch(/\bconfirmReset\b/);
    expect(data).toMatch(/\bversion\b/);
    expect(data).toMatch(/\bgetWorkspaceInfo\b|workspace/);
  });
});

describe('launch card, API key, single-overlay, and storage key invariants', () => {
  test('GuidedLaunchBar keeps only this-run choices, shows read-only inherited budget, and drops lineup save/delete forms', () => {
    const launchBar = sources['../guided/GuidedLaunchBar.tsx'] ?? '';
    expect(launchBar).toContain('thisRunOnly');
    expect(launchBar).toContain('projectDefault');
    expect(launchBar).toMatch(/\bonOpenBudget\b/);
    expect(launchBar).not.toMatch(/\bsaveLineupProfile\b/);
    expect(launchBar).not.toMatch(/\bdeleteLineupProfile\b/);
    expect(launchBar).not.toMatch(/\bonSaveProfile\b/);
    expect(launchBar).not.toMatch(/\bonDeleteProfile\b/);
    expect(launchBar).not.toContain('guided-launch-bar__profile');
  });

  test('GuidedBrainstormStep links tool/provider launch blocks to settings providers', () => {
    const brainstorm = sources['../guided/GuidedBrainstormStep.tsx'] ?? '';
    expect(brainstorm).toMatch(/\bonOpenProviders\b|#\/settings\/providers/);
    expect(brainstorm).not.toMatch(/\bonPanelAutoTeamChange=/);
  });

  // 2026-12-07: the user approved a write-only credentials editor in Settings, replacing the Phase 4
  // "no key input in Studio" rule. 2026-12-22: the assistant's own key moved from its page to the custom provider.
  // Only these two may accept a key, and only as a password field that never shows a stored value.
  test('only the credential rows and the custom provider accept API keys, write-only', () => {
    const editors = ['./CredentialSettings.tsx', './CustomProvider.tsx'];
    for (const [label, source] of [['../guided/GuidedSetupStep.tsx', sources['../guided/GuidedSetupStep.tsx'] ?? ''], ...settingsFiles]) {
      if (editors.includes(label)) continue;
      expect(source, label).not.toContain('type="password"');
      expect(source, label).not.toMatch(/\bsaveCredentials?\s*\(/);
    }
    for (const editor of editors) {
      const source = sources[editor] ?? '';
      expect(source, editor).toContain('type="password"');
      expect(source, editor).toContain('autoComplete="off"');
      expect(source, `${editor} shows masked status only`).not.toMatch(/value=\{(?:status|config)/);
    }
  });

  test('lib/overlay.ts exists and is wired into Modal, GlossaryDrawer, DecisionInbox, and SettingsCentre', () => {
    expect(Object.keys(sources)).toContain('../../lib/overlay.ts');
    for (const path of [
      '../ui/Modal.tsx',
      '../guided/GlossaryDrawer.tsx',
      '../guided/DecisionInbox.tsx',
      './SettingsCentre.tsx',
    ]) {
      const source = sources[path] ?? '';
      expect(source, `${path} must wire lib/overlay`).toMatch(/overlay/);
    }
  });

  test('preserves all existing browser storage keys intact in production sources', () => {
    const allProd = productionSources.map(([, source]) => source).join('\n');
    for (const key of [
      'vibebaton.theme',
      'vibebaton.locale',
      'vibebaton.soundEnabled',
      'vibebaton.soundVolume',
      'vibebaton.guided.typewriter',
      'vibebaton.importedCases.v1',
    ]) {
      expect(allProd, `missing storage key ${key}`).toContain(key);
    }
  });
});

describe('mounted Settings Centre', () => {
  let root: Root;
  let container: TestElement;
  let client: BatonApiClient;
  let props: SettingsCentreProps;
  let storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
  function find(predicate: (el: TestElement) => boolean) {
    const node = collectElements(container, predicate)[0];
    assert(node, 'Control missing in ' + container.textContent);
    return node;
  }
  function button(text: string) {
    return find((el) => el.tagName === 'BUTTON' && el.textContent === text);
  }
  async function click(node: TestElement) {
    expect(propsOf(node).disabled).not.toBe(true);
    await act(async () => { await (propsOf(node).onClick as () => void)(); });
  }
  function renderSection(section: SettingsCentreProps['section']) {
    return act(async () => root.render(createElement(I18nProvider, {
      children: createElement(SettingsCentre, { ...props, section }),
    })));
  }
  function setup(locale = 'en') {
    const document = new TestDocument();
    const stored = new Map<string, string>([['vibebaton.locale', locale]]);
    storage = { getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => stored.set(key, value), removeItem: (key: string) => stored.delete(key) };
    const win = Object.assign(new EventTarget(), { localStorage: storage, HTMLIFrameElement: class {}, document });
    vi.stubGlobal('window', win);
    vi.stubGlobal('localStorage', storage);
    vi.stubGlobal('document', document);
    vi.stubGlobal('StorageEvent', class extends Event { constructor(type: string, init: StorageEventInit) { super(type); Object.assign(this, init); } });
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    client = new BatonApiClient();
    props = { section: 'preferences', client, mode: 'local', onNavigate: vi.fn(), onClose: vi.fn(),
      onToast: vi.fn(), permission: 'default', requestPermission: vi.fn(), lineup: null, pricingWrite: { current: null } };
  }
  afterEach(async () => { await act(async () => root?.unmount()); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  test.each(['en', 'zh'] as const)('renders all device preference groups and section destinations in %s', async (locale) => {
    setup(locale);
    const msg = MESSAGES[locale];
    storage.setItem('vibebaton.theme', 'light');
    storage.setItem('vibebaton.soundEnabled', 'true');
    storage.setItem('vibebaton.soundVolume', '0.65');
    storage.setItem('vibebaton.guided.typewriter', 'off');
    markTermKnown('rfc');
    expect([readStoredTheme(), readStoredSoundEnabled(), readStoredSoundVolume()]).toEqual(['light', true, 0.65]);
    await renderSection('preferences');
    const dialog = find((el) => el.tagName === 'DIALOG');
    expect(dialog.open).toBe(true);
    expect(dialog.attributes['data-term-host']).toBe('true');
    expect(dialog.attributes['aria-modal']).toBe('true');
    for (const section of SETTINGS_SECTIONS) {
      await click(find((el) => el.attributes['data-settings-nav'] === section));
      expect(props.onNavigate).toHaveBeenLastCalledWith(section);
    }
    const titles = () => collectElements(container, (el) => el.tagName === 'SECTION' && (el.attributes.class ?? '').split(/\s+/).includes('settings-group'))
      .map((group) => collectElements(group, (el) => el.tagName === 'H3')[0]?.textContent);
    const own = SETTINGS_COPY[locale];
    expect(titles()).toEqual([own.storage.title, own.languageAndSound]);
    for (const text of [msg.settings.intros.preferences, msg.settings.language, msg.header.soundTitle]) expect(container.textContent).toContain(text);

    await renderSection('appearance');
    expect(titles()).toEqual([own.theme.title, own.motion.title]);
    for (const text of [msg.settings.theme, own.fonts.ui, own.fonts.code, own.motion.motion]) expect(container.textContent).toContain(text);
    const typewriter = find((el) => propsOf(el)['aria-label'] === own.motion.typing);
    expect(typewriter.attributes['aria-checked']).toBe('false');
    await click(typewriter);
    expect(storage.getItem('vibebaton.guided.typewriter')).toBe('on');
    await renderSection('personalization');
    expect(titles()).toEqual([own.instructions.title, own.signoff.title, own.lens.title, own.memory.title]);
    const lens = find((el) => propsOf(el)['aria-label'] === msg.settings.lens);
    expect(lens.attributes['aria-checked']).toBe('true');
    expect(storage.getItem('vibebaton.termLens')).toBeNull();
    // Known words are managed while the lens is on; turning the lens off hides that row.
    expect(container.textContent).toContain(msg.settings.layout.knownWords + (locale === 'zh' ? '（1）' : ' (1)'));
    await click(button(msg.settings.resetWords));
    expect(getKnownTermIds()).toEqual([]);
    await click(lens);
    expect(storage.getItem('vibebaton.termLens')).toBe('off');
    expect(container.textContent).not.toContain(msg.settings.layout.knownWords);
    await click(find((el) => 'data-settings-close' in el.attributes));
    expect(props.onClose).toHaveBeenCalledOnce();
    await act(async () => {
      (propsOf(dialog).onKeyDown as (event: { key: string; defaultPrevented: boolean; preventDefault(): void }) => void)({
        key: 'Escape', defaultPrevented: false, preventDefault() {},
      });
    });
    expect(props.onClose).toHaveBeenCalledTimes(2);
    expect(collectElements(dialog, (el) => el.attributes['data-primary'] === 'true')).toHaveLength(0);
  });

  test.each(['en', 'zh'] as const)('navigation is one list of nine sections, each with an icon and no headings, in %s', async (locale) => {
    setup(locale);
    props.mode = 'demo';
    const copy = MESSAGES[locale].settings;
    for (const section of SETTINGS_SECTIONS) {
      await renderSection(section);
      const nav = find((el) => el.tagName === 'NAV');
      const items = collectElements(nav, (el) => el.hasAttribute('data-settings-nav'));
      expect(items.map((el) => el.getAttribute('data-settings-nav'))).toEqual(SETTINGS_SECTIONS);
      expect(items.map((el) => el.textContent)).toEqual(SETTINGS_SECTIONS.map((item) => copy[item]));
      for (const item of items) expect(collectElements(item, (el) => el.tagName.toUpperCase() === 'SVG')).toHaveLength(1);
      // Only the item names are written in the navigation.
      expect(nav.textContent).toBe(items.map((el) => el.textContent).join(''));
      expect(items.filter((el) => el.getAttribute('aria-current') === 'page').map((el) => el.getAttribute('data-settings-nav'))).toEqual([section]);
    }
  });

  test('a running build adds a passive notice to the local project section and blocks nothing', async () => {
    setup('zh');
    const text = '修改将在下次开始施工时生效';
    const notices = () => collectElements(container, (el) => el.getAttribute('role') === 'status' && el.textContent === text);
    const controls = () => collectElements(find((el) => el.getAttribute('class') === 'settings-content'),
      (el) => ['BUTTON', 'INPUT', 'SELECT', 'FIELDSET'].includes(el.tagName)).map((el) => !!propsOf(el).disabled);
    await renderSection('workflow');
    expect(notices()).toHaveLength(0);
    const idle = controls();
    expect(idle).toContain(false);
    props.running = true;
    await renderSection('workflow');
    expect(notices()).toHaveLength(1);
    expect(controls()).toEqual(idle);
    expect(collectElements(container, (el) => el.tagName === 'DIALOG')).toHaveLength(1);
    await renderSection('data');
    expect(notices()).toHaveLength(0);
    props.mode = 'demo';
    await renderSection('workflow');
    expect(notices()).toHaveLength(0);
  });

  function mockAssistant() {
    vi.spyOn(assistantApi, 'getConfig').mockResolvedValue({
      mode: 'cli', cli: { provider: 'codex_sub', model: 'gpt-6', effort: null },
      api: { source: 'custom', base_url: '', model: '', effort: null, headers: {} },
      probes: {}, api_key_masked: '',
      advanced: { context_window_tokens: 128_000, compact_ratio: 0.8, tool_call_cap: 50, max_message_chars: 100_000, session_idle_hours: 24 },
    });
    vi.spyOn(assistantApi, 'getModels').mockResolvedValue({
      source: 'custom', providers: [], readiness: [], models: [], allow_manual: true, clis: [
        { name: 'codex_sub', tool: 'Codex', args: [], models: [{ id: 'gpt-6', label: 'GPT-6', efforts: [] }] },
      ],
    });
    vi.spyOn(assistantApi, 'getUsage').mockResolvedValue({ calls: 0, tokens: 0, reported_cost_usd: 0, unreported_calls: 0 });
  }

  test.each(SETTINGS_SECTIONS)(
    'a clean %s section has no primary action', async (section) => {
      setup();
      mockAssistant();
      props.running = true;
      await renderSection(section);
      // Nothing is waiting to be saved, so there is no Save anywhere.
      expect(collectElements(container, (el) => el.hasAttribute('data-assistant-save') || el.hasAttribute('data-settings-savebar'))).toHaveLength(0);
      expect(collectElements(container, (el) => el.attributes['data-primary'] === 'true')).toHaveLength(0);
    });

  test('permission and channel tests display only the allowed names, statuses and reason codes, including all-skipped channels', async () => {
    setup();
    const testChannels = vi.spyOn(client, 'testNotifications')
      .mockResolvedValueOnce({ configured: false, channels: [] })
      .mockResolvedValueOnce({ configured: false, channels: [
        { channel: 'webhook', status: 'skipped', reason: 'not_configured' },
      ] })
      .mockResolvedValueOnce({ configured: true, channels: [
        { channel: 'webhook', status: 'failed', reason: 'delivery_failed' },
        { channel: 'terminal_bell', status: 'skipped', reason: 'not_a_tty' },
        { channel: 'desktop_toast', status: 'sent', reason: null },
        { channel: 'https://private.invalid/test', status: 'failed', reason: 'private-token' },
      ] });
    await renderSection('notifications');
    // Turning on the device switch while permission is undecided asks the browser.
    const toggle = collectElements(container, (el) => el.attributes['data-browser-notifications'] !== undefined)[0];
    await click(toggle);
    expect(props.requestPermission).toHaveBeenCalledOnce();
    const action = button(MESSAGES.en.settings.layout.runTest);
    await click(action);
    expect(container.textContent).toContain(MESSAGES.en.settings.noChannels);
    await click(action);
    expect(container.textContent).not.toContain(MESSAGES.en.settings.noChannels);
    for (const text of ['Webhook', 'Skipped', 'Not configured']) expect(container.textContent).toContain(text);
    await click(action);
    expect(testChannels).toHaveBeenCalledTimes(3);
    for (const text of ['Webhook', 'Failed', 'Delivery failed', 'Skipped', 'No terminal attached', 'Desktop notification', 'Sent']) expect(container.textContent).toContain(text);
    expect(container.textContent).not.toMatch(/private|https:/);
  });

  test('the shared provider panel scans, shows name-only environment status, and checks each configured CLI', async () => {
    setup();
    vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue({ path: '/repo' } as never);
    vi.spyOn(client, 'getCliRegistry').mockResolvedValue({ drivers: [] } as never);
    vi.spyOn(client, 'getRoles').mockResolvedValue({ providers: { codex_sub: {}, openai_http: {} } } as never);
    const scan = vi.spyOn(client, 'scanCliRegistry').mockResolvedValue({ scan: { drivers: [], http_api_keys_present: ['OPENAI_API_KEY'] }, lineup: null } as never);
    const doctor = vi.spyOn(client, 'doctorRole').mockResolvedValue({ ok: true } as never);
    const catalog = vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {} } as never);
    vi.spyOn(client, 'listCredentials').mockResolvedValue([
      { provider_key: 'OPENAI_API_KEY', configured: true, source: 'env', masked: '' },
      { provider_key: 'ANTHROPIC_API_KEY', configured: false, source: 'none', masked: '' },
    ]);
    vi.spyOn(client, 'getAnthropicWorkspace').mockResolvedValue({ workspace_id: 'wrkspc_01Saved000000' });
    await renderSection('providers');
    expect(catalog).toHaveBeenCalled();
    expect(collectElements(container, (el) => el.attributes['data-channel-models'] === 'openai_http')[0]?.textContent)
      .toBe(MESSAGES.en.settings.providerCards.modelsCount(4));
    expect(collectElements(container, (el) => el.attributes['data-primary'] === 'true')).toHaveLength(0);
    expect(container.textContent).toContain(`OPENAI_API_KEY · ${MESSAGES.en.credentials.fromEnv}`);
    expect(container.textContent).toContain(`ANTHROPIC_API_KEY · ${MESSAGES.en.credentials.notSet}`);
    // No key field is open until the user chooses Set; a key set by the environment cannot be edited here.
    expect(collectElements(container, (el) => el.attributes.type === 'password')).toHaveLength(0);
    expect(collectElements(container, (el) => el.attributes['data-credential-edit'] === 'OPENAI_API_KEY')).toHaveLength(0);
    // A set key can be checked against its service; the row shows the verdict, never the key.
    expect(collectElements(container, (el) => el.attributes['data-credential-check'] === 'ANTHROPIC_API_KEY')).toHaveLength(0);
    const verify = vi.spyOn(client, 'verifyCredential').mockResolvedValueOnce({
      provider_key: 'OPENAI_API_KEY', status: 'invalid', http_status: 401, endpoint: 'https://api.openai.com/v1/models', reason: 'rejected',
    });
    await click(find((el) => el.attributes['data-credential-check'] === 'OPENAI_API_KEY'));
    expect(verify).toHaveBeenCalledWith('OPENAI_API_KEY');
    expect(container.textContent).toContain(`${MESSAGES.en.credentials.verify.invalid} (HTTP 401)`);
    // The workspace field belongs to an Anthropic key, so it stays hidden while that key is not set.
    expect(collectElements(container, (el) => el.attributes['data-anthropic-workspace'] !== undefined)).toHaveLength(0);
    await click(find((el) => el.tagName === 'BUTTON' && propsOf(el)['aria-label'] === `${MESSAGES.en.settings.doctor} codex_sub`));
    expect(doctor).toHaveBeenCalledWith({ provider: 'codex_sub' });
    expect(container.textContent).toContain(MESSAGES.en.settings.providerCards.statusUsable);
    await click(button(MESSAGES.en.guided.setup.rescan));
    expect(scan).toHaveBeenCalledTimes(2);
  });

  test('OpenCode credentials stay write-only and refresh models after saving', async () => {
    setup();
    const key = 'OPENCODE_API_KEY';
    vi.spyOn(client, 'listCredentials').mockResolvedValue([
      { provider_key: key, configured: false, source: 'none', masked: '' },
    ]);
    const save = vi.spyOn(client, 'saveCredentials').mockResolvedValue([
      { provider_key: key, configured: true, source: 'local_file', masked: '****1234' },
    ]);
    const status = { configured: false, api_key_masked: '', use_go: true, me: null,
      me_error: '', models_count: 0, models_cached_at: null };
    vi.spyOn(openCode, 'getStatus').mockResolvedValueOnce(status).mockResolvedValue({
      ...status, configured: true, api_key_masked: '****1234',
    });
    vi.spyOn(openCode, 'getModels').mockResolvedValue({
      use_go: true, provider_bucket: 'go', source: 'cache', cached_at: 0, models: [],
    });
    vi.spyOn(openCode, 'getUsage').mockRejectedValue(new Error('Usage unavailable'));
    const update = vi.spyOn(openCode, 'updateSettings').mockResolvedValue(status);
    await act(async () => root.render(createElement(I18nProvider, {
      children: createElement(OpenCodeApiSettings, { credentials: { client } }),
    })));
    const edit = () => click(find((el) => el.attributes['data-credential-edit'] === key));
    const input = () => find((el) => el.attributes['data-credential-input'] === key);
    await edit();
    const field = input();
    const form = find((el) => el.tagName === 'FORM');
    const submit = find((el) => el.tagName === 'BUTTON' && propsOf(el).type === 'submit');
    expect(propsOf(field)).toMatchObject({ type: 'password', autoComplete: 'off', value: '' });
    expect(propsOf(submit).disabled).toBe(true);
    await act(async () => {
      (propsOf(field).onChange as (event: unknown) => void)({ currentTarget: { value: ' fixture-1234 ' } });
    });
    await act(async () => (propsOf(form).onSubmit as (event: object) => void)({ preventDefault() {} }));
    expect({ credentials: save.mock.calls, settings: update.mock.calls }).toEqual({
      credentials: [[{ [key]: 'fixture-1234' }]], settings: [],
    });
    await edit();
    expect(propsOf(input()).value).toBe('');
    expect(container.textContent).toContain('****1234');
    expect(container.textContent).not.toContain('fixture-1234');
    expect(openCode.getModels).toHaveBeenLastCalledWith({ useGo: true, refresh: true });
  });

  test('the Anthropic workspace ID is a plain, editable field right under a set Anthropic key', async () => {
    setup();
    vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue({ path: '/repo' } as never);
    vi.spyOn(client, 'getCliRegistry').mockResolvedValue({ drivers: [] } as never);
    vi.spyOn(client, 'getRoles').mockResolvedValue({ providers: {} } as never);
    vi.spyOn(client, 'scanCliRegistry').mockResolvedValue({ scan: { drivers: [], http_api_keys_present: [] }, lineup: null } as never);
    vi.spyOn(client, 'listCredentials').mockResolvedValue([
      { provider_key: 'ANTHROPIC_API_KEY', configured: true, source: 'local_file', masked: 'sk-a••••AAAA' },
      { provider_key: 'OPENAI_API_KEY', configured: false, source: 'none', masked: '' },
    ]);
    vi.spyOn(client, 'getAnthropicWorkspace').mockResolvedValue({ workspace_id: 'wrkspc_01Saved000000' });
    await renderSection('providers');
    const form = find((el) => el.attributes['data-anthropic-workspace'] !== undefined);
    const field = collectElements(form, (el) => el.tagName === 'INPUT')[0];
    expect(field.attributes.type).toBeUndefined();
    expect(propsOf(field).value).toBe('wrkspc_01Saved000000');
    const update = vi.spyOn(client, 'updateAnthropicWorkspace').mockResolvedValueOnce({ workspace_id: 'wrkspc_01Newer000000' });
    await act(async () => { (propsOf(field).onChange as (e: unknown) => void)({ currentTarget: { value: ' wrkspc_01Newer000000 ' } }); });
    await act(async () => { (propsOf(form).onSubmit as (e: unknown) => void)({ preventDefault() {} }); });
    expect(update).toHaveBeenCalledWith('wrkspc_01Newer000000');
  });

  test('project budget, role defaults, profiles and custom prices show their storage scope', async () => {
    setup();
    vi.spyOn(client, 'getModelCatalog').mockRejectedValue(new Error());
    props.lineup = { roles: { critical_executor: 'codex_sub' }, model_overrides: { critical_executor: 'codex_sub:gpt-6@high' } };
    vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({
      profiles: [], last_used: { ...props.lineup, profile_id: null, profile_name: null, panel_auto_team: true, updated_at: 1 },
    });
    const save = vi.spyOn(client, 'saveLineupProfile');
    const remove = vi.spyOn(client, 'deleteLineupProfile');
    const saveLastUsed = vi.spyOn(client, 'saveLastUsedLineup').mockResolvedValue({
      profiles: [], last_used: { ...props.lineup, profile_id: null, profile_name: null, panel_auto_team: false, updated_at: 1 },
    });
    await renderSection('workflow');
    for (const key of ['eco', 'balanced', 'max_quality'] as const) {
      find((el) => el.attributes.role === 'radio'
        && el.textContent.includes(MESSAGES.en.budgetProfile.options[key].label));
    }
    // In the order a run meets them.
    expect(collectElements(container, (el) => el.tagName === 'H3').map((el) => el.textContent.replace(/(Project default|This device only)$/, ''))).toEqual([
      MESSAGES.en.settings.layout.rolesAndModels, SETTINGS_COPY.en.workflow.automatic, MESSAGES.en.guided.setup.savedProfilesTitle,
      SETTINGS_COPY.en.workflow.approvals, SETTINGS_COPY.en.workflow.limits, MESSAGES.en.settings.layout.diagnosis,
      MESSAGES.en.projectDefaults.worktreePresets.title,
    ]);
    expect(find((el) => el.tagName === 'H3' && el.textContent.includes(MESSAGES.en.guided.setup.savedProfilesTitle)).textContent).toContain('This device only');
    expect(container.textContent).toContain(MESSAGES.en.settings.layout.pricing);
    const autoTeamSwitch = find((el) => el.attributes.role === 'switch'
      && propsOf(el)['aria-label'] === MESSAGES.en.settings.layout.autoTeam);
    expect(autoTeamSwitch.attributes['aria-checked']).toBe('true');
    await click(autoTeamSwitch);
    expect(saveLastUsed).toHaveBeenCalledWith(expect.objectContaining({ ...props.lineup, panel_auto_team: false, updated_at: 1 }));
    expect(autoTeamSwitch.attributes['aria-checked']).toBe('false');
    const name = find((el) => el.attributes.placeholder === MESSAGES.en.guided.setup.saveProfilePlaceholder);
    await act(async () => { (propsOf(name).onChange as Function)({ target: { value: 'My team' } }); });
    const form = find((el) => el.tagName === 'FORM' && el.textContent.includes(MESSAGES.en.settings.saveCurrent));
    await act(async () => { (propsOf(form).onSubmit as Function)({ preventDefault() {} }); });
    expect(save).toHaveBeenCalledWith({ name: 'My team', ...props.lineup, create_only: true });
    const first = (await save.mock.results[0].value).profile;
    await act(async () => { (propsOf(name).onChange as Function)({ target: { value: 'MY TEAM' } }); });
    await act(async () => { (propsOf(form).onSubmit as Function)({ preventDefault() {} }); });
    expect(save).toHaveBeenLastCalledWith({ name: 'MY TEAM', ...props.lineup, id: first.id, updated_at: first.updated_at });
    const latest = (await save.mock.results[1].value).profile;
    await click(find((el) => el.tagName === 'BUTTON' && el.attributes['aria-label'] === MESSAGES.en.guided.setup.deleteProfileAria('MY TEAM')));
    expect(remove).toHaveBeenCalledWith('demo-profile', latest.updated_at);
    expect(collectElements(container, (el) => el.attributes['data-primary'] === 'true')).toHaveLength(0);
  });

  test('a settings deep link survives workbench hydration; fixing a blocked launch preserves the mounted Blueprint draft', async () => {
    setup();
    const location = { hash: '#/settings/unknown', search: '' };
    let previousHash = '';
    const history = {
      state: null as unknown,
      replaceState(state: unknown, _: string, next: string) { this.state = state; location.hash = next; },
      pushState(state: unknown, _: string, next: string) { previousHash = location.hash; this.replaceState(state, _, next); },
      back() { location.hash = previousHash; this.state = null; window.dispatchEvent(new Event('popstate')); },
    };
    Object.assign(window, { location, history, setInterval, clearInterval, matchMedia: () => ({ matches: true }) });
    vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
    // Blueprint mounts its wizard observer even when navigation only targets settings.
    vi.stubGlobal('MutationObserver', class {
      observe() {}
      disconnect() {}
    });
    const api = BatonApiClient.prototype;
    vi.spyOn(api, 'init').mockResolvedValue('local');
    vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(api, 'getInbox').mockResolvedValue({ items: [], window: 20 });
    vi.spyOn(api, 'listRuns').mockResolvedValue([]);
    vi.spyOn(api, 'getWorkspaceInfo').mockResolvedValue({ path: '/repo', is_git_repo: true, has_commits: true } as never);
    vi.spyOn(api, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [], tags: [] });
    vi.spyOn(api, 'getL0Models').mockResolvedValue({ models: [], auto_selected: null });
    vi.spyOn(api, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {} } as never);
    const team = { ready: true, source: 'cli' as const, roles: { brainstorm_and_final_gate: 'codex_sub' }, notes_en: '', notes_zh: '' };
    vi.spyOn(api, 'getLineupProfiles').mockResolvedValue({
      profiles: [], last_used: { roles: team.roles, model_overrides: {}, profile_id: null, profile_name: null, updated_at: 1 },
    });
    const readiness = { drivers: [], http_api_keys_present: [], scanned_at: 1 };
    const scan = vi.spyOn(api, 'scanCliRegistry').mockResolvedValue({ scan: readiness, lineup: { ...team, ready: false } });
    const recommendation = { mode: 'overnight', size: 'medium', preset: null,
      lineup: { roles: team.roles, model_overrides: {} }, flow: 'full', reason_code: 'medium_relay',
      explanation_key: 'workflow.medium_relay', fallback: false, size_changed: null, explanation_codes: [],
      substitutions: [], panelists: [], panel_blocked: null };
    const session = { schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
      open_human_gate: null, open_drawer: null,
      brainstorm: { messages: [{ role: 'assistant', content: 'Draft ready' }], checklist: [], latest_rfc_draft: '# Draft',
        selected_l0_model: null, has_online_draft: true, guided_turn_snapshot: JSON.stringify({ reply: 'Draft ready', offline: false,
          rfc_markdown: '# Draft', blueprint: { title: 'Draft', summary: '', deliverables: [], touched_areas: [],
          verification_plan: [], ready_to_launch: true, readiness_score: 100 }, guide: { checklist: [], options: [], question: '' }, recommendation }) },
      workflow: { mode: 'overnight', lineup: recommendation.lineup, preset: null, panel_enabled: false,
        launch_request_id: null, guided_selected_lineup: JSON.stringify(team) } } as const;
    vi.spyOn(api, 'getGuidedSession').mockResolvedValue(structuredClone(session) as never);
    vi.spyOn(api, 'saveGuidedSession').mockResolvedValue(structuredClone(session) as never);
    await act(async () => root.render(createElement(App)));
    expect(location.hash).toBe('#/settings/preferences');
    await click(find((el) => el.attributes['data-settings-nav'] === 'appearance'));
    await click(button(MESSAGES.en.settings.reduced));
    expect(storage.getItem('vibebaton.motion')).toBe('reduced');
    expect(document.documentElement.dataset.motion).toBe('reduced');
    await act(async () => {
      window.dispatchEvent(Object.assign(new Event('keydown'), { key: 't', code: 'KeyT', altKey: true }));
    });
    expect(storage.getItem('vibebaton.termLens')).toBe('off');
    expect(find((el) => 'data-term-lens-toggle' in el.attributes).attributes['aria-checked']).toBe('false');
    await click(find((el) => 'data-settings-close' in el.attributes));
    expect(location.hash).toBe('#/blueprint');
    const composer = find((el) => propsOf(el).className === 'guided-brainstorm__input');
    const draft = 'Keep these unsent changes while I check my tools.';
    await act(async () => { (propsOf(composer).onChange as Function)({ currentTarget: { value: draft }, target: { value: draft } }); });
    await click(find((el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.settings.providers));
    expect(location.hash).toBe('#/settings/providers?group=tools');
    const scansBeforeClose = scan.mock.calls.length;
    scan.mockResolvedValue({ scan: readiness, lineup: team });
    await click(find((el) => 'data-settings-close' in el.attributes));
    expect(location.hash).toBe('#/blueprint');
    expect(scan.mock.calls.length).toBeGreaterThan(scansBeforeClose);
    expect(find((el) => propsOf(el).className === 'guided-brainstorm__input')).toBe(composer);
    expect(propsOf(composer).value).toBe(draft);
    expect(collectElements(container, (el) => el.attributes.class?.includes('failure--launch-blocked'))).toHaveLength(0);
  });

  test('data lists device cases and shows workspace and version', async () => {
    setup();
    storage.setItem(SAVED_CASES_KEY, JSON.stringify([goldenCase]));
    const workspace = { path: '/sample', generation: 5 };
    vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue({ ...workspace, is_git_repo: true } as never);
    client.health = { version: '4.2.1' };
    await renderSection('data');
    for (const text of [goldenCase.title, 'This device only', '/sample', '4.2.1', MESSAGES.en.header.localConnected]) expect(container.textContent).toContain(text);
    await click(button(MESSAGES.en.settings.remove));
    expect(JSON.parse(storage.getItem(SAVED_CASES_KEY)!)).toEqual([]);
  });

  test('Assistant mounts the local persona and Save turns primary after an edit', async () => {
    setup('zh');
    props.running = true;
    mockAssistant();
    const profile = { name: '米拉', avatar: 'book', personality: 'concise_engineer' } as const;
    const response = { profile, path_available: true, scope: 'local' } as const;
    const fetchProfile = vi.spyOn(assistantApi, 'fetchProfile').mockResolvedValue(response);
    const putProfile = vi.spyOn(assistantApi, 'putProfile').mockResolvedValue(response);
    const updatePanel = vi.spyOn(assistantStore, 'setProfile').mockImplementation(() => {});
    await renderSection('assistant');
    const nav = find((el) => el.attributes['data-settings-nav'] === 'assistant');
    expect(nav.textContent).toBe(ASSISTANT_STRINGS.zh.title);
    expect(nav.attributes['aria-current']).toBe('page');
    const section = find((el) => el.hasAttribute('data-assistant-settings'));
    expect(section.textContent).toContain(ASSISTANT_STRINGS.zh.settings.localOnly);
    expect(section.textContent).toContain(ASSISTANT_STRINGS.zh.settings.sharedQuota);
    const persona = find((el) => el.hasAttribute('data-persona-settings'));
    expect(section.contains(persona)).toBe(true);
    expect(section.textContent).toContain(SETTINGS_COPY.zh.persona.title);
    expect(fetchProfile).toHaveBeenCalledExactlyOnceWith('zh');
    const primaries = () => collectElements(container, (el) => el.attributes['data-primary'] === 'true');
    expect(primaries()).toHaveLength(0);
    const renamed = { ...profile, name: '小薇' };
    putProfile.mockResolvedValue({ ...response, profile: renamed });
    await act(async () => { (propsOf(find((el) => el.hasAttribute('data-persona-name'))).onChange as (event: object) => void)({ currentTarget: { value: '小薇' } }); });
    await click(primaries()[0]);
    expect(putProfile).toHaveBeenCalledExactlyOnceWith({ ...renamed, traits: {} });
    expect(updatePanel).toHaveBeenCalledExactlyOnceWith(renamed);
    expect(primaries()).toHaveLength(0);
    const cap = find((el) => el.getAttribute('data-assistant-advanced-field') === 'tool_call_cap');
    await act(async () => { (propsOf(cap).onChange as (event: object) => void)({ target: { value: '7' }, currentTarget: { value: '7' } }); });
    expect(primaries()).toHaveLength(1);
  });

  test('keeps local persona settings reachable when assistant configuration fails to load', async () => {
    setup();
    vi.spyOn(assistantApi, 'getConfig').mockRejectedValue(new Error('Configuration unavailable'));
    vi.spyOn(assistantApi, 'getUsage').mockRejectedValue(new Error('Usage unavailable'));
    vi.spyOn(assistantApi, 'fetchProfile').mockResolvedValue({
      profile: { name: 'Mira', avatar: 'default', personality: 'patient_mentor' },
      path_available: true, scope: 'local',
    });
    await renderSection('assistant');
    expect(container.textContent).toContain(MESSAGES.en.settings.layout.loadFailed);
    expect(propsOf(find((el) => el.hasAttribute('data-persona-name'))).value).toBe('Mira');
  });
});

test('client posts an empty JSON object to the notification test endpoint', async () => {
  const result: NotificationsTestResponse = { configured: false, channels: [], reason: 'disabled' };
  const fetchImpl = vi.fn(async () => Response.json(result));
  const client = new BatonApiClient('', fetchImpl);
  client.mode = 'local';
  await expect(client.testNotifications()).resolves.toEqual(result);
  expect(fetchImpl).toHaveBeenCalledWith('/api/notifications/test', expect.objectContaining({ method: 'POST', body: '{}', headers: { 'Content-Type': 'application/json' } }));
});

describe('settings content layout', () => {
  test('rows never shrink below their content, so the embedded pricing table keeps its height', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./SettingsCentre.css', import.meta.url), 'utf8');
    const rule = css.match(/\.settings-content\s*\{([^}]*)\}/)?.[1] ?? '';
    // .pricing-modal sets min-height: 0; in an overflowing grid an auto row would collapse it to nothing.
    expect(rule).toMatch(/grid-auto-rows:\s*max-content/);
  });
});
