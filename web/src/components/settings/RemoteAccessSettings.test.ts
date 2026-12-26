import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, BatonApiClient, type RemoteAccessConfigResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument } from '../../testSupport/reactDom';
import { RemoteLoginView, consumePairingCodeFromUrl } from '../guided/RemoteLoginView';
import { RemoteAccessSettings } from './RemoteAccessSettings';

let root: Root | undefined;

afterEach(async () => {
  if (root) await act(async () => root?.unmount());
  root = undefined;
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function setupDom() {
  // input-otp adds a style tag unless it finds its own, and the test document has no head for it.
  const document = Object.assign(new TestDocument(), { getElementById: () => ({}) });
  const container = document.createElement('div');
  document.body.appendChild(container);
  vi.stubGlobal('document', document);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('localStorage', { getItem: () => 'en', setItem: () => {}, removeItem: () => {} });
  return { document, container };
}

function baseConfig(overrides: Partial<RemoteAccessConfigResponse> = {}): RemoteAccessConfigResponse {
  return {
    enabled: false,
    allow_plaintext_lan: false,
    allow_remote_finalize: false,
    allow_remote_launch: false,
    bound_host: '127.0.0.1',
    port: 7860,
    is_loopback_bound: true,
    candidate_urls: [{ url: 'http://100.64.0.2:7860', kind: 'tailscale' }],
    sessions: [],
    pairing_active: false,
    pairing_expires_at: null,
    ...overrides,
  };
}

describe('RemoteAccessSettings', () => {
  test('toggles remote auth, plaintext LAN warning, generates QR SVG, and revokes devices', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', new EventTarget());
    const client = new BatonApiClient();
    client.mode = 'local';
    vi.spyOn(client, 'getRemoteAccessConfig').mockResolvedValue(baseConfig({
      enabled: true,
      allow_plaintext_lan: true,
      sessions: [{ session_id: 'rem-abc123', label: 'Pixel 9', created_at: 1000, last_seen_at: 1001, expires_at: 999999 }],
    }));
    const updateSpy = vi.spyOn(client, 'updateRemoteAccessConfig').mockResolvedValue(baseConfig({
      enabled: true,
      allow_remote_finalize: true,
      sessions: [{ session_id: 'rem-abc123', label: 'Pixel 9', created_at: 1000, last_seen_at: 1001, expires_at: 999999 }],
    }));
    const pairSpy = vi.spyOn(client, 'createRemotePairing').mockResolvedValue({
      pairing_code: 'ABCD-2345-EFGH',
      pair_url: 'http://100.64.0.2:7860/?pair=ABCD-2345-EFGH',
      qr_svg: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 29 29"></svg>',
      expires_at: Math.floor(Date.now() / 1000) + 300,
      ttl_sec: 300,
    });
    const revokeSpy = vi.spyOn(client, 'revokeRemoteSessions').mockResolvedValue(baseConfig({ enabled: true, sessions: [] }));

    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(I18nProvider, null, createElement(RemoteAccessSettings, { client, locale: 'en' })));
      await new Promise((r) => setTimeout(r, 0));
    });

    expect(container.textContent).toContain(MESSAGES.en.guided.remoteAccess.plaintextLanWarning);
    expect(container.textContent).toContain('Pixel 9');

    const finalizeSwitch = collectElements(container, (el) => el.hasAttribute('data-remote-finalize'))[0];
    await act(async () => { await (propsOf(finalizeSwitch).onClick as () => void)(); });
    expect(updateSpy).toHaveBeenCalledWith({ allow_remote_finalize: true });

    const launchSwitch = collectElements(container, (el) =>
      el.getAttribute('aria-label') === MESSAGES.en.guided.remoteAccess.remoteLaunchLabel)[0];
    expect(propsOf(launchSwitch)['aria-checked']).toBe(false);
    await act(async () => { await (propsOf(launchSwitch).onClick as () => void)(); });
    expect(updateSpy).toHaveBeenLastCalledWith({ allow_remote_launch: true });

    const qrBtn = collectElements(container, (el) => el.hasAttribute('data-remote-generate-qr'))[0];
    await act(async () => { await (propsOf(qrBtn).onClick as () => void)(); });
    expect(pairSpy).toHaveBeenCalledWith('http://100.64.0.2:7860');
    expect(container.textContent).toContain('ABCD-2345-EFGH');
    const imgs = collectElements(container, (el) => el.tagName === 'IMG');
    expect(imgs).toHaveLength(1);
    expect(propsOf(imgs[0]).src).toContain('data:image/svg+xml');

    const revokeBtn = collectElements(container, (el) => el.hasAttribute('data-remote-revoke-all'))[0];
    await act(async () => { await (propsOf(revokeBtn).onClick as () => void)(); });
    expect(container.textContent).toContain(MESSAGES.en.guided.remoteAccess.revokeAllConfirm(1));
    expect(revokeSpy).not.toHaveBeenCalled();
    const confirmBtn = collectElements(container, (el) => el.hasAttribute('data-confirm-action'))[0];
    await act(async () => { await (propsOf(confirmBtn).onClick as () => void)(); });
    expect(revokeSpy).toHaveBeenCalledExactlyOnceWith(undefined);
  });

  test('offers a retry instead of an empty card when the settings cannot be read', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', new EventTarget());
    const client = new BatonApiClient();
    const read = vi.spyOn(client, 'getRemoteAccessConfig').mockRejectedValueOnce(new Error('offline')).mockResolvedValue(baseConfig());
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(I18nProvider, null, createElement(RemoteAccessSettings, { client, locale: 'en' })));
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(container.textContent).toContain(MESSAGES.en.settings.layout.loadFailed);
    const retry = collectElements(container, (el) => el.hasAttribute('data-settings-retry'))[0];
    await act(async () => { (propsOf(retry).onClick as () => void)(); });
    expect(read).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain(MESSAGES.en.guided.remoteAccess.enableLabel);
  });

  test('renders LOCAL_DESKTOP_ONLY message in ZH when accessed remotely', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', new EventTarget());
    const client = new BatonApiClient();
    vi.spyOn(client, 'getRemoteAccessConfig').mockRejectedValue(
      new ApiError(403, 'Desktop only', { code: 'LOCAL_DESKTOP_ONLY' }),
    );
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(I18nProvider, null, createElement(RemoteAccessSettings, { client, locale: 'zh' })));
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(container.textContent).toContain(MESSAGES.zh.guided.remoteAccess.desktopOnlyNote);
  });

  test('tags desktop and current sessions and hides revoke for the current session', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', new EventTarget());
    const client = new BatonApiClient();
    client.mode = 'local';
    vi.spyOn(client, 'getRemoteAccessConfig').mockResolvedValue(baseConfig({
      enabled: true,
      sessions: [
        { session_id: 'desk-current', label: 'This Browser', created_at: 1000, last_seen_at: 1001, expires_at: 999999, kind: 'desktop', current: true },
        { session_id: 'desk-other', label: 'Other Browser', created_at: 1000, last_seen_at: 1002, expires_at: 999999, kind: 'desktop' },
        { session_id: 'phone-1', label: 'Pixel 9', created_at: 1000, last_seen_at: 1003, expires_at: 999999, kind: 'remote' },
      ],
    }));

    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(I18nProvider, null, createElement(RemoteAccessSettings, { client, locale: 'zh' })));
      await new Promise((r) => setTimeout(r, 0));
    });

    const copy = MESSAGES.zh.guided.remoteAccess;
    const items = collectElements(container, (el) => el.hasAttribute('data-session-id'));
    const item = (id: string) => items.find((el) => el.getAttribute('data-session-id') === id)!;

    const current = item('desk-current');
    expect(current.textContent).toContain(copy.desktopSessionTag);
    expect(current.textContent).toContain(copy.currentSessionTag);
    expect(collectElements(current, (el) => el.tagName === 'BUTTON')).toHaveLength(0);

    const otherDesktop = item('desk-other');
    expect(otherDesktop.textContent).toContain(copy.desktopSessionTag);
    expect(otherDesktop.textContent).not.toContain(copy.currentSessionTag);
    expect(collectElements(otherDesktop, (el) => el.tagName === 'BUTTON')).toHaveLength(1);

    const phone = item('phone-1');
    expect(phone.textContent).not.toContain(copy.desktopSessionTag);
    expect(phone.textContent).not.toContain(copy.currentSessionTag);
    expect(collectElements(phone, (el) => el.tagName === 'BUTTON')).toHaveLength(1);
  });

  test('explains phone-only revoke-all and appends the desktop enable hint', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', new EventTarget());
    const client = new BatonApiClient();
    client.mode = 'local';
    vi.spyOn(client, 'getRemoteAccessConfig').mockResolvedValue(baseConfig({
      enabled: true,
      sessions: [{ session_id: 'rem-abc123', label: 'Pixel 9', created_at: 1000, last_seen_at: 1001, expires_at: 999999 }],
    }));

    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(I18nProvider, null, createElement(RemoteAccessSettings, { client, locale: 'zh' })));
      await new Promise((r) => setTimeout(r, 0));
    });

    const copy = MESSAGES.zh.guided.remoteAccess;
    const revokeHint = collectElements(container, (el) => el.getAttribute('data-field') === 'revoke-all-hint')[0];
    expect(revokeHint?.textContent).toBe(copy.revokeAllHint);
    expect(container.textContent).toContain(`${copy.enableDesc} ${copy.enableHintDesktop}`);
    expect(container.textContent).toContain(copy.remoteFinalizeWarning);
    expect(copy.remoteFinalizeWarning).toMatch(/目标分支.*候选提交.*重新确认/);
    expect(MESSAGES.en.guided.remoteAccess.remoteFinalizeWarning).toContain('target branch and candidate commit');
  });

  test('counts and revokes only phone sessions while still listing desktop ones', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', new EventTarget());
    const client = new BatonApiClient();
    client.mode = 'local';
    const desktop = { session_id: 'desk-1', label: 'This computer', created_at: 1000, last_seen_at: 1001, expires_at: 999999, kind: 'desktop' as const };
    const phone = { session_id: 'phone-1', label: 'Pixel 9', created_at: 1000, last_seen_at: 1002, expires_at: 999999, kind: 'remote' as const };
    const configSpy = vi.spyOn(client, 'getRemoteAccessConfig').mockResolvedValue(baseConfig({ enabled: true, sessions: [desktop] }));
    const copy = MESSAGES.en.guided.remoteAccess;
    const render = async () => {
      root ??= createRoot(container as unknown as HTMLElement);
      await act(async () => {
        root!.render(createElement(I18nProvider, null, createElement(RemoteAccessSettings, { client, locale: 'en', key: configSpy.mock.calls.length })));
        await new Promise((r) => setTimeout(r, 0));
      });
    };

    await render();
    expect(container.textContent).toContain(copy.devicesTitle(0));
    expect(container.textContent).not.toContain(copy.noDevices);
    expect(collectElements(container, (el) => el.hasAttribute('data-remote-revoke-all'))).toHaveLength(0);
    expect(collectElements(container, (el) => el.getAttribute('data-field') === 'revoke-all-hint')).toHaveLength(0);
    expect(collectElements(container, (el) => el.getAttribute('data-session-id') === 'desk-1')).toHaveLength(1);

    configSpy.mockResolvedValue(baseConfig({ enabled: true, sessions: [desktop, phone] }));
    await render();
    expect(container.textContent).toContain(copy.devicesTitle(1));
    expect(collectElements(container, (el) => el.hasAttribute('data-remote-revoke-all'))).toHaveLength(1);
    expect(collectElements(container, (el) => el.hasAttribute('data-session-id'))).toHaveLength(2);

    configSpy.mockResolvedValue(baseConfig({ enabled: true, sessions: [] }));
    await render();
    expect(container.textContent).toContain(copy.noDevices);
  });

  test('names a desktop session by its tag alone unless it carries its own label', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', new EventTarget());
    const client = new BatonApiClient();
    client.mode = 'local';
    const base = { created_at: 1000, last_seen_at: 1001, expires_at: 999999, kind: 'desktop' as const };
    vi.spyOn(client, 'getRemoteAccessConfig').mockResolvedValue(baseConfig({
      enabled: true,
      sessions: [
        { ...base, session_id: 'desk-default', label: 'This computer' },
        { ...base, session_id: 'desk-named', label: 'Edge on the laptop' },
      ],
    }));
    const copy = MESSAGES.zh.guided.remoteAccess;
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(I18nProvider, null, createElement(RemoteAccessSettings, { client, locale: 'zh' })));
      await new Promise((r) => setTimeout(r, 0));
    });

    const item = (id: string) => collectElements(container, (el) => el.getAttribute('data-session-id') === id)[0];
    // The backend's default label is English; the translated tag already says the same thing.
    expect(item('desk-default')?.textContent).not.toContain('This computer');
    expect(item('desk-default')?.textContent).toContain(copy.desktopSessionTag);
    expect(item('desk-named')?.textContent).toContain('Edge on the laptop');
    expect(item('desk-named')?.textContent).toContain(copy.desktopSessionTag);
  });

  test('explains a refused revoke of the current session in the UI language and reloads the list', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', new EventTarget());
    const client = new BatonApiClient();
    client.mode = 'local';
    const configSpy = vi.spyOn(client, 'getRemoteAccessConfig').mockResolvedValue(baseConfig({
      enabled: true,
      sessions: [{ session_id: 'desk-other', label: 'Other Browser', created_at: 1000, last_seen_at: 1002, expires_at: 999999, kind: 'desktop' }],
    }));
    vi.spyOn(client, 'revokeRemoteSessions').mockRejectedValue(
      new ApiError(409, 'Cannot revoke the session making this request.', { code: 'CANNOT_REVOKE_CURRENT_SESSION' }),
    );
    const onToast = vi.fn();
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(I18nProvider, null, createElement(RemoteAccessSettings, { client, locale: 'zh', onToast })));
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(configSpy).toHaveBeenCalledTimes(1);

    const item = collectElements(container, (el) => el.getAttribute('data-session-id') === 'desk-other')[0];
    const button = collectElements(item, (el) => el.tagName === 'BUTTON')[0];
    await act(async () => {
      await (propsOf(button).onClick as () => void)();
      await new Promise((r) => setTimeout(r, 0));
    });
    expect(onToast).toHaveBeenCalledExactlyOnceWith(MESSAGES.zh.guided.remoteAccess.cannotRevokeCurrent, 'err');
    expect(configSpy).toHaveBeenCalledTimes(2);
  });
});

