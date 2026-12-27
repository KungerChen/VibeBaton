import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import { isLoopbackHostname, normalizePairingCode, RemoteLoginView, type RemoteLoginViewProps } from './RemoteLoginView';

const copy = MESSAGES.en.guided.remoteAccess;

function props(overrides: Partial<RemoteLoginViewProps> = {}): RemoteLoginViewProps {
  return {
    client: {
      loginRemote: vi.fn().mockResolvedValue({ authenticated: true }),
      transportAllowed: true,
      desktopLoginFailed: false,
    },
    locale: 'en',
    onChangeLocale: vi.fn(),
    onAuthenticated: vi.fn(),
    ...overrides,
  };
}

function renderAt(hostname: string, overrides: Partial<RemoteLoginViewProps> = {}): string {
  vi.stubGlobal('window', {
    location: { hostname, pathname: '/', search: '', hash: '' },
    history: { state: null, replaceState: vi.fn() },
  });
  return renderToStaticMarkup(createElement(RemoteLoginView, props(overrides)));
}

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('isLoopbackHostname', () => {
  test.each(['127.0.0.1', 'localhost', '[::1]', '::1', 'localhost.', '127.0.0.1.'])('accepts %s as this computer', (hostname) => {
    expect(isLoopbackHostname(hostname)).toBe(true);
  });

  test.each(['192.168.1.20', 'baton.example.com', 'localhost.example.com', '127.0.0.2', ''])(
    'rejects %s', (hostname) => {
      expect(isLoopbackHostname(hostname)).toBe(false);
    },
  );
});

describe('RemoteLoginView desktop hint', () => {
  test.each(['127.0.0.1', 'localhost', '[::1]', '::1'])(
    'shows how to reopen the desktop window when opened from %s', (hostname) => {
      const html = renderAt(hostname);
      expect(html).toContain('data-desktop-use-here="true"');
      expect(html).toContain(copy.desktopUseHereTitle);
      expect(html).toContain(copy.desktopUseHereBody);
      expect(html.indexOf(copy.desktopUseHereTitle)).toBeLessThan(html.indexOf('remote-login__input'));
      expect(html).not.toContain(copy.desktopCodeExpired);
    },
  );

  test.each(['192.168.1.20', 'baton.example.com'])('is absent when opened from %s', (hostname) => {
    const html = renderAt(hostname);
    expect(html).not.toContain('data-desktop-use-here');
    expect(html).not.toContain(copy.desktopUseHereTitle);
    expect(html).not.toContain(copy.desktopUseHereBody);
    expect(html).not.toContain(copy.desktopCodeExpired);
  });

  test('explains an expired desktop code when the desktop login failed', () => {
    const client = { ...props().client, desktopLoginFailed: true };
    const failed = renderAt('127.0.0.1', { client });
    expect(failed).toContain(copy.desktopCodeExpired);
    expect(renderAt('127.0.0.1')).not.toContain(copy.desktopCodeExpired);
  });
});

