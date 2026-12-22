import './CliScanCacheSetting.css';
import { useEffect, useId, useState, type ReactNode } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { notifyLandingData } from '../../lib/locationLanding';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

export interface CliScanCacheSettingProps {
  client: Pick<BatonApiClient, 'getStudioSettings' | 'updateStudioSettings'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

const MAX_MINUTES = 1440;

/** How long Studio reuses a CLI scan. The server applies it, so it is stored on this device, not in the browser. */
export function CliScanCacheSetting({ client, onToast, children }: CliScanCacheSettingProps & { children?: ReactNode }) {
  const { messages } = useI18n();
  const copy = messages.settings.cliScanCache;
  const id = useId();
  const [saved, setSaved] = useState<number | null>(null);
  const [draft, setDraft] = useState('');
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    setFailed(false);
    if (typeof client.getStudioSettings !== 'function') return () => { current = false; };
    void client.getStudioSettings().then(
      (settings) => {
        if (!current) return;
        setSaved(settings.cli_scan_cache_minutes);
        setDraft(String(settings.cli_scan_cache_minutes));
      },
      () => { if (current) setFailed(true); },
    );
    return () => { current = false; };
  }, [client, attempt]);

  const value = /^\d+$/.test(draft.trim()) ? Number(draft.trim()) : NaN;
  const valid = Number.isInteger(value) && value >= 0 && value <= MAX_MINUTES;

  // The group reports loading until its value arrives or fails; retry a landing after that commit.
  useEffect(() => { notifyLandingData(); }, [saved, failed]);

  async function save(): Promise<boolean> {
    if (!valid || saving) return false;
    setSaving(true);
    try {
      const result = await client.updateStudioSettings({ cli_scan_cache_minutes: value });
      setSaved(result.cli_scan_cache_minutes);
      setDraft(String(result.cli_scan_cache_minutes));
      onToast(copy.saved, 'ok');
      return true;
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
      return false;
    } finally {
      setSaving(false);
    }
  }

  const sharedSave = useSettingsForm({
    dirty: saved !== null && value !== saved, blocked: !valid, save, discard: () => setDraft(String(saved)),
  });

  if (saved === null) {
    return (
      <SettingsGroup id="settings-scan" loading={!failed} title={messages.settings.layout.scanGroup} scope="device">
        <SettingsLoadState failed={failed} message={copy.loadFailed} onRetry={() => setAttempt((count) => count + 1)} />
        {children}
      </SettingsGroup>
    );
  }
  return (
    <SettingsGroup id="settings-scan" title={messages.settings.layout.scanGroup} scope="device">
      <form className="cli-scan-cache" data-cli-scan-cache="true" onSubmit={(event) => { event.preventDefault(); void save(); }}>
        <SettingsRow label={copy.label} htmlFor={id}
          description={<>{copy.help}{!valid && <span role="alert" className="settings-field-error"> {copy.invalid}</span>}</>}>
          <Input id={id} type="number" inputMode="numeric" min={0} max={MAX_MINUTES} step={1} value={draft}
            aria-invalid={!valid} onChange={(event) => setDraft(event.target.value)} />
          {!sharedSave && (value !== saved || saving) && (
            <Button type="submit" variant="outline" size="sm" disabled={!valid || saving}>{copy.save}</Button>
          )}
        </SettingsRow>
      </form>
      {children}
    </SettingsGroup>
  );
}
