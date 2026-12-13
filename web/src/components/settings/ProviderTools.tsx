import { Children, isValidElement, useState, type ReactNode } from 'react';
import { cliEntryReady, type BatonApiClient, type CliDriver, type CliScanEntry } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import type { DriverFilter } from '../guided/GuidedSetupStep';
import { formatProviderDisplay } from '../../i18n/presets';
import { Button } from '../ui/button';
import { CredentialRows, useCredentialStatuses, type CredentialSettingsProps } from './CredentialSettings';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

type Doctor = BatonApiClient['doctorRole'];
function DoctorCheck({ provider, check, locale }: { provider: string; check: Doctor; locale: Locale }) {
  const copy = MESSAGES[locale].settings;
  const [status, setStatus] = useState<'working' | 'doctorOk' | 'doctorFailed' | null>(null);
  async function run() {
    setStatus('working');
    try { setStatus((await check({ provider })).ok ? 'doctorOk' : 'doctorFailed'); }
    catch { setStatus('doctorFailed'); }
  }
  const [before, after = ''] = copy.layout.doctorItem.split('{name}');
  return <SettingsRow label={formatProviderDisplay(provider)} description={<>{before}<code>{provider}</code>{after}</>}>
    {status && <span role="status" className="settings-pill" data-state={status}>{copy[status]}</span>}
    <Button size="sm" variant="outline" disabled={status === 'working'} aria-label={copy.doctor + ' ' + provider} onClick={run}>
      {copy.layout.check}
    </Button>
  </SettingsRow>;
}

/** Ready tool rows whose scan did not confirm a sign-in, read from their `entry` prop. */
function unverifiedLoginDrivers(children: ReactNode): CliDriver[] {
  const drivers: CliDriver[] = [];
  Children.forEach(children, (child) => {
    if (!isValidElement<{ driver?: CliDriver; entry?: CliScanEntry }>(child)) return;
    const { driver, entry } = child.props;
    if (driver && cliEntryReady(entry) && entry?.auth_verified !== true) drivers.push(driver);
  });
  return drivers;
}

interface ProviderToolsProps {
  locale: Locale;
  showDrivers: boolean;
  readyCount: number;
  total: number;
  isBusy: boolean;
  scanning: boolean;
  onScan(): void;
  onSyncModels?: () => void;
  syncingModels?: boolean;
  onCollapse(): void;
  providersOnly: boolean;
  driverFilter: DriverFilter;
  setDriverFilter(filter: DriverFilter): void;
  envKeys: string[];
  present: string[] | null;
  /** Makes the keys Studio keeps editable in the key list; `onSaved` runs after a key is saved or cleared. */
  credentials?: CredentialSettingsProps & { onSaved(): void };
  doctorProviders?: string[];
  doctorRole?: Doctor;
  children: ReactNode;
}

export function ProviderTools({ locale, showDrivers, readyCount, total, isBusy, scanning, onScan,
  onSyncModels, syncingModels = false, onCollapse,
  providersOnly, driverFilter, setDriverFilter, envKeys, present, credentials, doctorProviders, doctorRole, children }: ProviderToolsProps) {
  const copy = MESSAGES[locale].guided.setup;
  const settings = MESSAGES[locale].settings;
  const keys = new Set(['OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'OPENCODE_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', ...envKeys]);
  const [statuses, setStatuses] = useCredentialStatuses(credentials?.client);
  const editable = new Set(credentials ? statuses?.map((status) => status.provider_key) : []);
  const unverifiedLogins = unverifiedLoginDrivers(children);
  return <>
      {showDrivers ? (
        <section id={providersOnly ? 'settings-tools' : undefined} className="guided-setup__card">
          <div className="guided-setup__row guided-setup__row--spread guided-setup__row--wrap">
            <div className="guided-setup__title-group">
              <h3 className="guided-setup__title">{copy.aiTools}</h3>
              {total > 0 ? <span className="guided-setup__count" data-ready={readyCount > 0}>
                {copy.scanSummary(readyCount, total)}
              </span> : null}
            </div>
            <div className="guided-setup__actions">
              <button type="button" className="guided-setup__button" disabled={isBusy} onClick={onScan}>
                {scanning ? copy.scanning : copy.rescan}
              </button>
              {onSyncModels ? (
                <button type="button" className="guided-setup__button" disabled={isBusy} onClick={onSyncModels}>
                  {syncingModels ? copy.syncingModels : copy.syncModels}
                </button>
              ) : null}
              {!providersOnly && readyCount > 0 ? <button type="button" className="guided-setup__button"
                onClick={onCollapse}>
                {MESSAGES[locale].glossary.close}
              </button> : null}
            </div>
          </div>
          {unverifiedLogins.length ? (
            <div className="guided-setup__row guided-setup__row--wrap" role="status">
              {unverifiedLogins.map((driver) => (
                <span key={driver.id} className="settings-pill" data-state="unknown">
                  {copy.loginUnverifiedForTool(driver.name.trim() || driver.id)}
                </span>
              ))}
            </div>
          ) : null}
          {total > 0 ? (
            <div className="guided-setup__filters" role="group" aria-label={copy.scanClis}>
              {([
                ['all', copy.filterAll], ['ready', copy.filterReady], ['needs_setup', copy.filterNeedsSetup],
              ] as const).map(([key, label]) => (
                <button key={key} type="button" className="guided-setup__chip" aria-pressed={driverFilter === key}
                  onClick={() => setDriverFilter(key)}>{label}</button>
              ))}
            </div>
          ) : null}
          {scanning ? (
            <div className="guided-setup__progress-wrap" role="status" aria-live="polite">
              <div className="guided-setup__progress" aria-hidden="true"><div className="guided-setup__progress-bar" /></div>
              <span className="guided-setup__progress-text">{copy.scanning}</span>
            </div>
          ) : null}
          <ul className="guided-setup__drivers">{children}</ul>
        </section>
      ) : null}
      {/* Settings has its own credentials editor; the blueprint setup edits the keys Studio keeps and lists the rest read-only. */}
      {!providersOnly && <SettingsGroup title={settings.env} note={settings.envHelp}>
        {credentials && statuses ? <CredentialRows client={credentials.client} onToast={credentials.onToast}
          statuses={statuses} onStatuses={setStatuses} onSaved={credentials.onSaved} /> : null}
        {[...keys].filter((key) => !editable.has(key)).map((key) => {
          const configured = present?.includes(key);
          return <SettingsRow key={key} label={<code>{key}</code>}>
            <span className="settings-pill" data-state={configured === undefined ? 'unknown' : configured ? 'set' : 'unset'}>
              {configured === undefined ? settings.unknown : configured ? settings.set : settings.unset}
            </span>
          </SettingsRow>;
        })}
      </SettingsGroup>}
      {doctorRole && !!doctorProviders?.length && <SettingsGroup title={settings.doctor} scope="project" note={settings.layout.doctorHelp}>
        {doctorProviders.map((provider) => <DoctorCheck key={provider} provider={provider} check={doctorRole} locale={locale} />)}
      </SettingsGroup>}
    </>;
}
