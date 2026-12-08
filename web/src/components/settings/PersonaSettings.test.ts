import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import type { AssistantProfile, AssistantProfileResponse } from '../assistant/types';
import { PersonaSettings, type PersonaSettingsClient } from './PersonaSettings';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const PROFILE: AssistantProfile = { name: 'Mira', avatar: 'compass', personality: 'warm_companion' };

const RESPONSE: AssistantProfileResponse = { profile: PROFILE, path_available: true, scope: 'local' };

let roots: Root[] = [];

afterEach(async () => {
  for (const root of roots) await act(async () => root.unmount());
  roots = [];
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function makeClient(overrides: Partial<PersonaSettingsClient> = {}): PersonaSettingsClient {
  return {
    fetchProfile: vi.fn(async () => structuredClone(RESPONSE)),
    putProfile: vi.fn(async (profile: AssistantProfile) => ({
      profile, path_available: true, scope: 'local' as const,
    })),
    ...overrides,
  };
}

interface MountOptions {
  locale?: Locale;
  client?: PersonaSettingsClient;
}

async function mount(options: MountOptions = {}) {
  const doc = new TestDocument();
  const win = Object.assign(new EventTarget(), {
    document: doc,
    HTMLIFrameElement: class {},
    localStorage: { getItem: () => options.locale ?? 'en' },
  });
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', win);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const root = createRoot(container as unknown as HTMLElement);
  roots.push(root);
  const client = options.client ?? makeClient();
  const onToast = vi.fn();
  await act(async () => {
    root.render(createElement(I18nProvider, null, createElement(PersonaSettings, { client, onToast })));
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  return { container, client, onToast };
}

function find(container: TestElement, predicate: (el: TestElement) => boolean, label: string): TestElement {
  const [element] = collectElements(container, predicate);
  assert(element, `Missing ${label}`);
  return element;
}

function byAttribute(container: TestElement, attribute: string, label: string): TestElement {
  return find(container, (el) => el.hasAttribute(attribute), label);
}

async function chooseCustom(container: TestElement) {
  await change(byAttribute(container, 'data-persona-custom-avatar', 'custom tile'), 'custom');
}

function kind(container: TestElement, value: string): TestElement {
  return find(container, (el) => el.getAttribute('data-persona-avatar-kind') === value, `${value} avatar kind`);
}

async function change(target: TestElement, value: string) {
  await act(async () => {
    const handler = propsOf(target).onChange as ((event: { currentTarget: { value: string } }) => void) | undefined;
    assert(handler, 'Missing change handler');
    handler({ currentTarget: { value } });
  });
}

async function click(target: TestElement) {
  await act(async () => {
    target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
}

function primaries(container: TestElement): TestElement[] {
  return collectElements(container, (el) => el.getAttribute('data-primary') === 'true');
}

describe('PersonaSettings', () => {
  test('loads the local persona, its scope badge and the three editors', async () => {
    const { container } = await mount();
    const copy = ASSISTANT_STRINGS.en;

    const section = byAttribute(container, 'data-persona-settings', 'persona block');
    expect(section.getAttribute('aria-labelledby')).toBeTruthy();
    const badge = find(container, (el) => el.getAttribute('data-scope') === 'local', 'scope badge');
    expect(badge.textContent).toBe(copy.settings.localOnly);
    expect(section.textContent).toContain(copy.persona.title);

    expect(propsOf(byAttribute(container, 'data-persona-name', 'name input')).value).toBe('Mira');
    expect(propsOf(byAttribute(container, 'data-persona-recommended-name', 'recommended names')).value)
      .toBe('mira');
    expect(propsOf(byAttribute(container, 'data-persona-personality', 'personality picker')).value)
      .toBe('warm_companion');
    expect(byAttribute(container, 'data-persona-builtin-avatar', 'builtin avatars').tagName).toBe('INPUT');
    // Seven built-in avatars plus the Custom tile fill two rows of four.
    expect(collectElements(container, (el) => el.hasAttribute('data-persona-builtin-avatar'))).toHaveLength(7);
    expect(byAttribute(container, 'data-persona-custom-avatar', 'custom tile').tagName).toBe('INPUT');
    expect(collectElements(container, (el) => el.hasAttribute('data-persona-avatar-kind'))).toHaveLength(0);
    expect(find(container, (el) => el.getAttribute('role') === 'img', 'avatar preview')
      .getAttribute('aria-label')).toBe('Mira');
    expect(primaries(container)).toHaveLength(0);
  });

  test('choosing Custom name clears the recommended name and stays on Custom while typing', async () => {
    const { container } = await mount();
    const picker = () => byAttribute(container, 'data-persona-recommended-name', 'recommended names');
    const custom = find(picker(), (el) => el.tagName === 'OPTION' && el.getAttribute('value') === '', 'custom option');
    expect(custom.hasAttribute('disabled')).toBe(false);

    await change(picker(), '');
    expect(propsOf(byAttribute(container, 'data-persona-name', 'name input')).value).toBe('');
    expect(propsOf(picker()).value).toBe('');

    await change(byAttribute(container, 'data-persona-name', 'name input'), 'Mira');
    expect(propsOf(picker()).value).toBe('');

    await change(picker(), 'atlas');
    expect(propsOf(picker()).value).toBe('atlas');
  });

  test('a recommended name fills the free input and the trimmed persona is saved', async () => {
    const { container, client, onToast } = await mount();
    const copy = ASSISTANT_STRINGS.en;

    await change(byAttribute(container, 'data-persona-recommended-name', 'recommended names'), 'atlas');
    expect(propsOf(byAttribute(container, 'data-persona-name', 'name input')).value).toBe(copy.persona.names.atlas);

    await change(byAttribute(container, 'data-persona-name', 'name input'), '  Atlas  ');
    await change(byAttribute(container, 'data-persona-personality', 'personality picker'), 'concise_engineer');
    await click(byAttribute(container, 'data-persona-save', 'save button'));

    expect(client.putProfile).toHaveBeenCalledOnce();
    expect(client.putProfile).toHaveBeenCalledWith({
      name: 'Atlas',
      avatar: 'compass',
      personality: 'concise_engineer',
    });
    expect(byAttribute(container, 'data-persona-saved', 'saved status').textContent).toBe(copy.persona.saved);
    expect(onToast).toHaveBeenCalledWith(copy.persona.saved, 'ok');
    expect(collectElements(container, (el) => el.hasAttribute('data-persona-error'))).toHaveLength(0);
  });

  test('each avatar kind previews and saves its wire form', async () => {
    const { container, client } = await mount();

    await chooseCustom(container);
    await change(kind(container, 'emoji'), 'emoji');
    const emoji = byAttribute(container, 'data-persona-emoji', 'emoji input');
    await change(emoji, '🦊');
    expect(container.textContent).toContain('🦊');
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(client.putProfile).toHaveBeenLastCalledWith(expect.objectContaining({
      avatar: { kind: 'emoji', value: '🦊' },
    }));

    await change(kind(container, 'initials'), 'initials');
    await change(byAttribute(container, 'data-persona-initials', 'initials input'), '米拉');
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(client.putProfile).toHaveBeenLastCalledWith(expect.objectContaining({
      avatar: { kind: 'initials', value: '米拉' },
    }));

    await change(find(
      container,
      (el) => el.getAttribute('data-persona-builtin-avatar') === 'robot',
      'robot avatar',
    ), 'robot');
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(client.putProfile).toHaveBeenLastCalledWith(expect.objectContaining({ avatar: 'robot' }));
  });

  test('a custom personality is saved as text and a preset as its ID', async () => {
    const { container, client } = await mount();

    await change(byAttribute(container, 'data-persona-personality', 'personality picker'), 'custom');
    await change(
      byAttribute(container, 'data-persona-custom-personality', 'custom personality'),
      'Explain the tradeoffs each time.',
    );
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(client.putProfile).toHaveBeenLastCalledWith(expect.objectContaining({
      personality: 'Explain the tradeoffs each time.',
    }));

    await change(byAttribute(container, 'data-persona-personality', 'personality picker'), 'patient_mentor');
    expect(collectElements(container, (el) => el.hasAttribute('data-persona-custom-personality'))).toHaveLength(0);
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(client.putProfile).toHaveBeenLastCalledWith(expect.objectContaining({
      personality: 'patient_mentor',
    }));
  });

  test('out-of-range fields show the front-end prompts and never reach the backend', async () => {
    const { container, client } = await mount();
    const copy = ASSISTANT_STRINGS.en;
    const name = byAttribute(container, 'data-persona-name', 'name input');

    await change(name, 'x'.repeat(25));
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(byAttribute(container, 'data-persona-error', 'validation error').textContent)
      .toBe(copy.persona.invalidName);
    expect(propsOf(name)['aria-invalid']).toBe(true);

    await change(name, 'Mira');
    await change(byAttribute(container, 'data-persona-personality', 'personality picker'), 'custom');
    await change(
      byAttribute(container, 'data-persona-custom-personality', 'custom personality'),
      'x'.repeat(301),
    );
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(byAttribute(container, 'data-persona-error', 'validation error').textContent)
      .toBe(copy.persona.invalidPersonality);

    await change(byAttribute(container, 'data-persona-personality', 'personality picker'), 'warm_companion');
    await chooseCustom(container);
    await change(kind(container, 'initials'), 'initials');
    await change(byAttribute(container, 'data-persona-initials', 'initials input'), 'ABC');
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(byAttribute(container, 'data-persona-error', 'validation error').textContent)
      .toBe(copy.persona.invalidInitials);

    await change(kind(container, 'emoji'), 'emoji');
    await change(byAttribute(container, 'data-persona-emoji', 'emoji input'), 'ab');
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(byAttribute(container, 'data-persona-error', 'validation error').textContent)
      .toBe(copy.persona.invalidEmoji);
    expect(client.putProfile).not.toHaveBeenCalled();
  });

  test('rejects a dangling joiner in an emoji avatar but saves a complete ZWJ sequence', async () => {
    const { container, client } = await mount();
    const copy = ASSISTANT_STRINGS.en;

    await chooseCustom(container);
    await change(kind(container, 'emoji'), 'emoji');
    const emoji = byAttribute(container, 'data-persona-emoji', 'emoji input');
    await change(emoji, '🦊\u200d');
    await click(byAttribute(container, 'data-persona-save', 'save button'));

    expect(byAttribute(container, 'data-persona-error', 'validation error').textContent)
      .toBe(copy.persona.invalidEmoji);
    expect(propsOf(emoji)['aria-invalid']).toBe(true);
    expect(client.putProfile).not.toHaveBeenCalled();

    await change(emoji, '👩\u200d💻');
    await click(byAttribute(container, 'data-persona-save', 'save button'));

    expect(client.putProfile).toHaveBeenCalledWith(expect.objectContaining({
      avatar: { kind: 'emoji', value: '👩\u200d💻' },
    }));
  });

  test('shows a backend 400 message next to the form', async () => {
    const message = 'name must contain 1 to 24 characters';
    const client = makeClient({
      putProfile: vi.fn(async () => { throw new ApiError(400, message, { code: 'VALIDATION' }); }),
    });
    const { container, onToast } = await mount({ client });

    await click(byAttribute(container, 'data-persona-save', 'save button'));

    expect(byAttribute(container, 'data-persona-error', 'backend error').textContent).toBe(message);
    expect(onToast).toHaveBeenCalledWith(message, 'err');
  });

  test('an unavailable profile path renders the block read-only with the local hint', async () => {
    const client = makeClient({
      fetchProfile: vi.fn(async () => ({ ...structuredClone(RESPONSE), path_available: false })),
    });
    const { container } = await mount({ client });
    const copy = ASSISTANT_STRINGS.en;

    expect(byAttribute(container, 'data-persona-readonly', 'read-only hint').textContent)
      .toBe(copy.errors.PROFILE_PATH_UNAVAILABLE);
    expect(propsOf(byAttribute(container, 'data-persona-name', 'name input')).readOnly).toBe(true);
    expect(propsOf(byAttribute(container, 'data-persona-recommended-name', 'recommended names')).disabled).toBe(true);
    expect(propsOf(byAttribute(container, 'data-persona-save', 'save button')).disabled).toBe(true);
  });

  test('a 409 PROFILE_PATH_UNAVAILABLE switches an open form to read-only', async () => {
    const client = makeClient({
      putProfile: vi.fn(async () => {
        throw new ApiError(409, 'The assistant profile requires a separate file outside the workspace', {
          code: 'PROFILE_PATH_UNAVAILABLE',
        });
      }),
    });
    const { container } = await mount({ client });
    const copy = ASSISTANT_STRINGS.en;

    await click(byAttribute(container, 'data-persona-save', 'save button'));

    expect(byAttribute(container, 'data-persona-readonly', 'read-only hint').textContent)
      .toBe(copy.errors.PROFILE_PATH_UNAVAILABLE);
    expect(collectElements(container, (el) => el.hasAttribute('data-persona-error'))).toHaveLength(0);
    expect(propsOf(byAttribute(container, 'data-persona-save', 'save button')).disabled).toBe(true);
  });

  test('renders the Chinese copy and its validation prompts', async () => {
    const { container } = await mount({ locale: 'zh' });
    const copy = ASSISTANT_STRINGS.zh;

    expect(container.textContent).toContain(copy.settings.localOnly);
    expect(container.textContent).toContain(copy.persona.title);
    await change(byAttribute(container, 'data-persona-name', 'name input'), '');
    await click(byAttribute(container, 'data-persona-save', 'save button'));
    expect(byAttribute(container, 'data-persona-error', 'validation error').textContent)
      .toBe(copy.persona.invalidName);
  });
});

test('the persona styles stack at 375px and use tokens without decorative effects', () => {
  const css = readFileSync(new URL('./PersonaSettings.css', import.meta.url), 'utf8');
  expect(css).toMatch(/@media \(max-width: 375px\)\s*\{[\s\S]*grid-template-columns: minmax\(0, 1fr\);/);
  expect(css).toMatch(/font-size: var\(--fs-(?:badge|meta|body|title|stage)\)/);
  expect(css).not.toMatch(/gradient\(|(?:box|text)-shadow\s*:|drop-shadow\(|#[0-9a-f]{3,8}\b|rgba?\(/i);
});
