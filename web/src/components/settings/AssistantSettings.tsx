import './AssistantSettings.css';
import { Fragment, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { useLiveClock } from '../../engine/liveClock';
import { useI18n } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
import { assistantApi, assistantModelsFromError, type AssistantApiClient } from '../assistant/api';
import { useAssistantStore } from '../assistant/assistantStore';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import {
  DEFAULT_MEMORY_INJECT_CHARS, tierFromDecision,
  type AssistantCliOption, type AssistantConfig, type AssistantConfigUpdate,
  type AssistantModelOption, type AssistantModelsResponse, type AssistantProfile, type AssistantUsage, type ProbeResponse,
} from '../assistant/types';
import { Button } from '../ui/button';
import { Input, Select, Textarea } from '../ui/input';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { Segmented } from '../ui/Segmented';
import { Switch } from '../ui/switch';
import { defaultOpenCodeApiClient, type OpenCodeApiClient } from './OpenCodeApiSettings';
import { PersonaSettings } from './PersonaSettings';
import { ScopeBadge } from './ScopeBadge';
import { SettingsGroup, SettingsLoadState, SettingsRow, useKeepFocus } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';
import { formatDshChannelLabel, formatProviderDisplay, isDshProvider } from '../../i18n/presets';

type Mode = AssistantConfig['mode'];

/** The assistant endpoints the settings form reads and writes. */
export type AssistantSettingsClient = Pick<
  AssistantApiClient, 'getConfig' | 'updateConfig' | 'probe' | 'getModels' | 'getUsage' | 'fetchProfile' | 'putProfile'
>;

export interface AssistantSettingsProps {
  /** Defaults to the shared assistant API client. */
  client?: AssistantSettingsClient;
  /** Defaults to the shared OpenCode API client. */
  openCodeClient?: OpenCodeApiClient;
  /** True when the current workspace has a running build. */
  running?: boolean;
  onProfileSaved?(profile: AssistantProfile): void;
  onToast?(message: string, kind?: 'ok' | 'err'): void;
}

interface AdvancedDraft {
  contextWindow: string;
  compactPercent: string;
  toolCallCap: string;
  maxMessageChars: string;
  idleHours: string;
  memoryInjectChars: string;
}

interface Draft {
  mode: Mode;
  cli: AssistantConfig['cli'];
  api: AssistantConfig['api'];
  headers: string;
  showThinking: boolean;
  advanced: AdvancedDraft;
}

/** Which source the discovered model list belongs to, so an edited endpoint cannot reuse it. */
interface ModelsFor {
  source: string;
  baseUrl: string;
}

interface ModelsError {
  message: string;
  source: string;
  baseUrl: string;
}

const MODES: readonly Mode[] = ['default', 'cli', 'api'];
const PROBE_CHECKS = ['plain', 'sse_text', 'tools', 'stream_tools'] as const;
const EMPTY = '\u2014';
const DEFAULT_CONTEXT_WINDOW_TOKENS = 128_000;

/** The advanced number fields. The ranges are the ones assistant_config.py accepts; outside them it falls back silently. */
const ADVANCED_FIELDS = [
  { key: 'contextWindow', name: 'context_window_tokens', label: 'contextWindow', hint: null, min: 1, max: 10_000_000 },
  { key: 'compactPercent', name: 'compact_ratio', label: 'compactRatio', hint: 'compactRatioHint', min: 1, max: 99 },
  { key: 'toolCallCap', name: 'tool_call_cap', label: 'toolCallCap', hint: null, min: 1, max: 1_000 },
  { key: 'maxMessageChars', name: 'max_message_chars', label: 'maxMessageLength', hint: null, min: 1, max: 1_000_000 },
  { key: 'idleHours', name: 'session_idle_hours', label: 'sessionIdleHours', hint: 'sessionIdleHint', min: 1, max: 720 },
  { key: 'memoryInjectChars', name: 'memory_inject_chars', label: 'memoryInjectChars', hint: 'memoryInjectCharsHint', min: 0, max: 20_000 },
] as const satisfies readonly { key: keyof AdvancedDraft; [field: string]: unknown }[];

function fromConfig(config: AssistantConfig): Draft {
  return {
    mode: config.mode,
    cli: { ...config.cli },
    api: { ...config.api, headers: { ...config.api.headers } },
    headers: headerText(config.api.headers),
    showThinking: config.show_thinking === true,
    advanced: {
      contextWindow: String(config.advanced.context_window_tokens),
      compactPercent: String(Math.round(config.advanced.compact_ratio * 1000) / 10),
      toolCallCap: String(config.advanced.tool_call_cap),
      maxMessageChars: String(config.advanced.max_message_chars),
      idleHours: String(config.advanced.session_idle_hours),
      memoryInjectChars: String(config.advanced.memoryInjectChars ?? DEFAULT_MEMORY_INJECT_CHARS),
    },
  };
}

function headerText(headers: Record<string, string>): string {
  return Object.entries(headers).map(([name, value]) => `${name}: ${value}`).join('\n');
}

function parseHeaders(text: string): Record<string, string> {
  const headers: Record<string, string> = {};
  for (const line of text.split(/\r?\n/)) {
    const colon = line.indexOf(':');
    if (colon <= 0) continue;
    const name = line.slice(0, colon).trim();
    if (name) headers[name] = line.slice(colon + 1).trim();
  }
  return headers;
}

/** The hostname the model request reaches, or "" when the address cannot be parsed. */
function hostOf(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return '';
  }
}

/**
 * The HTTP or CLI destination the default mode actually chooses.
 *
 * Mirrors `assistant._http_candidates`, `assistant_probe.choose_default` and
 * `assistant._cli_targets`: the saved custom endpoint first, then every
 * workspace HTTP provider's models in list order, then the first ready CLI
 * chat would target. Chat skips a CLI without a saved model, a configured
 * role model or a catalog model, so the footer must skip it too. A retained
 * probe for a provider or model that is no longer a candidate must not win.
 */
