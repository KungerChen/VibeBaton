import { act, createElement, useState } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { CredentialStatus, CredentialVerifyResult } from '../../types/graph';
import { CredentialRows } from './CredentialSettings';

const copy = MESSAGES.en.credentials;

afterEach(() => {
  unmountAll();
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

async function mountCredentials(element: ReturnType<typeof createElement>) {
  const { container } = await mount(createElement(I18nProvider, null, element), { locale: 'en' });
  const byAttr = (name: string, key: string) => collectElements(container, (el) => el.getAttribute(name) === key)[0] as TestElement | undefined;
  const click = async (el: TestElement | undefined) => {
    assert(el, 'Missing control');
    await act(async () => (propsOf(el).onClick as (event: object) => void)({}));
  };
  return { container, byAttr, click };
}

describe('CredentialRows', () => {
  test('sets, replaces and clears a key, asking before it clears', async () => {
    const client = fakeClient();
    const onToast = vi.fn();
    function Rows() {
      const [statuses, setStatuses] = useState(initialStatuses);
      return createElement(CredentialRows, { client, onToast, statuses, onStatuses: setStatuses });
    }
    const { container, byAttr, click } = await mountCredentials(createElement(Rows));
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

  test('calls onSaved after a successful save, not after a failed one, and carries no anchor', async () => {
    const client = fakeClient();
    const onToast = vi.fn();
    const onSaved = vi.fn();
    let statuses = initialStatuses();
    const { container, byAttr, click } = await mountCredentials(createElement(CredentialRows, {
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

  test('ignores stale verify results after clearing or replacing a key, while keeping fresh checks working', async () => {
    const pending: { resolve(result: CredentialVerifyResult): void; reject(error: Error): void }[] = [];
    const client = {
      ...fakeClient(),
      verifyCredential: vi.fn((key: string) => new Promise<CredentialVerifyResult>((resolve, reject) => {
        pending.push({ resolve, reject });
        void key;
      })),
    };
    const onToast = vi.fn();
    function Rows() {
      const [statuses, setStatuses] = useState(initialStatuses);
      return createElement(CredentialRows, { client, onToast, statuses, onStatuses: setStatuses });
    }
    const { container, byAttr, click } = await mountCredentials(createElement(Rows));

    // Normal control: verifying a key shows the verdict once it resolves.
    await click(byAttr('data-credential-check', 'OPENAI_API_KEY'));
    expect(byAttr('data-credential-check', 'OPENAI_API_KEY')?.textContent).toBe(copy.checking);
    await act(async () => {
      pending[0].resolve({
        provider_key: 'OPENAI_API_KEY', status: 'valid', http_status: 200, endpoint: 'https://api.openai.com', reason: '',
      });
    });
    expect(byAttr('data-credential-verdict', 'valid')).toBeDefined();
    expect(byAttr('data-credential-check', 'OPENAI_API_KEY')?.textContent).toBe(copy.check);

    // Start a check, then clear the key before the check settles.
    await click(byAttr('data-credential-check', 'OPENAI_API_KEY'));
    expect(byAttr('data-credential-check', 'OPENAI_API_KEY')?.textContent).toBe(copy.checking);
    await click(byAttr('data-credential-clear', 'OPENAI_API_KEY'));
    await click(byAttr('data-confirm-action', 'true'));
    // Late resolution from the cleared key must not write back a stale verdict.
    await act(async () => {
      pending[1].resolve({
        provider_key: 'OPENAI_API_KEY', status: 'invalid', http_status: 401, endpoint: 'https://api.openai.com', reason: 'bad key',
      });
    });
    expect(byAttr('data-credential-verdict', 'invalid')).toBeUndefined();
    expect(byAttr('data-credential-verdict', 'valid')).toBeUndefined();

    // Set a replacement key, start a check, replace again, then start a new check.
    await click(byAttr('data-credential-edit', 'OPENAI_API_KEY'));
    const input1 = byAttr('data-credential-input', 'OPENAI_API_KEY');
    assert(input1, 'Missing key input');
    await act(async () => (propsOf(input1).onChange as (event: object) => void)({ currentTarget: { value: 'sk-v1' } }));
    const [form1] = collectElements(container, (el) => el.tagName === 'FORM');
    await act(async () => (propsOf(form1).onSubmit as (event: object) => void)({ preventDefault() {} }));

    await click(byAttr('data-credential-check', 'OPENAI_API_KEY'));
    expect(byAttr('data-credential-check', 'OPENAI_API_KEY')?.textContent).toBe(copy.checking);

    // Replace while check #2 is still in flight; checking state must clear so a new check can start.
    await click(byAttr('data-credential-edit', 'OPENAI_API_KEY'));
    const input2 = byAttr('data-credential-input', 'OPENAI_API_KEY');
    assert(input2, 'Missing replacement key input');
    await act(async () => (propsOf(input2).onChange as (event: object) => void)({ currentTarget: { value: 'sk-v2' } }));
    const [form2] = collectElements(container, (el) => el.tagName === 'FORM');
    await act(async () => (propsOf(form2).onSubmit as (event: object) => void)({ preventDefault() {} }));

    await click(byAttr('data-credential-check', 'OPENAI_API_KEY'));
    expect(byAttr('data-credential-check', 'OPENAI_API_KEY')?.textContent).toBe(copy.checking);

    // Stale check #2 settles while check #3 is in flight: must neither write stale verdict nor clear checking.
    await act(async () => {
      pending[2].resolve({
        provider_key: 'OPENAI_API_KEY', status: 'invalid', http_status: 401, endpoint: 'https://api.openai.com', reason: 'stale',
      });
    });
    expect(byAttr('data-credential-verdict', 'invalid')).toBeUndefined();
    expect(byAttr('data-credential-check', 'OPENAI_API_KEY')?.textContent).toBe(copy.checking);

    // Fresh check #3 resolves and updates the verdict cleanly.
    await act(async () => {
      pending[3].resolve({
        provider_key: 'OPENAI_API_KEY', status: 'valid', http_status: 200, endpoint: 'https://api.openai.com', reason: '',
      });
    });
    expect(byAttr('data-credential-verdict', 'valid')).toBeDefined();
    expect(byAttr('data-credential-check', 'OPENAI_API_KEY')?.textContent).toBe(copy.check);
  });
});
