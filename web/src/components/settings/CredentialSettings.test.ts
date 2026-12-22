import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import type { CredentialStatus } from '../../types/graph';
import { CredentialRows, CredentialSettings } from './CredentialSettings';

const copy = MESSAGES.en.credentials;
let root: Root | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

function initialStatuses(): CredentialStatus[] {
  return [
    { provider_key: 'DEEPSEEK_API_KEY', configured: false, source: 'none', masked: '' },
    { provider_key: 'OPENAI_API_KEY', configured: true, source: 'local_file', masked: 'sk-...abcd' },
    { provider_key: 'GEMINI_API_KEY', configured: true, source: 'env', masked: 'AI...wxyz' },
  ];
}

function fakeClient() {
  let stored = initialStatuses();
  return {
    listCredentials: vi.fn(async () => stored),
    saveCredentials: vi.fn(async (updates: Record<string, string>) => {
      stored = stored.map((status) => status.provider_key in updates ? {
        ...status, configured: !!updates[status.provider_key], source: updates[status.provider_key] ? 'local_file' as const : 'none' as const,
        masked: updates[status.provider_key] ? 'sk-...0000' : '',
      } : status);
      return stored;
    }),
  };
}

async function mount(element: ReturnType<typeof createElement>) {
  const { container, root: mounted } = stubTestDom(createRoot, { locale: 'en', stubGlobal: vi.stubGlobal });
  const testRoot = mounted as unknown as Root;
  root = testRoot;
  await act(async () => testRoot.render(createElement(I18nProvider, null, element)));
  const byAttr = (name: string, key: string) => collectElements(container, (el) => el.getAttribute(name) === key)[0] as TestElement | undefined;
  const click = async (el: TestElement | undefined) => {
    assert(el, 'Missing control');
    await act(async () => (propsOf(el).onClick as (event: object) => void)({}));
  };
  return { container, byAttr, click };
}

describe('CredentialSettings in Settings', () => {
  test('keeps its anchor, one row per stored key, and the same set, replace and clear controls', async () => {
    const client = fakeClient();
    const onToast = vi.fn();
    const { container, byAttr, click } = await mount(createElement(CredentialSettings, { client, onToast }));
    const group = collectElements(container, (el) => el.getAttribute('id') === 'settings-credentials');
    expect(group).toHaveLength(1);
    expect(group[0].textContent).toContain(copy.title);
    expect(byAttr('data-credential-edit', 'DEEPSEEK_API_KEY')?.textContent).toBe(copy.set);
    expect(byAttr('data-credential-edit', 'OPENAI_API_KEY')?.textContent).toBe(copy.replace);
    expect(byAttr('data-credential-clear', 'OPENAI_API_KEY')).toBeDefined();
    // A key from the environment cannot be replaced or cleared here.
    expect(byAttr('data-credential-edit', 'GEMINI_API_KEY')).toBeUndefined();
    expect(container.textContent).toContain(copy.fromEnv);

    // Clearing asks first, says what stops working, and Cancel changes nothing.
    await click(byAttr('data-credential-clear', 'OPENAI_API_KEY'));
    expect(container.textContent).toContain(copy.clearConfirm(copy.keyLabels.OPENAI_API_KEY));
    await click(collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === copy.cancel)[0]);
    expect(client.saveCredentials).not.toHaveBeenCalled();
    await click(byAttr('data-credential-clear', 'OPENAI_API_KEY'));
    await click(byAttr('data-confirm-action', 'true'));
    expect(client.saveCredentials).toHaveBeenCalledExactlyOnceWith({ OPENAI_API_KEY: '' });
    expect(onToast).toHaveBeenCalledExactlyOnceWith(copy.clearedToast, 'ok');
    expect(byAttr('data-credential-edit', 'OPENAI_API_KEY')?.textContent).toBe(copy.set);
  });

  test('says it is loading, offers a retry when the list fails, and recovers', async () => {
    const client = fakeClient();
    let reject!: (cause: Error) => void;
    client.listCredentials.mockReturnValueOnce(new Promise((_, no) => { reject = no; }));
    const { container, byAttr, click } = await mount(createElement(CredentialSettings, { client, onToast: vi.fn() }));
    expect(byAttr('id', 'settings-credentials')?.hasAttribute('data-settings-loading')).toBe(true);
    expect(container.textContent).toContain(MESSAGES.en.settings.layout.loading);
    await act(async () => reject(new Error('offline')));
    const alert = byAttr('role', 'alert');
    expect(alert?.textContent).toBe(MESSAGES.en.settings.layout.loadFailed);
    await click(byAttr('data-settings-retry', 'true'));
    expect(client.listCredentials).toHaveBeenCalledTimes(2);
    expect(byAttr('data-credential-edit', 'DEEPSEEK_API_KEY')).toBeDefined();
    expect(byAttr('role', 'alert')).toBeUndefined();
  });

  test('puts the OpenCode credential only in its dedicated settings slot with the original shared status', async () => {
    const client = fakeClient();
    const openCode: CredentialStatus = { provider_key: 'OPENCODE_API_KEY', configured: true, source: 'env', masked: '****go' };
    client.listCredentials.mockResolvedValueOnce([...initialStatuses(), openCode]);
    const onToast = vi.fn();
    const { container } = await mount(createElement(CredentialSettings, {
      client,
      onToast,
      renderOpenCode: (credentials) => createElement('div', { 'data-open-code-slot': 'true' },
        createElement(CredentialRows, { ...credentials, onToast, keys: ['OPENCODE_API_KEY'] })),
    }));
    const slot = collectElements(container, (el) => el.hasAttribute('data-open-code-slot'))[0];
    expect(slot.textContent).toContain('OPENCODE_API_KEY');
    expect(slot.textContent).toContain(copy.fromEnv);
    expect(container.textContent.match(/OPENCODE_API_KEY/g)).toHaveLength(1);
    expect(collectElements(slot, (el) => el.hasAttribute('data-credential-edit') || el.hasAttribute('data-credential-clear'))).toHaveLength(0);
  });
});