describe('RemoteLoginView pairing code', () => {
  const invalid = new ApiError(401, 'wrong', { code: 'INVALID_PAIRING_CODE' });
  const limited = new ApiError(429, 'slow down', { code: 'AUTH_RATE_LIMITED', retry_after_sec: 3 });

  async function open(loginRemote = vi.fn().mockResolvedValue({ authenticated: true }), search = '') {
    vi.useFakeTimers();
    const selection = { selectionStart: 0, selectionEnd: 0, select: vi.fn(), setSelectionRange: vi.fn() };
    const given = props({ client: { loginRemote, transportAllowed: true, desktopLoginFailed: false } });
    const { container, render } = await mount(createElement(RemoteLoginView, given), {
      setup: ({ doc, win }) => {
        const create = doc.createElement.bind(doc);
        // input-otp adds a style tag unless it finds its own, and the test document has no head for it.
        Object.assign(doc, { getElementById: () => ({}), createElement: (tag: string) => Object.assign(create(tag), selection) });
        Object.assign(win, {
          location: new URL(`http://192.168.1.20/${search}`),
          history: { state: null, replaceState: vi.fn() },
        });
      },
    });
    const input = container.find('input')!;
    const fire = (name: string, event: object) => act(async () => { (propsOf(input)[name] as (event: object) => void)(event); });
    return {
      ...selection, loginRemote, input, fire,
      type: (value: string) => fire('onChange', { currentTarget: { value }, preventDefault() {} }),
      code: () => container.querySelectorAll('.remote-login__group').map((group) => group.textContent).join('-'),
      error: () => container.querySelectorAll('.remote-login__error')[0],
      disabled: () => [input, container.find('button', (el) => propsOf(el).type === 'submit')!].map((el) => el.hasAttribute('disabled')),
      useChinese: () => render(createElement(RemoteLoginView, { ...given, locale: 'zh' })),
      tick: () => act(async () => { vi.advanceTimersByTime(1000); }),
    };
  }

  test.each([
    'K7Q2-M9XD-4RTE', ' k7q2 m9xd 4rte\n', 'One-time code: K7Q2-M9XD-4RTE, expires in 5m', 'http://100.64.0.2:7860/?pair=K7Q2-M9XD-4RTE',
    'https://seasonal-deck-organisms-sf.example.com/?pair=K7Q2-M9XD-4RTE',
  ])('finds the code in %j', (text) => {
    expect(normalizePairingCode(text)).toBe('K7Q2M9XD4RTE');
  });

  test('shows capitals in groups of four, takes nothing but letters and digits, and submits at the twelfth', async () => {
    const view = await open();
    await view.type('k7q2m9xd4rt');
    await view.type('k7q2m9xd4rt-');
    expect(view.code()).toBe('K7Q2-M9XD-4RT');
    expect(view.disabled()).toEqual([false, true]);
    expect(view.loginRemote).not.toHaveBeenCalled();
    await view.type('k7q2m9xd4rte');
    expect(view.loginRemote).toHaveBeenCalledExactlyOnceWith('k7q2m9xd4rte', expect.any(String));
  });

  test('a pinyin keyboard spells the code with separators, which stay until it is done', async () => {
    const view = await open();
    const value = () => propsOf(view.input).value;
    await view.fire('onCompositionStart', { currentTarget: view.input });
    for (const spelled of ['k', "k'q", "k'q'm"]) await view.type(spelled);
    expect(value()).toBe("k'q'm");
    expect(view.code()).toBe('KQM--');
    await view.fire('onCompositionEnd', { currentTarget: { value: 'kqm' } });
    expect(value()).toBe('kqm');
    expect(view.setSelectionRange).not.toHaveBeenCalled();
  });

  test('a character deleted from the middle is filled in where it was', async () => {
    const view = await open();
    // What the browser does: it changes the text and leaves the caret there. The library selects a neighbour next.
    const edit = async (value: string, selectionStart: number) => {
      await view.fire('onInput', { currentTarget: { value, selectionStart } });
      await view.type(value);
    };
    const press = (data: string, selectionStart: number, selectionEnd: number) =>
      view.fire('onBeforeInput', { currentTarget: Object.assign(view.input, { selectionStart, selectionEnd }), data });
    await press('k', 0, 0);
    await edit('k7qqm9', 6);
    await edit('k7qm9', 2);
    // Leaving the input and coming back, to compare the code with the one on the desktop, does not lose the place.
    await view.fire('onFocus', { currentTarget: view.input });
    expect(view.setSelectionRange.mock.lastCall).toEqual([2, 2]);
    view.setSelectionRange.mockClear();
    await press('r', 1, 2);
    await edit('k7rqm9', 3);
    await press('s', 3, 4);
    expect(view.setSelectionRange.mock.calls).toEqual([[2, 2], [3, 3]]);
    // What the user selects is replaced, and the arrow keys leave the gap behind.
    await press('t', 0, 6);
    await view.fire('onKeyDown', { key: 'ArrowLeft' });
    await press('t', 2, 3);
    expect(view.setSelectionRange).toHaveBeenCalledTimes(2);
  });

  test('a whole code replaces what is there, pasted or typed out by a phone keyboard', async () => {
    const view = await open(vi.fn().mockRejectedValue(invalid));
    await view.type('ab');
    const paste = Object.assign(new Event('paste', { bubbles: true, cancelable: true }), { clipboardData: { getData: () => 'k7q2-m9xd-4rte' } });
    await act(async () => { view.input.dispatchEvent(paste); });
    expect(paste.defaultPrevented).toBe(true);
    expect(view.code()).toBe('K7Q2-M9XD-4RTE');
    await view.fire('onBeforeInput', { currentTarget: view.input, data: 'WXYZ-6789-ABCD', preventDefault() {}, stopPropagation() {} });
    expect(view.code()).toBe('WXYZ-6789-ABCD');
    const typed = vi.fn();
    for (const data of [' ', '-', '\r']) await view.fire('onBeforeInput', { currentTarget: view.input, data, preventDefault: typed });
    expect(typed).toHaveBeenCalledTimes(2);
    expect(view.loginRemote.mock.calls.map(([code]) => code)).toEqual(['K7Q2M9XD4RTE', 'WXYZ6789ABCD']);
  });

  test('a rejected link keeps its code, marked and selected, until something else is typed', async () => {
    const view = await open(vi.fn().mockRejectedValue(invalid), '?pair=WXYZ-6789-ABCD');
    expect(view.code()).toBe('WXYZ-6789-ABCD');
    expect(view.error().textContent).toBe(copy.invalidCode);
    expect(view.input.getAttribute('aria-invalid')).toBe('true');
    expect(view.input.getAttribute('aria-describedby')).toBe(view.error().getAttribute('id'));
    expect(view.select).toHaveBeenCalledOnce();
    await view.fire('onFocus', { currentTarget: view.input });
    expect(view.select).toHaveBeenCalledTimes(2);
    await view.useChinese();
    expect(view.error().textContent).toBe(MESSAGES.zh.guided.remoteAccess.invalidCode);
    await view.type('k');
    expect(view.error()).toBeUndefined();
    expect(view.input.hasAttribute('aria-invalid')).toBe(false);
  });

  test('a rate limit counts down by the clock, is read aloud once, and then lets go', async () => {
    const view = await open(vi.fn().mockRejectedValue(limited));
    await view.type('k7q2m9xd4rte');
    const shown = () => view.error().childNodes.map((node) => node.textContent);
    expect(shown()).toEqual([copy.rateLimited(3), copy.rateLimited(3)]);
    await view.tick();
    expect(shown()).toEqual([copy.rateLimited(3), copy.rateLimited(2)]);
    expect(view.disabled()).toEqual([true, true]);
    // The phone slept through the rest.
    vi.setSystemTime(Date.now() + 60_000);
    await view.tick();
    expect(view.error()).toBeUndefined();
    expect(view.disabled()).toEqual([false, false]);
    expect(view.code()).toBe('K7Q2-M9XD-4RTE');
    expect(view.select).toHaveBeenCalledOnce();
  });

  test('a code that was turned down is still marked wrong after the wait', async () => {
    const view = await open(vi.fn().mockRejectedValue(new ApiError(429, 'slow down', { ...limited.data, code: 'AUTH_RATE_LIMITED', code_rejected: true })));
    await view.type('k7q2m9xd4rte');
    expect(view.input.hasAttribute('aria-invalid')).toBe(false);
    vi.setSystemTime(Date.now() + 60_000);
    await view.tick();
    expect(view.error().textContent).toBe(copy.invalidCode);
    expect(view.input.getAttribute('aria-invalid')).toBe('true');
  });

  test('a tap picks the filled slot under it', async () => {
    const view = await open();
    await view.type('k7q2m');
    const slots = view.input.closest('.remote-login__input')!.querySelectorAll('.remote-login__slot');
    slots.forEach((slot, index) => { slot.rect = { ...slot.rect, left: index * 20, right: index * 20 + 20, top: 0, bottom: 36 }; });
    for (const [clientX, clientY] of [[45, 10], [130, 10], [45, -10]]) {
      await view.fire('onClick', { currentTarget: view.input, clientX, clientY });
    }
    expect(view.setSelectionRange.mock.calls).toEqual([[2, 3]]);
  });

  test('IME composition does not premature-submit and commits a 12-char code once', async () => {
    let resolveLogin!: (value: { authenticated: boolean }) => void;
    const loginRemote = vi.fn().mockImplementation(() => new Promise<{ authenticated: boolean }>((resolve) => {
      resolveLogin = resolve;
    }));
    const view = await open(loginRemote);

    await view.fire('onCompositionStart', { currentTarget: view.input });
    await view.type("k'7'q'2'm'9'x'd'4'r't'e");
    expect(loginRemote).not.toHaveBeenCalled();

    await view.fire('onCompositionEnd', { currentTarget: { value: 'k7q2m9xd4rte' } });
    // Even if a browser fires a trailing onChange right after compositionEnd, loginRemote is called only once.
    await view.type('k7q2m9xd4rte');
    expect(loginRemote).toHaveBeenCalledExactlyOnceWith('k7q2m9xd4rte', expect.any(String));

    await act(async () => { resolveLogin({ authenticated: true }); });
  });

  test('concurrent rapid submits invoke loginRemote only once while in flight', async () => {
    let rejectFirst!: (err: unknown) => void;
    const loginRemote = vi.fn()
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectFirst = reject; }))
      .mockResolvedValueOnce({ authenticated: true });
    const view = await open(loginRemote);
    const form = view.input.closest('form')!;
    const submitForm = () => (propsOf(form).onSubmit as (event: { preventDefault(): void }) => void)({ preventDefault() {} });

    await view.type('k7q2m9xd4rt');
    // Fire 12th char auto-submit and a synchronous form submit in the same act before React re-renders busy=true.
    await act(async () => {
      (propsOf(view.input).onChange as (event: object) => void)({ currentTarget: { value: 'k7q2m9xd4rte' }, preventDefault() {} });
      submitForm();
    });
    expect(loginRemote).toHaveBeenCalledTimes(1);

    // After the first request finishes, a retry submit is allowed again.
    await act(async () => { rejectFirst(invalid); });
    await act(async () => { submitForm(); });
    expect(loginRemote).toHaveBeenCalledTimes(2);
  });
});
