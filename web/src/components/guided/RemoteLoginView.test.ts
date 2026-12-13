import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
import { isLoopbackHostname, RemoteLoginView, type RemoteLoginViewProps } from './RemoteLoginView';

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
