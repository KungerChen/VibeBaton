import './RemoteAccessSettings.css';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { ApiError, type BatonApiClient, type RemoteAccessConfigResponse, type RemotePairingResult } from '../../api/client';
import { formatDurationSec, useLiveClock } from '../../engine/liveClock';
import { useI18n } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import { Switch } from '../ui/switch';
import { ConfirmButton, SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';

export interface RemoteAccessSettingsProps {
  client: Pick<
    BatonApiClient,
    'getRemoteAccessConfig' | 'updateRemoteAccessConfig' | 'createRemotePairing' | 'revokeRemoteSessions'
  >;
  locale?: Locale;
  onToast?: (message: string, kind?: 'ok' | 'err') => void;
}

function isLocalDesktopError(err: unknown): boolean {
  return typeof err === 'object' && err !== null && 'code' in err && err.code === 'LOCAL_DESKTOP_ONLY';
}

/** Desktop-only controls for enabling authenticated remote access, QR phone pairing, and revocation. */
export function RemoteAccessSettings({ client, locale: requestedLocale, onToast }: RemoteAccessSettingsProps) {
  const i18n = useI18n();
  const locale = requestedLocale ?? i18n.locale;
  const copy = MESSAGES[locale].guided.remoteAccess;
  const [config, setConfig] = useState<RemoteAccessConfigResponse | null>(null);
  const [desktopOnly, setDesktopOnly] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [pairing, setPairing] = useState<RemotePairingResult | null>(null);
  const [customUrl, setCustomUrl] = useState('');
  const [copyStatus, setCopyStatus] = useState<'copied' | 'failed'>();
  const copyRequest = useRef(0);
  const mountedRef = useRef(true);
  const configSeqRef = useRef(0);
  const enableId = useId();
  const lanId = useId();
  const finalizeId = useId();
  const launchId = useId();
  const urlId = useId();

  const rawNowSec = Date.now() / 1000;
  const hasLivePairing = Boolean(pairing && pairing.expires_at > rawNowSec);
  const nowSec = Math.max(useLiveClock(hasLivePairing), rawNowSec);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadConfig = useCallback(async () => {
    if (typeof client.getRemoteAccessConfig !== 'function') return;
    const seq = ++configSeqRef.current;
    setLoadFailed(false);
    try {
      const next = await client.getRemoteAccessConfig();
      if (!mountedRef.current || seq !== configSeqRef.current) return;
      setConfig(next);
      setDesktopOnly(false);
      setCustomUrl((prev) => prev || next.candidate_urls[0]?.url || `http://127.0.0.1:${next.port}`);
    } catch (err) {
      if (!mountedRef.current || seq !== configSeqRef.current) return;
      if (isLocalDesktopError(err)) setDesktopOnly(true);
      else setLoadFailed(true);
    }
  }, [client]);

  useEffect(() => {
    void loadConfig();
    return () => {
      configSeqRef.current += 1;
    };
  }, [loadConfig]);

  async function patchConfig(patch: {
    enabled?: boolean;
    allow_plaintext_lan?: boolean;
    allow_remote_finalize?: boolean;
    allow_remote_launch?: boolean;
  }) {
    if (typeof client.updateRemoteAccessConfig !== 'function') return;
    const seq = ++configSeqRef.current;
    setBusy(true);
    try {
      const next = await client.updateRemoteAccessConfig(patch);
      if (!mountedRef.current || seq !== configSeqRef.current) return;
      setConfig(next);
      if (patch.enabled === false) setPairing(null);
    } catch (err) {
      if (!mountedRef.current || seq !== configSeqRef.current) return;
      if (isLocalDesktopError(err)) setDesktopOnly(true);
      onToast?.(err instanceof Error ? err.message : String(err), 'err');
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  async function generatePairing() {
    if (typeof client.createRemotePairing !== 'function') return;
    setBusy(true);
    copyRequest.current++;
    setCopyStatus(undefined);
    try {
      const result = await client.createRemotePairing(customUrl.trim() || undefined);
      if (!mountedRef.current) return;
      setPairing(result);
    } catch (err) {
      if (!mountedRef.current) return;
      onToast?.(err instanceof Error ? err.message : String(err), 'err');
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  async function revoke(sessionId?: string) {
    if (typeof client.revokeRemoteSessions !== 'function') return;
    const seq = ++configSeqRef.current;
    setBusy(true);
    try {
      const next = await client.revokeRemoteSessions(sessionId);
      if (!mountedRef.current || seq !== configSeqRef.current) return;
      setConfig(next);
      if (!sessionId) setPairing(null);
    } catch (err) {
      if (!mountedRef.current || seq !== configSeqRef.current) return;
      if (err instanceof ApiError && err.code === 'CANNOT_REVOKE_CURRENT_SESSION') {
        onToast?.(copy.cannotRevokeCurrent, 'err');
        void loadConfig();
      } else {
        onToast?.(err instanceof Error ? err.message : String(err), 'err');
      }
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  }

  async function copyPairingLink() {
    if (!pairing || busy) return;
    const request = ++copyRequest.current;
    setCopyStatus(undefined);
    try {
      await navigator.clipboard.writeText(pairing.pair_url);
      if (mountedRef.current && request === copyRequest.current) setCopyStatus('copied');
    } catch {
      if (mountedRef.current && request === copyRequest.current) setCopyStatus('failed');
    }
  }

  if (typeof client.getRemoteAccessConfig !== 'function') return null;

  const remainingPairingSec = pairing ? Math.max(0, Math.ceil(pairing.expires_at - nowSec)) : 0;
  // Revoke-all only signs out phones, so desktop sessions are listed but not counted.
  const phoneSessionCount = config ? config.sessions.filter((item) => item.kind !== 'desktop').length : 0;

  return (
    <SettingsGroup id="settings-remote-access" title={copy.groupTitle} scope="device" note={copy.groupNote}>
      <div className="remote-access" data-remote-access-settings="true">
        {desktopOnly ? (
          <p className="remote-access__note" data-field="desktop-only">{copy.desktopOnlyNote}</p>
        ) : config ? (
          <>
            <SettingsRow
              label={copy.enableLabel}
              description={`${copy.enableDesc} ${copy.enableHintDesktop}`}
              htmlFor={enableId}
            >
              <Switch
                id={enableId}
                aria-label={copy.enableLabel}
                checked={config.enabled}
                disabled={busy}
                data-remote-enable={config.enabled ? 'true' : 'false'}
                onCheckedChange={(checked) => void patchConfig({ enabled: checked })}
              />
            </SettingsRow>

            {config.enabled && config.is_loopback_bound ? (
              <p className="remote-access__note" data-field="loopback-hint">
                {copy.loopbackBindNote(config.port)}
              </p>
            ) : null}

            <SettingsRow label={copy.plaintextLanLabel} description={copy.plaintextLanWarning} htmlFor={lanId}>
              <Switch
                id={lanId}
                aria-label={copy.plaintextLanLabel}
                checked={config.allow_plaintext_lan}
                disabled={busy}
                data-remote-plaintext-lan={config.allow_plaintext_lan ? 'true' : 'false'}
                onCheckedChange={(checked) => void patchConfig({ allow_plaintext_lan: checked })}
              />
            </SettingsRow>

            {config.allow_plaintext_lan ? (
              <p className="remote-access__warning" data-field="plaintext-warning">
                {copy.plaintextLanWarning}
              </p>
            ) : null}

            <SettingsRow label={copy.remoteFinalizeLabel} description={copy.remoteFinalizeWarning} htmlFor={finalizeId}>
              <Switch
                id={finalizeId}
                aria-label={copy.remoteFinalizeLabel}
                checked={config.allow_remote_finalize}
                disabled={busy}
                data-remote-finalize={config.allow_remote_finalize ? 'true' : 'false'}
                onCheckedChange={(checked) => void patchConfig({ allow_remote_finalize: checked })}
              />
            </SettingsRow>

            <SettingsRow label={copy.remoteLaunchLabel} description={copy.remoteLaunchWarning} htmlFor={launchId}>
              <Switch
                id={launchId}
                aria-label={copy.remoteLaunchLabel}
                checked={config.allow_remote_launch}
                disabled={busy}
                onCheckedChange={(checked) => void patchConfig({ allow_remote_launch: checked })}
              />
            </SettingsRow>

            {config.enabled ? (
              <SettingsRow label={copy.urlLabel} htmlFor={urlId} stacked>
                <div className="remote-access__pair-controls">
                  {config.candidate_urls.length > 0 ? (
                    <select
                      className="remote-access__url-select"
                      aria-label={copy.urlLabel}
                      value={config.candidate_urls.some((c) => c.url === customUrl) ? customUrl : ''}
                      onChange={(e) => { if (e.target.value) setCustomUrl(e.target.value); }}
                    >
                      {config.candidate_urls.map((cand) => (
                        <option key={cand.url} value={cand.url}>
                          {`${cand.kind.toUpperCase()}: ${cand.url}`}
                        </option>
                      ))}
                      <option value="">{copy.urlCustom}</option>
                    </select>
                  ) : null}
                  <input
                    id={urlId}
                    type="text"
                    className="remote-access__url-input"
                    value={customUrl}
                    placeholder={copy.urlPlaceholder}
                    onChange={(e) => setCustomUrl(e.target.value)}
                  />
                  <Button
                    size="sm"
                    variant="outline"
                    data-remote-generate-qr="true"
                    disabled={busy}
                    onClick={() => void generatePairing()}
                  >
                    {busy ? copy.generatingQr : copy.generateQr}
                  </Button>
                </div>
              </SettingsRow>
            ) : null}

            {pairing ? (
              <div className="remote-access__qr-card" data-remote-qr-card="true">
                <h4 className="remote-access__qr-title">{copy.qrTitle}</h4>
                <img
                  className="remote-access__qr-img"
                  src={`data:image/svg+xml;utf8,${encodeURIComponent(pairing.qr_svg)}`}
                  alt={copy.qrTitle}
                />
                <div className="remote-access__code-row">
                  <span>{copy.manualCodeLabel}:</span>
                  <code className="remote-access__code" data-term-skip="true" data-field="pairing-code">
                    {pairing.pairing_code}
                  </code>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => void copyPairingLink()}>
                    {copyStatus === 'copied' ? copy.copiedLink : copy.copyLink}
                  </Button>
                </div>
                {copyStatus === 'failed' && <span role="alert">{copy.copyLinkFailed}</span>}
                <span className="remote-access__expiry" data-field="pairing-expiry">
                  {remainingPairingSec > 0
                    ? copy.qrExpires(formatDurationSec(remainingPairingSec, locale, true))
                    : copy.qrExpired}
                </span>
              </div>
            ) : null}

            <div className="remote-access__devices">
              <div className="remote-access__devices-head">
                <h4 className="remote-access__devices-title">{copy.devicesTitle(phoneSessionCount)}</h4>
                {phoneSessionCount > 0 ? (
                  <div className="remote-access__devices-actions">
                    <span className="remote-access__devices-hint" data-field="revoke-all-hint">
                      {copy.revokeAllHint}
                    </span>
                    <ConfirmButton
                      data-remote-revoke-all="true"
                      disabled={busy}
                      label={copy.revokeAll}
                      consequence={copy.revokeAllConfirm(phoneSessionCount)}
                      confirmLabel={copy.revokeAllConfirmAction}
                      cancelLabel={copy.revokeAllCancel}
                      onConfirm={() => void revoke()}
                    />
                  </div>
                ) : null}
              </div>
              {config.sessions.length === 0 ? (
                <p className="remote-access__note">{copy.noDevices}</p>
              ) : (
                <ul className="remote-access__device-list">
                  {config.sessions.map((item) => (
                    <li key={item.session_id} className="remote-access__device-item" data-session-id={item.session_id}>
                      <div>
                        <div className="remote-access__device-label">
                          {/* The backend's default label is English; the translated tag below already names it. */}
                          {item.kind === 'desktop' && item.label === 'This computer' ? null : <span>{item.label}</span>}
                          {item.kind === 'desktop' ? (
                            <span className="remote-access__device-tag" data-field="desktop-session-tag">
                              {copy.desktopSessionTag}
                            </span>
                          ) : null}
                          {item.current ? (
                            <span className="remote-access__device-tag" data-field="current-session-tag">
                              {copy.currentSessionTag}
                            </span>
                          ) : null}
                        </div>
                        <div className="remote-access__device-meta">{item.session_id}</div>
                      </div>
                      {item.current ? null : (
                        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void revoke(item.session_id)}>
                          {copy.revokeOne}
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </>
        ) : <SettingsLoadState failed={loadFailed} onRetry={() => void loadConfig()} />}
      </div>
    </SettingsGroup>
  );
}
