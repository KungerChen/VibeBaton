import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, expect, test, vi } from 'vitest';
import { BatonApiClient, type RolesConfigResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { parseHash, type SettingsSection } from '../../lib/hashRoute';
import { dispatchLanding, setLandingNavigator, setLandingNotifier } from '../../lib/locationLanding';
import { STUDIO_LOCATIONS } from '../../lib/locations.gen';
import { collectElements, TestDocument, type TestElement } from '../../testSupport/reactDom';
import type { PricingStatusResponse } from '../../types/graph';
import { assistantApi } from '../assistant/api';
import { BUILTIN_MODEL_CATALOG } from '../guided/GuidedSetupStep';
import { SETTINGS_ENTRIES } from './searchIndex';
import { pickSetting } from './settingsEntry';
import { SettingsCentre, type SettingsCentreProps } from './SettingsCentre';
import { LANDING_IDS, landingElementId } from './SettingsLayout';

const ROLES: RolesConfigResponse = {
  config_path: '/project/baton.toml', budget_profile: 'balanced', model_catalog: [], providers: {}, roles: {},
};

const PRICING: PricingStatusResponse = {
  models: [],
  custom_path: '',
  cache: {
    path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24, auto_sync: false, source_url: '',
  },
};

const DOM_IDS: Readonly<Record<SettingsSection, readonly string[]>> = {
  preferences: ['settings-storage', 'settings-sound'],
  appearance: ['settings-appearance', 'settings-motion'],
  providers: ['settings-tools', 'settings-credentials'],
  assistant: ['settings-model', 'settings-persona'],
  personalization: ['settings-instructions', 'settings-expression', 'settings-reading', 'settings-memory'],
  workflow: ['settings-roles', 'settings-automatic', 'settings-lineups', 'settings-run-policy', 'settings-limits', 'settings-diagnosis', 'settings-worktree-presets'],
  notifications: ['settings-alert-events', 'settings-permission', 'settings-quiet-hours'],
  remote: [],
  data: ['settings-desktop', 'settings-cases', 'settings-advanced', 'settings-about'],
};

const navigate = vi.fn();
let root: Root | undefined;

afterEach(async () => {
  dispatchLanding({ view: 'none' }, { local: true, onLab: false });
  if (root) await act(async () => root?.unmount());
  root = undefined;
  setLandingNavigator();
  setLandingNotifier();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

interface Mounted {
  client: BatonApiClient;
  container: TestElement;
  onClose: SettingsCentreProps['onClose'];
  window: { location: { hash: string }; history: { state: unknown } };
  findId(id: string): TestElement[];
  render(section: SettingsSection): Promise<void>;
}

function setup({ roles = Promise.resolve(ROLES) }: { roles?: Promise<RolesConfigResponse> } = {}): Mounted {
  const document = new TestDocument();
  const container = document.createElement('div');
  document.body.appendChild(container);
  const stored = new Map<string, string>([['vibebaton.locale', 'en']]);
  const storage = {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => { stored.set(key, value); },
    removeItem: (key: string) => { stored.delete(key); },
  };
  const windowStub = Object.assign(new EventTarget(), {
    document,
    HTMLIFrameElement: class {},
    localStorage: storage,
    location: { hash: '' },
    history: { state: { marker: 'settings' }, replaceState: vi.fn() },
  });
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', windowStub);
  vi.stubGlobal('localStorage', storage);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  Object.defineProperty(document, 'getElementById', {
    configurable: true,
    value: (id: string) => collectElements(container, (el) => el.getAttribute('id') === id)[0] ?? null,
  });

  const client = new BatonApiClient();
  client.mode = 'local';
  vi.spyOn(client, 'getStudioSettings').mockResolvedValue({ cli_scan_cache_minutes: 60 });
  vi.spyOn(client, 'getNotificationSettings').mockResolvedValue({
    enabled: true, quiet_hours_start: '22:00', quiet_hours_end: '08:00', quiet_hours_timezone: '',
  } as never);
  vi.spyOn(client, 'getRegressionSettings').mockResolvedValue({ platform: 'linux', enabled: true, can_disable: false });
  vi.spyOn(client, 'getRolesConfig').mockReturnValue(roles);
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {} } as never);
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'getPricing').mockResolvedValue(PRICING);
  vi.spyOn(client, 'getDiagnosisConfig').mockResolvedValue({
    auto_on_failure: true, auto_apply: false, config_path: ROLES.config_path,
  });
  vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue({ path: '/project', is_git_repo: true, has_commits: true } as never);
  vi.spyOn(client, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [], tags: [] } as never);
  vi.spyOn(client, 'getRoles').mockResolvedValue({ providers: {} } as never);
  vi.spyOn(client, 'scanCliRegistry').mockResolvedValue({
    scan: { drivers: [], http_api_keys_present: [], scanned_at: 1 }, lineup: null,
  } as never);
  vi.spyOn(client, 'doctorRole').mockResolvedValue({ ok: true } as never);
  // The credentials editor (merged from main) carries the settings-credentials anchor once its list loads.
  vi.spyOn(client, 'listCredentials').mockResolvedValue([
    { provider_key: 'OPENAI_API_KEY', configured: false, source: 'none', masked: '' },
  ]);
  vi.spyOn(assistantApi, 'getConfig').mockResolvedValue({
    mode: 'default',
    cli: { provider: '', model: '', effort: null },
    api: { source: 'custom', base_url: '', model: '', effort: null, headers: {} },
    probes: {},
    api_key_masked: '',
    advanced: {
      context_window_tokens: 128_000, compact_ratio: 0.8, tool_call_cap: 50,
      max_message_chars: 100_000, session_idle_hours: 24,
    },
  });
  vi.spyOn(assistantApi, 'getModels').mockResolvedValue({
    source: 'custom', providers: [], readiness: [], models: [], allow_manual: true, clis: [],
  });
  vi.spyOn(assistantApi, 'getUsage').mockResolvedValue({
    calls: 0, tokens: 0, reported_cost_usd: 0, unreported_calls: 0,
  });
  vi.spyOn(assistantApi, 'fetchProfile').mockResolvedValue({
    profile: { name: 'Mira', avatar: 'default', personality: 'patient_mentor' },
    path_available: true, scope: 'local',
  });

  const props: SettingsCentreProps = {
    section: 'preferences', client, mode: 'local', permission: 'default', lineup: null,
    pricingWrite: { current: null }, onToast: vi.fn(), onNavigate: vi.fn(), onClose: vi.fn(), requestPermission: vi.fn(),
  };
  root = createRoot(container as unknown as HTMLElement);
  const render = (section: SettingsSection) => act(async () => {
    root!.render(createElement(I18nProvider, null, createElement(SettingsCentre, { ...props, section })));
    // Let each section's cached reads and effects commit.
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  const findId = (id: string) => collectElements(container, (el) => el.getAttribute('id') === id);
  return {
    client,
    container,
    onClose: props.onClose,
    window: windowStub,
    findId,
    render,
  };
}

test('landing ids cover exactly the routable settings sub-locations', () => {
  const expected = STUDIO_LOCATIONS
    .filter(({ id, route, kind }) => id.startsWith('settings.') && route !== null && kind !== 'page')
    .map(({ id }) => id);
  expect(expected).toHaveLength(27);
  expect([...LANDING_IDS]).toEqual(expected);
  expect(LANDING_IDS.filter((id) => id !== 'settings.data.pricing').map(landingElementId))
    .toEqual(expect.arrayContaining(Object.values(DOM_IDS).flat()));
  expect(Object.values(DOM_IDS).flat()).toHaveLength(expected.length - 1);
  expect(landingElementId('settings.data.pricing')).toBe('settings-pricing');
});

test('every group landing id is rendered as a section by its settings section', async () => {
  const mounted = setup();
  for (const [section, ids] of Object.entries(DOM_IDS) as [SettingsSection, readonly string[]][]) {
    await mounted.render(section);
    for (const id of ids) {
      const [target] = mounted.findId(id);
      assert(target, `Missing #${id} in ${section}`);
      expect(target.tagName).toBe('SECTION');
    }
  }
});

test('project groups stay pending until the config commits, then scroll and highlight', async () => {
  let resolveRoles!: (value: RolesConfigResponse) => void;
  const roles = new Promise<RolesConfigResponse>((resolve) => { resolveRoles = resolve; });
  const mounted = setup({ roles });
  setLandingNavigator(navigate);
  setLandingNotifier(vi.fn());
  await mounted.render('workflow');

  const hash = '#/settings/project?group=run-policy';
  mounted.window.location.hash = hash;
  const route = parseHash(hash);
  await act(async () => { dispatchLanding(route, { local: true, onLab: false }); });

  const [loading] = mounted.findId('settings-roles');
  assert(loading, 'Missing the loading group');
  expect(mounted.findId('settings-run-policy')).toHaveLength(0);
  expect(loading.attributes['data-settings-loading']).toBe('true');
  expect(loading.hasAttribute('data-location-highlight')).toBe(false);
  expect(navigate).not.toHaveBeenCalled();

  resolveRoles(ROLES);
  await act(async () => {
    await roles;
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

  const [target] = mounted.findId('settings-run-policy');
  assert(target, 'Missing the run-policy group after the config loaded');
  expect(target.hasAttribute('data-settings-loading')).toBe(false);
  expect(target.attributes['data-location-highlight']).toBe('true');
  expect(navigate).toHaveBeenCalledExactlyOnceWith(
    { view: 'settings', section: 'workflow' },
    { replace: true, state: { marker: 'settings' } },
  );
});

test('a credentials landing waits for the late credentials list, then scrolls and highlights', async () => {
  const mounted = setup();
  let resolveList!: (rows: Awaited<ReturnType<typeof mounted.client.listCredentials>>) => void;
  vi.mocked(mounted.client.listCredentials).mockReturnValue(new Promise((resolve) => { resolveList = resolve; }));
  setLandingNavigator(navigate);
  setLandingNotifier(vi.fn());
  await mounted.render('providers');
  expect(mounted.findId('settings-credentials')[0]?.hasAttribute('data-settings-loading')).toBe(true);

  mounted.window.location.hash = '#/settings/providers?group=credentials';
  await act(async () => { dispatchLanding(parseHash(mounted.window.location.hash), { local: true, onLab: false }); });
  expect(navigate).not.toHaveBeenCalled();

  await act(async () => {
    resolveList([{ provider_key: 'OPENAI_API_KEY', configured: false, source: 'none', masked: '' }]);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  const [target] = mounted.findId('settings-credentials');
  assert(target, 'Missing the credentials group after the list loaded');
  expect(target.attributes['data-location-highlight']).toBe('true');
  expect(navigate).toHaveBeenCalledOnce();
});

test('a searched setting marks its own row, not the whole group', async () => {
  const mounted = setup();
  setLandingNavigator(navigate);
  setLandingNotifier(vi.fn());
  await mounted.render('appearance');

  const theme = SETTINGS_ENTRIES.find(({ id }) => id === 'settings.preferences.appearance.0');
  assert(theme, 'Missing the theme entry');
  pickSetting(theme);
  mounted.window.location.hash = '#/settings/appearance?group=appearance';
  await act(async () => { dispatchLanding(parseHash(mounted.window.location.hash), { local: true, onLab: false }); });

  const marked = () => collectElements(mounted.container, (el) => el.hasAttribute('data-location-highlight'));
  expect(marked()).toHaveLength(1);
  expect(marked()[0].getAttribute('class')).toBe('settings-item');
  expect(marked()[0].textContent).toContain(theme.label.en);

  // The next plain link to the group marks the group again: the choice was used up.
  await act(async () => { dispatchLanding(parseHash(mounted.window.location.hash), { local: true, onLab: false }); });
  expect(marked().map((el) => el.getAttribute('id'))).toContain('settings-appearance');
});

test('each key is typed once: the assistant key with the custom provider, the others in the provider cards', async () => {
  const mounted = setup();
  vi.mocked(mounted.client.listCredentials).mockResolvedValue(
    ['OPENAI_API_KEY', 'VIBEBATON_ASSISTANT_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN']
      .map((provider_key) => ({ provider_key, configured: false, source: 'none' as const, masked: '' })),
  );
  await mounted.render('providers');
  const edits = collectElements(mounted.container, (el) => el.hasAttribute('data-credential-edit')).map((el) => el.getAttribute('data-credential-edit'));
  expect(edits.sort()).toEqual(['CLAUDE_CODE_OAUTH_TOKEN', 'OPENAI_API_KEY']);
  expect(collectElements(mounted.container, (el) => el.getAttribute('data-custom-field') === 'key')).toHaveLength(1);
});

test('a diagnosis landing stays pending after the config request fails', async () => {
  const mounted = setup();
  vi.mocked(mounted.client.getDiagnosisConfig).mockRejectedValue(new Error('Config unavailable'));
  setLandingNavigator(navigate);
  await mounted.render('workflow');

  const [target] = mounted.findId('settings-diagnosis');
  assert(target, 'Missing the diagnosis group');
  expect(collectElements(target, (el) => el.getAttribute('role') === 'alert')).toHaveLength(1);

  mounted.window.location.hash = '#/settings/project?group=diagnosis';
  const route = parseHash(mounted.window.location.hash);
  await act(async () => { dispatchLanding(route, { local: true, onLab: false }); });

  expect(target.hasAttribute('data-location-highlight')).toBe(false);
  expect(navigate).not.toHaveBeenCalled();
});

test('model pricing opens the existing dialog and settles the landing with settings still open', async () => {
  const mounted = setup();
  setLandingNavigator(navigate);
  setLandingNotifier(vi.fn());
  await mounted.render('workflow');

  const [opener] = collectElements(mounted.container, (el) => el.hasAttribute('data-open-pricing'));
  assert(opener, 'Missing the pricing opener');
  const click = vi.fn();
  (opener as unknown as { click(): void }).click = click;

  mounted.window.location.hash = '#/settings/data?dialog=pricing';
  const route = parseHash(mounted.window.location.hash);
  await act(async () => { dispatchLanding(route, { local: true, onLab: false }); });
  await act(async () => { await vi.dynamicImportSettled(); });

  const [pricing] = mounted.findId('settings-pricing');
  assert(pricing, 'Missing the pricing dialog after the landing');
  expect(pricing.getAttribute('class')).toContain('pricing-modal');
  expect(pricing.getAttribute('data-location-highlight')).toBe('true');
  expect(click).not.toHaveBeenCalled();
  expect(mounted.onClose).not.toHaveBeenCalled();
  expect(navigate).toHaveBeenCalledExactlyOnceWith(
    { view: 'settings', section: 'workflow' },
    { replace: true, state: { marker: 'settings' } },
  );
});

test('holdInView cancels previous observers, listeners, and timer on a second landing and on unmount', async () => {
  const resizeObservers: { observe: ReturnType<typeof vi.fn>; disconnect: ReturnType<typeof vi.fn> }[] = [];
  const mutationObservers: { observe: ReturnType<typeof vi.fn>; disconnect: ReturnType<typeof vi.fn> }[] = [];
  class FakeResizeObserver {
    observe = vi.fn();
    disconnect = vi.fn();
    constructor() { resizeObservers.push(this); }
  }
  class FakeMutationObserver {
    observe = vi.fn();
    disconnect = vi.fn();
    constructor() { mutationObservers.push(this); }
  }

  const mounted = setup();
  vi.stubGlobal('ResizeObserver', FakeResizeObserver);
  vi.stubGlobal('MutationObserver', FakeMutationObserver);
  const setTimeoutSpy = vi.spyOn(globalThis, 'setTimeout');
  const clearTimeoutSpy = vi.spyOn(globalThis, 'clearTimeout');
  setLandingNavigator(navigate);
  setLandingNotifier(vi.fn());
  await mounted.render('appearance');

  const [pane] = collectElements(mounted.container, (el) => el.getAttribute('class')?.split(' ').includes('settings-content') ?? false);
  assert(pane, 'Missing .settings-content pane');
  Object.defineProperty(pane, 'children', {
    configurable: true,
    get: () => pane.childNodes.filter((node) => node.nodeType === 1),
  });
  const removeListenerSpy = vi.spyOn(pane, 'removeEventListener');
  resizeObservers.length = 0;
  mutationObservers.length = 0;
  setTimeoutSpy.mockClear();
  clearTimeoutSpy.mockClear();

  const holdTimers = () => setTimeoutSpy.mock.calls
    .map(([, delay], idx) => (delay === 6_000 ? setTimeoutSpy.mock.results[idx]?.value : undefined))
    .filter((id) => id !== undefined);

  mounted.window.location.hash = '#/settings/appearance?group=appearance';
  await act(async () => { dispatchLanding(parseHash(mounted.window.location.hash), { local: true, onLab: false }); });
  expect(resizeObservers).toHaveLength(1);
  expect(mutationObservers).toHaveLength(1);
  expect(resizeObservers[0].disconnect).not.toHaveBeenCalled();
  expect(mutationObservers[0].disconnect).not.toHaveBeenCalled();
  expect(holdTimers()).toHaveLength(1);
  const [firstTimer] = holdTimers();

  // A second landing cancels the first hold instead of stacking competing observers.
  mounted.window.location.hash = '#/settings/appearance?group=motion';
  await act(async () => { dispatchLanding(parseHash(mounted.window.location.hash), { local: true, onLab: false }); });
  expect(resizeObservers).toHaveLength(2);
  expect(mutationObservers).toHaveLength(2);
  expect(resizeObservers[0].disconnect).toHaveBeenCalledTimes(1);
  expect(mutationObservers[0].disconnect).toHaveBeenCalledTimes(1);
  expect(resizeObservers[1].disconnect).not.toHaveBeenCalled();
  expect(mutationObservers[1].disconnect).not.toHaveBeenCalled();
  expect(removeListenerSpy).toHaveBeenCalledTimes(4);
  expect(clearTimeoutSpy).toHaveBeenCalledWith(firstTimer);
  expect(holdTimers()).toHaveLength(2);
  const [, secondTimer] = holdTimers();

  // Unmounting SettingsContent cleans up the remaining active hold.
  await act(async () => { root?.unmount(); });
  root = undefined;
  expect(resizeObservers[1].disconnect).toHaveBeenCalledTimes(1);
  expect(mutationObservers[1].disconnect).toHaveBeenCalledTimes(1);
  expect(removeListenerSpy).toHaveBeenCalledTimes(8);
  expect(clearTimeoutSpy).toHaveBeenCalledWith(secondTimer);
});

test('holdInView guards when MutationObserver is unavailable', async () => {
  class FakeResizeObserver {
    observe = vi.fn();
    disconnect = vi.fn();
  }
  const mounted = setup();
  vi.stubGlobal('ResizeObserver', FakeResizeObserver);
  vi.stubGlobal('MutationObserver', undefined);
  setLandingNavigator(navigate);
  setLandingNotifier(vi.fn());
  await mounted.render('appearance');

  mounted.window.location.hash = '#/settings/appearance?group=appearance';
  await act(async () => { dispatchLanding(parseHash(mounted.window.location.hash), { local: true, onLab: false }); });
  const [target] = mounted.findId('settings-appearance');
  assert(target, 'Missing #settings-appearance');
  expect(target.getAttribute('data-location-highlight')).toBe('true');
});