function defaultDestination(config: AssistantConfig, models: AssistantModelsResponse | null): string {
  const candidates: { baseUrl: string; model: string }[] = [];
  const probes = config.probes ?? {};
  if (config.api.source === 'custom') {
    candidates.push({ baseUrl: config.api.base_url, model: config.api.model });
  }
  for (const provider of models?.providers ?? []) {
    for (const model of provider.models) {
      candidates.push({ baseUrl: provider.base_url ?? '', model: model.id });
    }
    if (config.api.source === provider.name && config.api.model
      && !provider.models.some((model) => model.id === config.api.model)) {
      candidates.push({ baseUrl: provider.base_url ?? '', model: config.api.model });
    }
  }
  for (const candidate of candidates) {
    if (!candidate.baseUrl.trim() || !candidate.model.trim()) continue;
    if (probes[candidate.baseUrl]?.[candidate.model]?.plain) {
      return hostOf(candidate.baseUrl);
    }
  }
  const cli = models?.clis?.find((option) => option.models.length > 0
    || (config.cli.provider === option.name && Boolean(config.cli.model)));
  return cli?.tool ?? '';
}

function destinationFor(
  draft: Draft, config: AssistantConfig | null, models: AssistantModelsResponse | null,
): string {
  const clis = models?.clis ?? [];
  if (draft.mode === 'cli') {
    return clis.find((cli) => cli.name === draft.cli.provider)?.tool ?? draft.cli.provider;
  }
  if (draft.mode === 'api') {
    if (draft.api.source === 'custom') return hostOf(draft.api.base_url);
    const provider = models?.providers.find((item) => item.name === draft.api.source);
    return hostOf(provider?.base_url ?? '') || draft.api.source;
  }
  return config ? defaultDestination(config, models) : '';
}

function positiveContextWindow(option: AssistantModelOption | undefined, provider: string): number | null {
  const entry = option as (AssistantModelOption & { provider_context_windows?: Record<string, number> }) | undefined;
  const cw = entry?.provider_context_windows?.[provider] ?? option?.context_window;
  return typeof cw === 'number' && Number.isFinite(cw) && cw > 0 ? Math.round(cw) : null;
}

function toModelPickerOption(model: AssistantModelOption, provider: string): ModelPickerOption {
  return {
    id: model.id,
    label: model.label,
    provider,
    model: model.id,
    contextWindow: positiveContextWindow(model, provider),
  };
}

function activeModelContextWindow(
  draft: Draft,
  config: AssistantConfig | null,
  models: AssistantModelsResponse | null,
): number | null {
  if (!models) return null;
  if (draft.mode === 'cli') {
    const cli = models.clis?.find((item) => item.name === draft.cli.provider);
    if (!cli) return null;
    const model = cli.models.find((item) => item.id === draft.cli.model) ?? cli.models[0];
    return positiveContextWindow(model, cli.name);
  }
  if (draft.mode === 'api') {
    if (draft.api.source === 'custom') {
      return positiveContextWindow(models.models.find((item) => item.id === draft.api.model), draft.api.source);
    }
    const provider = models.providers.find((item) => item.name === draft.api.source);
    const model = provider?.models.find((item) => item.id === draft.api.model) ?? provider?.models[0];
    return positiveContextWindow(model, draft.api.source);
  }
  if (!config) return null;
  const probes = config.probes ?? {};
  if (config.api.source === 'custom' && config.api.base_url.trim() && config.api.model.trim()) {
    if (probes[config.api.base_url]?.[config.api.model]?.plain) {
      return positiveContextWindow(models.models.find((item) => item.id === config.api.model), config.api.source);
    }
  }
  for (const provider of models.providers) {
    const baseUrl = provider.base_url ?? '';
    if (!baseUrl.trim()) continue;
    for (const model of provider.models) {
      if (model.id.trim() && probes[baseUrl]?.[model.id]?.plain) {
        return positiveContextWindow(model, provider.name);
      }
    }
  }
  const cli = models.clis?.find((option) => option.models.length > 0
    || (config.cli.provider === option.name && Boolean(config.cli.model)));
  if (!cli) return null;
  const model = cli.models.find((item) => item.id === config.cli.model) ?? cli.models[0];
  return positiveContextWindow(model, cli.name);
}

function messageOf(cause: unknown): string {
  return cause instanceof Error ? cause.message : String(cause);
}

/** Why each advanced value cannot be saved; fields that are fine are left out. */
function advancedProblems(
  advanced: AdvancedDraft, copy: { fieldEmpty: string; fieldNotWhole: string; fieldOutOfRange: string },
): Partial<Record<keyof AdvancedDraft, string>> {
  const problems: Partial<Record<keyof AdvancedDraft, string>> = {};
  for (const { key, min, max } of ADVANCED_FIELDS) {
    const text = advanced[key].trim();
    const value = Number(text);
    const percent = key === 'compactPercent';
    if (!text || Number.isNaN(value)) problems[key] = copy.fieldEmpty;
    else if (percent ? value <= 0 || value >= 100 : value < min || value > max) problems[key] = copy.fieldOutOfRange;
    else if (!percent && !Number.isInteger(value)) problems[key] = copy.fieldNotWhole;
  }
  return problems;
}

function formatCost(value: number): string {
  if (!Number.isFinite(value)) return EMPTY;
  const digits = value.toFixed(6).replace(/0+$/, '').replace(/\.$/, '');
  return `$${digits || '0'}`;
}

