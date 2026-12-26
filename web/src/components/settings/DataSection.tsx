import { version as studioVersion } from '../../../package.json';
import { useEffect, useState } from 'react';
import type { ApiMode, BatonApiClient, WorkspaceInfo } from '../../api/client';
import { readSavedCases, writeSavedCases, SAVED_CASES_KEY } from '../../engine/caseReplay';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { CliScanCacheSetting } from './CliScanCacheSetting';
import { SETTINGS_COPY } from './copy';
import { DesktopSettings } from './DesktopSettings';
import { PtyQuotaProbeSetting } from './PtyQuotaProbeSetting';
import { RegressionSetting } from './RegressionSetting';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

export function DataSection({ client, mode, onToast }: {
  client: BatonApiClient; mode: ApiMode | null;
  onToast: (message: string, kind?: 'ok' | 'err') => void;
}) {
  const { locale, messages } = useI18n();
  const copy = messages.settings;
  const own = SETTINGS_COPY[locale].experiments;
  const [cases, setCases] = useState(() => readSavedCases());
  const [workspace, setWorkspace] = useState<WorkspaceInfo | null>(null);
  const local = mode === 'local';
  useEffect(() => {
    let active = true;
    if (mode === 'local') void client.getWorkspaceInfo().then((info) => { if (active) setWorkspace(info); }, () => {});
    return () => { active = false; };
  }, [client, mode]);
  function remove(id: string) {
    writeSavedCases(readSavedCases().filter((item) => item.case_id !== id));
    const saved = readSavedCases();
    setCases(saved);
    if (!saved.some((item) => item.case_id === id)) {
      window.dispatchEvent(new StorageEvent('storage', { key: SAVED_CASES_KEY }));
    }
  }
  return <>
    {local && <DesktopSettings client={client} onToast={onToast} />}
    <SettingsGroup id="settings-cases" title={copy.cases} scope="device">
      {!cases.length && <p className="settings-placeholder">{copy.emptyCases}</p>}
      {cases.map((item) => <SettingsRow key={item.case_id} label={item.title}>
        <Button size="sm" variant="ghost" aria-label={copy.remove + ' ' + item.title} onClick={() => remove(item.case_id)}>{copy.remove}</Button>
      </SettingsRow>)}
    </SettingsGroup>
    {local && <SettingsGroup id="settings-advanced" title={own.title} note={own.note} scope="device">
      <CliScanCacheSetting client={client} onToast={onToast} />
      <PtyQuotaProbeSetting client={client} onToast={onToast} />
      <RegressionSetting client={client} onToast={onToast} />
    </SettingsGroup>}
    <SettingsGroup id="settings-about" title={copy.layout.about}>
      <SettingsRow label={copy.version}><span>{typeof client.health?.version === 'string' ? client.health.version : studioVersion}</span></SettingsRow>
      <SettingsRow label={copy.connection}><span>{mode === 'local' ? messages.header.localConnected : mode === 'demo' ? messages.header.standaloneDemo : copy.unknown}</span></SettingsRow>
      <SettingsRow label={copy.workspace}><code data-term-skip="true">{workspace?.path || copy.unknown}</code></SettingsRow>
    </SettingsGroup>
  </>;
}
