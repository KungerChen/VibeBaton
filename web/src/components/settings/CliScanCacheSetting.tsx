import './CliScanCacheSetting.css';
import { useEffect, useId, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { ScopeBadge } from './ScopeBadge';

export interface CliScanCacheSettingProps {
  client: Pick<BatonApiClient, 'getStudioSettings' | 'updateStudioSettings'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

const MAX_MINUTES = 1440;

/** How long Studio reuses a CLI scan. The server applies it, so it is stored on this device, not in the browser. */
export function CliScanCacheSetting({ client, onToast }: CliScanCacheSettingProps) {
  const { messages } = useI18n();
  const copy = messages.settings.cliScanCache;
  const id = useId();
  const [saved, setSaved] = useState<number | null>(null);
  const [draft, setDraft] = useState('');
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let current = true;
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
  }, [client]);

  const value = /^\d+$/.test(draft.trim()) ? Number(draft.trim()) : NaN;
  const valid = Number.isInteger(value) && value >= 0 && value <= MAX_MINUTES;

  async function save() {
    if (!valid || saving) return;
    setSaving(true);
    try {
      const result = await client.updateStudioSettings({ cli_scan_cache_minutes: value });
      setSaved(result.cli_scan_cache_minutes);
      setDraft(String(result.cli_scan_cache_minutes));
      onToast(copy.saved, 'ok');
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setSaving(false);
    }
  }

  if (failed && saved === null) return <p role="alert" data-cli-scan-cache="true">{copy.loadFailed}</p>;
  if (saved === null) return null;
  return (
    <form className="cli-scan-cache" data-cli-scan-cache="true" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <div className="cli-scan-cache__text">
        <label className="cli-scan-cache__label" htmlFor={id}>{copy.label}</label> <ScopeBadge scope="device" />
        <p id={`${id}-help`}>{copy.help}</p>
        {!valid && <p id={`${id}-error`} role="alert" className="cli-scan-cache__error">{copy.invalid}</p>}
      </div>
      <div className="cli-scan-cache__controls">
        <Input id={id} type="number" inputMode="numeric" min={0} max={MAX_MINUTES} step={1} value={draft}
          aria-describedby={`${id}-help${valid ? '' : ` ${id}-error`}`} aria-invalid={!valid}
          onChange={(event) => setDraft(event.target.value)} />
        <Button type="submit" variant="outline" size="sm" disabled={!valid || saving || value === saved}>{copy.save}</Button>
      </div>
    </form>
  );
}