/** Choose the assistant channel, its CLI or HTTP endpoint, the shared footer and the advanced limits. */
export function AssistantSettings({
  client, openCodeClient, running = false, onProfileSaved, onToast,
}: AssistantSettingsProps) {
  const { locale } = useI18n();
  const assistantState = useAssistantStore();
  const quotaCooldowns = Object.values(assistantState.quotas).flatMap((entry) => {
    const quota = entry?.quota;
    return quota ? [{
      provider: quota.provider, cooldown_until: quota.cooldown_until ?? 0, consecutive_429s: 0,
      reset_at: null, quota_kind: 'window_cooldown', rate_limit_summary: '',
    }] : [];
  });
  const rawNowSec = Date.now() / 1000;
  const clockSec = useLiveClock(
    activeCooldowns(buildProviderQuotaView({ cooldowns: quotaCooldowns, nowSec: rawNowSec })).length > 0,
  );
  const nowSec = Math.max(clockSec, rawNowSec);
  const sortContext = {
    cooldownProviders: activeCooldowns(buildProviderQuotaView({ cooldowns: quotaCooldowns, nowSec }))
      .map((entry) => entry.provider),
    nowSec,
  };
  const copy = ASSISTANT_STRINGS[locale];
  const settings = copy.settings;
  const effortNames = MESSAGES[locale].settings.effortNames as Record<string, string>;
  const effortName = (effort: string) => effortNames[effort] ?? effort;
  const api = client ?? assistantApi;
  const ocClient = openCodeClient ?? defaultOpenCodeApiClient;
  const id = useId();
  const titleId = `${id}-title`;
  const [config, setConfig] = useState<AssistantConfig | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const draftRef = useRef<Draft | null>(null);
  draftRef.current = draft;
  const [models, setModels] = useState<AssistantModelsResponse | null>(null);
  const [modelsFor, setModelsFor] = useState<ModelsFor | null>(null);
  const [modelsError, setModelsError] = useState<ModelsError | null>(null);
  const [usage, setUsage] = useState<AssistantUsage | null>(null);
  const [probe, setProbe] = useState<ProbeResponse | null>(null);
  const [keyDraft, setKeyDraft] = useState('');
  const [keyEditing, setKeyEditing] = useState(false);
  const [keyDirty, setKeyDirty] = useState(false);
  const [busy, setBusy] = useState<'save' | 'probe' | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [opencodeGo, setOpencodeGo] = useState<boolean>(true);
  const [opencodeBusy, setOpencodeBusy] = useState(false);
  const modelsRequest = useRef(0);
  const probeRequest = useRef(0);
  // Marks every user edit so a save response that arrives late cannot reset a newer form.
  const editEpoch = useRef(0);
  // Prevents automatic provider selection from overriding an explicit choice of custom endpoint.
  const userChoseCustom = useRef(false);
  const autoSourceSelected = useRef(false);
  // Preserves a user-typed context window limit until another model is selected.
  const contextWindowEdited = useRef(false);

  function reconcileProviderDraft(
    current: Draft | null,
    discovered: AssistantModelsResponse,
    providerName: string,
  ): Draft | null {
    if (!current || current.mode !== 'api' || current.api.source !== providerName) return null;
    const provider = discovered.providers.find((item) => item.name === providerName);
    const providerModels = provider?.models ?? [];
    const nextModel = providerModels.some((item) => item.id === current.api.model)
      ? current.api.model
      : (providerModels[0]?.id ?? '');
    const selectedOption = providerModels.find((item) => item.id === nextModel);
    const allowed = selectedOption?.efforts ?? [];
    const nextEffort = allowed.includes(current.api.effort ?? '') ? current.api.effort : null;
    const nextBaseUrl = provider?.base_url ?? current.api.base_url;
    if (nextModel === current.api.model && nextEffort === current.api.effort && nextBaseUrl === current.api.base_url) {
      return null;
    }
    const nextApi = { ...current.api, base_url: nextBaseUrl, model: nextModel, effort: nextEffort };
    const cw = positiveContextWindow(selectedOption, providerName);
    // A metadata refresh of the same model keeps a hand-edited window; only a model change replaces it.
    const keepEdited = contextWindowEdited.current && nextModel === current.api.model;
    return {
      ...current,
      api: nextApi,
      advanced: cw === null || keepEdited ? current.advanced : { ...current.advanced, contextWindow: String(cw) },
    };
  }

  function loadModels(
    source: string,
    baseUrl: string,
    options?: { reconcileProvider?: string },
  ): Promise<void> {
    const request = ++modelsRequest.current;
    const discoveredFor = (discoveredSource: string): ModelsFor => ({
      source: discoveredSource,
      // A custom list only belongs to the custom endpoint it was requested for.
      baseUrl: discoveredSource === 'custom' && source === 'custom' ? baseUrl : '',
    });
    return api.getModels().then(
      (discovered) => {
        if (request !== modelsRequest.current) return;
        setModels(discovered);
        setModelsFor(discoveredFor(discovered.source));
        setModelsError(null);
        const providerName = options?.reconcileProvider;
        if (providerName) {
          const reconciled = reconcileProviderDraft(draftRef.current, discovered, providerName);
          if (reconciled) {
            editEpoch.current += 1;
            invalidateProbe();
            if (reconciled.advanced.contextWindow !== draftRef.current?.advanced.contextWindow) {
              contextWindowEdited.current = false;
            }
            setDraft((current) => reconcileProviderDraft(current, discovered, providerName) ?? current);
          }
        }
      },
      (cause: unknown) => {
        if (request !== modelsRequest.current) return;
        const partial = assistantModelsFromError(cause);
        if (partial) {
          setModels(partial);
          setModelsFor(discoveredFor(partial.source || source));
        } else {
          setModels(null);
          setModelsFor(null);
        }
        setModelsError({ message: messageOf(cause), source, baseUrl });
      },
    );
  }

  useEffect(() => {
    let current = true;
    setError('');
    void api.getConfig().then(
      (saved) => {
        if (!current) return;
        setConfig(saved);
        setDraft(fromConfig(saved));
        contextWindowEdited.current = false;
        // The model list must be paired with the endpoint it was discovered for.
        loadModels(saved.api.source, saved.api.base_url);
      },
      (cause: unknown) => {
        if (current) setError(messageOf(cause));
      },
    );
    void api.getUsage().then(
      (totals) => { if (current) setUsage(totals); },
      () => {},
    );
    return () => {
      current = false;
      modelsRequest.current += 1;
      probeRequest.current += 1;
    };
  }, [api, attempt]);

  useKeepFocus(busy !== null);

  const isOpenCodeSelected = draft?.mode === 'api' && draft.api.source === 'opencode_http';
  useEffect(() => {
    if (!isOpenCodeSelected) return;
    let active = true;
    void ocClient.getStatus().then(
      (st) => { if (active) setOpencodeGo(st.use_go); },
      () => {},
    );
    return () => { active = false; };
  }, [isOpenCodeSelected, ocClient]);

  useEffect(() => {
    if (!draft || draft.mode !== 'api' || draft.api.source !== 'custom'
      || draft.api.base_url.trim() || config?.api_key_masked || userChoseCustom.current) {
      return;
    }
    const readyProvider = models?.providers.find((item) => item.configured);
    if (readyProvider) {
      autoSourceSelected.current = true;
      chooseSource(readyProvider.name, { automatic: true });
    }
  }, [models, draft?.mode, draft?.api.source, draft?.api.base_url, config?.api_key_masked]);

  useEffect(() => {
    if (!draft || !config || !models || contextWindowEdited.current) return;
    if (config.advanced.context_window_tokens !== DEFAULT_CONTEXT_WINDOW_TOKENS) return;
    if (draft.advanced.contextWindow !== String(DEFAULT_CONTEXT_WINDOW_TOKENS)) return;
    const cw = activeModelContextWindow(draft, config, models);
    if (cw !== null && cw !== DEFAULT_CONTEXT_WINDOW_TOKENS) {
      setDraft((current) => current
        ? { ...current, advanced: { ...current.advanced, contextWindow: String(cw) } }
        : current);
    }
  }, [
    models,
    draft?.mode,
    draft?.api.source,
    draft?.api.model,
    draft?.cli.provider,
    draft?.cli.model,
    config?.advanced.context_window_tokens,
  ]);

  async function toggleOpenCodeGo(nextGo: boolean) {
    if (!draft || opencodeBusy) return;
    setOpencodeBusy(true);
    try {
      const st = await ocClient.updateSettings({ use_go: nextGo });
      setOpencodeGo(st.use_go);
      await ocClient.getModels({ useGo: st.use_go, refresh: true }).catch(() => {});
      await loadModels(draft.api.source, draft.api.base_url, { reconcileProvider: 'opencode_http' });
    } catch (cause) {
      fail(cause);
    } finally {
      setOpencodeBusy(false);
    }
  }

  async function refreshOpenCodeModels() {
    if (!draft || opencodeBusy) return;
    setOpencodeBusy(true);
    try {
      await ocClient.getModels({ useGo: opencodeGo, refresh: true });
      await loadModels(draft.api.source, draft.api.base_url, { reconcileProvider: 'opencode_http' });
    } catch (cause) {
      fail(cause);
    } finally {
      setOpencodeBusy(false);
    }
  }

  function invalidateProbe() {
    probeRequest.current += 1;
    setProbe(null);
    // A probe that no longer matches the form must not keep the new selection from being probed.
    setBusy((current) => current === 'probe' ? null : current);
  }

  function update(patch: Partial<Draft>) {
    if (draft) editEpoch.current += 1;
    // A probe result only describes the endpoint and model it ran against.
    if ('api' in patch || 'cli' in patch || 'headers' in patch) invalidateProbe();
    setDraft((current) => current ? { ...current, ...patch } : current);
  }

  function fail(cause: unknown) {
    const message = messageOf(cause);
    setError(message);
    onToast?.(message, 'err');
  }

  function withModelContextWindow(nextDraft: Draft, cw: number | null): AdvancedDraft {
    if (cw === null) return nextDraft.advanced;
    contextWindowEdited.current = false;
    return { ...nextDraft.advanced, contextWindow: String(cw) };
  }

  function chooseMode(mode: Mode) {
    if (!draft) return;
    const available = models?.clis ?? [];
    let autoPicked = false;
    if (mode === 'cli' && available.length > 0
      && !available.some((cli) => cli.name === draft.cli.provider)) {
      chooseCli(available[0]);
      autoPicked = true;
    }
    if (mode === 'api' && draft.api.source === 'custom' && !draft.api.base_url.trim()
      && !config?.api_key_masked && !userChoseCustom.current) {
      const readyProvider = (models?.providers ?? []).find((item) => item.configured);
      if (readyProvider) {
        chooseSource(readyProvider.name);
        autoPicked = true;
      }
    }
    if (autoPicked) {
      update({ mode });
    } else {
      const nextDraft: Draft = { ...draft, mode };
      const cw = activeModelContextWindow(nextDraft, config, models);
      update({ mode, advanced: withModelContextWindow(nextDraft, cw) });
    }
    invalidateProbe();
    setError('');
    setKeyDraft('');
    setKeyEditing(false);
    setKeyDirty(false);
  }

  function chooseCli(cli: AssistantCliOption) {
    if (!draft) return;
    const current = draft.cli;
    const known = cli.models.find((model) => model.id === current.model);
    const modelOption = known ?? cli.models[0];
    const model = modelOption?.id ?? '';
    const allowed = modelOption?.efforts ?? [];
    const effort = current.provider === cli.name && allowed.includes(current.effort ?? '')
      ? current.effort : null;
    const nextCli = { ...current, provider: cli.name, model, effort };
    const cw = positiveContextWindow(modelOption, cli.name);
    update({ cli: nextCli, advanced: withModelContextWindow({ ...draft, cli: nextCli }, cw) });
  }

  function chooseCliModel(model: AssistantModelOption) {
    if (!draft) return;
    const effort = model.efforts.includes(draft.cli.effort ?? '') ? draft.cli.effort : null;
    const nextCli = { ...draft.cli, model: model.id, effort };
    const cw = positiveContextWindow(model, draft.cli.provider);
    update({ cli: nextCli, advanced: withModelContextWindow({ ...draft, cli: nextCli }, cw) });
  }

  function chooseSource(source: string, pick?: { automatic?: boolean }) {
    if (!draft) return;
    if (!pick?.automatic) autoSourceSelected.current = false;
    userChoseCustom.current = source === 'custom';
    const provider = models?.providers.find((item) => item.name === source);
    const options = provider?.models ?? [];
    const model = options.some((option) => option.id === draft.api.model)
      ? draft.api.model
      : options[0]?.id ?? (source === 'custom' ? draft.api.model : '');
    const selectedOption = options.find((option) => option.id === model);
    const allowed = selectedOption?.efforts ?? [];
    const effort = allowed.includes(draft.api.effort ?? '') ? draft.api.effort : null;
    const nextApi = {
      ...draft.api,
      source,
      base_url: source === 'custom' ? draft.api.base_url : provider?.base_url ?? '',
      model,
      effort,
    };
    // An automatic provider pick must not replace a window the user already typed.
    const keepEdited = pick?.automatic === true && contextWindowEdited.current;
    const cw = source === 'custom' || keepEdited ? null : positiveContextWindow(selectedOption, source);
    update({
      api: nextApi,
      advanced: withModelContextWindow({ ...draft, api: nextApi }, cw),
    });
    setKeyDraft('');
    setKeyEditing(false);
    setKeyDirty(false);
  }

  function chooseApiModel(model: AssistantModelOption) {
    if (!draft) return;
    autoSourceSelected.current = false;
    const effort = model.efforts.includes(draft.api.effort ?? '') ? draft.api.effort : null;
    const nextApi = { ...draft.api, model: model.id, effort };
    const cw = positiveContextWindow(model, draft.api.source);
    update({ api: nextApi, advanced: withModelContextWindow({ ...draft, api: nextApi }, cw) });
  }

  async function persist(): Promise<AssistantConfig | null> {
    if (!draft || !config) return null;
    // The field already says what is wrong; saving would silently keep the old value.
    if (Object.keys(advancedProblems(draft.advanced, settings)).length > 0) return null;
    const previous = config;
    const payload: AssistantConfigUpdate = {
      mode: draft.mode,
      show_thinking: draft.showThinking,
      advanced: {
        context_window_tokens: Number(draft.advanced.contextWindow),
        compact_ratio: Number(draft.advanced.compactPercent) / 100,
        tool_call_cap: Number(draft.advanced.toolCallCap),
        max_message_chars: Number(draft.advanced.maxMessageChars),
        session_idle_hours: Number(draft.advanced.idleHours),
        memoryInjectChars: Number(draft.advanced.memoryInjectChars),
      },
    };
    if (draft.mode === 'cli') payload.cli = { ...draft.cli };
    if (draft.mode === 'api') {
      payload.api = { ...draft.api, headers: parseHeaders(draft.headers) };
      if (draft.api.source === 'custom' && keyDirty) payload.api_key = keyDraft;
    }
    const epoch = editEpoch.current;
    const saved = await api.updateConfig(payload);
    // The response describes the endpoint saved by this request. If the form or
    // the key editor changed while it was in flight, applying it would pair that
    // endpoint with the newer form and its probe result.
    if (epoch !== editEpoch.current) return saved;
    setConfig(saved);
    setDraft(fromConfig(saved));
    contextWindowEdited.current = false;
    autoSourceSelected.current = false;
    setKeyDraft('');
    setKeyEditing(false);
    setKeyDirty(false);
    if (saved.api.source !== previous.api.source || saved.api.base_url !== previous.api.base_url) {
      // The old list described another endpoint. Fetch the saved one before offering a select.
      setModels(null);
      setModelsFor(null);
      setModelsError(null);
      loadModels(saved.api.source, saved.api.base_url);
    }
    return saved;
  }

  /** A switch saves on its own, without sending the unsaved edits around it. */
  async function toggleThinking(checked: boolean) {
    if (busy) return;
    setBusy('save');
    setError('');
    try {
      const saved = await api.updateConfig({ show_thinking: checked });
      setConfig((current) => current ? { ...current, show_thinking: saved.show_thinking } : current);
      setDraft((current) => current ? { ...current, showThinking: saved.show_thinking === true } : current);
      onToast?.(MESSAGES[locale].settings.layout.saved, 'ok');
    } catch (cause) {
      fail(cause);
    } finally {
      setBusy(null);
    }
  }

  async function handleSave(): Promise<boolean> {
    if (!draft || busy) return false;
    setBusy('save');
    setError('');
    try {
      const saved = await persist();
      if (saved) onToast?.(settings.saved, 'ok');
      return saved !== null;
    } catch (cause) {
      fail(cause);
      return false;
    } finally {
      setBusy(null);
    }
  }

  async function handleProbe() {
    if (!draft || draft.mode !== 'api' || busy) return;
    const request = ++probeRequest.current;
    setBusy('probe');
    setError('');
    setProbe(null);
    try {
      const saved = await persist();
      if (!saved || request !== probeRequest.current) return;
      const result = await api.probe({ ...saved.api });
      if (request !== probeRequest.current) return;
      setProbe(result);
      setConfig((current) => current ? {
        ...current,
        probes: {
          ...current.probes,
          [result.base_url]: { ...current.probes[result.base_url], [result.model]: result.probe },
        },
      } : current);
      const totals = await api.getUsage();
      if (request === probeRequest.current) setUsage(totals);
    } catch (cause) {
      if (request === probeRequest.current) fail(cause);
    } finally {
      if (request === probeRequest.current) setBusy(null);
    }
  }

  const effectiveSnapshot = (source: Draft, saved: AssistantConfig, ignoreAutoCw: boolean, ignoreAutoSource: boolean) => ({
    mode: source.mode,
    showThinking: source.showThinking,
    advanced: ignoreAutoCw
      ? { ...source.advanced, contextWindow: String(saved.advanced.context_window_tokens) }
      : source.advanced,
    ...(source.mode === 'cli' ? { cli: source.cli } : {}),
    ...(source.mode === 'api'
      ? { api: ignoreAutoSource ? fromConfig(saved).api : source.api, headers: source.headers }
      : {}),
  });
  const ignoreAutoCw = !contextWindowEdited.current
    && config?.advanced.context_window_tokens === DEFAULT_CONTEXT_WINDOW_TOKENS;
  const dirty = keyDirty || (draft !== null && config !== null && JSON.stringify(
    effectiveSnapshot(draft, config, ignoreAutoCw, autoSourceSelected.current),
  ) !== JSON.stringify(effectiveSnapshot(fromConfig(config), config, false, false)));
  const problems = draft ? advancedProblems(draft.advanced, settings) : {};
  const problemCount = Object.keys(problems).length;
  const sharedSave = useSettingsForm({
    dirty, blocked: problemCount > 0, save: handleSave,
    discard: () => {
      if (!config) return;
      editEpoch.current += 1;
      setDraft(fromConfig(config));
      contextWindowEdited.current = false;
      autoSourceSelected.current = false;
      setKeyDraft('');
      setKeyEditing(false);
      setKeyDirty(false);
      setError('');
    },
  });

  const scope = <ScopeBadge scope="device" />;
  // Keyed so the form keeps its state while the rest of the section loads around it.
  const persona = <PersonaSettings key="persona" client={api} onSaved={onProfileSaved} onToast={onToast} />;
  if (!draft) {
    return <section className="assistant-settings" data-assistant-settings="true" aria-labelledby={titleId}>
      <h3 id={titleId} className={sharedSave ? 'sr-only' : undefined}>{copy.title} {scope}</h3>
      <SettingsGroup title={settings.connection}>
        <SettingsLoadState failed={error !== ''} message={<>{MESSAGES[locale].settings.layout.loadFailed} <span data-assistant-error>{error}</span></>}
          onRetry={() => setAttempt((count) => count + 1)} />
      </SettingsGroup>
      {persona}
    </section>;
  }

  const blocked = busy !== null || problemCount > 0;
  const problemId = problemCount > 0 ? `${id}-advanced-invalid` : undefined;
  const clis = models?.clis ?? [];
  const dshClis = clis.filter((cli) => isDshProvider(cli.name));
  const providers = models?.providers ?? [];
  const selectedCli = clis.find((cli) => cli.name === draft.cli.provider);
  const cliEntries: { key: string; cli: (typeof clis)[number]; label: string; isDshGroup: boolean; checked: boolean }[] = [];
  let dshRadioAdded = false;
  for (const cli of clis) {
    if (isDshProvider(cli.name)) {
      if (!dshRadioAdded) {
        const activeDsh = selectedCli && isDshProvider(selectedCli.name) ? selectedCli : cli;
        cliEntries.push({
          key: '__dsh__',
          cli: activeDsh,
          label: 'DeepSeek Harness',
          isDshGroup: true,
          checked: Boolean(selectedCli && isDshProvider(selectedCli.name)),
        });
        dshRadioAdded = true;
      }
      continue;
    }
    cliEntries.push({
      key: cli.name,
      cli,
      label: formatProviderDisplay(cli.name),
      isDshGroup: false,
      checked: draft.cli.provider === cli.name,
    });
  }
  const cliEfforts = selectedCli?.models.find((model) => model.id === draft.cli.model)?.efforts ?? [];
  const cliModelOptions = selectedCli
    ? selectedCli.models.map((model) => toModelPickerOption(model, selectedCli.name))
    : [];
  const providerNames = providers.map((provider) => provider.name);
  if (draft.api.source !== 'custom' && !providerNames.includes(draft.api.source)) {
    providerNames.unshift(draft.api.source);
  }
  const customModels = modelsFor !== null && modelsFor.source === 'custom'
    && modelsFor.baseUrl !== '' && modelsFor.baseUrl === draft.api.base_url;
  const apiModels = draft.api.source === 'custom'
    ? (customModels ? models?.models ?? [] : [])
    : (providers.find((provider) => provider.name === draft.api.source)?.models ?? []);
  const apiModelOptions = apiModels.map((model) => toModelPickerOption(model, draft.api.source));
  const selectedApiModel = apiModels.find((model) => model.id === draft.api.model);
  const manualApiModel = draft.api.source === 'custom'
    && (!customModels || models?.allow_manual === true);
  const modelsErrorVisible = modelsError !== null && modelsError.source === draft.api.source
    && modelsError.baseUrl === draft.api.base_url;
  const destination = destinationFor(draft, config, models);
  const keyValue = keyEditing ? keyDraft : (config?.api_key_masked ?? '');

  const probeButton = <Button data-assistant-probe="true" size={sharedSave ? 'sm' : undefined} disabled={blocked} aria-describedby={problemId}
    onClick={() => void handleProbe()}>
    {sharedSave && !dirty ? settings.probeOnly : settings.probe}
  </Button>;
  // One shared look with the other settings sections: titled cards of rows, wide controls stacked under their text.
  const select = (fieldId: string, label: string, control: ReactNode, description?: ReactNode) =>
    <SettingsRow label={label} htmlFor={fieldId} description={description}>{control}</SettingsRow>;

  return <section className="assistant-settings" data-assistant-settings="true" aria-labelledby={titleId}>
    <h3 id={titleId} className={sharedSave ? 'sr-only' : undefined}>{copy.title} {scope}</h3>
    {error && <p role="alert" data-assistant-error>{error}</p>}

    <SettingsGroup title={settings.connection}>
      <div className="settings-item">
        <Segmented
          aria-label={settings.connection}
          value={draft.mode}
          options={MODES.map((mode) => ({ value: mode, label: settings.modes[mode] }))}
          onChange={(mode) => { if (mode !== draft.mode) chooseMode(mode); }}
        />
      </div>
      {draft.mode === 'default' && <p className="assistant-settings__hint assistant-settings__row-note"
        data-assistant-auto-hint="true">{settings.autoHint}</p>}

      {draft.mode === 'cli' && <section className="assistant-settings__panel" aria-label={settings.modes.cli}
        data-assistant-cli-panel="true">
        <SettingsRow label={settings.modes.cli} description={settings.cliReadOnly} stacked>
          {clis.length === 0
            ? <p className="assistant-settings__hint" role="status">{models === null ? settings.detectingClis : settings.noClis}</p>
            : <div className="assistant-settings__clis" role="radiogroup" aria-label={settings.modes.cli}>
              {cliEntries.map(({ key, cli, label, isDshGroup, checked }) => <div
                className="assistant-settings__cli"
                key={key}
                data-assistant-cli={cli.name}
                data-selected={checked ? 'true' : 'false'}
              >
                <label className="assistant-settings__choice">
                  <input
                    type="radio"
                    name={`${id}-cli`}
                    value={cli.name}
                    data-assistant-cli-choice={cli.name}
                    checked={checked}
                    onChange={() => chooseCli(cli)}
                  />
                  <span>{label}</span>
                  <code>{isDshGroup ? 'dsh' : cli.name}</code>
                </label>
                <details className="assistant-settings__args-details">
                  <summary>{settings.showArgs}</summary>
                  <code className="assistant-settings__args" data-assistant-cli-args={cli.name}>
                    {(cli.args ?? []).join(' ')}
                  </code>
                </details>
              </div>)}
            </div>}
        </SettingsRow>
        {selectedCli && <>
          {isDshProvider(selectedCli.name) && dshClis.length > 0 && select(`${id}-cli-channel`, copy.channel, <Select
            id={`${id}-cli-channel`}
            data-assistant-cli-channel="true"
            value={selectedCli.name}
            onChange={(event) => {
              const next = dshClis.find((cli) => cli.name === event.currentTarget.value);
              if (next) chooseCli(next);
            }}
          >
            {dshClis.map((cli) => (
              <option key={cli.name} value={cli.name}>{formatDshChannelLabel(cli.name, locale)}</option>
            ))}
          </Select>)}
          {select(`${id}-cli-model`, copy.model, selectedCli.models.length > 0
            ? <ModelPicker
              id={`${id}-cli-model`}
              ariaLabel={copy.model}
              value={draft.cli.model}
              options={cliModelOptions}
              sortContext={sortContext}
              onChange={(value) => {
                const model = selectedCli.models.find((option) => option.id === value);
                if (model && model.id !== draft.cli.model) chooseCliModel(model);
              }}
            />
            : <Input
              id={`${id}-cli-model`}
              data-assistant-cli-model="true"
              value={draft.cli.model}
              onChange={(event) => update({ cli: { ...draft.cli, model: event.currentTarget.value } })}
            />)}
          {select(`${id}-cli-effort`, settings.effort, <Select
            id={`${id}-cli-effort`}
            data-assistant-cli-effort="true"
            value={draft.cli.effort ?? ''}
            onChange={(event) => update({
              cli: { ...draft.cli, effort: event.currentTarget.value || null },
            })}
          >
            <option value="">{settings.effortDefault}</option>
            {cliEfforts.map((effort) => <option key={effort} value={effort}>{effortName(effort)}</option>)}
            {draft.cli.effort && !cliEfforts.includes(draft.cli.effort)
              && <option value={draft.cli.effort}>{draft.cli.effort}</option>}
          </Select>)}
        </>}
        {running && <p className="assistant-settings__hint assistant-settings__row-note" data-assistant-shared-quota="true">
          {settings.sharedQuota}
        </p>}
      </section>}

      {draft.mode === 'api' && <section className="assistant-settings__panel" aria-label={settings.modes.api}
        data-assistant-api="true">
        {select(`${id}-source`, settings.provider, <Select
          id={`${id}-source`}
          data-assistant-source="true"
          value={draft.api.source}
          onChange={(event) => chooseSource(event.currentTarget.value)}
        >
          <option value="custom">{settings.custom}</option>
          {providerNames.map((name) => {
            const provider = providers.find((item) => item.name === name);
            const suffix = provider?.configured ? settings.configuredSuffix : '';
            return <option key={name} value={name}>{`${formatProviderDisplay(name)}${suffix}`}</option>;
          })}
        </Select>, settings.providerHint)}
        {draft.api.source === 'opencode_http' && <SettingsRow label={settings.opencodeGo} description={settings.opencodeGoHint}>
          <div className="assistant-settings__control">
            <Switch
              aria-label={settings.opencodeGo}
              data-assistant-opencode-go="true"
              checked={opencodeGo}
              disabled={opencodeBusy}
              onCheckedChange={(checked) => void toggleOpenCodeGo(checked)}
            />
            <Button
              size="sm"
              variant="outline"
              data-assistant-opencode-refresh="true"
              disabled={opencodeBusy}
              onClick={() => void refreshOpenCodeModels()}
            >
              {settings.refreshModels}
            </Button>
          </div>
        </SettingsRow>}
        {draft.api.source === 'custom' && <>
          {select(`${id}-base-url`, settings.baseUrl, <Input
            id={`${id}-base-url`}
            type="url"
            spellCheck={false}
            data-assistant-base-url="true"
            value={draft.api.base_url}
            onChange={(event) => update({ api: { ...draft.api, base_url: event.currentTarget.value } })}
          />)}
          {select(`${id}-api-key`, settings.apiKey, <Input
            id={`${id}-api-key`}
            type={keyEditing ? 'password' : 'text'}
            autoComplete="off"
            spellCheck={false}
            data-assistant-api-key="true"
            readOnly={!keyEditing}
            value={keyValue}
            onFocus={() => {
              editEpoch.current += 1;
              setKeyEditing(true);
            }}
            onBlur={() => { if (!keyDirty) setKeyEditing(false); }}
            onChange={(event) => {
              editEpoch.current += 1;
              invalidateProbe();
              setKeyEditing(true);
              setKeyDirty(true);
              setKeyDraft(event.currentTarget.value);
            }}
          />, settings.apiKeyHint)}
        </>}
        {select(`${id}-model`, copy.model, apiModels.length > 0 && !manualApiModel
          ? <ModelPicker
            id={`${id}-model`}
            ariaLabel={copy.model}
            value={draft.api.model}
            options={apiModelOptions}
            sortContext={sortContext}
            onChange={(value) => {
              const model = apiModels.find((option) => option.id === value);
              if (model && model.id !== draft.api.model) chooseApiModel(model);
            }}
          />
          : <Input
            id={`${id}-model`}
            data-assistant-model="true"
            value={draft.api.model}
            onChange={(event) => update({ api: { ...draft.api, model: event.currentTarget.value } })}
          />, modelsErrorVisible && <span role="alert" className="assistant-settings__hint"
            data-assistant-models-error="true">
            {modelsError?.message}
          </span>)}
        {select(`${id}-api-effort`, settings.effort, <Select
          id={`${id}-api-effort`}
          data-assistant-api-effort="true"
          value={draft.api.effort ?? ''}
          onChange={(event) => update({
            api: { ...draft.api, effort: event.currentTarget.value || null },
          })}
        >
          <option value="">{settings.effortDefault}</option>
          {(selectedApiModel?.efforts ?? []).map((effort) => <option key={effort} value={effort}>{effortName(effort)}</option>)}
          {draft.api.effort && !(selectedApiModel?.efforts ?? []).includes(draft.api.effort)
            && <option value={draft.api.effort}>{draft.api.effort}</option>}
        </Select>)}
        {draft.api.source === 'custom' && <SettingsRow label={settings.headers} htmlFor={`${id}-headers`} stacked>
          <Textarea
            id={`${id}-headers`}
            rows={3}
            spellCheck={false}
            data-assistant-headers="true"
            value={draft.headers}
            placeholder={settings.headersPlaceholder}
            onChange={(event) => update({ headers: event.currentTarget.value })}
          />
        </SettingsRow>}
        {sharedSave && <SettingsRow label={settings.probeOnly} description={settings.probeHint}>{probeButton}</SettingsRow>}
        {probe && <section className="assistant-settings__probe" data-assistant-probe-result="true" aria-live="polite">
          <h4>{settings.probeResult}</h4>
          <p className="assistant-settings__tier">
            {settings.tierPrefix}
            <span data-assistant-tier={probe.tier}>{copy.tierLabels[tierFromDecision(probe.tier)]}</span>
          </p>
          <ul role="list">
            {PROBE_CHECKS.map((check) => <li
              key={check}
              data-assistant-probe-check={check}
              data-supported={probe.probe[check] ? 'true' : 'false'}
            >
              <span>{settings.probeChecks[check]}</span>
              <strong>{probe.probe[check] ? settings.supported : settings.unavailable}</strong>
            </li>)}
          </ul>
          {probe.effort_fallback && <p className="assistant-settings__hint">{settings.effortFallback}</p>}
        </section>}
      </section>}
      <SettingsRow label={settings.showThinking} description={settings.showThinkingHint}>
        <Switch
          aria-label={settings.showThinking}
          data-assistant-show-thinking="true"
          checked={draft.showThinking}
          disabled={busy !== null}
          onCheckedChange={(checked) => void toggleThinking(checked)}
        />
      </SettingsRow>
      <SettingsRow label={copy.dataDestination}>
        <strong data-assistant-destination="true">{destination || EMPTY}</strong>
      </SettingsRow>
    </SettingsGroup>

    <section className="settings-group">
      <div className="settings-card">
      <details className="settings-item settings-details assistant-settings__advanced" data-assistant-advanced="true">
        <summary>
          <span className="settings-item__text">
            <span className="settings-item__label">{settings.advanced}</span>
            <span className="settings-item__description">{settings.advancedHint}</span>
          </span>
        </summary>
        <div className="assistant-settings__advanced-rows">
          {ADVANCED_FIELDS.map(({ key, name, label, hint, min, max }) => {
            const fieldId = `${id}-${name}`;
            const problem = problems[key];
            const input = <Input
              id={fieldId}
              type="number"
              min={min}
              max={max}
              data-assistant-advanced-field={name}
              aria-describedby={`${fieldId}-help`}
              aria-invalid={Boolean(problem) || undefined}
              value={draft.advanced[key]}
              onChange={(event) => {
                if (key === 'contextWindow') contextWindowEdited.current = true;
                update({ advanced: { ...draft.advanced, [key]: event.currentTarget.value } });
              }}
            />;
            return <Fragment key={key}>{select(fieldId, settings[label], key === 'compactPercent'
              ? <div className="assistant-settings__control">{input}<span aria-hidden="true">%</span></div>
              : input, <span id={`${fieldId}-help`}>
              {hint && <>{settings[hint]} </>}
              {problem && <span role="alert" className="settings-field-error" data-assistant-field-error={name}>{problem} </span>}
              {key === 'compactPercent' ? settings.rangePercent : settings.rangeWhole
                .replace('{min}', min.toLocaleString('en')).replace('{max}', max.toLocaleString('en'))}
            </span>)}</Fragment>;
          })}
        </div>
      </details>
      </div>
    </section>

    {!sharedSave && <div className="assistant-settings__actions">
      <Button primary={dirty} data-assistant-save="true" disabled={blocked} aria-describedby={problemId} onClick={() => void handleSave()}>
        {settings.save}
      </Button>
      {draft.mode === 'api' && probeButton}
    </div>}
    {problemCount > 0 && <p id={problemId} className="settings-field-error" data-assistant-advanced-invalid="true">
      {settings.advancedInvalid.replace('{count}', String(problemCount))}
    </p>}
    {!sharedSave && draft.mode === 'api' && <p className="assistant-settings__hint" data-assistant-probe-hint="true">{settings.probeHint}</p>}

    <SettingsGroup title={settings.usage}>
      <footer className="assistant-settings__footer" data-assistant-footer="true">
        <dl className="assistant-settings__usage" data-assistant-usage="true">
          <div>
            <dt>{settings.calls}</dt>
            <dd data-assistant-usage="calls">{usage ? usage.calls.toLocaleString(locale) : EMPTY}</dd>
          </div>
          <div>
            <dt>{settings.tokens}</dt>
            <dd data-assistant-usage="tokens">{usage ? usage.tokens.toLocaleString(locale) : EMPTY}</dd>
          </div>
          <div>
            <dt>{settings.reportedCost}</dt>
            <dd data-assistant-usage="reportedCost">{usage ? formatCost(usage.reported_cost_usd) : EMPTY}</dd>
          </div>
          <div>
            <dt>{settings.unreportedCalls}</dt>
            <dd data-assistant-usage="unreportedCalls">
              {usage ? usage.unreported_calls.toLocaleString(locale) : EMPTY}
            </dd>
          </div>
        </dl>
      </footer>
    </SettingsGroup>

    {persona}
  </section>;
}
