import { useEffect, useId, useState } from 'react';
import type { BatonApiClient, RegressionSettings } from '../../api/client';
import { useI18n } from '../../i18n';
import { notifyLandingData } from '../../lib/locationLanding';
import { Badge } from '../ui/badge';
import { Button } from '../ui/button';
import { Switch } from '../ui/switch';
import { PtyQuotaProbeSetting } from './PtyQuotaProbeSetting';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

interface Props {
  client: Pick<BatonApiClient, 'getRegressionSettings' | 'setRegressionAcceleration'
    | 'getPtyQuotaSettings' | 'setPtyQuotaSettings'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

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
      {failed && <SettingsRow label={<span role="alert">{copy.loadFailed}</span>}>
        <Button size="sm" variant="outline" onClick={() => setAttempt(attempt + 1)}>{copy.retry}</Button>
      </SettingsRow>}
      {settings && <SettingsRow label={copy.label} htmlFor={id}
        description={<span id={id + '-help'}>{settings.enabled ? copy[settings.platform] : copy.off} {copy.next}</span>}>
        <Switch id={id} aria-label={copy.label} aria-describedby={id + '-help'} checked={settings.enabled}
          disabled={!settings.can_disable || saving} aria-busy={saving} onCheckedChange={save} />
      </SettingsRow>}
      {settings && <SettingsRow label={verified
        ? <>{copy.version} <code>{runtime.revision}</code> · {copy.fingerprint} <code>{runtime.fingerprint}</code></>
        : copy.version} description={verified ? copy.protections : copy.verify}>
        <Badge variant={verified ? 'passed' : 'idle'}>{verified ? copy.passed : copy.unverified}</Badge>
      </SettingsRow>}
      <PtyQuotaProbeSetting client={client} onToast={onToast} />
    </SettingsGroup>
  );
}
