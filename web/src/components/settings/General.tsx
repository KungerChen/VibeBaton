import { useEffect, useState } from 'react';
import type { BatonApiClient, StudioStorage } from '../../api/client';
import { useI18n } from '../../i18n';
import { notifyLandingData } from '../../lib/locationLanding';
import { useTheme } from '../../theme';
import { Button } from '../ui/button';
import { Modal } from '../ui/Modal';
import { Segmented } from '../ui/Segmented';
import { Switch } from '../ui/switch';
import { SETTINGS_COPY } from './copy';
import { SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';

type Client = Pick<BatonApiClient, 'getStudioStorage' | 'updateStudioStorage' | 'pickFolder' | 'openDataFolder' | 'getWorkspaceInfo'>;
interface Props { client: Client; onToast(message: string, kind?: 'ok' | 'err'): void }

function StorageSettings({ client, onToast }: Props) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].storage;
  const [storage, setStorage] = useState<StudioStorage | null>(null);
  const [current, setCurrent] = useState('');
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  /** The folder waiting for confirmation; null inside means the default one. */
  const [target, setTarget] = useState<{ path: string | null } | null>(null);

  useEffect(() => {
    let active = true;
    setFailed(false);
    client.getStudioStorage().then((value) => { if (active) setStorage(value); }, () => { if (active) setFailed(true); });
    client.getWorkspaceInfo().then(({ path }) => { if (active) setCurrent(path ?? ''); }, () => {});
    return () => { active = false; };
  }, [client, attempt]);
  useEffect(() => { notifyLandingData(); }, [storage, failed]);

  async function run(work: () => Promise<unknown>) {
    setBusy(true);
    try { await work(); }
    catch (error) { onToast(error instanceof Error ? error.message : String(error), 'err'); }
    finally { setBusy(false); }
  }
  const saveProject = async (path: string | null) => {
    setStorage(await client.updateStudioStorage({ default_workspace: path }));
    onToast(copy.saved, 'ok');
  };
  const pick = (use: (path: string) => unknown) => run(async () => {
    const { path } = await client.pickFolder();
    if (path) await use(path);
  });

  if (!storage) return <SettingsGroup id="settings-storage" title={copy.title} loading={!failed}>
    <SettingsLoadState failed={failed} onRetry={() => setAttempt((count) => count + 1)} />
  </SettingsGroup>;
  return <SettingsGroup id="settings-storage" title={copy.title}>
    <SettingsRow label={copy.project} description={<>{copy.projectHelp}<span className="settings-path" data-default-project>{storage.default_workspace ? <code>{storage.default_workspace}</code> : copy.unset}</span></>}>
      {current && current !== storage.default_workspace && <Button size="sm" variant="ghost" disabled={busy} data-use-current-project
        onClick={() => void run(() => saveProject(current))}>{copy.useCurrent}</Button>}
      {storage.default_workspace && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(() => saveProject(null))}>{copy.clear}</Button>}
      <Button size="sm" variant="outline" disabled={busy} data-pick-project onClick={() => void pick(saveProject)}>{copy.choose}</Button>
    </SettingsRow>
    <SettingsRow label={copy.data} description={<>{copy.dataHelp}<code className="settings-path" data-data-folder>{storage.data_dir}</code>
      {storage.pending_data_dir && <span role="status" className="settings-path">{copy.pending} <code>{storage.pending_data_dir}</code></span>}</>}>
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(() => client.openDataFolder())}>{copy.open}</Button>
      {!storage.is_default_data_dir && <Button size="sm" variant="ghost" disabled={busy || !!storage.pending_data_dir}
        onClick={() => setTarget({ path: null })}>{copy.restore}</Button>}
      <Button size="sm" variant="outline" disabled={busy || !!storage.pending_data_dir} data-move-data
        onClick={() => void pick((path) => setTarget({ path }))}>{copy.change}</Button>
    </SettingsRow>
    {target && <Modal open nested title={copy.moveTitle} onClose={() => { if (!busy) setTarget(null); }}>
      <div className="settings-desktop__confirm">
        <p>{copy.moveBody}</p>
        <dl className="settings-facts"><dt>{copy.from}</dt><dd><code>{storage.data_dir}</code></dd>
          <dt>{copy.to}</dt><dd>{target.path ? <code>{target.path}</code> : copy.defaultFolder}</dd></dl>
        <div className="settings-desktop__actions">
          <Button variant="ghost" disabled={busy} onClick={() => setTarget(null)}>{copy.cancel}</Button>
          <Button primary disabled={busy} data-confirm-move onClick={() => void run(async () => {
            setStorage(await client.updateStudioStorage({ data_dir: target.path }));
            setTarget(null);
            onToast(copy.moved, 'ok');
          })}>{busy ? copy.moving : copy.confirm}</Button>
        </div>
      </div>
    </Modal>}
  </SettingsGroup>;
}

export function General({ local, ...props }: Props & { local: boolean }) {
  const { locale, setLocale, messages } = useI18n();
  const copy = messages.settings;
  const { soundEnabled, setSoundEnabled, soundVolume, setSoundVolume, previewSound } = useTheme();
  const volume = Math.round(soundVolume * 100);
  return <>
    {local && <StorageSettings {...props} />}
    <SettingsGroup id="settings-sound" title={SETTINGS_COPY[locale].languageAndSound}>
      <SettingsRow label={copy.language} description={copy.layout.languageHelp}>
        <Segmented aria-label={copy.language} value={locale} onChange={setLocale}
          options={(['zh', 'en'] as const).map((value) => ({ value, label: value === 'en' ? 'English' : '中文' }))} />
      </SettingsRow>
      <SettingsRow label={messages.header.soundTitle} description={copy.layout.soundHelp}>
        <Switch aria-label={messages.header.soundToggleLabel} checked={soundEnabled} onCheckedChange={setSoundEnabled} />
      </SettingsRow>
      {/* The volume only matters while sounds play. */}
      {soundEnabled && <SettingsRow label={messages.header.soundVolumeLabel}>
        <input type="range" min="0" max="100" value={volume} aria-label={messages.header.soundVolumeLabel}
          className="settings-volume" onChange={(event) => setSoundVolume(event.currentTarget.valueAsNumber / 100)} />
        <span className="settings-volume__value">{volume}%</span>
        <Button size="sm" variant="outline" onClick={previewSound}>{messages.header.soundPreview}</Button>
      </SettingsRow>}
    </SettingsGroup>
  </>;
}
