import './RemoteLoginView.css';
import { OTPInput } from 'input-otp';
import { useEffect, useId, useRef, useState, type FormEvent, type MouseEvent, type SyntheticEvent } from 'react';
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

// The server issues 12 characters and the desktop shows them as XXXX-XXXX-XXXX.
const CODE_LENGTH = 12;
const GROUP_STARTS = [0, 4, 8];

const clean = (text: string) => text.replace(/[^a-z0-9]/gi, '');

/**
 * Drops separators and case, as the server does. The desktop copies a whole link, so a code inside other text counts:
 * the last one, since a host name can look like a code too.
 */
export function normalizePairingCode(raw: string): string {
  const code = raw.match(/[a-z0-9]{4}(-[a-z0-9]{4}){2}/gi)?.at(-1) ?? raw;
  return clean(code).toUpperCase().slice(0, CODE_LENGTH);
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

function retryAfterSec(err: unknown): number {
  if (!(err instanceof ApiError) || err.code !== 'AUTH_RATE_LIMITED') return 0;
  return typeof err.data?.retry_after_sec === 'number' ? err.data.retry_after_sec : 5;
}

function mapLoginError(err: unknown, copy: (typeof MESSAGES)['en']['guided']['remoteAccess']): string {
  if (err instanceof ApiError) {
    if (err.code === 'PLAINTEXT_LAN_DISABLED') return copy.plaintextBlocked;
    if (err.code === 'AUTH_RATE_LIMITED') return copy.rateLimited(retryAfterSec(err));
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
  const errorId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const [wait, setWait] = useState(0);
  const limited = wait > 0;
  const disabled = busy || limited || client.transportAllowed === false;
  // Once the wait is over, a code the server turned down is still wrong. One it never looked at can go again.
  const message = client.transportAllowed === false ? copy.plaintextBlocked
    : !failure ? null
    : limited || !retryAfterSec(failure) ? mapLoginError(failure, copy)
    : (failure as ApiError).data?.code_rejected ? copy.invalidCode : null;
  const autoPairedRef = useRef(false);
  const composing = useRef(false);
  // Where a character was deleted. The library then selects its neighbour, and typing would overwrite that one.
  const gap = useRef<number | null>(null);
  const typed = normalizePairingCode(code);

  async function submitCode(rawCode: string) {
    const trimmed = rawCode.trim();
    if (!trimmed || busy) return;
    gap.current = null;
    setBusy(true);
    setFailure(null);
    try {
      const label = typeof navigator !== 'undefined' ? navigator.userAgent.slice(0, 80) : 'Remote browser';
      await client.loginRemote(trimmed, label);
      await onAuthenticated();
    } catch (err) {
      setFailure(err);
      setWait(retryAfterSec(err));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (autoPairedRef.current) return;
    autoPairedRef.current = true;
    const urlCode = consumePairingCodeFromUrl();
    if (urlCode) {
      setCode(normalizePairingCode(urlCode));
      void submitCode(urlCode);
    }
  }, []);

  useEffect(() => {
    if (!limited) return;
    // Measured against the clock: a phone pauses timers while its screen is off.
    const until = Date.now() + wait * 1000;
    const timer = setInterval(() => setWait(Math.max(0, Math.ceil((until - Date.now()) / 1000))), 1000);
    return () => clearInterval(timer);
  }, [limited]);

  // A disabled input loses focus. Give it back with the failed code selected, so typing replaces it.
  useEffect(() => {
    if (disabled || !failure) return;
    inputRef.current?.focus();
    inputRef.current?.select();
  }, [disabled]);

  // The value keeps the case it was typed in, and only the slots show capitals:
  // rewriting it under a keyboard that is still composing repeats letters.
  function change(next: string) {
    // Pinyin keyboards put separators between the letters until they are done.
    const chars = clean(next).slice(0, CODE_LENGTH);
    setCode(composing.current ? next : chars);
    setFailure(null);
    if (chars.length === CODE_LENGTH && typed.length < CODE_LENGTH) void submitCode(chars);
  }

  /** Runs before the library moves the caret, which the browser left where a character was deleted or filled in. */
  function trackGap({ currentTarget: { value, selectionStart } }: FormEvent<HTMLInputElement>) {
    const editing = clean(value).length < typed.length || gap.current !== null;
    gap.current = editing ? clean(value.slice(0, selectionStart!)).length : null;
  }

  /** Only while the neighbour is still selected: anything else selected since then is there to be replaced. */
  function returnToGap(input: HTMLInputElement) {
    const at = gap.current;
    const { selectionStart: from, selectionEnd: to } = input;
    if (at !== null && to! - from! < 2 && from! <= at && at <= to!) input.setSelectionRange(at, at);
  }

  /** A whole code replaces what is there. Phone keyboards type out a copied one, and its dashes would not fit. */
  function takeWholeCode(event: SyntheticEvent, text: string) {
    const whole = normalizePairingCode(text);
    if (whole.length < CODE_LENGTH) return;
    event.preventDefault();
    event.stopPropagation(); // Otherwise the library pastes it as well.
    setCode(whole);
    void submitCode(whole);
  }

  /** The library's transparent input does not line up with the slots, so the browser cannot tell which one was tapped. */
  function selectSlot({ currentTarget: input, clientX, clientY }: MouseEvent<HTMLInputElement>) {
    gap.current = null;
    const slots = [...input.closest('.remote-login__input')!.querySelectorAll('.remote-login__slot')];
    const index = slots.findIndex((slot) => {
      const { left, right, top, bottom } = slot.getBoundingClientRect();
      return clientX >= left && clientX < right && clientY >= top && clientY < bottom;
    });
    if (index >= 0 && index < code.length) input.setSelectionRange(index, index + 1);
  }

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

        {message ? (
          <p id={errorId} className="remote-login__error" role="alert" data-field="login-error">
            {limited ? (
              // Read aloud once: an alert that changes every second would keep interrupting.
              <>
                <span className="sr-only">{message}</span>
                <span aria-hidden="true">{copy.rateLimited(wait)}</span>
              </>
            ) : message}
          </p>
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
          <label className="remote-login__label" htmlFor={inputId}>{copy.codeLabel}</label>
          <OTPInput
            ref={inputRef}
            id={inputId}
            containerClassName="remote-login__input"
            maxLength={CODE_LENGTH * 2} // Room for the separators of a pinyin keyboard.
            inputMode="text"
            autoComplete="one-time-code"
            autoCapitalize="characters"
            autoCorrect="off"
            spellCheck={false}
            // The default measures the page every second to dodge password manager badges. Nobody saves these codes.
            pushPasswordManagerStrategy="none"
            value={code}
            disabled={disabled}
            aria-invalid={message === copy.invalidCode || undefined}
            aria-describedby={message ? errorId : undefined}
            onChange={change}
            onInput={trackGap}
            pasteTransformer={normalizePairingCode}
            onPasteCapture={(event) => {
              returnToGap(event.currentTarget);
              gap.current = null;
              takeWholeCode(event, event.clipboardData.getData('text/plain'));
            }}
            onBeforeInput={(event) => {
              // A space or a dash is not part of the code, and would only delete what is selected. Some browsers report Enter.
              if (event.data !== '\r' && !clean(event.data)) return event.preventDefault();
              returnToGap(event.currentTarget);
              takeWholeCode(event, event.data);
            }}
            onCompositionStart={(event) => {
              composing.current = true;
              returnToGap(event.currentTarget);
            }}
            onCompositionEnd={(event) => {
              composing.current = false;
              change(event.currentTarget.value);
            }}
            onKeyDown={({ key }) => { if (/^(Arrow|Home$|End$)/.test(key)) gap.current = null; }}
            // The library has just sent the caret to the end, as it does whenever the focus comes back. A failed code is
            // selected again, or typing the new one would do nothing.
            onFocus={({ currentTarget: input }) => {
              if (gap.current !== null) input.setSelectionRange(gap.current, gap.current);
              else if (failure) input.select();
            }}
            onClick={selectSlot}
            render={({ slots }) => GROUP_STARTS.map((start) => (
              <span key={start} className="remote-login__group" aria-hidden="true">
                {slots.slice(start, start + 4).map((slot, index) => (
                  <span key={index} className="remote-login__slot" data-active={slot.isActive || undefined}>
                    {typed[start + index]}
                  </span>
                ))}
              </span>
            ))}
          />
          <Button type="submit" disabled={disabled || typed.length < CODE_LENGTH}>
            {busy ? copy.pairingInProgress : copy.loginButton}
          </Button>
        </form>
      </section>
    </main>
  );
}
