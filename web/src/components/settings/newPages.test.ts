import { act, createElement, type ReactElement } from 'react';
import { afterEach, assert, expect, test, vi } from 'vitest';
import type { StudioStorage } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { ThemeProvider } from '../../theme';
import { EXPRESSION_STYLE_KEY } from '../../lib/expressionStyle';
import { applyFonts, readFonts, saveFonts } from '../../lib/fonts';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { AssistantConfig } from '../assistant/types';
import { SETTINGS_COPY } from './copy';
import { CustomProvider, useCustomProvider, type CustomProviderClient } from './CustomProvider';
import { General } from './General';
import { Personalization } from './Personalization';
import { SettingsDraftsProvider, type SettingsForm } from './settingsDrafts';

afterEach(() => { unmountAll(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

async function open(element: ReactElement) {
  const forms = new Map<string, SettingsForm>();
  const { container } = await mount(createElement(I18nProvider, null,
    createElement(SettingsDraftsProvider, { value: { forms, changed: () => {} } }, element)));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const find = (test: (el: TestElement) => boolean) => { const [el] = collectElements(container, test); assert(el, 'Missing control'); return el; };
  const has = (name: string, value?: string) => (el: TestElement) => value === undefined ? el.hasAttribute(name) : el.getAttribute(name) === value;
  const press = (el: TestElement) => act(async () => {
    el.dispatchEvent(new Event('click', { bubbles: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  const type = (el: TestElement, value: string) => act(async () => {
    const event: { currentTarget: { value: string } | null } = { currentTarget: { value } };
    (propsOf(el).onChange as (event: object) => void)(event);
    // React clears currentTarget after the handler, before deferred state updates run.
    event.currentTarget = null;
  });
  return { container, forms, find, has, press, type };
}

test('General sets the default project, and moves the data folder only after confirming', async () => {
  const copy = SETTINGS_COPY.en.storage;
  let state: StudioStorage = { default_workspace: null, data_dir: '/home/.vibebaton', is_default_data_dir: true, pending_data_dir: null };
  const client = {
    getStudioStorage: vi.fn(async () => state), getWorkspaceInfo: vi.fn(async () => ({ path: '/work/app' })),
    pickFolder: vi.fn(async () => ({ path: '/disk/data' })), openDataFolder: vi.fn(),
    updateStudioStorage: vi.fn(async (change: { default_workspace?: string | null; data_dir?: string | null }) => {
      state = 'data_dir' in change ? { ...state, pending_data_dir: change.data_dir! } : { ...state, default_workspace: change.default_workspace! };
      return state;
    }),
  };
  const page = await open(createElement(General, { client: client as never, local: true, onToast: vi.fn() }));
  await page.press(page.find(page.has('data-use-current-project')));
  expect(client.updateStudioStorage).toHaveBeenCalledExactlyOnceWith({ default_workspace: '/work/app' });
  expect(page.find(page.has('data-default-project')).textContent).toBe('/work/app');

  await page.press(page.find(page.has('data-move-data')));
  expect(client.updateStudioStorage).toHaveBeenCalledOnce();
  const dialog = page.container.ownerDocument.body;
  expect(dialog.textContent).toContain(copy.moveBody);
  await page.press(collectElements(dialog, page.has('data-confirm-move'))[0]);
  expect(client.updateStudioStorage).toHaveBeenLastCalledWith({ data_dir: '/disk/data' });
  expect(page.container.textContent).toContain(copy.pending);
  expect(propsOf(page.find(page.has('data-move-data'))).disabled).toBe(true);
});

test('font names cannot carry CSS, and the standard size leaves the page alone', () => {
  const stored = new Map<string, string>();
  vi.stubGlobal('localStorage', { getItem: (key: string) => stored.get(key) ?? null, setItem: (key: string, value: string) => stored.set(key, value) });
  const style = { setProperty: vi.fn(), removeProperty: vi.fn() };
  vi.stubGlobal('document', { documentElement: { style } });
  saveFonts({ ui: 'Inter"; } body { display: none', code: '', size: 'large' });
  expect(readFonts().ui).not.toMatch(/["';{}]/);
  expect(style.setProperty).toHaveBeenCalledWith('--fs-meta', '0.84375rem');
  stored.set('vibebaton.fonts', '{"size":"huge"}');
  applyFonts();
  expect(style.removeProperty).toHaveBeenCalledWith('--fs-body');
});

const profile = { name: 'Mira', avatar: 'compass' as const, personality: 'warm_companion' };
function assistant(memoryInjectChars = 3_000) {
  return {
    fetchProfile: vi.fn(async () => ({ profile, path_available: true, scope: 'local' as const })),
    putProfile: vi.fn(async (next: object) => ({ profile: next, path_available: true, scope: 'local' as const })),
    getConfig: vi.fn(async () => ({ advanced: { memoryInjectChars } })), updateConfig: vi.fn(async (update: object) => update),
    fetchMemory: vi.fn(async () => ({ items: [{ id: 'm1' }], workspace: { path: '/work/app', generation: 1 } })),
  };
}

test('Personalization saves instructions together with the stored persona and turns memory off and on', async () => {
  const client = assistant();
  const page = await open(createElement(Personalization, { local: true, client: client as never, onToast: vi.fn() }));
  await page.type(page.find(page.has('data-instruction', 'instructions')), ' Reply in Chinese. ');
  await act(async () => { await [...page.forms.values()][0].save(); });
  expect(client.putProfile).toHaveBeenCalledExactlyOnceWith({ ...profile, call_me: '', about_me: '', instructions: 'Reply in Chinese.' });
  await page.type(page.find(page.has('data-instruction', 'about_me')), 'x'.repeat(501));
  expect([...page.forms.values()][0].blocked).toBe(true);
  await page.press(page.find(page.has('data-use-memory')));
  expect(client.updateConfig).toHaveBeenLastCalledWith({ advanced: { memoryInjectChars: 0 } });
  await page.press(page.find(page.has('data-use-memory')));
  expect(client.updateConfig).toHaveBeenLastCalledWith({ advanced: { memoryInjectChars: 3_000 } });
});

test('a sign-off style sets all three writing options, and an older mix stays until one is chosen', async () => {
  const page = await open(createElement(Personalization, { local: false, client: assistant() as never, onToast: vi.fn() }));
  const radio = (value: string) => page.find((el) => el.tagName === 'INPUT' && propsOf(el).value === value);
  expect(propsOf(radio('standard')).checked).toBe(true);
  expect(page.container.textContent).not.toContain(SETTINGS_COPY.en.signoff.legacy);
  await act(async () => { (propsOf(radio('audit')).onChange as () => void)(); });
  expect(JSON.parse(window.localStorage.getItem(EXPRESSION_STYLE_KEY)!)).toEqual({ tone: 'strict', clarity: 'technical', structure: 'detailed' });
  expect(page.find(page.has('data-signoff-preview')).textContent).toContain('[M1-T1]');
  window.localStorage.setItem(EXPRESSION_STYLE_KEY, JSON.stringify({ tone: 'friendly', clarity: 'plain', structure: 'bullets' }));
  await act(async () => { window.dispatchEvent(new Event('vibebaton:expression-style-change')); });
  expect(propsOf(radio('legacy')).checked).toBe(true);
});

test('the custom provider keeps its key write-only, and removing it releases the assistant', async () => {
  const custom = { base_url: 'https://api.example.com/v1', headers: { 'X-Org': 'demo' }, models: [] };
  let config = { mode: 'api', api: { source: 'custom' }, custom, api_key_masked: '****1234' } as unknown as AssistantConfig;
  const client = {
    getConfig: vi.fn(async () => config), updateConfig: vi.fn(async (update: object) => (config = { ...config, ...update } as AssistantConfig)),
    getModels: vi.fn(async () => ({ providers: [{ name: 'custom', models: [{ id: 'a' }, { id: 'b' }] }] })),
  } as unknown as CustomProviderClient;
  function Card() { return createElement(CustomProvider, { provider: useCustomProvider(client), onToast: vi.fn() }); }
  const page = await open(createElement(Card));
  expect(page.container.textContent).toContain('2 models');
  const field = (name: string) => page.find(page.has('data-custom-field', name));
  expect(propsOf(field('key'))).toMatchObject({ type: 'password', autoComplete: 'off', value: '' });
  expect(page.container.textContent).not.toContain('1234');
  await page.type(field('base_url'), 'not an address');
  expect([...page.forms.values()][0].blocked).toBe(true);
  await page.type(field('base_url'), 'https://new.example.com/v1');
  await page.type(field('key'), 'fixture-key');
  await act(async () => { await [...page.forms.values()][0].save(); });
  expect(client.updateConfig).toHaveBeenCalledExactlyOnceWith({ api_key: 'fixture-key', custom: { ...custom, base_url: 'https://new.example.com/v1' } });
  expect(propsOf(field('key')).value).toBe('');
  await page.press(page.find((el) => el.tagName === 'BUTTON' && el.textContent === SETTINGS_COPY.en.providers.remove));
  await page.press(page.find(page.has('data-confirm-action', 'true')));
  expect(client.updateConfig).toHaveBeenLastCalledWith({ custom: { base_url: '', headers: {}, models: [] }, api_key: '', mode: 'default' });
});

test('following the system theme reacts to it until a theme is chosen by hand', async () => {
  const { Appearance } = await import('./Appearance');
  let changed: () => void = () => {};
  const system = { matches: true, addEventListener: (_: string, listener: () => void) => { changed = listener; }, removeEventListener: () => { changed = () => {}; } };
  const page = await open(createElement(ThemeProvider, null, createElement(Appearance)));
  Object.assign(window, { matchMedia: () => system });
  Object.assign(document, { querySelectorAll: () => [] });
  const theme = (label: string) => page.find((el) => el.getAttribute('role') === 'radio' && el.textContent === label);
  await page.press(theme('System'));
  expect(document.documentElement.dataset.theme).toBe('light');
  system.matches = false;
  await act(async () => changed());
  expect(document.documentElement.dataset.theme).toBe('dark');
  expect(theme('System').getAttribute('aria-checked')).toBe('true');
  await page.press(theme('Light'));
  expect(theme('System').getAttribute('aria-checked')).toBe('false');
});
