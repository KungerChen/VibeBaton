import { act, createElement } from 'react';
import { afterEach, assert, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import type { AssistantProfile } from '../assistant/types';
import { SETTINGS_COPY } from './copy';
import { PersonaSettings, type PersonaSettingsClient } from './PersonaSettings';
import { SettingsDraftsProvider, type SettingsForm } from './settingsDrafts';

const copy = SETTINGS_COPY.en.persona;
const PROFILE: AssistantProfile = { name: 'Mira', avatar: 'compass', personality: 'warm_companion', instructions: 'Reply in Chinese.' };
afterEach(() => { unmountAll(); vi.unstubAllGlobals(); });

async function open(overrides: Partial<PersonaSettingsClient> = {}, available = true) {
  const client: PersonaSettingsClient = {
    fetchProfile: vi.fn(async () => ({ profile: structuredClone(PROFILE), path_available: available, scope: 'local' as const })),
    putProfile: vi.fn(async (profile: AssistantProfile) => ({ profile, path_available: true, scope: 'local' as const })),
    previewProfile: vi.fn(async () => ({ text: 'A **real** reply.', provider: 'team_http', model: 'team-model' })),
    ...overrides,
  };
  const forms = new Map<string, SettingsForm>();
  const onToast = vi.fn();
  const { container } = await mount(createElement(I18nProvider, null, createElement(SettingsDraftsProvider, { value: { forms, changed: () => {} } },
    createElement(PersonaSettings, { client, onToast }))));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const get = (test: (el: TestElement) => boolean, label: string) => { const [el] = collectElements(container, test); assert(el, `Missing ${label}`); return el; };
  const type = (attribute: string, value: string) => act(async () => {
    const event: { currentTarget: { value: string } | null } = { currentTarget: { value } };
    (propsOf(get((el) => el.hasAttribute(attribute), attribute)).onChange as (event: object) => void)(event);
    event.currentTarget = null;
  });
  const style = (value: string) => act(async () => {
    (propsOf(get((el) => el.tagName === 'INPUT' && propsOf(el).value === value, value)).onChange as () => void)();
  });
  const press = (el: TestElement) => act(async () => { el.dispatchEvent(new Event('click', { bubbles: true })); });
  const form = () => [...forms.values()][0] as SettingsForm | undefined;
  const save = async () => { let ok = false; await act(async () => { ok = await form()!.save(); }); return ok; };
  const preview = () => get((el) => el.hasAttribute('data-persona-preview'), 'preview').textContent;
  return { client, container, onToast, get, type, style, press, form, save, preview };
}

test('saves the name, avatar, style and adjustments without touching what Personalization stores', async () => {
  const page = await open();
  expect(page.form()).toBeUndefined();
  await page.type('data-persona-name', ' Nova ');
  await page.press(page.get((el) => el.getAttribute('data-persona-builtin-avatar') === 'robot', 'robot'));
  await page.style('candid_partner');
  const more = collectElements(page.get((el) => el.getAttribute('aria-label') === copy.traits.detail, 'detail'), (el) => el.textContent === copy.levels.more)[0];
  await page.press(more);
  expect(await page.save()).toBe(true);
  expect(page.client.putProfile).toHaveBeenCalledExactlyOnceWith({ name: 'Nova', avatar: 'robot', personality: 'candid_partner', traits: { detail: 'more' } });
  expect(page.form()).toBeUndefined();
});

test('the preview follows the style and every adjustment', async () => {
  const page = await open();
  expect(page.preview()).toContain(copy.samples.warm_companion[0]);
  await page.style('terse_operator');
  expect(page.preview()).toContain(copy.samples.terse_operator[0]);
  expect(page.preview()).not.toContain(copy.extra);
  await page.press(collectElements(page.get((el) => el.getAttribute('aria-label') === copy.traits.detail, 'detail'), (el) => el.textContent === copy.levels.more)[0]);
  expect(page.preview()).toContain(copy.extra);
  await page.press(collectElements(page.get((el) => el.getAttribute('aria-label') === copy.traits.lists, 'lists'), (el) => el.textContent === copy.levels.more)[0]);
  expect(collectElements(page.container, (el) => el.tagName === 'LI').length).toBeGreaterThan(1);
});

test.each([
  ['\u{1F989}', { kind: 'emoji', value: '\u{1F989}' }],
  ['AB', { kind: 'initials', value: 'AB' }],
  ['\u9cb8', { kind: 'initials', value: '\u9cb8' }],
])('typed avatar %s is sent as %o', async (typed, avatar) => {
  const page = await open();
  await page.type('data-persona-text-avatar', typed);
  expect(page.form()?.blocked).toBe(false);
  await page.save();
  expect(page.client.putProfile).toHaveBeenCalledWith(expect.objectContaining({ avatar }));
});

test('values the server would refuse are marked and cannot be saved', async () => {
  const page = await open();
  for (const [attribute, bad, good] of [['data-persona-name', 'x'.repeat(25), 'Nova'], ['data-persona-text-avatar', 'ABC', 'AB']] as const) {
    await page.type(attribute, bad);
    expect(page.form()?.blocked, attribute).toBe(true);
    expect(page.get((el) => el.hasAttribute(attribute), attribute).getAttribute('aria-invalid')).toBe('true');
    await page.type(attribute, good);
    expect(page.form()?.blocked, attribute).toBe(false);
  }
  await page.style('custom');
  expect(page.form()?.blocked).toBe(true);
  await page.type('data-persona-custom-personality', 'Short and calm');
  expect(page.form()?.blocked).toBe(false);
});

test('an unavailable file makes the page read-only, also when a save finds out', async () => {
  const locked = await open({}, false);
  expect(locked.container.textContent).toContain(ASSISTANT_STRINGS.en.errors.PROFILE_PATH_UNAVAILABLE);
  unmountAll();
  const page = await open({ putProfile: vi.fn(async () => { throw new ApiError(409, 'no', { code: 'PROFILE_PATH_UNAVAILABLE' }); }) });
  await page.type('data-persona-name', 'Nova');
  expect(await page.save()).toBe(false);
  expect(page.container.textContent).toContain(ASSISTANT_STRINGS.en.errors.PROFILE_PATH_UNAVAILABLE);
});

test('a custom style is previewed by the current model only after the cost is confirmed, and an edit marks it outdated', async () => {
  const page = await open();
  await page.style('warm_companion');
  expect(page.preview()).not.toContain(copy.generate);
  await page.style('custom');
  await page.type('data-persona-custom-personality', 'Speak like a calm sailor');
  expect(page.preview()).toContain(copy.previewEmpty);
  await page.press(page.get((el) => el.hasAttribute('data-persona-generate'), 'generate'));
  expect(page.preview()).toContain(copy.generateConfirm.replace('{model}', copy.noModel));
  expect(page.client.previewProfile).not.toHaveBeenCalled();
  await page.press(page.get((el) => el.hasAttribute('data-confirm-action'), 'confirm'));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(vi.mocked(page.client.previewProfile).mock.calls[0][0].personality).toBe('Speak like a calm sailor');
  expect(page.preview()).toContain('A real reply.');
  expect(page.preview()).toContain(copy.previewReal.replace('{model}', 'team-model'));
  expect(page.client.putProfile).not.toHaveBeenCalled();
  await page.type('data-persona-custom-personality', 'Speak like a pirate');
  expect(page.preview()).toContain(copy.previewStale);
});
