import './ProviderTools.css';
import { CircleAlert, CircleCheck, CircleHelp } from 'lucide-react';
import { Children, isValidElement, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  cliEntryReady,
  type BatonApiClient,
  type CliDriver,
  type CliScanEntry,
  type ModelCatalogEntry,
} from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatDshChannelLabel, formatProviderDisplay, isDshProvider } from '../../i18n/presets';
import { notifyLandingData } from '../../lib/locationLanding';
import type { CredentialStatus } from '../../types/graph';
import type { DriverFilter } from '../guided/GuidedSetupStep';
import { Button } from '../ui/button';
import { Popover } from '../ui/Popover';
import { Segmented } from '../ui/Segmented';
import { CredentialRows, useCredentialStatuses, type CredentialSettingsProps } from './CredentialSettings';
import { PROVIDER_COPY } from './providerCopy';
import { SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';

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

type DoctorState = 'working' | 'doctorOk' | 'doctorFailed';

/** The one line a card leads with: can this tool be used, and if not, what is missing. */
interface CardStatus {
  state: 'ok' | 'todo' | 'failed' | 'unknown';
  label: string;
  hint?: string;
}

const STATUS_ICONS = { ok: CircleCheck, todo: CircleAlert, failed: CircleAlert, unknown: CircleHelp } as const;

function driverStatus(entry: CliScanEntry | undefined, canCheck: boolean, apiUsable: boolean, locale: Locale): CardStatus {
  const copy = MESSAGES[locale].settings.providerCards;
  if (!entry) return { state: 'unknown', label: copy.statusChecking };
  if (cliEntryReady(entry)) {
    return entry.auth_verified === true
      ? { state: 'ok', label: copy.statusUsable }
      : { state: 'unknown', label: copy.statusUnverified, hint: canCheck ? copy.hintUnverified : copy.hintUnverifiedNoCheck };
  }
  if (apiUsable) return { state: 'ok', label: copy.statusViaApi, hint: copy.hintViaApi };
  if (entry.status === 'ready') return { state: 'todo', label: copy.statusKeyMissing, hint: copy.hintKeyMissing };
  return { state: 'todo', label: entry.status === 'installed_unauthenticated' ? copy.statusNeedsLogin : copy.statusMissing };
}

/** One tool or service: its status and check up front, everything else behind the details. */
function ProviderCard({
  id, ready, head, status: scanned, doctorProviders, check, resetKey, health: scannedHealth, facts, keys, keysFirst, extra, channels, catalogModels, locale,
}: {
  id: string;
  ready: boolean;
  head: ReactNode;
  status: CardStatus;
  doctorProviders: readonly string[];
  check: Doctor | undefined;
  /** A new scan or key makes earlier check results stale. */
  resetKey: unknown;
  /** What the scan says about reaching the tool; a check run here overrides it. Omitted for services without one. */
  health?: PillState;
  facts: ReactNode;
  keys: ReactNode;
  /** The key is what is missing, so it must not hide behind the details. */
  keysFirst: boolean;
  /** Settings of this provider only, shown with its keys. */
  extra?: ReactNode;
  channels: readonly string[];
  catalogModels: readonly ModelCatalogEntry[];
  locale: Locale;
}) {
  const settings = MESSAGES[locale].settings;
  const copy = settings.providerCards;
  const own = PROVIDER_COPY[locale];
  const [results, setResults] = useState<Record<string, DoctorState>>({});
  // A check started before a new scan or key says nothing about what is set up now.
  const round = useRef(0);
  useEffect(() => { round.current += 1; setResults({}); }, [resetKey]);
  async function run(provider: string) {
    if (!check) return;
    const started = round.current;
    const put = (state: DoctorState) => { if (round.current === started) setResults((current) => ({ ...current, [provider]: state })); };
    put('working');
    try { put((await check({ provider })).ok ? 'doctorOk' : 'doctorFailed'); }
    catch { put('doctorFailed'); }
  }
  const checked = Object.values(results);
  const status: CardStatus = checked.includes('working') ? { state: 'unknown', label: copy.statusTesting }
    : checked.includes('doctorFailed') ? { state: 'failed', label: copy.statusFailed, hint: copy.hintFailed }
      : checked.includes('doctorOk') ? { state: 'ok', label: copy.statusUsable }
        : scanned;
  const Icon = STATUS_ICONS[status.state];
  const health = scannedHealth && (checked.includes('doctorFailed') ? 'unset' : checked.includes('doctorOk') ? 'set' : scannedHealth);
  return (
    <article className="provider-card" data-provider-card={id} data-provider-ready={ready ? 'true' : 'false'}>
      <div className="provider-card__main">
        <div className="provider-card__head">{head}</div>
        <div className="provider-card__verdict">
          <div aria-live="polite">
            <p className="provider-card__status" data-provider-status={status.state}>
              <Icon size={14} aria-hidden="true" />{status.label}
            </p>
            {status.hint && <p className="provider-card__hint">{status.hint}</p>}
          </div>
          {check && doctorProviders.map((provider) => (
            <Button key={provider} size="sm" variant="outline" data-provider-doctor={provider}
              disabled={results[provider] === 'working'} aria-label={settings.doctor + ' ' + provider} onClick={() => void run(provider)}>
              {settings.layout.check}{doctorProviders.length > 1 && ` · ${formatDshChannelLabel(provider, locale)}`}
            </Button>
          ))}
        </div>
      </div>
      {keysFirst && keys}
      <details className="provider-card__details">
        <summary>{ready ? own.manage : own.setUp}</summary>
        <div className="provider-card__status-row">
          {facts}
          {health && (
            <span className="settings-pill" data-provider-health={health} data-state={health}>
              {health === 'set' ? copy.healthVerified : health === 'unset' ? copy.healthOffline : copy.healthUnchecked}
            </span>
          )}
        </div>
        {!keysFirst && keys}
        {extra}
        <ChannelSummaryList channels={channels} catalogModels={catalogModels} locale={locale} />
      </details>
    </article>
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
        aria-label={copy.modelsPopoverTitle(channelLabel)}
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
  /** Settings only: the OpenCode account panel for its card, and the provider the user adds. */
  openCode?: ReactNode;
  custom?: { ready: boolean; card: ReactNode };
  children: ReactNode;
}

export function ProviderTools({ locale, showDrivers, readyCount, total, isBusy, scanning, onScan,
  onSyncModels, syncingModels = false, onCollapse,
  providersOnly, driverFilter, setDriverFilter, envKeys, present, credentials, doctorProviders, doctorRole,
  catalogModels = [], configuredProviders = [], openCode, custom, children }: ProviderToolsProps) {
  const copy = MESSAGES[locale].guided.setup;
  const settings = MESSAGES[locale].settings;
  const cardCopy = settings.providerCards;
  const keys = new Set(['OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'OPENCODE_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', ...envKeys]);
  const [statuses, setStatuses, keyLoad] = useCredentialStatuses(credentials?.client);
  // A link to a key waits for the list; let it try again once the list is there.
  useEffect(() => { notifyLandingData(); }, [statuses, keyLoad.failed]);
  // A key saved in the list below changes which tools are ready.
  const seenStatuses = useRef(statuses);
  useEffect(() => {
    if (providersOnly && seenStatuses.current && statuses !== seenStatuses.current) credentials?.onSaved();
    seenStatuses.current = statuses;
  }, [statuses]);
  /** The keys of one card, each typed right where its provider is. */
  const editableKeys = (keys: readonly string[]) => credentials && statuses && keys.length > 0
    && <div className="settings-card"><CredentialRows client={credentials.client} onToast={credentials.onToast} statuses={statuses} onStatuses={setStatuses} keys={keys} /></div>;
  const shownKeys = new Set(['OPENCODE_API_KEY', 'VIBEBATON_ASSISTANT_API_KEY']);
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

  const missing = new Set(driverItems.filter(({ entry }) => entry?.status === 'missing' || entry?.status === 'prereq_missing').map(({ driver }) => driver.id));
  const driverCards = providersOnly
    ? driverItems.map(({ driver, entry, element }) => {
      const channels = channelsForDriver(driver, configuredProviders, catalogModels);
      for (const pid of channels) coveredProviders.add(pid);
      const cliReady = cliEntryReady(entry);
      const hasCliChannel = channels.some((pid) => providerTransport(pid) === 'cli');
      const hasHttpChannel = channels.some((pid) => providerTransport(pid) === 'http');
      const cardEnvKeys = [...new Set([
        ...driver.env_keys,
        ...(driver.id === 'claude' ? ['CLAUDE_CODE_OAUTH_TOKEN'] : []),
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
        ? cardEnvKeys.filter((key) => !shownKeys.has(key) && statuses.some((status) => status.provider_key === key))
        : [];
      for (const key of managedKeys) shownKeys.add(key);
      const cardDoctorProviders = doctorRole
        ? channels.filter((pid) => doctorSet.has(pid))
        : [];
      for (const pid of cardDoctorProviders) coveredDoctorProviders.add(pid);
      const apiUsable = channels.some((pid) => providerTransport(pid) === 'http' && configuredProviders.includes(pid)
        && keyViews.some((item) => item.key === HTTP_PROVIDER_ENV_KEYS[pid] && item.state === 'set'));
      const health: PillState | undefined = cliReady ? (entry?.auth_verified === true ? 'set' : 'unknown') : entry ? 'unset' : undefined;

      return (
        <ProviderCard
          key={driver.id}
          id={driver.id}
          ready={cliReady || apiUsable}
          head={<ul className="provider-card__driver-list">{element}</ul>}
          status={driverStatus(entry, cardDoctorProviders.length > 0, apiUsable, locale)}
          doctorProviders={cardDoctorProviders}
          check={doctorRole}
          resetKey={entry}
          health={health}
          facts={<>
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
          </>}
          keysFirst={entry?.status === 'ready' && !cliReady}
          extra={driver.id === 'opencode' && openCode}
          keys={managedKeys.length > 0 ? editableKeys(managedKeys) : cardEnvKeys.length > 0 && driver.id !== 'opencode' && (
            <div className="provider-card__keys">
              <div className="provider-card__key-list">
                {keyViews.map(({ key, state, label }) => (
                  <span key={key} className="provider-card__key-item">
                    <code>{key}</code>
                    <span className="settings-pill" data-provider-key={key} data-state={state}>{label}</span>
                  </span>
                ))}
              </div>
            </div>
          )}
          channels={channels}
          catalogModels={catalogModels}
          locale={locale}
        />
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
    const managed = Boolean(envKey && !shownKeys.has(envKey) && statuses?.some((status) => status.provider_key === envKey));
    if (managed) shownKeys.add(envKey);
    const hasDoctor = Boolean(doctorRole && doctorSet.has(provider));
    if (hasDoctor) coveredDoctorProviders.add(provider);

    const status: CardStatus = keyView?.state === 'set' ? { state: 'unknown', label: cardCopy.statusKeySet, hint: hasDoctor ? cardCopy.hintKeySet : undefined }
      : keyView?.state === 'unset' ? { state: 'todo', label: cardCopy.statusKeyMissing, hint: cardCopy.hintKeyMissing }
        : { state: 'unknown', label: hasDoctor ? cardCopy.statusUntested : cardCopy.statusUnknown };
    return (
      <ProviderCard
        key={provider}
        id={provider}
        ready={keyView?.state === 'set'}
        head={(
          <div className="provider-card__standalone-title">
            <span className="provider-card__name">{formatProviderDisplay(provider)}</span>
            <code className="provider-card__id">{provider}</code>
          </div>
        )}
        status={status}
        doctorProviders={hasDoctor ? [provider] : []}
        check={doctorRole}
        resetKey={keyView?.state}
        facts={transport === 'http' ? (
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
        keysFirst={keyView?.state === 'unset'}
        keys={managed ? editableKeys([envKey]) : envKey && keyView && (
          <div className="provider-card__keys">
            <div className="provider-card__key-list">
              <span className="provider-card__key-item">
                <code>{envKey}</code>
                <span className="settings-pill" data-provider-key={envKey} data-state={keyView.state}>{keyView.label}</span>
              </span>
            </div>
          </div>
        )}
        channels={[provider]}
        catalogModels={catalogModels}
        locale={locale}
      />
    );
  });

  const remainingDoctorProviders = (doctorProviders ?? []).filter((provider) => !coveredDoctorProviders.has(provider));

  if (providersOnly) {
    const own = PROVIDER_COPY[locale];
    const cards = [...driverCards.filter((card) => !missing.has(card.key ?? '')), ...standaloneCards];
    const connected = cards.filter((card) => card.props.ready);
    const connectedCount = connected.length + (custom?.ready ? 1 : 0);
    const waiting = cards.filter((card) => !card.props.ready);
    const otherKeys = (statuses ?? []).map(({ provider_key }) => provider_key).filter((key) => !shownKeys.has(key));
    return <>
      <section id="settings-tools" className="settings-group provider-tools" data-provider-cards="true">
        <div className="settings-group__head provider-tools__toolbar">
          <h3>{own.connected}{connectedCount > 0 && ` (${connectedCount})`}</h3>
          <div className="guided-setup__actions">
            <Button size="sm" variant="ghost" disabled={isBusy} onClick={onScan}>{scanning ? copy.scanning : copy.rescan}</Button>
            {onSyncModels && <Button size="sm" variant="ghost" disabled={isBusy} onClick={onSyncModels}>
              {syncingModels ? copy.syncingModels : copy.syncModels}</Button>}
          </div>
        </div>
        {scanning && <div className="guided-setup__progress-wrap" role="status" aria-live="polite">
          <div className="guided-setup__progress" aria-hidden="true"><div className="guided-setup__progress-bar" /></div>
          <span className="guided-setup__progress-text">{copy.scanning}</span>
        </div>}
        <div className="provider-cards" data-provider-card-grid="true">
          {connected}
          {custom?.ready && custom.card}
          {!connected.length && !custom?.ready && !scanning && <p className="settings-placeholder">{own.noneConnected}</p>}
        </div>
      </section>
      <section id="settings-credentials" className="settings-group provider-tools" data-settings-loading={credentials && !statuses && !keyLoad.failed ? 'true' : undefined}>
        <div className="settings-group__head"><h3>{own.available}</h3></div>
        {credentials && !statuses && <div className="settings-card"><SettingsLoadState failed={keyLoad.failed}
          message={own.keysFailed} onRetry={keyLoad.retry} /></div>}
        <div className="provider-cards">
          {waiting}
          {custom && !custom.ready && custom.card}
          {editableKeys(otherKeys)}
        </div>
        {missing.size > 0 && <details className="provider-tools__missing" data-provider-missing="true">
          <summary>{cardCopy.notInstalled(missing.size)}</summary>
          <div className="provider-cards">{driverCards.filter((card) => missing.has(card.key ?? ''))}</div>
        </details>}
        {nonDriverChildren.length > 0 && <ul className="guided-setup__drivers">{nonDriverChildren}</ul>}
      </section>
      {doctorRole && remainingDoctorProviders.length > 0 && (
        <SettingsGroup title={settings.doctor} scope="project" note={settings.layout.doctorHelp}>
          {remainingDoctorProviders.map((provider) => <DoctorCheck key={provider} provider={provider} check={doctorRole} locale={locale} />)}
        </SettingsGroup>
      )}
    </>;
  }
  return <>
      {showDrivers ? (
        <section className="guided-setup__card">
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
              {readyCount > 0 ? (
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
          <ul className="guided-setup__drivers">{children}</ul>
        </section>
      ) : null}
      <SettingsGroup title={settings.env} note={settings.envHelp}>
        {credentials && statuses ? <CredentialRows client={credentials.client} onToast={credentials.onToast}
          statuses={statuses} onStatuses={setStatuses} onSaved={credentials.onSaved}
          keys={[...keys]} renderOther={readOnlyRow} /> : [...keys].map(readOnlyRow)}
      </SettingsGroup>
      {doctorRole && remainingDoctorProviders.length > 0 && (
        <SettingsGroup title={settings.doctor} scope="project" note={settings.layout.doctorHelp}>
          {remainingDoctorProviders.map((provider) => (
            <DoctorCheck key={provider} provider={provider} check={doctorRole} locale={locale} />
          ))}
        </SettingsGroup>
      )}
    </>;
}
