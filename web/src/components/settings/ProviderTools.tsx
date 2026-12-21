import './ProviderTools.css';
import { Children, isValidElement, useRef, useState, type ReactNode } from 'react';
import {
  cliEntryReady,
  type BatonApiClient,
  type CliDriver,
  type CliScanEntry,
  type ModelCatalogEntry,
} from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay, isDshProvider } from '../../i18n/presets';
import type { CredentialStatus } from '../../types/graph';
import type { DriverFilter } from '../guided/GuidedSetupStep';
import { Button } from '../ui/button';
import { Popover } from '../ui/Popover';
import { Segmented } from '../ui/Segmented';
import { CredentialRows, useCredentialStatuses, type CredentialSettingsProps } from './CredentialSettings';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

type Doctor = BatonApiClient['doctorRole'];
type PillState = 'set' | 'unset' | 'unknown';

export type ProviderTransport = 'cli' | 'http';

export interface ProviderModelSummary {
  id: string;
  label: string;
  contextWindow: number | null;
}

export interface ProviderChannelSummary {
  provider: string;
  transport: ProviderTransport;
  modelCount: number;
  minContextWindow: number | null;
  maxContextWindow: number | null;
  models: ProviderModelSummary[];
}

const DRIVER_RELATED_HTTP: Readonly<Record<string, readonly string[]>> = {
  claude: ['anthropic_http'],
  codex: ['openai_http'],
  gemini: ['gemini_http'],
  dsh: ['deepseek_http'],
  opencode: ['opencode_http'],
};

const HTTP_PROVIDER_ENV_KEYS: Readonly<Record<string, string>> = {
  openai_http: 'OPENAI_API_KEY',
  anthropic_http: 'ANTHROPIC_API_KEY',
  gemini_http: 'GEMINI_API_KEY',
  deepseek_http: 'DEEPSEEK_API_KEY',
  opencode_http: 'OPENCODE_API_KEY',
};

const DSH_CHANNEL_ORDER: Readonly<Record<string, number>> = {
  dsh_account: 0,
  dsh_deepseek: 1,
  dsh_opencode: 2,
};

export function providerTransport(providerId: string): ProviderTransport {
  return providerId.endsWith('_http') ? 'http' : 'cli';
}

/** Resolve a model's context window for a specific provider channel without cross-channel leakage. */
export function resolveProviderContextWindow(
  entry: Pick<ModelCatalogEntry, 'context_window' | 'provider_context_windows'>,
  provider: string,
): number | null {
  const channelWindow = entry.provider_context_windows?.[provider];
  const candidate = typeof channelWindow === 'number' && Number.isFinite(channelWindow) && channelWindow > 0
    ? channelWindow
    : entry.context_window;
  return typeof candidate === 'number' && Number.isFinite(candidate) && candidate > 0
    ? Math.round(candidate)
    : null;
}

