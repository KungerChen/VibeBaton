import './AssistantSettings.css';
import { useEffect, useId, useRef, useState } from 'react';
import { useLiveClock } from '../../engine/liveClock';
import { useI18n } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { notifyLandingData } from '../../lib/locationLanding';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
import { assistantApi, assistantModelsFromError, type AssistantApiClient } from '../assistant/api';
import { resolveAssistantConnection } from '../assistant/AssistantRoot';
import { useAssistantStore } from '../assistant/assistantStore';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import {
  tierFromDecision, type AssistantConfig, type AssistantConfigUpdate, type AssistantModelOption, type AssistantModelsResponse,
  type AssistantProfile,
} from '../assistant/types';
import { Button } from '../ui/button';
import { Input, Select } from '../ui/input';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { Switch } from '../ui/switch';
import { AssistantUsageGroup } from './AssistantUsageGroup';
import { SETTINGS_COPY } from './copy';
import { PersonaSettings } from './PersonaSettings';
import { SettingsGroup, SettingsLoadState, SettingsRow, useKeepFocus } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

export type AssistantSettingsClient = Pick<
  AssistantApiClient, 'getConfig' | 'updateConfig' | 'probe' | 'getModels' | 'getUsage' | 'fetchProfile' | 'putProfile' | 'previewProfile'
>;

export interface AssistantSettingsProps {
  client?: AssistantSettingsClient;
  /** True when the current workspace has a running build. */
  running?: boolean;
  onOpenProviders?(): void;
  onProfileSaved?(profile: AssistantProfile): void;
  onToast?(message: string, kind?: 'ok' | 'err'): void;
}

/** A model of a provider that is already set up. Nothing on this page can add a key or an address. */
interface Choice { key: string; channel: 'api' | 'cli'; provider: string; destination: string; option: AssistantModelOption }

const EMPTY = '—';
/** The ranges assistant_config.py accepts, outside which it falls back silently, and its defaults. */
const ADVANCED = [
  { name: 'context_window_tokens', hint: null, min: 1, max: 10_000_000, standard: '128000' },
  { name: 'compact_ratio', hint: 'compactRatioHint', min: 1, max: 99, standard: '80' },
  { name: 'tool_call_cap', hint: null, min: 1, max: 1_000, standard: '50' },
  { name: 'max_message_chars', hint: null, min: 1, max: 1_000_000, standard: '100000' },
  { name: 'session_idle_hours', hint: 'sessionIdleHint', min: 1, max: 720, standard: '24' },
] as const;
type AdvancedName = (typeof ADVANCED)[number]['name'];

function hostOf(url: string): string {
  try { return new URL(url).hostname; } catch { return url; }
}

function choicesFrom(models: AssistantModelsResponse | null): Choice[] {
  const rows = (channel: Choice['channel'], provider: string, destination: string, options: readonly AssistantModelOption[]) =>
    options.map((option) => ({ key: JSON.stringify([channel, provider, option.id]), channel, provider, destination, option }));
  return [
    ...(models?.clis ?? []).flatMap(({ name, tool, models: options }) => rows('cli', name, tool, options)),
    ...(models?.providers ?? []).filter(({ configured }) => configured)
      .flatMap(({ name, base_url, models: options }) => rows('api', name, base_url ?? '', options)),
  ];
}

function advancedText(config: AssistantConfig, name: AdvancedName): string {
  const value = config.advanced[name];
  return String(name === 'compact_ratio' ? Math.round(value * 1000) / 10 : value);
}

