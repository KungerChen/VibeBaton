import './RemoteLoginView.css';
import { useEffect, useId, useRef, useState } from 'react';
import { ApiError, type BatonApiClient } from '../../api/client';
import type { Locale } from '../../i18n/messages';
import { MESSAGES } from '../../i18n/messages';
import { Button } from '../ui/button';

export interface RemoteLoginViewProps {
  client: Pick<BatonApiClient, 'loginRemote' | 'transportAllowed' | 'desktopLoginFailed'>;
  locale: Locale;
  onChangeLocale: (locale: Locale) => void;
  onAuthenticated: () => void | Promise<void>;
}

/** True for hostnames that mean this machine, including the bracketed IPv6 loopback and a trailing dot. */
export function isLoopbackHostname(hostname: string): boolean {
  const host = hostname.replace(/\.+$/, '');
  return host === '127.0.0.1' || host === 'localhost' || host === '[::1]' || host === '::1';
}

/** Extract and strip `?pair=...` from query or hash so one-time pairing codes never stay in URL history. */
export function consumePairingCodeFromUrl(): string | null {
  if (typeof window === 'undefined' || !window.location) return null;
  const search = typeof window.location.search === 'string' ? window.location.search : '';
  const params = new URLSearchParams(search);
  const code = params.get('pair');
  if (!code) return null;
  params.delete('pair');
  const nextQuery = params.toString();
  const nextUrl = `${window.location.pathname ?? '/'}${nextQuery ? `?${nextQuery}` : ''}${window.location.hash ?? ''}`;
  window.history?.replaceState?.(window.history.state, '', nextUrl);
  return code;
}

function mapLoginError(err: unknown, copy: (typeof MESSAGES)['en']['guided']['remoteAccess']): string {
  if (err instanceof ApiError) {
    if (err.code === 'PLAINTEXT_LAN_DISABLED') return copy.plaintextBlocked;
    if (err.code === 'AUTH_RATE_LIMITED') {
      const wait = typeof err.data?.retry_after_sec === 'number' ? err.data.retry_after_sec : 5;
      return copy.rateLimited(wait);
    }
    if (err.code === 'INVALID_PAIRING_CODE' || err.status === 401) return copy.invalidCode;
  }
  return err instanceof Error ? err.message : String(err);
}

/** Minimal mobile/remote pairing login screen shown before loading any workspace/run data. */
export function RemoteLoginView({ client, locale, onChangeLocale, onAuthenticated }: RemoteLoginViewProps) {
  const copy = MESSAGES[locale].guided.remoteAccess;
  const showDesktopUseHere = typeof window !== 'undefined'
    && isLoopbackHostname(window.location?.hostname ?? '');
  const inputId = useId();
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(
    client.transportAllowed === false ? copy.plaintextBlocked : null,
  );
  const autoPairedRef = useRef(false);

  async function submitCode(rawCode: string) {
    const trimmed = rawCode.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setError(null);
    try {
      const label = typeof navigator !== 'undefined' ? navigator.userAgent.slice(0, 80) : 'Remote browser';
      await client.loginRemote(trimmed, label);
      await onAuthenticated();
    } catch (err) {
      setError(mapLoginError(err, copy));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (autoPairedRef.current) return;
    autoPairedRef.current = true;
    const urlCode = consumePairingCodeFromUrl();
    if (urlCode) {
      setCode(urlCode);
      void submitCode(urlCode);
    }
  }, []);

  return (
    <main className="remote-login" data-remote-login="true">
      <section className="remote-login__card" aria-label={copy.loginTitle}>
        <div className="remote-login__head">
          <h1 className="remote-login__title">{copy.loginTitle}</h1>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => onChangeLocale(locale === 'en' ? 'zh' : 'en')}
          >
            {locale === 'en' ? '中文' : 'EN'}
          </Button>
        </div>
        <p className="remote-login__subtitle">{copy.loginSubtitle}</p>

        {error ? (
          <p className="remote-login__error" role="alert" data-field="login-error">{error}</p>
        ) : null}

        {showDesktopUseHere ? (
          <div className="remote-login__desktop-hint" data-desktop-use-here="true">
            <h2 className="remote-login__desktop-title">{copy.desktopUseHereTitle}</h2>
            <p className="remote-login__desktop-body">{copy.desktopUseHereBody}</p>
            {client.desktopLoginFailed ? (
              <p className="remote-login__desktop-expired" role="status">{copy.desktopCodeExpired}</p>
            ) : null}
          </div>
        ) : null}

        <form
          className="remote-login__form"
          onSubmit={(event) => {
            event.preventDefault();
            void submitCode(code);
          }}
        >
          <label className="remote-login__label" htmlFor={inputId}>
            {copy.codeLabel}
            <input
              id={inputId}
              className="remote-login__input"
              type="text"
              autoComplete="one-time-code"
              placeholder={copy.codePlaceholder}
              value={code}
              disabled={busy || client.transportAllowed === false}
              onChange={(e) => setCode(e.target.value)}
            />
          </label>
          <Button
            type="submit"
            disabled={busy || !code.trim() || client.transportAllowed === false}
          >
            {busy ? copy.pairingInProgress : copy.loginButton}
          </Button>
        </form>
      </section>
    </main>
  );
}
