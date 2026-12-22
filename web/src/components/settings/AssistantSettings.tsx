import './AssistantSettings.css';
import { useEffect, useId, useState } from 'react';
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
  type AssistantProfile, type AssistantUsage,
} from '../assistant/types';
import { Button } from '../ui/button';
import { Input, Select } from '../ui/input';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { Switch } from '../ui/switch';
import { SETTINGS_COPY } from './copy';
import { PersonaSettings } from './PersonaSettings';
import { SettingsGroup, SettingsLoadState, SettingsRow, useKeepFocus } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

export type AssistantSettingsClient = Pick<
  AssistantApiClient, 'getConfig' | 'updateConfig' | 'probe' | 'getModels' | 'getUsage' | 'fetchProfile' | 'putProfile'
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
/** The ranges assistant_config.py accepts; outside them it falls back silently. */
const ADVANCED = [
  { name: 'context_window_tokens', label: 'contextWindow', hint: null, min: 1, max: 10_000_000 },
  { name: 'compact_ratio', label: 'compactRatio', hint: 'compactRatioHint', min: 1, max: 99 },
  { name: 'tool_call_cap', label: 'toolCallCap', hint: null, min: 1, max: 1_000 },
  { name: 'max_message_chars', label: 'maxMessageLength', hint: null, min: 1, max: 1_000_000 },
  { name: 'session_idle_hours', label: 'sessionIdleHours', hint: 'sessionIdleHint', min: 1, max: 720 },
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
  const [usage, setUsage] = useState<AssistantUsage | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState<'save' | 'probe' | null>(null);
  const [probeFailed, setProbeFailed] = useState('');
  const [edits, setEdits] = useState<Partial<Record<AdvancedName, string>>>({});
  useKeepFocus(busy !== null);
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
    client.getUsage().then((totals) => { if (active) setUsage(totals); }, () => {});
    return () => { active = false; };
  }, [client, attempt]);
  useEffect(() => { notifyLandingData(); }, [config, failed]);

  async function write(update: AssistantConfigUpdate): Promise<AssistantConfig | null> {
    setBusy('save');
    try {
      const saved = await client.updateConfig(update);
      setConfig(saved);
      return saved;
    } catch (cause) {
      onToast?.(cause instanceof Error ? cause.message : String(cause), 'err');
      return null;
    } finally { setBusy(null); }
  }

  async function probe(saved: AssistantConfig) {
    setBusy('probe');
    setProbeFailed('');
    try {
      const result = await client.probe({ ...saved.api });
      setConfig((current) => current && { ...current, probes: { ...current.probes,
        [result.base_url]: { ...current.probes[result.base_url], [result.model]: result.probe } } });
      if (!result.probe.plain) setProbeFailed(result.probe.reason || copy.failed);
      client.getUsage().then(setUsage, () => {});
    } catch (cause) {
      setProbeFailed(cause instanceof Error ? cause.message : String(cause));
    } finally { setBusy(null); }
  }

  async function choose(value: string, effort: string | null = null) {
    const picked = choices.find(({ key }) => key === value);
    const selection = picked && { model: picked.option.id, effort: effort && picked.option.efforts.includes(effort) ? effort : null };
    setProbeFailed('');
    const saved = await write(!picked ? { mode: 'default' }
      : picked.channel === 'cli' ? { mode: 'cli', cli: { provider: picked.provider, ...selection } }
        : { mode: 'api', api: { source: picked.provider, ...selection } });
    if (!saved) return;
    onToast?.(copy.saved, 'ok');
    // An HTTP model has to answer once before the assistant can use it.
    if (picked?.channel === 'api' && !saved.probes[picked.destination]?.[picked.option.id]?.plain) await probe(saved);
  }

  const text = (name: AdvancedName) => edits[name] ?? (config ? advancedText(config, name) : '');
  function problem({ name, min, max }: (typeof ADVANCED)[number]): string {
    const typed = text(name).trim();
    const value = Number(typed);
    if (!typed || Number.isNaN(value)) return settings.fieldEmpty;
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
  const state = busy === 'probe' || !models ? copy.checking
    : probeFailed || (config?.mode === 'api' && !connection) ? copy.failed
      : !connection ? copy.unavailable : tier === 'query_on_demand' ? copy.readyTools : copy.readyPage;

  // Keyed so what is being typed there survives while the model group loads or fails.
  const persona = <PersonaSettings key="persona" client={client} onSaved={onProfileSaved} onToast={onToast} />;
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
              disabled={busy !== null || !models} onChange={(value) => void choose(value, saved?.effort)} />
          </SettingsRow>
          {selected && selected.option.efforts.length > 0 && <SettingsRow label={copy.effort} htmlFor={`${id}-effort`}>
            <Select id={`${id}-effort`} data-assistant-effort="true" value={saved?.effort ?? ''} disabled={busy !== null}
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
            {config.mode === 'api' && <Button size="sm" variant="outline" title={copy.checkHelp} data-assistant-probe disabled={busy !== null}
              onClick={() => void probe(config)}>{copy.check}</Button>}
          </SettingsRow>
        </>}
    </SettingsGroup>

    {persona}

    <SettingsGroup title={copy.behavior}>
      <SettingsRow label={settings.showThinking} description={settings.showThinkingHint}>
        <Switch aria-label={settings.showThinking} data-assistant-show-thinking="true" checked={config.show_thinking === true}
          disabled={busy !== null} onCheckedChange={(checked) => void write({ show_thinking: checked })} />
      </SettingsRow>
      <details className="settings-item settings-details" data-assistant-advanced="true">
        <summary>
          <span className="settings-item__text">
            <span className="settings-item__label">{settings.advanced}</span>
            <span className="settings-item__description">{settings.advancedHint}</span>
          </span>
        </summary>
        <div className="assistant-settings__advanced-rows">
          {ADVANCED.map((field) => {
            const { name, label, hint, min, max } = field;
            const issue = problem(field);
            return <SettingsRow key={name} label={settings[label]} htmlFor={`${id}-${name}`} description={<span id={`${id}-${name}-help`}>
              {hint && <>{settings[hint]} </>}
              {issue && <span role="alert" className="settings-field-error" data-assistant-field-error={name}>{issue} </span>}
              {name === 'compact_ratio' ? settings.rangePercent : settings.rangeWhole
                .replace('{min}', min.toLocaleString('en')).replace('{max}', max.toLocaleString('en'))}</span>}>
              <div className="assistant-settings__control">
                <Input id={`${id}-${name}`} type="number" min={min} max={max} data-assistant-advanced-field={name} value={text(name)}
                  aria-describedby={`${id}-${name}-help`} aria-invalid={issue !== '' || undefined}
                  onChange={(event) => { const { value } = event.currentTarget; setEdits((current) => ({ ...current, [name]: value })); }} />
                {name === 'compact_ratio' && <span aria-hidden="true">%</span>}
              </div>
            </SettingsRow>;
          })}
        </div>
      </details>
    </SettingsGroup>

    <SettingsGroup title={settings.usage}>
      <dl className="assistant-settings__usage" data-assistant-usage="true">
        {([
          ['calls', usage?.calls.toLocaleString(locale)], ['tokens', usage?.tokens.toLocaleString(locale)],
          ['reportedCost', usage && `$${Number(usage.reported_cost_usd.toFixed(6))}`], ['unreportedCalls', usage?.unreported_calls.toLocaleString(locale)],
        ] as const).map(([key, value]) => <div key={key}><dt>{settings[key]}</dt><dd data-assistant-usage={key}>{value ?? EMPTY}</dd></div>)}
      </dl>
    </SettingsGroup>
  </div>;
}