describe('CredentialRows', () => {
  test('calls onSaved after a successful save, not after a failed one, and carries no anchor', async () => {
    const client = fakeClient();
    const onToast = vi.fn();
    const onSaved = vi.fn();
    let statuses = initialStatuses();
    const { container, byAttr, click } = await mount(createElement(CredentialRows, {
      client, onToast, onSaved, statuses, onStatuses: (next: CredentialStatus[]) => { statuses = next; },
    }));
    expect(collectElements(container, (el) => el.getAttribute('id') === 'settings-credentials')).toHaveLength(0);

    await click(byAttr('data-credential-edit', 'DEEPSEEK_API_KEY'));
    const input = byAttr('data-credential-input', 'DEEPSEEK_API_KEY');
    assert(input, 'Missing key input');
    expect(propsOf(input).type).toBe('password');
    await act(async () => (propsOf(input).onChange as (event: object) => void)({ currentTarget: { value: 'sk-new' } }));
    const [form] = collectElements(container, (el) => el.tagName === 'FORM');
    await act(async () => (propsOf(form).onSubmit as (event: object) => void)({ preventDefault() {} }));
    expect(client.saveCredentials).toHaveBeenCalledExactlyOnceWith({ DEEPSEEK_API_KEY: 'sk-new' });
    expect(statuses.find((status) => status.provider_key === 'DEEPSEEK_API_KEY')?.configured).toBe(true);
    expect(onSaved).toHaveBeenCalledOnce();

    client.saveCredentials.mockRejectedValueOnce(new Error('LOCAL_DESKTOP_ONLY'));
    await click(byAttr('data-credential-clear', 'OPENAI_API_KEY'));
    await click(byAttr('data-confirm-action', 'true'));
    expect(onToast).toHaveBeenLastCalledWith('LOCAL_DESKTOP_ONLY', 'err');
    expect(onSaved).toHaveBeenCalledOnce();
  });

  test('renders the same rows as the Settings group, without its heading', () => {
    vi.stubGlobal('window', { localStorage: { getItem: () => 'en' } });
    const html = renderToStaticMarkup(createElement(I18nProvider, null, createElement(CredentialRows, {
      client: fakeClient(), onToast: vi.fn(), statuses: initialStatuses(), onStatuses: vi.fn(),
    })));
    expect(html).toContain(`${copy.savedAs} sk-...abcd`);
    expect(html).toContain(copy.notSet);
    expect(html).not.toContain(copy.title);
    expect(html).not.toContain('value="sk');
  });
});
