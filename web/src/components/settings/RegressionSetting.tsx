import { useEffect, useId, useState } from 'react';
import type { BatonApiClient, RegressionSettings } from '../../api/client';
import { useI18n } from '../../i18n';
import { notifyLandingData } from '../../lib/locationLanding';
import { Badge } from '../ui/badge';
import { Switch } from '../ui/switch';
import { SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';

interface Props {
  client: Pick<BatonApiClient, 'getRegressionSettings' | 'setRegressionAcceleration'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

/** Only matters to people who work on VibeBaton itself, so it stays folded. */
export function RegressionSetting({ client, onToast }: Props) {
  const copy = useI18n().messages.settings.regression;
  const id = useId();
  const [settings, setSettings] = useState<RegressionSettings>();
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let current = true;
    setFailed(false);
    setSettings(undefined);
    void client.getRegressionSettings().then(
      (value) => { if (current) setSettings(value); },
      () => { if (current) setFailed(true); },
    );
    return () => { current = false; };
  }, [client, attempt]);

  useEffect(() => { if (settings || failed) notifyLandingData(); }, [settings, failed]);

  async function save(enabled: boolean) {
    if (!settings?.can_disable || saving) return;
    setSaving(true);
    try {
      setSettings(await client.setRegressionAcceleration(enabled));
      onToast(copy.saved, 'ok');
    } catch {
      onToast(copy.saveFailed, 'err');
    } finally {
      setSaving(false);
    }
  }

  const runtime = settings?.runtime;
  const verified = runtime && [runtime.revision, runtime.fingerprint].every(value => typeof value === 'string' && value.trim())
    && Array.isArray(runtime.protections) && runtime.protections.length === 4
    && ['plan', 'dispatch', 'discovery', 'receipt'].every(key => runtime.protections.includes(key));
  return (
    <SettingsGroup id="settings-advanced" title={copy.title} loading={!settings && !failed}>
      {!settings && <SettingsLoadState failed={failed} message={copy.loadFailed} onRetry={() => setAttempt(attempt + 1)} />}
      {settings && <details className="settings-item settings-details" data-landing-open="true">
        <summary>
          <span className="settings-item__text">
            <span className="settings-item__label">{copy.foldTitle}</span>
            <span className="settings-item__description">{copy.foldHelp}</span>
          </span>
        </summary>
      <SettingsRow label={copy.label} htmlFor={id}
        description={<span id={id + '-help'}>{settings.enabled ? copy[settings.platform] : copy.off} {copy.next}</span>}>
        <Switch id={id} aria-label={copy.label} aria-describedby={id + '-help'} checked={settings.enabled}
          disabled={!settings.can_disable || saving} aria-busy={saving} onCheckedChange={save} />
      </SettingsRow>
      <SettingsRow label={verified
        ? <>{copy.version} <code>{runtime.revision}</code> · {copy.fingerprint} <code>{runtime.fingerprint}</code></>
        : copy.version} description={verified ? copy.protections : copy.verify}>
        <Badge variant={verified ? 'passed' : 'idle'}>{verified ? copy.passed : copy.unverified}</Badge>
      </SettingsRow>
      </details>}
    </SettingsGroup>
  );
}