export function formatContextWindowTokens(tokens: number | null | undefined): string {
  if (typeof tokens !== 'number' || !Number.isFinite(tokens) || tokens <= 0) return '-';
  if (tokens >= 1_000_000) {
    const millions = tokens / 1_000_000;
    return `${Number.isInteger(millions) ? millions : Number(millions.toFixed(1))}M`;
  }
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}K`;
  return String(Math.round(tokens));
}

export function formatContextWindowRange(min: number | null, max: number | null): string | null {
  if (min === null || max === null) return null;
  const minText = formatContextWindowTokens(min);
  const maxText = formatContextWindowTokens(max);
  return minText === maxText ? maxText : `${minText}-${maxText}`;
}

/** Aggregate available models and isolated context window bounds for a single provider channel. */
export function summarizeProviderChannel(
  provider: string,
  models: readonly ModelCatalogEntry[],
): ProviderChannelSummary {
  const matched = models
    .filter((entry) => entry.providers.includes(provider))
    .sort((left, right) => left.rank - right.rank || left.id.localeCompare(right.id));
  const items: ProviderModelSummary[] = matched.map((entry) => ({
    id: entry.id,
    label: entry.label || entry.id,
    contextWindow: resolveProviderContextWindow(entry, provider),
  }));
  const windows = items
    .map((item) => item.contextWindow)
    .filter((value): value is number => value !== null);
  return {
    provider,
    transport: providerTransport(provider),
    modelCount: items.length,
    minContextWindow: windows.length > 0 ? Math.min(...windows) : null,
    maxContextWindow: windows.length > 0 ? Math.max(...windows) : null,
    models: items,
  };
}

/** Collect the ordered CLI and related HTTP channels associated with a CLI driver card. */
export function channelsForDriver(
  driver: Pick<CliDriver, 'id' | 'provider_ids'>,
  configuredProviders: readonly string[] = [],
  catalogModels: readonly ModelCatalogEntry[] = [],
): string[] {
  const known = new Set<string>([
    ...configuredProviders,
    ...catalogModels.flatMap((entry) => entry.providers),
  ]);
  const ordered = new Set<string>(driver.provider_ids);
  if (driver.id === 'dsh') {
    const dshChannels = [...known]
      .filter(isDshProvider)
      .sort((a, b) => (DSH_CHANNEL_ORDER[a] ?? 99) - (DSH_CHANNEL_ORDER[b] ?? 99) || a.localeCompare(b));
    for (const pid of dshChannels) ordered.add(pid);
  }
  for (const httpId of DRIVER_RELATED_HTTP[driver.id] ?? []) {
    if (ordered.has(httpId) || known.has(httpId)) ordered.add(httpId);
  }
  const all = [...ordered];
  return [
    ...all.filter((pid) => providerTransport(pid) === 'cli'),
    ...all.filter((pid) => providerTransport(pid) === 'http'),
  ];
}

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

function DoctorCheckInline({ provider, check, locale }: { provider: string; check: Doctor; locale: Locale }) {
  const copy = MESSAGES[locale].settings;
  const [status, setStatus] = useState<'working' | 'doctorOk' | 'doctorFailed' | null>(null);
  async function run() {
    setStatus('working');
    try { setStatus((await check({ provider })).ok ? 'doctorOk' : 'doctorFailed'); }
    catch { setStatus('doctorFailed'); }
  }
  return (
    <span className="provider-card__doctor" data-provider-doctor={provider}>
      {status && <span role="status" className="settings-pill" data-state={status}>{copy[status]}</span>}
      <Button size="sm" variant="outline" disabled={status === 'working'} aria-label={copy.doctor + ' ' + provider} onClick={run}>
        {copy.layout.check}
      </Button>
    </span>
  );
}

function maskedKeyPresentation(
  key: string,
  statuses: CredentialStatus[] | null,
  present: string[] | null,
  locale: Locale,
): { state: PillState; label: string } {
  const settings = MESSAGES[locale].settings;
  const cards = settings.providerCards;
  const status = statuses?.find((item) => item.provider_key === key);
  if (status) {
    if (status.source === 'env') return { state: 'set', label: cards.keyFromEnv };
    if (status.configured) {
      return {
        state: 'set',
        label: status.masked ? `${cards.keySaved} ${status.masked}` : settings.set,
      };
    }
    return { state: 'unset', label: cards.keyNotSet };
  }
  if (present === null) return { state: 'unknown', label: settings.unknown };
  return present.includes(key)
    ? { state: 'set', label: settings.set }
    : { state: 'unset', label: settings.unset };
}

function ProviderKeyPopover({
  cardId,
  keys,
  locale,
  credentials,
  statuses,
  onStatuses,
}: {
  cardId: string;
  keys: readonly string[];
  locale: Locale;
  credentials: CredentialSettingsProps & { onSaved(): void };
  statuses: CredentialStatus[];
  onStatuses(statuses: CredentialStatus[]): void;
}) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const copy = MESSAGES[locale].settings.providerCards;
  return (
    <>
      <Button
        ref={triggerRef}
        size="xs"
        variant="outline"
        aria-expanded={open}
        data-provider-key-trigger={cardId}
        onClick={() => setOpen((current) => !current)}
      >
        {copy.manageKey}
      </Button>
      <Popover
        open={open}
        anchorRef={triggerRef}
        onClose={() => setOpen(false)}
        className="provider-card__popover"
        data-provider-key-popover={cardId}
      >
        <div className="provider-card__popover-head">
          <span className="provider-card__popover-title">{copy.apiKeyLabel}</span>
          <Button size="xs" variant="ghost" onClick={() => setOpen(false)}>{copy.closeKeyPopover}</Button>
        </div>
        <CredentialRows
          client={credentials.client}
          onToast={credentials.onToast}
          statuses={statuses}
          onStatuses={onStatuses}
          onSaved={credentials.onSaved}
          keys={keys}
        />
      </Popover>
    </>
  );
}

function ChannelModelsPopover({
  summary,
  locale,
}: {
  summary: ProviderChannelSummary;
  locale: Locale;
}) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const copy = MESSAGES[locale].settings.providerCards;
  const channelLabel = formatProviderDisplay(summary.provider);
  return (
    <>
      <Button
        ref={triggerRef}
        size="xs"
        variant="ghost"
        aria-expanded={open}
        data-channel-models-trigger={summary.provider}
        onClick={() => setOpen((current) => !current)}
      >
        {copy.viewModels}
      </Button>
      <Popover
        open={open}
        anchorRef={triggerRef}
        onClose={() => setOpen(false)}
        className="provider-card__popover"
        data-channel-models-popover={summary.provider}
      >
        <div className="provider-card__popover-head">
          <span className="provider-card__popover-title">{copy.modelsPopoverTitle(channelLabel)}</span>
          <Button size="xs" variant="ghost" onClick={() => setOpen(false)}>{copy.closeKeyPopover}</Button>
        </div>
        {summary.models.length === 0 ? (
          <p className="provider-card__empty">{copy.noModels}</p>
        ) : (
          <ul className="provider-card__models-list">
            {summary.models.map((model) => (
              <li key={model.id} className="provider-card__model-row" data-channel-model-item={model.id}>
                <span className="provider-card__model-meta">
                  <span className="provider-card__model-label">{model.label}</span>
                  <code className="provider-card__model-id">{model.id}</code>
                </span>
                <span className="provider-card__model-window">
                  {model.contextWindow !== null ? formatContextWindowTokens(model.contextWindow) : copy.contextUnknown}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Popover>
    </>
  );
}

function ChannelSummaryList({
  channels,
  catalogModels,
  locale,
}: {
  channels: readonly string[];
  catalogModels: readonly ModelCatalogEntry[];
  locale: Locale;
}) {
  const copy = MESSAGES[locale].settings.providerCards;
  if (channels.length === 0) return null;
  return (
    <div className="provider-card__channels">
      {channels.map((channel) => {
        const summary = summarizeProviderChannel(channel, catalogModels);
        const range = formatContextWindowRange(summary.minContextWindow, summary.maxContextWindow);
        return (
          <div
            key={channel}
            className="provider-card__channel"
            data-provider-channel={channel}
            data-channel-transport={summary.transport}
          >
            <span className="provider-card__channel-name">
              <span>{formatProviderDisplay(channel)}</span>
              <span className="settings-pill" data-state="unknown">
                {summary.transport === 'http' ? copy.channelHttp : copy.channelCli}
              </span>
            </span>
            <span className="provider-card__channel-metrics">
              <span
                className="settings-pill"
                data-state={summary.modelCount > 0 ? 'set' : 'unset'}
                data-channel-models={channel}
              >
                {copy.modelsCount(summary.modelCount)}
              </span>
              <span
                className="settings-pill"
                data-state={range ? 'set' : 'unknown'}
                data-channel-window={channel}
              >
                {range ? copy.contextSummary(range) : copy.contextUnknown}
              </span>
              {summary.modelCount > 0 && <ChannelModelsPopover summary={summary} locale={locale} />}
            </span>
          </div>
        );
      })}
    </div>
  );
}

interface DriverCardItem {
  driver: CliDriver;
  entry: CliScanEntry | undefined;
  element: ReactNode;
}

function extractDriverItems(children: ReactNode): { items: DriverCardItem[]; fallback: ReactNode[] } {
  const items: DriverCardItem[] = [];
  const fallback: ReactNode[] = [];
  Children.forEach(children, (child) => {
    if (isValidElement<{ driver?: CliDriver; entry?: CliScanEntry }>(child) && child.props.driver) {
      items.push({ driver: child.props.driver, entry: child.props.entry, element: child });
    } else if (child !== null && child !== undefined && typeof child !== 'boolean') {
      fallback.push(child);
    }
  });
  return { items, fallback };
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

export interface ProviderToolsProps {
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
  /** Real model catalog entries used for per-channel model counts and isolated context window summaries. */
  catalogModels?: readonly ModelCatalogEntry[];
  /** Configured provider channels in baton.toml (CLI and HTTP). */
  configuredProviders?: readonly string[];
  children: ReactNode;
}

export function ProviderTools({ locale, showDrivers, readyCount, total, isBusy, scanning, onScan,
  onSyncModels, syncingModels = false, onCollapse,
  providersOnly, driverFilter, setDriverFilter, envKeys, present, credentials, doctorProviders, doctorRole,
  catalogModels = [], configuredProviders = [], children }: ProviderToolsProps) {
  const copy = MESSAGES[locale].guided.setup;
  const settings = MESSAGES[locale].settings;
  const cardCopy = settings.providerCards;
  const keys = new Set(['OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'OPENCODE_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', ...envKeys]);
  const [statuses, setStatuses] = useCredentialStatuses(credentials?.client);
  const readOnlyRow = (key: string) => {
    const configured = present?.includes(key);
    return <SettingsRow key={key} label={<code>{key}</code>}>
      <span className="settings-pill" data-state={configured === undefined ? 'unknown' : configured ? 'set' : 'unset'}>
        {configured === undefined ? settings.unknown : configured ? settings.set : settings.unset}
      </span>
    </SettingsRow>;
  };
  const unverifiedLogins = unverifiedLoginDrivers(children);
  const { items: driverItems, fallback: nonDriverChildren } = extractDriverItems(children);
  const doctorSet = new Set(doctorProviders ?? []);
  const coveredProviders = new Set<string>();
  const coveredDoctorProviders = new Set<string>();

  const driverCards = providersOnly
    ? driverItems.map(({ driver, entry, element }) => {
      const channels = channelsForDriver(driver, configuredProviders, catalogModels);
      for (const pid of channels) coveredProviders.add(pid);
      const cliReady = cliEntryReady(entry);
      const hasCliChannel = channels.some((pid) => providerTransport(pid) === 'cli');
      const hasHttpChannel = channels.some((pid) => providerTransport(pid) === 'http');
      const cardEnvKeys = [...new Set([
        ...driver.env_keys,
        ...channels
          .map((pid) => HTTP_PROVIDER_ENV_KEYS[pid])
          .filter((key): key is string => Boolean(key)),
      ])];
      const keyViews = cardEnvKeys.map((key) => ({
        key,
        ...maskedKeyPresentation(key, statuses, present, locale),
      }));
      const httpState: PillState = keyViews.some((item) => item.state === 'set')
        ? 'set'
        : keyViews.some((item) => item.state === 'unset')
          ? 'unset'
          : 'unknown';
      const managedKeys = statuses
        ? cardEnvKeys.filter((key) => statuses.some((status) => status.provider_key === key))
        : [];
      const cardDoctorProviders = doctorRole
        ? channels.filter((pid) => doctorSet.has(pid))
        : [];
      for (const pid of cardDoctorProviders) coveredDoctorProviders.add(pid);
      const healthPill = cliReady
        ? entry?.auth_verified === true
          ? { state: 'set' as const, label: cardCopy.healthVerified }
          : { state: 'unknown' as const, label: cardCopy.healthUnchecked }
        : entry
          ? { state: 'unset' as const, label: cardCopy.healthOffline }
          : null;

      return (
        <article
          key={driver.id}
          className="provider-card"
          data-provider-card={driver.id}
          data-provider-ready={cliReady ? 'true' : 'false'}
        >
          <ul className="provider-card__driver-list">{element}</ul>

          <div className="provider-card__status-row">
            {hasCliChannel && (
              <span
                className="settings-pill"
                data-provider-readiness="cli"
                data-state={cliReady ? 'set' : entry ? 'unset' : 'unknown'}
              >
                {cliReady ? cardCopy.cliReady : entry ? cardCopy.cliNeedsSetup : cardCopy.cliChecking}
              </span>
            )}
            {(hasHttpChannel || cardEnvKeys.length > 0) && (
              <span
                className="settings-pill"
                data-provider-readiness="http"
                data-state={httpState}
              >
                {httpState === 'set' ? cardCopy.httpReady : httpState === 'unset' ? cardCopy.httpUnset : cardCopy.httpUnknown}
              </span>
            )}
            {healthPill && (
              <span
                className="settings-pill"
                data-provider-health={healthPill.state}
                data-state={healthPill.state}
              >
                {healthPill.label}
              </span>
            )}
            {doctorRole && cardDoctorProviders.map((provider) => (
              <DoctorCheckInline key={provider} provider={provider} check={doctorRole} locale={locale} />
            ))}
          </div>

          {cardEnvKeys.length > 0 && (
            <div className="provider-card__keys">
              <div className="provider-card__key-list">
                {keyViews.map(({ key, state, label }) => (
                  <span key={key} className="provider-card__key-item">
                    <code>{key}</code>
                    <span className="settings-pill" data-provider-key={key} data-state={state}>{label}</span>
                  </span>
                ))}
              </div>
              {credentials && statuses && managedKeys.length > 0 && (
                <ProviderKeyPopover
                  cardId={driver.id}
                  keys={managedKeys}
                  locale={locale}
                  credentials={credentials}
                  statuses={statuses}
                  onStatuses={setStatuses}
                />
              )}
            </div>
          )}

          <ChannelSummaryList channels={channels} catalogModels={catalogModels} locale={locale} />
        </article>
      );
    })
    : [];

  const standaloneProviders = providersOnly
    ? [...new Set([...configuredProviders, ...(doctorProviders ?? [])])].filter((pid) => {
      if (coveredProviders.has(pid)) return false;
      if (driverFilter === 'all') return true;
      const envKey = HTTP_PROVIDER_ENV_KEYS[pid];
      if (!envKey) return driverFilter === 'needs_setup';
      const isReady = maskedKeyPresentation(envKey, statuses, present, locale).state === 'set';
      return driverFilter === 'ready' ? isReady : !isReady;
    })
    : [];

  const standaloneCards = standaloneProviders.map((provider) => {
    const transport = providerTransport(provider);
    const envKey = HTTP_PROVIDER_ENV_KEYS[provider];
    const keyView = envKey ? maskedKeyPresentation(envKey, statuses, present, locale) : null;
    const managed = Boolean(envKey && statuses?.some((status) => status.provider_key === envKey));
    const hasDoctor = Boolean(doctorRole && doctorSet.has(provider));
    if (hasDoctor) coveredDoctorProviders.add(provider);

    return (
      <article
        key={provider}
        className="provider-card provider-card--standalone"
        data-provider-card={provider}
        data-provider-ready={keyView?.state === 'set' ? 'true' : 'false'}
      >
        <div className="provider-card__standalone-head">
          <div className="provider-card__standalone-title">
            <span className="provider-card__name">{formatProviderDisplay(provider)}</span>
            <code className="provider-card__id">{provider}</code>
          </div>
          <div className="provider-card__channel-metrics">
            {transport === 'http' ? (
              <span
                className="settings-pill"
                data-provider-readiness="http"
                data-state={keyView?.state ?? 'unknown'}
              >
                {keyView?.state === 'set' ? cardCopy.httpReady : keyView?.state === 'unset' ? cardCopy.httpUnset : cardCopy.httpUnknown}
              </span>
            ) : (
              <span className="settings-pill" data-provider-readiness="cli" data-state="unknown">
                {cardCopy.channelCli}
              </span>
            )}
            {hasDoctor && doctorRole && (
              <DoctorCheckInline provider={provider} check={doctorRole} locale={locale} />
            )}
          </div>
        </div>

        {envKey && keyView && (
          <div className="provider-card__keys">
            <div className="provider-card__key-list">
              <span className="provider-card__key-item">
                <code>{envKey}</code>
                <span className="settings-pill" data-provider-key={envKey} data-state={keyView.state}>{keyView.label}</span>
              </span>
            </div>
            {credentials && statuses && managed && (
              <ProviderKeyPopover
                cardId={provider}
                keys={[envKey]}
                locale={locale}
                credentials={credentials}
                statuses={statuses}
                onStatuses={setStatuses}
              />
            )}
          </div>
        )}

        <ChannelSummaryList channels={[provider]} catalogModels={catalogModels} locale={locale} />
      </article>
    );
  });

  const remainingDoctorProviders = (doctorProviders ?? []).filter((provider) => !coveredDoctorProviders.has(provider));

  return <>
      {showDrivers ? (
        <section
          id={providersOnly ? 'settings-tools' : undefined}
          className={providersOnly ? 'guided-setup__card provider-tools' : 'guided-setup__card'}
          data-provider-cards={providersOnly ? 'true' : undefined}
        >
          <div className="guided-setup__row guided-setup__row--spread guided-setup__row--wrap provider-tools__toolbar">
            <div className="guided-setup__title-group">
              <h3 className="guided-setup__title">{copy.aiTools}</h3>
              {total > 0 ? <span className="guided-setup__count" data-ready={readyCount > 0}>
                {copy.scanSummary(readyCount, total)}
              </span> : null}
            </div>
            <div className="guided-setup__actions">
              <Button size="sm" variant="outline" disabled={isBusy} onClick={onScan}>
                {scanning ? copy.scanning : copy.rescan}
              </Button>
              {onSyncModels ? (
                <Button size="sm" variant="outline" disabled={isBusy} onClick={onSyncModels}>
                  {syncingModels ? copy.syncingModels : copy.syncModels}
                </Button>
              ) : null}
              {!providersOnly && readyCount > 0 ? (
                <Button size="sm" variant="outline" onClick={onCollapse}>
                  {MESSAGES[locale].glossary.close}
                </Button>
              ) : null}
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
            <div className="provider-tools__filters">
              <Segmented
                aria-label={copy.scanClis}
                value={driverFilter}
                onChange={setDriverFilter}
                options={[
                  { value: 'all', label: copy.filterAll },
                  { value: 'ready', label: copy.filterReady },
                  { value: 'needs_setup', label: copy.filterNeedsSetup },
                ]}
              />
            </div>
          ) : null}
          {scanning ? (
            <div className="guided-setup__progress-wrap" role="status" aria-live="polite">
              <div className="guided-setup__progress" aria-hidden="true"><div className="guided-setup__progress-bar" /></div>
              <span className="guided-setup__progress-text">{copy.scanning}</span>
            </div>
          ) : null}
          {providersOnly ? (
            <>
              {(driverCards.length > 0 || standaloneCards.length > 0) && (
                <div className="provider-cards" data-provider-card-grid="true">
                  {driverCards}
                  {standaloneCards}
                </div>
              )}
              {nonDriverChildren.length > 0 && (
                <ul className="guided-setup__drivers">{nonDriverChildren}</ul>
              )}
            </>
          ) : (
            <ul className="guided-setup__drivers">{children}</ul>
          )}
        </section>
      ) : null}
      {/* Settings has its own credentials editor; the blueprint setup keeps its key list and order, editing the keys Studio keeps. */}
      {!providersOnly && <SettingsGroup title={settings.env} note={settings.envHelp}>
        {credentials && statuses ? <CredentialRows client={credentials.client} onToast={credentials.onToast}
          statuses={statuses} onStatuses={setStatuses} onSaved={credentials.onSaved}
          keys={[...keys]} renderOther={readOnlyRow} /> : [...keys].map(readOnlyRow)}
      </SettingsGroup>}
      {doctorRole && remainingDoctorProviders.length > 0 && (
        <SettingsGroup title={settings.doctor} scope="project" note={settings.layout.doctorHelp}>
          {remainingDoctorProviders.map((provider) => (
            <DoctorCheck key={provider} provider={provider} check={doctorRole} locale={locale} />
          ))}
        </SettingsGroup>
      )}
    </>;
}