/** Pick the assistant's model from the configured providers, then its persona, behavior and limits. */
export function AssistantSettings({ client = assistantApi, running = false, onOpenProviders, onProfileSaved, onToast }: AssistantSettingsProps) {
  const { locale } = useI18n();
  const strings = ASSISTANT_STRINGS[locale];
  const settings = strings.settings;
  const copy = SETTINGS_COPY[locale].model;
  const providerCopy = SETTINGS_COPY[locale].providers;
  const effortNames = MESSAGES[locale].settings.effortNames as Record<string, string>;
  const id = useId();
  const [config, setConfig] = useState<AssistantConfig | null>(null);
  const [models, setModels] = useState<AssistantModelsResponse | null>(null);
  /** Counts billed requests made here, so the usage below stays current. */
  const [billed, setBilled] = useState(0);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [savingCount, setSavingCount] = useState(0);
  const [probing, setProbing] = useState(false);
  const [probeFailed, setProbeFailed] = useState('');
  const [edits, setEdits] = useState<Partial<Record<AdvancedName, string>>>({});
  const mountedRef = useRef(true);
  const writeSeqRef = useRef(0);
  const probeSeqRef = useRef(0);
  const saving = savingCount > 0;
  const busy = saving || probing;
  useKeepFocus(busy);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  const cooldowns = Object.values(useAssistantStore().quotas).flatMap((entry) => entry?.quota ? [{
    provider: entry.quota.provider, cooldown_until: entry.quota.cooldown_until ?? 0, consecutive_429s: 0,
    reset_at: null, quota_kind: 'window_cooldown', rate_limit_summary: '',
  }] : []);
  const cooling = (nowSec: number) => activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec })).map(({ provider }) => provider);
  const nowSec = Math.max(useLiveClock(cooling(Date.now() / 1000).length > 0), Date.now() / 1000);

  useEffect(() => {
    let active = true;
    setFailed(false);
    client.getConfig().then((saved) => { if (active) setConfig(saved); }, () => { if (active) setFailed(true); });
    client.getModels().then((found) => { if (active) setModels(found); }, (cause: unknown) => {
      if (active) setModels(assistantModelsFromError(cause) ?? { source: '', providers: [], clis: [], readiness: [], models: [], allow_manual: false });
    });
    return () => { active = false; };
  }, [client, attempt]);
  useEffect(() => { notifyLandingData(); }, [config, failed]);

  async function write(update: AssistantConfigUpdate): Promise<AssistantConfig | null> {
    const seq = ++writeSeqRef.current;
    setSavingCount((count) => count + 1);
    try {
      const saved = await client.updateConfig(update);
      if (mountedRef.current && writeSeqRef.current === seq) setConfig(saved);
      return saved;
    } catch (cause) {
      if (mountedRef.current && writeSeqRef.current === seq) {
        onToast?.(cause instanceof Error ? cause.message : String(cause), 'err');
      }
      return null;
    } finally {
      if (mountedRef.current) setSavingCount((count) => Math.max(0, count - 1));
    }
  }

  async function probe(saved: AssistantConfig) {
    const seq = ++probeSeqRef.current;
    setProbing(true);
    setProbeFailed('');
    try {
      const result = await client.probe({ ...saved.api });
      if (!mountedRef.current || probeSeqRef.current !== seq) return;
      setConfig((current) => current && { ...current, probes: { ...current.probes,
        [result.base_url]: { ...current.probes[result.base_url], [result.model]: result.probe } } });
      if (!result.probe.plain) setProbeFailed(result.probe.reason || copy.failed);
      setBilled((count) => count + 1);
    } catch (cause) {
      if (!mountedRef.current || probeSeqRef.current !== seq) return;
      setProbeFailed(cause instanceof Error ? cause.message : String(cause));
    } finally {
      if (mountedRef.current && probeSeqRef.current === seq) setProbing(false);
    }
  }

  async function choose(value: string, effort: string | null = null) {
    const picked = choices.find(({ key }) => key === value);
    const selection = picked && { model: picked.option.id, effort: effort && picked.option.efforts.includes(effort) ? effort : null };
    const seq = ++probeSeqRef.current;
    setProbing(false);
    setProbeFailed('');
    const saved = await write(!picked ? { mode: 'default' }
      : picked.channel === 'cli' ? { mode: 'cli', cli: { provider: picked.provider, ...selection } }
        : { mode: 'api', api: { source: picked.provider, ...selection } });
    if (!saved || !mountedRef.current || probeSeqRef.current !== seq) return;
    onToast?.(copy.saved, 'ok');
    // An HTTP model has to answer once before the assistant can use it.
    if (picked?.channel === 'api' && !saved.probes[picked.destination]?.[picked.option.id]?.plain) await probe(saved);
  }

  const text = (name: AdvancedName) => edits[name] ?? (config ? advancedText(config, name) : '');
  function problem({ name, min, max }: (typeof ADVANCED)[number]): string {
    const typed = text(name).trim();
    const value = Number(typed);
    if (!typed) return settings.fieldEmpty;
    if (Number.isNaN(value)) return settings.fieldNotNumber;
    if (name === 'compact_ratio' ? value <= 0 || value >= 100 : value < min || value > max) return settings.fieldOutOfRange;
    return name !== 'compact_ratio' && !Number.isInteger(value) ? settings.fieldNotWhole : '';
  }
  useSettingsForm({
    dirty: config !== null && ADVANCED.some(({ name }) => text(name).trim() !== advancedText(config, name)),
    blocked: ADVANCED.some((field) => problem(field) !== ''),
    save: async () => {
      const advanced = Object.fromEntries(ADVANCED.filter(({ name }) => name in edits)
        .map(({ name }) => [name, name === 'compact_ratio' ? Number(edits[name]) / 100 : Number(edits[name])]));
      const saved = await write({ advanced });
      if (saved) { setEdits({}); onToast?.(settings.saved, 'ok'); }
      return saved !== null;
    },
    discard: () => setEdits({}),
  });

  const changed = ADVANCED.filter(({ name, standard }) => text(name).trim() !== standard).length;
  const choices = choicesFrom(models);
  const selected = config && config.mode !== 'default' ? choices.find(({ channel, provider, option }) => channel === config.mode
    && provider === (channel === 'cli' ? config.cli.provider : config.api.source)
    && option.id === (channel === 'cli' ? config.cli.model : config.api.model)) : undefined;
  const connection = config ? resolveAssistantConnection(config, models) : null;
  const saved = config?.mode === 'api' ? config.api : config?.mode === 'cli' ? config.cli : null;
  const options: ModelPickerOption[] = [
    ...choices.map(({ key, provider, destination, option }) => ({
      id: key, label: option.label || option.id, provider, model: option.id,
      group: provider === 'custom' ? providerCopy.custom : formatProviderDisplay(provider), groupDetail: hostOf(destination),
      contextWindow: option.context_window,
    })),
    // A saved model whose provider is no longer set up stays visible until another one is chosen.
    ...(saved && models && !selected ? [{ id: 'gone', label: saved.model || EMPTY, provider: '', model: saved.model, badge: copy.unavailable }] : []),
  ];
  const tier = connection && tierFromDecision(connection.tierDecision);
  const state = probing || !models ? copy.checking
    : probeFailed || (config?.mode === 'api' && !connection) ? copy.failed
      : !connection ? copy.unavailable : tier === 'query_on_demand' ? copy.readyTools : copy.readyPage;

  // Keyed so what is being typed there survives while the model group loads or fails.
  const persona = <PersonaSettings key="persona" client={client} onSaved={onProfileSaved} onToast={onToast}
    model={connection?.model} onGenerated={() => setBilled((count) => count + 1)} />;
  if (!config) return <div className="assistant-settings" data-assistant-settings="true"><SettingsGroup id="settings-model" title={copy.title} scope="device" loading={!failed}>
    <SettingsLoadState failed={failed} onRetry={() => setAttempt((count) => count + 1)} />
  </SettingsGroup>{persona}</div>;
  return <div className="assistant-settings" data-assistant-settings="true">
    <SettingsGroup id="settings-model" title={copy.title} scope="device">
      {models && choices.length === 0
        ? <SettingsRow label={copy.label} description={copy.none}>
          <Button size="sm" variant="outline" data-open-providers onClick={onOpenProviders}>{copy.manage}</Button>
        </SettingsRow>
        : <>
          <SettingsRow label={copy.label} description={copy.help} htmlFor={`${id}-model`}>
            <ModelPicker ariaLabel={copy.label} value={config.mode === 'default' ? '' : selected?.key ?? 'gone'} options={options} id={`${id}-model`}
              sortContext={{ cooldownProviders: cooling(nowSec), nowSec }} allowAuto autoLabel={`${copy.auto} · ${connection && config.mode === 'default' ? connection.model : copy.autoDetail}`}
              disabled={busy || !models} onChange={(value) => void choose(value, saved?.effort)} />
          </SettingsRow>
          {selected && selected.option.efforts.length > 0 && <SettingsRow label={copy.effort} htmlFor={`${id}-effort`}>
            <Select id={`${id}-effort`} data-assistant-effort="true" value={saved?.effort ?? ''} disabled={busy}
              onChange={(event) => void choose(selected.key, event.currentTarget.value || null)}>
              <option value="">{copy.effortDefault}</option>
              {selected.option.efforts.map((effort) => <option key={effort} value={effort}>{effortNames[effort] ?? effort}</option>)}
            </Select>
          </SettingsRow>}
          <SettingsRow label={copy.status} description={<>
            <span data-assistant-status role="status">{state}</span>
            {probeFailed && <span className="settings-field-error"> {probeFailed}</span>}
            {connection && !probeFailed && <> · <span data-assistant-destination>{copy.destination.replace('{name}', connection.channel === 'cli' ? formatProviderDisplay(connection.provider) : connection.dataDestination ?? '')}</span></>}
            {running && config.mode === 'cli' && <> · {settings.sharedQuota}</>}</>}>
            {config.mode === 'api' && <Button size="sm" variant="outline" title={copy.checkHelp} data-assistant-probe disabled={busy}
              onClick={() => void probe(config)}>{copy.check}</Button>}
          </SettingsRow>
        </>}
    </SettingsGroup>

    {persona}

    <SettingsGroup title={copy.behavior}>
      <SettingsRow label={settings.showThinking} description={settings.showThinkingHint}>
        <Switch aria-label={settings.showThinking} data-assistant-show-thinking="true" checked={config.show_thinking === true}
          disabled={busy} onCheckedChange={(checked) => void write({ show_thinking: checked })} />
      </SettingsRow>
      <details className="settings-item settings-details" data-assistant-advanced="true">
        <summary>
          <span className="settings-item__label">{copy.advanced}</span>
          <span className="settings-details__value">{changed ? copy.advancedChanged.replace('{count}', String(changed)) : copy.advancedDefault}</span>
        </summary>
        {ADVANCED.map((field) => {
          const { name, hint, min, max } = field;
          const issue = problem(field);
          const range = name === 'compact_ratio' ? settings.rangePercent : settings.rangeWhole
            .replace('{min}', min.toLocaleString('en')).replace('{max}', max.toLocaleString('en'));
          return <SettingsRow key={name} label={copy.fields[name]} htmlFor={`${id}-${name}`} description={issue
            ? <span role="alert" className="settings-field-error" data-assistant-field-error={name}>{issue} {range}</span> : hint && settings[hint]}>
            <Input id={`${id}-${name}`} inputMode="numeric" className="settings-number" data-assistant-advanced-field={name} value={text(name)} title={range}
              aria-invalid={issue !== '' || undefined}
              onChange={(event) => { const { value } = event.currentTarget; setEdits((current) => ({ ...current, [name]: value })); }} />
          </SettingsRow>;
        })}
        {changed > 0 && <div className="settings-item settings-item--action">
          <Button size="sm" variant="ghost" data-advanced-reset onClick={() => setEdits(Object.fromEntries(ADVANCED.map(({ name, standard }) => [name, standard])))}>{copy.reset}</Button>
        </div>}
      </details>
    </SettingsGroup>

    <AssistantUsageGroup client={client} version={billed} />
  </div>;
}