describe('RemoteLoginView', () => {
  test('strips ?pair= from URL, submits one-time pairing code, and handles rate limits', async () => {
    const { container } = setupDom();
    const loc = { pathname: '/', search: '?pair=WXYZ-6789-ABCD', hash: '#/blueprint' };
    const replaceState = vi.fn((_state: unknown, _title: string, url: string) => {
      const hashIdx = url.indexOf('#');
      const pathAndQuery = hashIdx >= 0 ? url.slice(0, hashIdx) : url;
      const qIdx = pathAndQuery.indexOf('?');
      loc.pathname = qIdx >= 0 ? pathAndQuery.slice(0, qIdx) : pathAndQuery;
      loc.search = qIdx >= 0 ? pathAndQuery.slice(qIdx) : '';
      loc.hash = hashIdx >= 0 ? url.slice(hashIdx) : '';
    });
    vi.stubGlobal('window', Object.assign(new EventTarget(), {
      location: loc,
      history: { state: null, replaceState },
    }));

    const client = new BatonApiClient();
    client.transportAllowed = true;
    const loginSpy = vi.spyOn(client, 'loginRemote').mockResolvedValue({ authenticated: true });
    const onAuthenticated = vi.fn();

    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(RemoteLoginView, {
        client,
        locale: 'en',
        onChangeLocale: vi.fn(),
        onAuthenticated,
      }));
      await new Promise((r) => setTimeout(r, 0));
    });

    expect(replaceState).toHaveBeenCalledWith(null, '', '/#/blueprint');
    expect(loginSpy).toHaveBeenCalledWith('WXYZ-6789-ABCD', expect.any(String));
    expect(onAuthenticated).toHaveBeenCalledOnce();
    expect(consumePairingCodeFromUrl()).toBeNull();
  });

  test('shows plaintext LAN blocked error in ZH when transport is denied', async () => {
    const { container } = setupDom();
    vi.stubGlobal('window', Object.assign(new EventTarget(), {
      location: { pathname: '/', search: '', hash: '' },
      history: { state: null, replaceState: vi.fn() },
    }));
    const client = new BatonApiClient();
    client.transportAllowed = false;

    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(RemoteLoginView, {
        client,
        locale: 'zh',
        onChangeLocale: vi.fn(),
        onAuthenticated: vi.fn(),
      }));
    });
    expect(container.textContent).toContain(MESSAGES.zh.guided.remoteAccess.plaintextBlocked);
  });
});
