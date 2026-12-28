import { clearProjectCache, hasPresetSuggestions, invalidateProjectModelCatalog, useWorktreePresets } from '../settings/projectCache';
import './GuidedSetupStep.css';
import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  ApiError,
  BatonApiClient,
  cliEntryReady,
  type ApiMode,
  type CliDriver,
  type CliInstallRequest,
  type CliLoginResult,
  type CliPrereq,
  type CliPrereqStatus,
  type CliRegistryScanResponse,
  type CliScanEntry,
  type CliScanResult,
  type EffortCorrection,
  type ModelCatalogEntry,
  type ModelCatalogResponse,
  type RecommendedLineup,
  type PanelSpecialist,
  type SavedLineupProfile,
  type WorkspaceInfo,
} from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay, formatProviderIdsInText, translateRole } from '../../i18n/presets';
import { isWorkspaceIdentity, sameWorkspace, subscribeWorkspaceChanged, subscribeWorkspaceReadinessChanged } from '../../lib/workspaceEvents';
import { BlueprintSetupLanding } from '../blueprint/BlueprintSetupLanding';
import { ProviderTools } from '../settings/ProviderTools';
import { MarkdownInline } from '../ui/MarkdownView';
import { localizeGuidedError } from './guidedErrors';
import { CliSummaryBar } from './CliSummaryBar';
import { InstallConfirmPopover } from './InstallConfirmPopover';
import { useGuidedSession, type GuidedSessionApi, type GuidedSessionState } from './useGuidedSession';

/** The client methods this step needs; inject a fake in tests. */
export type GuidedSetupApi = Pick<
  BatonApiClient,
  'getWorkspaceInfo' | 'selectWorkspace' | 'initGitWorkspace' | 'getCliRegistry' | 'scanCliRegistry' | 'installCli' | 'loginCli'
> & Partial<Pick<
  BatonApiClient,
  'browseWorkspace' | 'createWorkspace' | 'getConfiguredProviders' | 'getRoles' | 'doctorRole' | 'getModelCatalog' | 'syncModelCatalog'
  | 'getLineupProfiles' | 'saveLineupProfile' | 'deleteLineupProfile' | 'saveLastUsedLineup'
  | 'getGuidedSession' | 'saveGuidedSession' | 'resetGuidedSession'
  | 'getWorktreePresets' | 'updateWorktreePresets'
  | 'listCredentials' | 'saveCredentials' | 'verifyCredential' | 'getAnthropicWorkspace' | 'updateAnthropicWorkspace'
>>;

let defaultApi: GuidedSetupApi | null = null;
function requestScan(api: GuidedSetupApi, info: WorkspaceInfo, force = false, signal?: AbortSignal) {
  const { path } = info;
  if (isWorkspaceIdentity(info)) return api.scanCliRegistry(path, force, signal, { path, generation: info.generation });
  if (signal) return api.scanCliRegistry(path, force, signal);
  return force ? api.scanCliRegistry(path, true) : api.scanCliRegistry(path);
}

const DSH_TEXT_RE = /\bdsh_(?:opencode|deepseek)\b/gi;

export type DriverFilter = 'all' | 'ready' | 'needs_setup';

/** Registry `name` for display; the dsh driver is always shown as `DeepSeek Harness`, never its backend wiring. */
export function driverDisplayName(driver: Pick<CliDriver, 'id' | 'name'>): string {
  if (driver.id === 'dsh') return 'DeepSeek Harness';
  return driver.name.trim() || driver.id;
}

/** Free text shown in a driver row; for dsh, any text mentioning its OpenCode backend is dropped. */
function driverText(driver: Pick<CliDriver, 'id'>, text: string): string {
  const scrubbed = text.replace(DSH_TEXT_RE, 'DeepSeek Harness');
  return driver.id === 'dsh' && /opencode/i.test(scrubbed) ? '' : scrubbed;
}

/** Filter registry drivers by scan status for quick triage in Guided Setup. */
export function filterDrivers(
  drivers: readonly CliDriver[],
  entries: Record<string, CliScanEntry>,
  filter: DriverFilter,
): CliDriver[] {
  if (filter === 'all') return [...drivers];
  if (filter === 'ready') return drivers.filter((driver) => cliEntryReady(entries[driver.id]));
  return drivers.filter((driver) => !cliEntryReady(entries[driver.id]));
}

/** Ready CLI drivers whose providers are all HTTP-backed and missing their required API key. */
export function driversNeedingApiKey(
  drivers: readonly CliDriver[],
  entries: Record<string, CliScanEntry>,
  httpApiKeysPresent: readonly string[],
): { driver: CliDriver; envKey: string }[] {
  const keys = new Set(httpApiKeysPresent);
  const missing: { driver: CliDriver; envKey: string }[] = [];
  for (const driver of drivers) {
    if (entries[driver.id]?.status !== 'ready') continue;
    if (driver.provider_ids.length === 0 || !driver.provider_ids.every((pid) => pid.endsWith('_http'))) continue;
    if (driver.env_keys.length === 0 || driver.env_keys.some((key) => keys.has(key))) continue;
    missing.push({ driver, envKey: driver.env_keys[0] });
  }
  return missing;
}

/** Collect selectable ready/configured provider IDs for team role customization. */
export function availableLineupProviders(
  lineup: RecommendedLineup | null,
  drivers: readonly CliDriver[],
  entries: Record<string, CliScanEntry>,
  configuredProviders?: readonly string[],
  httpApiKeysPresent: readonly string[] = [],
): string[] {
  const activeRoleProviders = new Set(Object.values(lineup?.roles ?? {}));
  const result = new Set<string>(activeRoleProviders);
  const configured = configuredProviders ? new Set(configuredProviders) : null;
  const httpKeys = new Set(httpApiKeysPresent);
  // The server lists the providers whose tool and keys are in place; older servers leave it out.
  const providersReady = lineup?.providers_ready ? new Set(lineup.providers_ready) : null;

  for (const driver of drivers) {
    if (entries[driver.id]?.status !== 'ready') continue;
    const hasHttpKey = driver.env_keys.some((key) => httpKeys.has(key));
    for (const pid of driver.provider_ids) {
      if (configured && !configured.has(pid)) continue;
      if (pid.endsWith('_http') && !activeRoleProviders.has(pid) && !hasHttpKey) continue;
      if (providersReady ? !providersReady.has(pid) : pid === 'dsh_opencode' && driver.id !== 'dsh') continue;
      result.add(pid);
    }
  }
  if (providersReady) {
    for (const pid of providersReady) {
      if (configured && !configured.has(pid)) continue;
      result.add(pid);
    }
  }
  return [...result];
}

export const EFFORT_LABELS: Record<string, string> = {
  minimal: 'Minimal',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'XHigh',
  max: 'Max',
  ultra: 'Ultra',
};

/** Weakest first; the order "closest lower level" relies on (mirrors model_catalog.EFFORT_LEVELS). */
const EFFORT_ORDER = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'];
/** What the server assumes when no tool, declaration or feed says anything (marked "default"). */
const DEFAULT_EFFORT_IDS = ['low', 'medium', 'high'];

function builtinEntry(
  id: string,
  label: string,
  family: string,
  providers: string[],
  cost_tier: ModelCatalogEntry['cost_tier'],
  rank: number,
  default_effort: string,
): ModelCatalogEntry {
  const efforts = family === 'deepseek' ? ['low', 'high', 'max'] : DEFAULT_EFFORT_IDS;
  const entry: ModelCatalogEntry = { id, label, family, providers, status: 'latest', cost_tier, rank, efforts, default_effort };
  if (family === 'deepseek') entry.provider_efforts = Object.fromEntries(providers.map(id => [id, [...efforts]]));
  return entry;
}

/** Offline fallback only: the recommended models. The full, daily-synced list comes from GET /api/models/catalog. */
export const BUILTIN_MODEL_CATALOG: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers' | 'efforts'> = {
  efforts: ['low', 'medium', 'high', 'xhigh', 'max'].map(id => ({ id, label: EFFORT_LABELS[id] })),
  role_tiers: {
    brainstorm_and_final_gate: 'L0',
    tactical_planner: 'L1',
    milestone_reviewer: 'L1',
    critical_executor: 'L2',
    micro_orchestrator: 'L2',
    bulk_worker: 'L3',
  },
  // Mirrors model_catalog.TIER_RECOMMENDATIONS: each entry's effort is legal for every provider it lists.
  tier_recommendations: {
    L0: [
      { providers: ['agy_sub', 'gemini_http'], model: 'gemini-4-carbon', effort: 'medium', note_en: '', note_zh: '' },
      { providers: ['claude_sub'], model: 'claude-fable-5-2', effort: 'medium', note_en: '', note_zh: '' },
      { providers: ['codex_sub'], model: 'gpt-6.2-astra', effort: 'xhigh', note_en: '', note_zh: '' },
      { providers: ['openai_http'], model: 'gpt-6.2-astra', effort: 'high', note_en: '', note_zh: '' },
    ],
    L1: [
      { providers: ['claude_sub'], model: 'claude-opus-5-5', effort: 'medium', note_en: '', note_zh: '' },
      { providers: ['agy_sub', 'gemini_http'], model: 'gemini-4-neon', effort: 'medium', note_en: '', note_zh: '' },
      { providers: ['codex_sub'], model: 'gpt-6.2-sol', effort: 'max', note_en: '', note_zh: '' },
      { providers: ['openai_http'], model: 'gpt-6.2-sol', effort: 'high', note_en: '', note_zh: '' },
    ],
    L2: [
      { providers: ['codex_sub'], model: 'gpt-6.2-sol', effort: 'max', note_en: '', note_zh: '' },
      { providers: ['openai_http'], model: 'gpt-6.2-sol', effort: 'high', note_en: '', note_zh: '' },
      { providers: ['claude_sub'], model: 'claude-sonnet-5-5', effort: 'max', note_en: '', note_zh: '' },
      { providers: ['agy_sub'], model: 'gemini-4-hydrogen', effort: 'xhigh', note_en: '', note_zh: '' },
      { providers: ['gemini_http'], model: 'gemini-4-hydrogen', effort: 'high', note_en: '', note_zh: '' },
    ],
    L3: [
      { providers: ['dsh_opencode'], model: 'deepseek-v4.1-flash', effort: 'max', note_en: '', note_zh: '' },
      { providers: ['dsh_deepseek'], model: 'deepseek-flash', effort: 'max', note_en: '', note_zh: '' },
      { providers: ['claude_sub'], model: 'claude-haiku-5-5', effort: 'max', note_en: '', note_zh: '' },
      { providers: ['codex_sub'], model: 'gpt-6.1-terra', effort: 'max', note_en: '', note_zh: '' },
      { providers: ['openai_http'], model: 'gpt-6.1-terra', effort: 'high', note_en: '', note_zh: '' },
      { providers: ['codex_sub'], model: 'gpt-6-luna', effort: 'max', note_en: '', note_zh: '' },
    ],
  },
  models: [
    builtinEntry('gemini-4-carbon', 'Gemini 4 Carbon', 'gemini', ['agy_sub', 'gemini_http'], 'flagship', 1, 'medium'),
    builtinEntry('gemini-4-neon', 'Gemini 4 Neon', 'gemini', ['agy_sub', 'gemini_http'], 'standard', 2, 'medium'),
    builtinEntry('gemini-4-hydrogen', 'Gemini 4 Hydrogen', 'gemini', ['agy_sub', 'gemini_http'], 'eco', 3, 'high'),
    builtinEntry('claude-fable-5-2', 'Claude Fable 5.2', 'claude', ['claude_sub'], 'flagship', 1, 'medium'),
    builtinEntry('claude-opus-5-5', 'Claude Opus 5.5', 'claude', ['claude_sub', 'agy_sub'], 'flagship', 2, 'medium'),
    builtinEntry('claude-sonnet-5-5', 'Claude Sonnet 5.5', 'claude', ['claude_sub', 'agy_sub'], 'standard', 3, 'high'),
    builtinEntry('claude-haiku-5-5', 'Claude Haiku 5.5', 'claude', ['claude_sub', 'agy_sub'], 'eco', 4, 'max'),
    builtinEntry('gpt-6.2-astra', 'GPT-6.2 Astra', 'openai', ['codex_sub', 'openai_http'], 'flagship', 1, 'xhigh'),
    builtinEntry('gpt-6.2-sol', 'GPT-6.2 Sol', 'openai', ['codex_sub', 'openai_http'], 'standard', 2, 'max'),
    builtinEntry('gpt-6.1-terra', 'GPT-6.1 Terra', 'openai', ['codex_sub', 'openai_http'], 'eco', 3, 'max'),
    builtinEntry('gpt-6-luna', 'GPT-6 Luna', 'openai', ['codex_sub', 'openai_http'], 'eco', 4, 'max'),
    builtinEntry('deepseek-v4-pro', 'DeepSeek V4 Pro', 'deepseek', ['dsh_deepseek'], 'standard', 2, 'high'),
    builtinEntry('deepseek-flash', 'DeepSeek Flash', 'deepseek', ['dsh_deepseek'], 'eco', 3, 'max'),
    builtinEntry('deepseek-v4.1-flash', 'DeepSeek V4.1 Flash', 'deepseek', ['dsh_opencode'], 'eco', 1, 'max'),
  ],
};

/** Parse a `provider:model@effort[+speed]` spec cleanly with fallback defaults (a speed only follows an effort). */
export function parseRoleSpec(
  spec: string,
  fallbackProvider: string,
): { provider: string; model: string; effort: string; speed: string } {
  const trimmed = spec.trim();
  const colonIdx = trimmed.indexOf(':');
  const provider = colonIdx > 0 ? trimmed.slice(0, colonIdx) : fallbackProvider;
  const rest = colonIdx > 0 ? trimmed.slice(colonIdx + 1) : trimmed;
  const atIdx = rest.indexOf('@');
  if (atIdx >= 0) {
    const tail = rest.slice(atIdx + 1);
    const plusIdx = tail.indexOf(SPEED_SEPARATOR);
    const effort = plusIdx >= 0 ? tail.slice(0, plusIdx) : tail;
    return { provider, model: rest.slice(0, atIdx), effort: effort || 'high', speed: plusIdx >= 0 ? tail.slice(plusIdx + 1) : '' };
  }
  return { provider, model: rest, effort: '', speed: '' };
}

/** Serialize `{provider, model, effort, speed}` back into a VibeBaton `model_overrides` string. */
export function formatRoleSpec(provider: string, model: string, effort: string, speed = ''): string {
  if (!model) return provider;
  return effort ? `${provider}:${model}@${withSpeed(effort, speed)}` : `${provider}:${model}`;
}

/** Separator between an effort and a speed tier in a model spec (`gpt-6.2-sol@max+fast`). */
export const SPEED_SEPARATOR = '+';
/** The speed tier the Studio switch turns on (Codex: 2x speed, higher usage). */
export const FAST_SPEED = 'fast';

/** `effort+speed`, or the effort alone when there is no speed. */
export function withSpeed(effort: string, speed: string): string {
  return effort && speed ? `${effort}${SPEED_SEPARATOR}${speed}` : effort;
}

/** Whether the server's catalog says the provider's tool offers the fast tier for this model. */
export function offersFastSpeed(entry: Pick<ModelCatalogEntry, 'provider_speeds'> | undefined, providerId: string): boolean {
  return !!entry?.provider_speeds?.[providerId]?.includes(FAST_SPEED);
}

/** Bundled presets that read the whole `model@effort` spec from the VIBEBATON_MODEL environment variable. */
const ENV_MODEL_PRESETS = ['dsh-headless-opencode-go.patch.yml'];

/**
 * Which role pickers take effect for a provider, judged from its loaded command template.
 * HTTP providers (empty command) send model and reasoning effort in the request; unknown providers keep both.
 * A template loading an env-driven preset (DSH's patch file) gets the spec via VIBEBATON_MODEL instead.
 */
export function providerTemplateSupport(command: readonly string[] | undefined): { model: boolean; effort: boolean } {
  if (!command || command.length === 0) return { model: true, effort: true };
  const uses = (placeholder: string) => command.some((token) => token.includes(placeholder));
  if (ENV_MODEL_PRESETS.some(uses)) return { model: true, effort: true };
  return { model: uses('{model_name}') || uses('{model}'), effort: uses('{effort}') || uses('{model}') };
}

/**
 * Efforts a model offers on a provider, exactly as the server resolved them (tool list, tool declaration,
 * feed flags, or the low/medium/high default). An empty list means the tool takes no effort at all.
 * A model the catalog does not know keeps every level, since it cannot be checked.
 */
export function effortOptionsFor(
  entry: Pick<ModelCatalogEntry, 'provider_efforts' | 'efforts'> | undefined,
  providerId: string,
  efforts: readonly { id: string; label: string }[],
): { id: string; label: string }[] {
  if (!entry) return [...efforts];
  const reported = entry.provider_efforts?.[providerId] ?? entry.efforts ?? DEFAULT_EFFORT_IDS;
  return reported.map((id) => ({ id, label: efforts.find((e) => e.id === id)?.label ?? EFFORT_LABELS[id] ?? id }));
}

/** An effort level in the interface language; levels Studio has no name for keep the catalog label. */
export function effortDisplayName(id: string, fallback: string, locale: Locale): string {
  return (MESSAGES[locale].settings.effortNames as Record<string, string>)[id] ?? fallback;
}

/** Where the server got a provider's effort list; `default` means nothing confirmed it. */
export function effortSourceFor(
  entry: Pick<ModelCatalogEntry, 'effort_sources'> | undefined,
  providerId: string,
): string | undefined {
  return entry?.effort_sources?.[providerId];
}

/** `preferred` when allowed, else the closest lower allowed level, else the lowest; "" when none (server rule). */
export function legalDefaultEffort(preferred: string, allowed: readonly string[]): string {
  if (allowed.length === 0) return '';
  if (allowed.includes(preferred)) return preferred;
  const ordered = EFFORT_ORDER.filter(id => allowed.includes(id));
  const lower = ordered.filter(id => EFFORT_ORDER.indexOf(id) < EFFORT_ORDER.indexOf(preferred));
  return lower.at(-1) ?? ordered[0] ?? allowed[0];
}

/** The allowed level nearest to `effort` (ties go to the lower, cheaper one); null for an unknown level. */
export function closestEffort(effort: string, allowed: readonly string[]): string | null {
  const rank = EFFORT_ORDER.indexOf(effort);
  if (rank < 0) return null;
  const distance = (id: string) => Math.abs(EFFORT_ORDER.indexOf(id) - rank);
  return EFFORT_ORDER.filter(id => allowed.includes(id))
    .reduce<string | null>((best, id) => !best || distance(id) < distance(best) ? id : best, null);
}

/**
 * Keep `effort` when offered, else the nearest offered level (ties go lower), else the legal default
 * from `fallback`; no options means no effort. Same rule as model_catalog.normalize_spec.
 */
export function coerceEffort(effort: string, options: readonly { id: string }[], fallback: string): string {
  const ids = options.map((option) => option.id);
  if (ids.length === 0) return '';
  if (ids.includes(effort)) return effort;
  return closestEffort(effort, ids) ?? legalDefaultEffort(fallback || effort, ids);
}

/** "Role: before -> after" for the saved-team correction notice, with display names only. */
export function describeCorrections(corrections: readonly EffortCorrection[], locale: Locale): string {
  return corrections.map((change) => {
    const before = parseRoleSpec(change.before, '');
    const after = parseRoleSpec(change.after, '');
    const label = (effort: string) => (effort ? EFFORT_LABELS[effort] ?? effort : '—');
    return `${translateRole(change.role, locale)}: ${label(before.effort)} → ${label(after.effort)}`;
  }).join(locale === 'zh' ? '；' : '; ');
}

/** Mirrors model_catalog.normalize_spec: an unknown model is left alone, an illegal effort becomes the nearest legal one. */
export function normalizeRoleEffort(
  providerId: string,
  model: string,
  effort: string,
  models: readonly ModelCatalogEntry[],
): string {
  const entry = modelsForProvider(models, providerId).find((item) => item.id === model);
  return model ? normalizedEffort(entry, providerId, effort) : effort;
}

function normalizedEffort(entry: ModelCatalogEntry | undefined, providerId: string, effort: string) {
  if (!entry) return effort;
  const allowed = entry.provider_efforts?.[providerId] ?? entry.efforts ?? DEFAULT_EFFORT_IDS;
  if (allowed.length === 0) return '';
  if (allowed.includes(effort)) return effort;
  return closestEffort(effort, allowed)
    ?? legalDefaultEffort(entry.provider_defaults?.[providerId] || entry.default_effort, allowed);
}

/** Wait for the server's start-up sync (20s fetch timeout) before re-reading a stale catalog. */
export const STALE_CATALOG_REFETCH_MS = 30_000;

/** Re-read a stale catalog once after a delay; returns a cancel function, or null when nothing is scheduled. */
export function scheduleStaleCatalogRefetch(
  catalog: Pick<ModelCatalogResponse, 'cache'> | null,
  refetch: () => void,
  delayMs: number = STALE_CATALOG_REFETCH_MS,
): (() => void) | null {
  if (!catalog?.cache?.stale) return null;
  const timer = setTimeout(refetch, delayMs);
  return () => clearTimeout(timer);
}

/** List all active + legacy models supported by `providerId` in ranked order. */
export function modelsForProvider(models: readonly ModelCatalogEntry[], providerId: string): ModelCatalogEntry[] {
  return models
    .filter((entry) => entry.providers.includes(providerId))
    .sort((left, right) => left.rank - right.rank || left.id.localeCompare(right.id));
}

function fallbackTierEffort(provider: string, tier: string): string {
  if (tier !== 'L0' && tier !== 'L1') return 'max';
  return provider === 'dsh_deepseek' ? 'high' : 'medium';
}

type RoleCatalog = Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers'>;

function roleRecommender(selectable: readonly string[], catalog: RoleCatalog) {
  const cache = new Map<string, { ranked: ModelCatalogEntry[]; choices: ModelCatalogEntry[] }>();
  return (role: string, preferred?: string) => {
    const tier = catalog.role_tiers[role] ?? 'L2';
    const recs = catalog.tier_recommendations[tier] ?? [];
    const provider = preferred || recs.flatMap(rec => rec.providers).find(id => selectable.includes(id)) || selectable[0];
    if (!provider) return { provider: '', model: '', effort: 'medium' };

    let pool = cache.get(provider);
    if (!pool) {
      const ranked = modelsForProvider(catalog.models, provider);
      const choices = ranked.filter(m => m.status !== 'synced' || m.provider_listed?.includes(provider));
      pool = { ranked, choices };
      cache.set(provider, pool);
    }
    const { ranked, choices } = pool;
    const rec = recs.find(item => item.providers.includes(provider));
    const match = rec && choices.some(m => m.id === rec.model) ? rec : undefined;
    const target = tier === 'L0' ? 'flagship' : tier === 'L3' ? 'eco' : 'standard';
    const model = match?.model ?? (choices.find(m => m.cost_tier === target) ?? choices[0])?.id ?? '';
    const effort = match ? match.efforts_by_provider?.[provider] ?? match.effort : fallbackTierEffort(provider, tier);
    const entry = model ? ranked.find(m => m.id === model) : undefined;
    return { provider, model, effort: normalizedEffort(entry, provider, effort) };
  };
}

export function recommendRoleSpec(
  role: string, selectableProviders: readonly string[],
  catalog: RoleCatalog = BUILTIN_MODEL_CATALOG, preferredProvider?: string,
) {
  return roleRecommender(selectableProviders, catalog)(role, preferredProvider);
}

/** Build the tiered default lineup (with L0..L3 market-rank model@effort specs) for a ready team. */
export function buildTieredLineup(
  base: RecommendedLineup,
  selectableProviders: readonly string[],
  catalog: RoleCatalog = BUILTIN_MODEL_CATALOG,
): RecommendedLineup {
  if (!base.ready || Object.keys(base.roles).length === 0) return base;
  const effectiveProviders = selectableProviders.length > 0 ? selectableProviders : [...new Set(Object.values(base.roles))];
  const roles: Record<string, string> = {};
  const model_overrides: Record<string, string> = {};
  const recommend = roleRecommender(effectiveProviders, catalog);
  for (const role of Object.keys(base.roles)) {
    const rec = recommend(role);
    const chosenProvider = rec.provider || base.roles[role];
    roles[role] = chosenProvider;
    if (rec.model) model_overrides[role] = formatRoleSpec(chosenProvider, rec.model, rec.effort);
  }
  return { ...base, roles, model_overrides };
}

/** Build a new lineup assigning every role to `providerId` with each role's tier-appropriate model & effort. */
export function assignAllRoles(
  lineup: RecommendedLineup,
  providerId: string,
  catalog: RoleCatalog = BUILTIN_MODEL_CATALOG,
): RecommendedLineup {
  return Object.keys(lineup.roles).reduce<RecommendedLineup>(
    (next, role) => assignRoleProvider(next, role, providerId, catalog),
    { ...lineup, model_overrides: {} },
  );
}

/** Build a new lineup overriding one role's provider (plus auto-picking its best tier model under that provider). */
export function assignRoleProvider(
  lineup: RecommendedLineup,
  role: string,
  providerId: string,
  catalog: RoleCatalog = BUILTIN_MODEL_CATALOG,
): RecommendedLineup {
  const rec = recommendRoleSpec(role, [providerId], catalog, providerId);
  return assignRoleModelSpec(lineup, role, providerId, rec.model, rec.effort);
}

/** Build a new lineup updating one role's explicit model or thinking effort without changing provider. */
export function assignRoleModelSpec(
  lineup: RecommendedLineup,
  role: string,
  providerId: string,
  model: string,
  effort: string,
  speed = '',
): RecommendedLineup {
  const model_overrides = { ...(lineup.model_overrides ?? {}) };
  if (model) {
    model_overrides[role] = formatRoleSpec(providerId, model, effort, speed);
  } else {
    delete model_overrides[role];
  }
  return { ...lineup, roles: { ...lineup.roles, [role]: providerId }, model_overrides };
}

/** True when any role provider or model@effort differs from the baseline lineup. */
export function isLineupCustomized(
  base: RecommendedLineup | null,
  current: RecommendedLineup | null,
): boolean {
  if (!base || !current) return false;
  return Object.keys(base.roles).some((role) => (
    base.roles[role] !== current.roles[role]
    || (base.model_overrides?.[role] ?? '') !== (current.model_overrides?.[role] ?? '')
  ));
}

/** Apply a saved or last-used lineup onto `baseline`, gracefully falling back if a provider is no longer available. */
export function applySavedLineup(
  baseline: RecommendedLineup,
  saved: { roles: Record<string, string>; model_overrides?: Record<string, string> },
  selectableProviders: readonly string[],
  catalog: RoleCatalog = BUILTIN_MODEL_CATALOG,
): RecommendedLineup {
  const allowed = new Set(selectableProviders);
  const roles: Record<string, string> = {};
  const model_overrides: Record<string, string> = {};
  for (const [role, defaultProvider] of Object.entries(baseline.roles)) {
    const savedProvider = saved.roles?.[role];
    const provider = savedProvider && allowed.has(savedProvider) ? savedProvider : defaultProvider;
    roles[role] = provider;
    const savedSpec = saved.model_overrides?.[role];
    const parsed = savedSpec ? parseRoleSpec(savedSpec, provider) : null;
    if (parsed && parsed.provider === provider && parsed.model) {
      const providerModels = modelsForProvider(catalog.models, provider);
      if (providerModels.length === 0 || providerModels.some((entry) => entry.id === parsed.model)) {
        model_overrides[role] = formatRoleSpec(provider, parsed.model, parsed.effort, parsed.speed);
        continue;
      }
    }
    const rec = recommendRoleSpec(role, selectableProviders, catalog, provider);
    if (rec.model) {
      model_overrides[role] = formatRoleSpec(provider, rec.model, rec.effort);
    } else if (baseline.model_overrides?.[role] && provider === defaultProvider) {
      model_overrides[role] = baseline.model_overrides[role];
    }
  }
  return { ...baseline, roles, model_overrides };
}

/** Find a saved profile whose roles and model specs match `lineup`, or null when modified/unmatched. */
export function matchSavedProfile(
  profiles: readonly SavedLineupProfile[],
  lineup: RecommendedLineup | null,
  panel?: { selected?: readonly PanelSpecialist[] | null; recommended?: readonly PanelSpecialist[] | null },
): SavedLineupProfile | null {
  if (!lineup || profiles.length === 0) return null;
  const roleKeys = Object.keys(lineup.roles);
  if (roleKeys.length === 0) return null;
  return profiles.find((profile) => {
    if (panel) {
      // A role-only profile uses the automatic panel until the user changes a seat.
      const expected = profile.panelists?.length ? profile.panelists : panel.recommended ?? [];
      const actual = panel.selected ?? panel.recommended ?? [];
      if (actual.length !== expected.length || !expected.every(saved =>
        actual.some(seat => seat.id === saved.id && seat.provider === saved.provider && seat.model === saved.model)
      )) return false;
    }
    return roleKeys.every((role) => (
      profile.roles?.[role] === lineup.roles[role]
      && (profile.model_overrides?.[role] ?? '') === (lineup.model_overrides?.[role] ?? '')
    ));
  }) ?? null;
}

/** One line listing who plays each role (with model & effort when specified); falls back to notes. */
export function lineupSummary(
  lineup: RecommendedLineup,
  locale: Locale,
  models: readonly ModelCatalogEntry[] = BUILTIN_MODEL_CATALOG.models,
): string {
  const roles = Object.entries(lineup.roles).map(([role, provider]) => {
    const spec = lineup.model_overrides?.[role];
    if (!spec) return `${translateRole(role, locale)}: ${formatProviderDisplay(provider)}`;
    const parsed = parseRoleSpec(spec, provider);
    const modelLabel = models.find((m) => m.id === parsed.model)?.label ?? parsed.model;
    const effortLabel = parsed.effort ? (EFFORT_LABELS[parsed.effort] ?? parsed.effort) : '';
    const detail = modelLabel
      ? `${modelLabel}${effortLabel ? ` · ${effortLabel}` : ''} (${formatProviderDisplay(parsed.provider)})`
      : formatProviderDisplay(parsed.provider);
    return `${translateRole(role, locale)}: ${detail}`;
  });
  if (roles.length === 0) return lineupNotes(lineup, locale);
  return roles.join(locale === 'zh' ? '，' : ', ');
}

function lineupNotes(lineup: RecommendedLineup, locale: Locale): string {
  return formatProviderIdsInText(locale === 'zh' ? lineup.notes_zh : lineup.notes_en);
}

/** An install may run only for a missing CLI after explicit confirmation. */
export function canInstall(entry: Pick<CliScanEntry, 'status'> | undefined, consent: boolean): boolean {
  return consent === true && entry?.status === 'missing';
}

/** Runs the install recipe only when `canInstall` allows it; returns whether the API was called and succeeded. */
export async function installWithConsent(
  api: Pick<GuidedSetupApi, 'installCli'>,
  entry: CliScanEntry | undefined,
  consent: boolean,
): Promise<boolean> {
  if (!entry || !canInstall(entry, consent)) return false;
  await runInstall(api, { cliId: entry.id, confirmed: true });
  return true;
}

/** Runs one confirmed registry install and throws the output tail when it fails. */
async function runInstall(api: Pick<GuidedSetupApi, 'installCli'>, request: CliInstallRequest): Promise<void> {
  const result = await api.installCli(request);
  if (!result.ok) {
    throw new Error(result.output.trim() || `Install failed (exit ${result.returncode})`);
  }
}

/** What a prerequisite row offers: the registry entry plus this host's install command, if any. */
export interface GuidedPrereqOffer {
  prereq: CliPrereq;
  installCmd: string[] | null;
  canInstall: boolean;
  /** Studio installed it, yet the latest scan still does not find it. */
  installedNotFound: boolean;
}

/** One offer per missing prerequisite the registry lists; unlisted ones keep only the row's reason text. */
export function prereqOffers(
  entry: CliScanEntry | undefined,
  registry: readonly CliPrereq[],
  scanned: readonly CliPrereqStatus[],
  installed: readonly string[],
): GuidedPrereqOffer[] {
  if (entry?.status !== 'prereq_missing') return [];
  return entry.prereq_missing.flatMap((id) => {
    const prereq = registry.find((item) => item.id === id);
    if (!prereq) return [];
    const state = scanned.find((item) => item.id === id);
    return [{
      prereq, installCmd: state?.install_cmd ?? null, canInstall: state?.can_install === true && !!state.install_cmd?.length,
      installedNotFound: installed.includes(id),
    }];
  });
}

/** Turns on Git for the current workspace, then re-reads the workspace info. */
export async function initGitAndRefresh(
  api: Pick<GuidedSetupApi, 'initGitWorkspace' | 'getWorkspaceInfo'>,
  shown?: WorkspaceInfo | null,
  refresh = () => api.getWorkspaceInfo(),
): Promise<WorkspaceInfo> {
  // The folder the page shows: the server refuses if another tab switched the workspace since.
  await api.initGitWorkspace(shown?.generation ? { path: shown.path, generation: shown.generation } : undefined);
  return refresh();
}

/**
 * Version-history state of the folder: the engine needs a git repo with at least one commit.
 * `unknown` (no info yet) never blocks.
 */
export function workspaceHistoryState(workspace: WorkspaceInfo | null): 'unknown' | 'missing' | 'no-commits' | 'ready' {
  if (!workspace) return 'unknown';
  if (!workspace.is_git_repo) return 'missing';
  return workspace.has_commits === false ? 'no-commits' : 'ready';
}

/** The team can be confirmed only when the folder's history lets a build start. */
export function historyAllowsBuild(workspace: WorkspaceInfo | null): boolean {
  const state = workspaceHistoryState(workspace);
  return state === 'unknown' || state === 'ready';
}

/** What this step knows about the folder and its tools; each part is null until it has been read. */
export interface SetupReadinessInput {
  workspace: WorkspaceInfo | null;
  drivers: readonly CliDriver[];
  scan: CliScanResult | null;
  /** The scan's recommended team; `ready` means at least one complete team can run. */
  recommended: RecommendedLineup | null;
  configuredProviders?: readonly string[];
}

export type ReadinessState = 'ready' | 'partial' | 'blocked';
export type ReadinessReason =
  | { code: 'no_git' | 'no_commits' | 'no_team' }
  | { code: 'tools_unavailable'; providers: string[] };
export interface WorkspaceReadiness {
  state: ReadinessState;
  reasons: ReadinessReason[];
}

/**
 * Whether a build can start here; the Continue button and the workbench readiness capsule both use it.
 * Blocked: the folder has no Git history or first commit, or no team can run at all. Partly ready: a team
 * can run, but a tool used by `team` (default: the recommended team) is not ready. Null until both the
 * folder and the tool scan are known.
 */
export function workspaceReadiness(input: SetupReadinessInput, team?: Record<string, string> | null): WorkspaceReadiness | null {
  const { workspace, scan, recommended } = input;
  if (!workspace || !scan || !recommended) return null;
  const reasons: ReadinessReason[] = [];
  const history = workspaceHistoryState(workspace);
  if (history === 'missing') reasons.push({ code: 'no_git' });
  if (history === 'no-commits') reasons.push({ code: 'no_commits' });
  if (!recommended.ready) reasons.push({ code: 'no_team' });
  if (reasons.length) return { state: 'blocked', reasons };
  const entries = Object.fromEntries(scan.drivers.map((entry) => [entry.id, entry]));
  const available = new Set(availableLineupProviders(
    recommended, input.drivers, entries, input.configuredProviders, scan.http_api_keys_present,
  ));
  const used = Object.values(team && Object.keys(team).length ? team : recommended.roles);
  const missing = [...new Set(used)].filter((provider) => !available.has(provider));
  return missing.length
    ? { state: 'partial', reasons: [{ code: 'tools_unavailable', providers: missing }] }
    : { state: 'ready', reasons: [] };
}

/** What the workbench needs to show readiness and to check it again before a launch. */
export interface SetupReadinessReport {
  input: SetupReadinessInput;
  /** Loading, scanning, or another action of this step is still running. */
  checking: boolean;
  draftAllowed?: boolean;
  workspacePending?: boolean;
  waiting?: 'settings' | 'folder' | 'tools';
  signal?: AbortSignal;
  /** Reads the folder and scans the tools again; null when that check failed (the step shows why), undefined when it was replaced. */
  recheck(mode?: 'launch'): Promise<SetupReadinessInput | null | undefined>;
}

/** Hands the lineup to the next step only when it is ready; returns whether `onReady` fired. */
export function confirmLineup(lineup: RecommendedLineup | null, onReady: (lineup: RecommendedLineup) => void): boolean {
  if (!lineup?.ready) return false;
  onReady(lineup);
  return true;
}

export interface GuidedDriverRowProps {
  locale: Locale;
  driver: CliDriver;
  entry: CliScanEntry | undefined;
  /** Retained for callers using the previous row contract; installation now uses a popover. */
  consent?: boolean;
  busy: boolean;
  activeAction?: string | null;
  feedback?: string | null;
  needsApiKey?: string | null;
  login: CliLoginResult | null;
  onConsentChange?(consent: boolean): void;
  installOpen?: boolean;
  installError?: string | null;
  highlightSignIn?: boolean;
  primary?: boolean;
  onOpenInstall?(): void;
  onCancelInstall?(): void;
  onInstall(): void;
  onLogin(): void;
  /** Download and install entries for the missing prerequisites the registry lists. */
  prereqs?: GuidedPrereqOffer[];
  /** The prerequisite whose install confirmation is open in this row. */
  prereqInstallOpen?: string | null;
  onOpenPrereqInstall?(id: string): void;
  onInstallPrereq?(id: string): void;
}

function safeHttpUrl(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? trimmed : null;
  } catch {
    return null;
  }
}

function progress(label: string) {
  return <div className="guided-setup__progress-wrap" role="status" aria-live="polite">
    <div className="guided-setup__progress" aria-hidden="true"><div className="guided-setup__progress-bar" /></div>
    <span className="guided-setup__progress-text">{label}</span>
  </div>;
}

/** One toolkit row: name, tier badge, status pill, diagnostics, and action. */
export function GuidedDriverRow({
  locale, driver, entry, busy, activeAction = null, feedback = null, needsApiKey = null, login,
  installOpen = false, installError = null, highlightSignIn = false, primary = false,
  onOpenInstall, onCancelInstall, onInstall, onLogin,
  prereqs = [], prereqInstallOpen = null, onOpenPrereqInstall, onInstallPrereq,
}: GuidedDriverRowProps) {
  const copy = MESSAGES[locale].guided.setup;
  const installCopy = MESSAGES[locale].guided.m3.installConfirm;
  // Until the first scan answers, a row is still being checked; showing it as missing would offer a needless install.
  const status = entry?.status ?? 'checking';
  const keysNeeded = status === 'ready' ? entry?.keys_needed ?? [] : [];
  const reason = entry ? driverText(driver, locale === 'zh' ? entry.reason_zh : entry.reason_en) : '';
  const summary = driverText(driver, locale === 'zh' ? driver.summary_zh : driver.summary_en);
  const tierLabel = copy.tiers[driver.tier as keyof typeof copy.tiers] ?? driver.tier;
  const pill = keysNeeded.length ? copy.keysMissing : status === 'ready' ? copy.ready : status === 'installed_unauthenticated' ? copy.needsLogin
    : status === 'checking' ? copy.checkingStatus : copy.missing;
  const loginNote = login ? driverText(driver, locale === 'zh' ? login.message_zh : login.message_en) : '';
  const officialHref = safeHttpUrl(driver.official_url);
  const isInstalling = activeAction === `install:${driver.id}`;
  const isLoggingIn = activeAction === `login:${driver.id}`;

  return (
    <li className="guided-setup__driver" data-status={status}>
      <div className="guided-setup__driver-head">
        <span className="guided-setup__driver-name">{driverDisplayName(driver)}</span>
        <span className="guided-setup__tier" data-tier={driver.tier}>{tierLabel}</span>
        <span className="guided-setup__pill" data-status={keysNeeded.length ? 'keys_missing' : status}>{pill}</span>
        {entry?.version ? <span className="guided-setup__version">{entry.version}</span> : null}
      </div>
      {keysNeeded.length ? (
        <p className="guided-setup__reason" data-keys-needed="true">{keysNeeded.join(` ${copy.keysJoiner} `)}</p>
      ) : null}
      {status === 'ready' && (entry?.binary_path || summary) ? (
        <div className="guided-setup__meta">
          {summary ? <p className="guided-setup__reason">{summary}</p> : null}
          {entry?.binary_path ? <code data-term-skip="true" className="guided-setup__binary">{entry.binary_path}</code> : null}
        </div>
      ) : null}
      {status === 'ready' && !keysNeeded.length && needsApiKey ? (
        <div className="guided-setup__api-hint" role="note">
          <span>{copy.needsApiKeyForTeam(needsApiKey)}</span>
        </div>
      ) : null}
      {status !== 'ready' && reason ? <p className="guided-setup__reason">{reason}</p> : null}
      {status === 'prereq_missing' ? prereqs.map(({ prereq, installCmd, canInstall: installable, installedNotFound }) => {
        const href = safeHttpUrl(locale === 'zh' ? prereq.url_zh : prereq.url_en);
        const open = prereqInstallOpen === prereq.id;
        return (
          <div key={prereq.id} className="guided-setup__actions" data-prereq={prereq.id}>
            {href ? <a href={href} target="_blank" rel="noreferrer">{copy.downloadPrereq(prereq.name)}</a> : null}
            {installable && installCmd ? <>
              <button type="button" className="guided-setup__button" disabled={busy} onClick={() => onOpenPrereqInstall?.(prereq.id)}>
                {activeAction === `prereq:${prereq.id}` ? copy.installing : copy.installPrereq(prereq.name)}
              </button>
              <InstallConfirmPopover title={copy.installPrereq(prereq.name)} description={copy.prereqInstallNote}
                command={installCmd} open={open} primary={primary} busy={busy} error={open ? installError : null}
                onConfirm={() => onInstallPrereq?.(prereq.id)} onCancel={() => onCancelInstall?.()} />
            </> : null}
            {installedNotFound ? <p className="guided-setup__done-note" role="status">{copy.prereqRestartNeeded}</p> : null}
          </div>
        );
      }) : null}
      {status === 'missing' ? (
        <div className="guided-setup__actions">
          <button type="button" className="guided-setup__button" data-primary={primary && !installOpen ? 'true' : undefined}
            disabled={busy || !entry} onClick={onOpenInstall}>
            {isInstalling ? copy.installing : copy.install}
          </button>
          <InstallConfirmPopover title={installCopy.title} description={installCopy.description} command={driver.install_cmd}
            open={installOpen} primary={primary} busy={busy} error={installError}
            onConfirm={onInstall} onCancel={() => onCancelInstall?.()} />
        </div>
      ) : null}
      {status === 'installed_unauthenticated' ? (
        <div className="guided-setup__actions">
          <button type="button" className={`guided-setup__button${highlightSignIn ? ' guided-setup__button--sign-in' : ''}`}
            data-primary={primary ? 'true' : undefined} disabled={busy} onClick={onLogin}>
            {isLoggingIn ? copy.openingLogin : copy.login}
          </button>
        </div>
      ) : null}
      {(isInstalling || isLoggingIn) && progress(isInstalling ? copy.installing : copy.openingLogin)}
      {feedback ? <p className="guided-setup__done-note" role="status">{feedback}</p> : null}
      {login ? (
        <p className="guided-setup__login-note">
          {loginNote}{' '}
          {officialHref ? (
            <a href={officialHref} target="_blank" rel="noreferrer">{driver.official_url}</a>
          ) : driver.official_url ? (
            <span>{driver.official_url}</span>
          ) : null}
        </p>
      ) : null}
    </li>
  );
}

type SetupSession = Pick<GuidedSessionState, 'workspace' | 'save' | 'flush' | 'error'> & {
  session: Pick<NonNullable<GuidedSessionState['session']>, 'workspace_path'> | null;
};

export interface GuidedSetupStepProps {
  blueprintCustomized?: boolean;
  firstUse?: import('./GuidedWorkbench').FirstUseState;
  onFirstUseRead?(state: 'first' | 'configured' | 'failed'): void;
  /** Resolve after last_used is saved and accepted. Reject to keep the card open. */
  onAcceptRecommendation?(lineup: RecommendedLineup): Promise<void>;
  /** Continue without saving and request the lineup editor. */
  onConfigureManually?(lineup: RecommendedLineup): void;
  locale: Locale;
  onReady(lineup: RecommendedLineup): void;
  /** Resolved client mode (`null` waits until `client.init()` completes before scanning). */
  apiMode?: ApiMode | null;
  /** Let an address finish opening before starting the automatic CLI scan. */
  deferInitialScan?: boolean;
  /** Optional saved role->provider choices preserved when returning from Step 2. */
  initialRoles?: Record<string, string> | null;
  /** Optional saved role->`provider:model@effort` choices preserved when returning from Step 2. */
  initialModelOverrides?: Record<string, string> | null;
  /** Defaults to a `BatonApiClient`; tests pass a fake. */
  api?: GuidedSetupApi;
  /** Share the parent session owner so every queued write is flushed before a workspace switch. */
  guidedSession?: GuidedSessionState | SetupSession;
  recentPaths?: readonly string[];
  handoffPaused?(): boolean;
  /** Reports the active workspace and any failure to save the selected path. */
  onWorkspaceChanged?(workspace: WorkspaceInfo, saveError?: string): void;
  /** The host remounts by path and generation, and the remounted session saves the path it was opened for. */
  workspaceHandoff?: boolean;
  /** Receives what readiness is computed from whenever it changes. */
  onReadiness?(report: SetupReadinessReport): void;
  retryCheck?: SetupReadinessReport['recheck'];
  /** Continue by itself once the workspace is ready, exactly as the Continue button would. */
  autoContinue?: boolean;
  /** Replaces "Continue to Blueprint" on the button when the wizard is opened over a stage. */
  continueLabel?: string;
  activePrimary?: boolean;
  providersOnly?: boolean;
  /** Settings only, handed to the provider cards. */
  openCode?: ReactNode;
  custom?: { ready: boolean; card: ReactNode };
  onCatalogSynced?: () => void;
  /** Increment when another settings control updates the remote model catalog so providersOnly cards reload it. */
  catalogVersion?: number;
  /** Lets the key list edit the keys Studio keeps; without it the list stays read-only. */
  onToast?: (message: string, kind?: 'ok' | 'err') => void;
}

type CredentialApi = GuidedSetupApi & Required<Pick<GuidedSetupApi, 'listCredentials' | 'saveCredentials'>>;
function hasCredentialApi(api: GuidedSetupApi): api is CredentialApi {
  return typeof api.listCredentials === 'function' && typeof api.saveCredentials === 'function';
}

function hasSessionApi(api: GuidedSetupApi): api is GuidedSetupApi & GuidedSessionApi {
  return typeof api.getGuidedSession === 'function' && typeof api.saveGuidedSession === 'function'
    && typeof api.resetGuidedSession === 'function';
}

/** Guided step 1: choose a workspace, prepare Git and inspect the available coding tools. */
export const GuidedSetupStep = memo(function GuidedSetupStep(props: GuidedSetupStepProps) {
  const api = props.api ?? (defaultApi ??= new BatonApiClient());
  if (!props.providersOnly && !props.guidedSession && props.apiMode !== null && hasSessionApi(api)) {
    return <GuidedSetupWithSession {...props} api={api} />;
  }
  return <GuidedSetupBody {...props} api={api} guidedSession={props.providersOnly ? null : props.guidedSession ?? null} />;
});

function GuidedSetupWithSession(props: GuidedSetupStepProps & { api: GuidedSetupApi & GuidedSessionApi }) {
  const guidedSession = useGuidedSession(props.api);
  return <GuidedSetupBody {...props} guidedSession={guidedSession} />;
}

const matchesFolder = (owner: Pick<WorkspaceInfo, 'path' | 'generation'>, info: WorkspaceInfo | null) =>
  info?.path === owner.path && (info.generation === undefined || owner.generation === undefined || info.generation === owner.generation);

function GuidedSetupBody({
  locale, onReady, apiMode, deferInitialScan = false, initialRoles = null, initialModelOverrides = null,
  api, guidedSession, recentPaths, handoffPaused, onWorkspaceChanged, workspaceHandoff = false,
  onReadiness, retryCheck, autoContinue = false, continueLabel, activePrimary = true, providersOnly = false, onCatalogSynced, catalogVersion, onToast, openCode, custom,
  blueprintCustomized, firstUse, onFirstUseRead, onAcceptRecommendation, onConfigureManually,
}: Omit<GuidedSetupStepProps, 'api' | 'guidedSession'> & { api: GuidedSetupApi; guidedSession: SetupSession | null }) {
  const copy = MESSAGES[locale].guided.setup;
  const lineupCopy = MESSAGES[locale].guided.m3.lineup;
  const [workspace, displayWorkspace] = useState<WorkspaceInfo | null>(null);
  // Keep the last confirmed identity for comparisons only. Legacy replies remain unversioned for display and writes.
  const workspaceEpoch = useRef<{ folder: WorkspaceInfo | null }>({ folder: null });
  const setWorkspace = useCallback((info: WorkspaceInfo, replace = false) => {
    if (replace || info.generation !== undefined || workspaceEpoch.current.folder?.path !== info.path) workspaceEpoch.current.folder = info;
    displayWorkspace(info);
  }, []);
  const sameFolder = (a: WorkspaceInfo | null, b: WorkspaceInfo) => a?.path === b.path && a.generation === b.generation;
  const gitRead = useRef<{ info?: WorkspaceInfo }>({});
  const refreshGit = useCallback(async (epoch = workspaceEpoch.current) => {
    const read = { info: gitRead.current.info };
    if (epoch === workspaceEpoch.current) gitRead.current = read;
    const info = await api.getWorkspaceInfo();
    if (read === gitRead.current && epoch === workspaceEpoch.current && mounted.current) {
      read.info = info;
      displayWorkspace(current => sameFolder(current, info) ? info : current);
    }
    return info;
  }, [api]);
  useEffect(() => subscribeWorkspaceReadinessChanged(() => void refreshGit().catch(() => {})), [refreshGit]);
  const [pathInput, setPathInput] = useState('');
  const [prefilled, setPrefilled] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const alert = useRef<HTMLParagraphElement>(null);
  const [drivers, setDrivers] = useState<CliDriver[]>([]);
  const [lineup, setLineup] = useState<RecommendedLineup | null>(null);
  const [configuredProviders, setConfiguredProviders] = useState<string[] | undefined>(undefined);
  const [modelCatalog, setModelCatalog] = useState(BUILTIN_MODEL_CATALOG);
  const catalogRead = useRef(0);
  const catalogSync = useRef(0);
  const catalogRequests = useRef(new Set<AbortController>());
  const appliedCatalog = useRef(0);
  const cancelCatalogRefetch = useRef<(() => void) | null>(null);
  const [customRoles, setCustomRoles] = useState<Record<string, string> | null>(() => initialRoles);
  const [customModelOverrides, setCustomModelOverrides] = useState<Record<string, string> | null>(() => initialModelOverrides);
  // Saved settings the server just corrected (shown once; the server already saved the fix).
  const [profiles, setProfiles] = useState<Awaited<ReturnType<BatonApiClient['getLineupProfiles']>>>();
  const savedCorrections = profiles?.corrections ?? [];
  const [driverFilter, setDriverFilter] = useState<DriverFilter>('all');
  const [scanResult, setScanResult] = useState<CliScanResult | null>(null);
  const entries = useMemo(() => Object.fromEntries((scanResult?.drivers ?? []).map(entry => [entry.id, entry])), [scanResult]);
  const httpApiKeysPresent = scanResult?.http_api_keys_present;
  const [deferredScan, setDeferredScan] = useState<{ info: WorkspaceInfo; signal?: AbortSignal } | null>(null);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [installOpen, setInstallOpen] = useState<string | null>(null);
  const [prereqOpen, setPrereqOpen] = useState<{ driverId: string; prereqId: string } | null>(null);
  const [registryPrereqs, setRegistryPrereqs] = useState<CliPrereq[]>([]);
  const [scanPrereqs, setScanPrereqs] = useState<CliPrereqStatus[]>([]);
  const [installedPrereqs, setInstalledPrereqs] = useState<string[]>([]);
  const [installError, setInstallError] = useState<string | null>(null);
  const [highlightSignIn, setHighlightSignIn] = useState<Record<string, boolean>>({});
  const [workspaceSaved, setWorkspaceSaved] = useState(true);
  const scanInFlight = useRef<{
    info: WorkspaceInfo; generation: number; force: boolean; promise: Promise<CliRegistryScanResponse | undefined>;
  } | null>(null);
  const scanGeneration = useRef(0);
  const toolVersion = useRef(0);
  const mounted = useRef(true);
  // An external switch can win before React unmounts the old workbench.
  const checkRead = useRef<AbortController | null>(null);
  // The initial read can finish well before the rest of setup. Compare successful reads by start order.
  const retireStaleCatalog = useCallback((replacement?: ModelCatalogResponse, read = ++catalogRead.current) => {
    if (read < appliedCatalog.current) return false;
    appliedCatalog.current = read;
    cancelCatalogRefetch.current?.();
    cancelCatalogRefetch.current = null;
    if (replacement) setModelCatalog(replacement);
    return true;
  }, []);
  const stopReads = useCallback(() => {
    scanGeneration.current += 1;
    catalogSync.current += 1;
    checkRead.current?.abort();
    for (const request of catalogRequests.current) request.abort();
    retireStaleCatalog();
  }, [retireStaleCatalog]);
  useEffect(() => subscribeWorkspaceChanged(() => {
    workspaceEpoch.current = { folder: null };
    stopReads();
  }), [stopReads]);
  // The folder and the tool list were both read; until then an explicit retry repeats the whole first load.
  const loaded = useRef(false);
  const signInRefresh = useRef<{ driverId: string; state: 'starting' | 'waiting' | 'requested' } | null>(null);
  const writeInFlight = useRef<{ key: string; probing: boolean } | null>(null);
  const [logins, setLogins] = useState<Record<string, CliLoginResult>>({});
  const [workspaceFeedback, setWorkspaceFeedback] = useState<string | null>(null);
  const [pathError, setPathError] = useState<string | null>(null);
  useEffect(() => {
    if (pathError) alert.current?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [pathError]);
  const pathEdit = useRef(0);
  const editPath = (value: string, source: 'input' | 'recent' | 'workspace' = 'input') => {
    if (source !== 'workspace') {
      pathEdit.current++;
      setPathError(null);
    }
    setPrefilled(source === 'recent');
    setPathInput(value);
    if (source === 'recent') field.current?.focus();
  };
  if (prefilled && !recentPaths) editPath(workspace?.path ?? '', 'workspace');
  const [presetRound, setPresetRound] = useState(0);
  const presetTarget = providersOnly || apiMode === null || !workspaceSaved ? null : workspace;
  const { data: worktreePresets, save: savePresets } = useWorktreePresets(api, presetTarget, presetRound);
  const [modelsFeedback, setModelsFeedback] = useState<string | null>(null);
  const [busy, setActivity] = useState<string | null>('load');  // The first load is due from the start.
  const [pendingWrite, setPendingWrite] = useState<string | null>(null);
  const [handoff, setHandoff] = useState<{ team: RecommendedLineup; action: string; workspace: WorkspaceInfo | null; current(): boolean }>();
  const [signal, setSignal] = useState<AbortSignal>();
  const activeRun = useRef<{ key: string; probing: boolean; refresh?: () => void; sourceChanged?: boolean } | null>(null);
  const lastAction: typeof activeRun = useRef(null);
  const [error, setError] = useState<string | null>(null);
  const [recommendationError, setRecommendationError] = useState<string | null>(null);
  const autoContinued = useRef(false);
  const lastBlock = useRef(0);

  const loadProps = {
    locale, deferInitialScan, onFirstUseRead, retryCheck, owner: guidedSession?.workspace, hasTeam: initialRoles !== null || initialModelOverrides !== null,
  };
  const latest = useRef(loadProps);
  latest.current = loadProps;

  // A newer scan can retire an install's follow-up probe, never the install itself.
  const replaceScan = useCallback((scanning: boolean) => {
    if (writeInFlight.current?.probing) {
      writeInFlight.current = null;
      setPendingWrite(null);
    }
    scanInFlight.current = null;
    setScanning(scanning);
    return ++scanGeneration.current;
  }, []);

  const checkingWorkspace = () => activeRun.current?.key === 'check' || activeRun.current?.key === 'launch';
  const clearOnConflict = (failure: unknown) => {
    if (!(failure instanceof ApiError && failure.code === 'WORKSPACE_CHANGED')) return;
    scanGeneration.current += 1;
    if (activeRun.current) activeRun.current.sourceChanged = true;
    signInRefresh.current = null;
    setScanResult(null);
  };
  const run = useCallback(async <T,>(key: string, task: (current: () => boolean, signal?: AbortSignal) => Promise<T>, install = false) => {
    // Refreshes can replace other checks, but not a confirmed install or an entry write.
    const writing = install || key === 'accept' || key === 'manual' || key === 'continue' || key === 'auto';
    if (writing && writeInFlight.current) return;
    const read = key === 'load' || key === 'check' ? new AbortController() : null;
    if (read || key === 'launch') {
      checkRead.current?.abort();
      checkRead.current = read;
      replaceScan(false);
      setDeferredScan(null);
    }
    const slot = writing ? writeInFlight : activeRun;
    const operation: NonNullable<typeof activeRun.current> = { key, probing: false };
    if (!writing && !['load', 'scan', 'check', 'launch'].includes(key)) lastAction.current = operation;
    slot.current = operation;
    if (install) setInstallError(null);
    const setBusy = writing ? setPendingWrite : setActivity;
    const epoch = workspaceEpoch.current;
    const sameVisit = () => mounted.current && epoch === workspaceEpoch.current;
    const current = () => sameVisit() && !read?.signal.aborted && ((writing && !install) || slot.current === operation);
    const edit = pathEdit.current;
    const folderAction = ['workspace', 'browse', 'create'].includes(key);
    const showError = install ? setInstallError : folderAction ? setPathError : setError;
    setSignal(checkRead.current?.signal);
    setBusy(key);
    setError(null);
    if (folderAction) setPathError(null);
    try {
      const result = await task(current, read?.signal);
      return current() ? result : undefined;
    } catch (failure) {
      if (!current() && !(sameVisit() && lastAction.current === operation)) return;
      if (folderAction && edit !== pathEdit.current) return;
      if (key === 'check' && writeInFlight.current?.probing) replaceScan(false);
      if (key.startsWith('login:') && signInRefresh.current?.state !== 'waiting') signInRefresh.current = null;
      if (current()) clearOnConflict(failure);
      if (key === 'accept') setRecommendationError(MESSAGES[latest.current.locale].guided.m3.lineup.firstUse.failed);
      else showError(localizeGuidedError(failure, latest.current.locale));
      return null;
    } finally {
      if (current()) {
        setBusy(null);
        if (slot.current === operation) slot.current = null;
        if (!operation.sourceChanged) operation.refresh?.();
      }
    }
  }, [replaceScan]);

  const rereadCatalog = useCallback(() => {
    const read = ++catalogRead.current;
    if (!api.getModelCatalog) return;
    const request = new AbortController();
    catalogRequests.current.add(request);
    void api.getModelCatalog(request.signal).then(catalog => {
      if (catalog && !request.signal.aborted) retireStaleCatalog(catalog, read);
    }).catch(() => {}).finally(() => catalogRequests.current.delete(request));
    return () => request.abort();
  }, [api, retireStaleCatalog]);

  /** Shows a scan's tools, prerequisites and lineup; `refreshCatalog` also re-reads the model catalog. */
  const applyScan = useCallback((result: CliRegistryScanResponse, refreshCatalog: boolean) => {
    if (signInRefresh.current && result.scan.drivers.some((entry) =>
      entry.id === signInRefresh.current?.driverId && entry.status === 'ready')) signInRefresh.current = null;
    setScanResult(result.scan);
    setInstallOpen((current) => current && result.scan.drivers.some((entry) => entry.id === current && entry.status === 'missing') ? current : null);
    setPrereqOpen((current) => current && result.scan.drivers.some((entry) =>
      entry.id === current.driverId && entry.prereq_missing.includes(current.prereqId)) ? current : null);
    setScanPrereqs(result.prereqs ?? []);
    setLineup(result.lineup);
    if (refreshCatalog) {
      invalidateProjectModelCatalog(api);
      rereadCatalog();
    }
  }, [api, rereadCatalog]);

  /** Only equivalent scans share a request. Installs skip the catalog refresh. Superseded scans resolve undefined. */
  const scanRegistry = useCallback((info: WorkspaceInfo, { force = false, refreshCatalog = force, signal, destination }: {
    force?: boolean; refreshCatalog?: boolean; signal?: AbortSignal; destination?: typeof activeRun.current;
  } = {}): Promise<CliRegistryScanResponse | undefined> => {
    const inFlight = scanInFlight.current;
    if (inFlight && sameFolder(inFlight.info, info) && inFlight.generation === scanGeneration.current
      && (inFlight.force || !force)) return inFlight.promise;
    const generation = replaceScan(true);
    const current = () => !signal?.aborted && mounted.current && generation === scanGeneration.current;
    const probe = async (): Promise<CliRegistryScanResponse | undefined> => {
      // A focus scan can still be checking the source. Only the selected folder consumes a pending key refresh.
      const refresh = Boolean(destination?.refresh);
      const version = toolVersion.current;
      const request = requestScan(api, info, force || refresh, signal);
      if (refresh && destination) destination.refresh = undefined;
      const result = await request;
      if (!current()) return;
      // Changes made during the POST require a newer snapshot, shared by all callers of this check.
      if (destination?.refresh || version !== toolVersion.current) return probe();
      applyScan(result, refreshCatalog || refresh);
      return result;
    };
    const promise = probe().catch(failure => {
      if (current()) throw failure;
      return undefined;
    }).finally(() => {
      if (scanInFlight.current?.promise === promise) {
        scanInFlight.current = null;
        if (mounted.current) setScanning(false);
      }
    });
    scanInFlight.current = { info, generation, force, promise };
    return promise;
  }, [api, applyScan, replaceScan]);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; scanGeneration.current += 1; signInRefresh.current = null; };
  }, []);

  /** One fresh scan; a failure shows as the step's error. */
  const rescanOrShowError = useCallback((refreshCatalog: boolean) => (
    scanRegistry(readinessInputRef.current.workspace!, { force: true, refreshCatalog }).catch((failure: unknown) => {
      clearOnConflict(failure);
      if (mounted.current) setError(localizeGuidedError(failure, latest.current.locale));
      return undefined;
    })
  ), [scanRegistry]);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onFocus = () => {
      const pending = signInRefresh.current;
      if (pending?.state === 'starting') pending.state = 'requested';
      else if (pending?.state === 'waiting' && !checkingWorkspace()) void rescanOrShowError(true);
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [rescanOrShowError]);

  const syncCatalog = api.syncModelCatalog;
  const syncModels = syncCatalog && (() => run('syncModels', async () => {
    setModelsFeedback(null);
    const sync = ++catalogSync.current;
    const read = catalogRead.current;
    try {
      const res = await syncCatalog.call(api, true);
      if (!mounted.current || sync !== catalogSync.current) return;
      // Credential scans and version changes can read the old cache before sync finishes.
      const overlap = read !== catalogRead.current;
      if (res.catalog) retireStaleCatalog(read < appliedCatalog.current ? undefined : res.catalog);
      if (overlap) rereadCatalog();
      invalidateProjectModelCatalog(api);
      onCatalogSynced?.();
      setModelsFeedback(res.ok ? copy.modelsSyncedDone(res.added_count) : copy.modelsSyncFailed);
    } catch {
      if (mounted.current && sync === catalogSync.current) setModelsFeedback(copy.modelsSyncFailed);
    }
  }));

  useEffect(() => {
    if (deferInitialScan || !deferredScan) return;
    setDeferredScan(null);
    const { info, signal } = deferredScan;
    if (signal?.aborted || !sameFolder(workspace, info)) return;
    void run('deferred', () => scanRegistry(info, { signal }));
  }, [deferInitialScan, deferredScan, run, scanRegistry, workspace]);

  /** The wizard only needs names; settings and older clients read the full roles config. */
  const readConfiguredProviders = useCallback(async (signal?: AbortSignal) => {
    const config = await (!providersOnly && api.getConfiguredProviders
      ? api.getConfiguredProviders(signal) : api.getRoles?.(signal))?.catch(() => null);
    return config ? Object.keys(config.providers) : undefined;
  }, [api, providersOnly]);

  // Another window can switch projects before this one receives the event.
  const readWorkspace = useCallback(async (signal?: AbortSignal, shown?: WorkspaceInfo | null) => {
    const info = await (signal ? api.getWorkspaceInfo(signal) : api.getWorkspaceInfo());
    // Legacy hosts without a session identity or a generation report the active path through GET.
    const owner = latest.current.owner ?? (shown?.generation !== undefined || info.generation !== undefined ? shown : null);
    if (owner && !matchesFolder(owner, info)) throw new ApiError(409, 'Workspace changed', { code: 'WORKSPACE_CHANGED' });
    return info;
  }, [api]);

  const showWorkspace = useCallback((info: WorkspaceInfo, replace = false) => {
    const previous = workspaceEpoch.current.folder?.path;
    setWorkspace(info, replace);
    // Do not overwrite a path typed during a slow check.
    setPathInput(typed => !typed.trim() || typed === previous ? info.path : typed);
  }, [setWorkspace]);

  /** Reads the required setup data; null when a newer load, a workspace switch or an unmount replaced it. */
  const loadSetup = useCallback(async (current: () => boolean, signal?: AbortSignal) => {
    const profiles = providersOnly || !api.getLineupProfiles ? Promise.resolve(null) : api.getLineupProfiles(signal).catch(() => null);
    void profiles.then(store => {
      if (signal ? !signal.aborted : current()) latest.current.onFirstUseRead?.(!store ? 'failed' : store.last_used === null ? 'first' : 'configured');
    });
    const read = ++catalogRead.current;
    const [info, registry, providers, remoteCatalog, lineupStore] = await Promise.all([
      readWorkspace(signal),
      api.getCliRegistry(signal),
      readConfiguredProviders(signal),
      api.getModelCatalog?.(signal).catch(() => null),
      profiles,
    ]);
    if (!current()) return null;
    loaded.current = true;
    showWorkspace(info, true);
    setDrivers(registry.drivers);
    setRegistryPrereqs(registry.prereqs ?? []);
    setConfiguredProviders(providers);
    if (lineupStore) {
      setProfiles(lineupStore);
      if (!latest.current.hasTeam && lineupStore.last_used && Object.keys(lineupStore.last_used.roles).length) {
        setCustomRoles(lineupStore.last_used.roles);
        setCustomModelOverrides(lineupStore.last_used.model_overrides);
      }
    }
    if (remoteCatalog && retireStaleCatalog(remoteCatalog, read)) {
      cancelCatalogRefetch.current = scheduleStaleCatalogRefetch(remoteCatalog, rereadCatalog);
    }
    return { workspace: info, drivers: registry.drivers, configuredProviders: providers };
  }, [api, providersOnly, readConfiguredProviders, readWorkspace, rereadCatalog, retireStaleCatalog, showWorkspace]);

  useEffect(() => {
    if (apiMode === null) return;
    loaded.current = false;
    void run('load', async (current, signal) => {
      const first = await loadSetup(current, signal);
      if (!first || !current()) return;
      if (latest.current.deferInitialScan) setDeferredScan({ signal, info: first.workspace });
      else await scanRegistry(first.workspace, { signal });
    });
    return stopReads;
  }, [apiMode, loadSetup, run, scanRegistry, stopReads]);

  const initialCatalogVersion = useRef(catalogVersion);
  useEffect(() => {
    if (catalogVersion === undefined || catalogVersion === initialCatalogVersion.current) return;
    initialCatalogVersion.current = catalogVersion;
    return rereadCatalog();
  }, [catalogVersion, rereadCatalog]);

  /** Resolves false once a keyed host has taken the target over: this form must not save or continue for it. */
  const rememberWorkspace = async (target: WorkspaceInfo | null): Promise<boolean> => {
    if (!guidedSession || !target?.path) return true;
    const { path, generation } = target;
    const patch = { workspace_path: path };
    const owned = guidedSession.workspace && matchesFolder(guidedSession.workspace, target);
    if (workspaceHandoff && !owned && guidedSession.workspace && isWorkspaceIdentity(target)) {
      onWorkspaceChanged?.(target);
      return false;
    }
    // A separate write to the session's own folder would leave its revision behind.
    if (!owned && generation !== undefined && api.saveGuidedSession) await api.saveGuidedSession(patch, { path, generation });
    else {
      const identityGap = !owned && isWorkspaceIdentity(workspaceEpoch.current.folder);
      if (identityGap || guidedSession.session?.workspace_path !== path) guidedSession.save(patch);
      await guidedSession.flush();
    }
    return true;
  };

  const applyWorkspace = async (info: WorkspaceInfo, epoch: typeof workspaceEpoch.current) => {
    const currentSwitch = () => mounted.current && epoch === workspaceEpoch.current;
    if (!currentSwitch()) return;
    if (epoch.folder?.path !== info.path || workspace?.generation !== info.generation) clearProjectCache(api);
    setWorkspaceSaved(false);
    stopReads();
    replaceScan(false);
    setError(null);
    setWorkspace(info);
    editPath(info.path, 'workspace');
    setCustomRoles(null);
    setCustomModelOverrides(null);
    setConfiguredProviders(undefined);
    setLineup(null);
    setRecommendationError(null);
    setScanResult(null);
    setDetailsOpen(false);
    signInRefresh.current = null;
    try {
      if (!await rememberWorkspace(info)) return;
    } catch (failure) {
      if (!currentSwitch()) return;
      const current = await api.getWorkspaceInfo().catch(() => info);
      if (!currentSwitch()) return;
      setWorkspace(current);
      editPath(current.path, 'workspace');
      onWorkspaceChanged?.(current, localizeGuidedError(failure, locale));
      throw failure;
    }
    if (!currentSwitch()) return;
    setWorkspaceSaved(true);
    onWorkspaceChanged?.(info);
    // The legacy workbench reloads its session locally, without dispatching workspaceChanged.
    if (!currentSwitch() || (workspaceHandoff && info.generation === undefined)) return;
    setPresetRound(previous => previous + 1);
    await Promise.all([
      scanRegistry(info, { destination: activeRun.current }),
      readConfiguredProviders().then((ids) => { if (currentSwitch()) setConfiguredProviders(ids); }),
    ]);
    if (currentSwitch()) setWorkspaceFeedback(copy.folderSelected);
  };

  const createSource = apiMode !== null && apiMode !== 'demo' && typeof api.createWorkspace === 'function'
    && isWorkspaceIdentity(workspace) && (!guidedSession?.workspace || sameWorkspace(workspace, guidedSession.workspace))
    ? { path: workspace.path, generation: workspace.generation } : null;
  const path = pathInput.trim();
  // A typed path changes nothing until it is opened, so nothing may act on the current project meanwhile.
  const pathPending = !providersOnly && workspace !== null && path !== workspace.path;
  const workspaceSettled = workspaceSaved && !pathPending;
  // Returning from Settings can start a check while the selected team is still being saved.
  const draftAllowed = workspaceSettled && (!pendingWrite || pendingWrite === 'auto') && !handoff && (workspace !== null || !path);
  const pathNote = pathPending ? copy.pathPending.replace('{path}', workspace.path) : null;
  const continueNote = pathNote ?? (historyAllowsBuild(workspace) ? null : copy.continueNeedsHistory);
  const canCreate = !prefilled && createSource && path !== createSource.path && /^(?:\/|[a-z]:[\\/]|\\\\)/i.test(path);
  const selectFolder = (action: 'workspace' | 'browse' | 'create' = 'workspace') => run(action, async current => {
    const epoch = workspaceEpoch.current;
    setWorkspaceFeedback(null);
    if (guidedSession) await guidedSession.flush();
    if (!mounted.current || epoch !== workspaceEpoch.current) return;
    let info: WorkspaceInfo;
    if (action === 'create') {
      if (!createSource || !canCreate || !api.createWorkspace) return;
      info = await api.createWorkspace(path, createSource);
    } else if (action === 'browse' && api.browseWorkspace) {
      const picked = await api.browseWorkspace();
      if (picked.cancelled) return;
      info = picked.workspace;
    } else info = await api.selectWorkspace(path);
    // A completed selection takes ownership back from checks started while the picker was open.
    if (current()) await applyWorkspace(info, epoch);
    else if (mounted.current && epoch === workspaceEpoch.current) await run(action, () => applyWorkspace(info, epoch));
  });

  const initGit = () => run('git', async () => {
    const repairing = workspaceHistoryState(workspace) === 'no-commits';
    setWorkspaceFeedback(null);
    const epoch = workspaceEpoch.current;
    const next = await initGitAndRefresh(api, workspace, () => refreshGit(epoch));
    if (!mounted.current || epoch !== workspaceEpoch.current || gitRead.current.info !== next) return;
    setWorkspaceFeedback(repairing ? copy.firstCommitDone : copy.gitEnabledDone);
  });

  const applyRecommendedWorktreePresets = () => run('worktreePresets', async () => {
    if (await savePresets(true)) setWorkspaceFeedback(MESSAGES[locale].projectDefaults.worktreePresets.applySuccess);
  });

  const install = (driver: CliDriver, prereq?: string) => {
    const currentEntry = entries[driver.id];
    const confirmed = prereq ? prereqOpen?.driverId === driver.id && prereqOpen.prereqId === prereq
      : installOpen === driver.id && canInstall(currentEntry, true);
    if (!workspace || isBusy || !confirmed) return;
    void run(prereq ? `prereq:${prereq}` : `install:${driver.id}`, async current => {
      if (prereq) await runInstall(api, { prereq, confirmed: true });
      else await installWithConsent(api, currentEntry, true);
      if (!current()) return;
      toolVersion.current += 1;
      if (prereq) setPrereqOpen(null);
      else setInstallOpen(null);
      // A full check owns the folder identity. A focus scan started before installation cannot verify it.
      const checking = checkingWorkspace();
      if (!checking && scanInFlight.current) replaceScan(false);
      const probe = checking ? scanInFlight.current?.promise.catch(() => undefined)
        : prereq ? rescanOrShowError(false) : undefined;
      writeInFlight.current!.probing = true;
      const generation = scanGeneration.current;
      const applicable = () => current() && generation === scanGeneration.current;
      const shared = await probe;
      if (!applicable() || (probe && !shared)) return;
      if (prereq) {
        if (shared?.scan.drivers.some(entry => entry.prereq_missing.includes(prereq))) {
          setInstalledPrereqs(ids => ids.includes(prereq) ? ids : [...ids, prereq]);
        }
        return;
      }
      // A concurrent check repeats its probe after the install. A standalone probe only detects missing keys.
      if (shared?.scan.drivers.some(item => item.id === driver.id && item.status === 'ready')) return;
      const fresh = shared ?? await requestScan(api, workspace, true).catch(failure => {
        if (failure instanceof ApiError && failure.code === 'WORKSPACE_CHANGED') throw failure;
        return undefined;
      });
      if (!applicable()) return;
      if (fresh?.scan.drivers.find(item => item.id === driver.id)?.keys_needed?.length) return applyScan(fresh, false);
      const installed = { ...currentEntry!, status: 'installed_unauthenticated' as const, reason_en: '', reason_zh: '' };
      setScanResult((current) => current ? {
        ...current, drivers: current.drivers.map((item) => item.id === driver.id ? installed : item),
      } : current);
      setHighlightSignIn((current) => ({ ...current, [driver.id]: true }));
    }, true);
  };

  const login = (driver: CliDriver) => run(`login:${driver.id}`, async () => {
    signInRefresh.current = { driverId: driver.id, state: 'starting' };
    const result = await api.loginCli(driver.id);
    if (!mounted.current) return;
    setLogins((current) => ({ ...current, [driver.id]: result }));
    if (!result.launched) signInRefresh.current = null;
    if (!signInRefresh.current) return;
    setHighlightSignIn(current => ({ ...current, [driver.id]: false }));
    const requested = signInRefresh.current?.state === 'requested';
    signInRefresh.current.state = 'waiting';
    if (requested && !checkingWorkspace()) await rescanOrShowError(true);
  });

  const selectableProviders = useMemo(
    () => availableLineupProviders(lineup, drivers, entries, configuredProviders, httpApiKeysPresent),
    [configuredProviders, drivers, entries, httpApiKeysPresent, lineup],
  );

  const { pendingApiDrivers, pendingApiKeyByDriver } = useMemo(() => {
    const pendingApiDrivers = driversNeedingApiKey(drivers, entries, httpApiKeysPresent ?? []);
    const pendingApiKeyByDriver = Object.fromEntries(pendingApiDrivers.map(({ driver, envKey }) => [driver.id, envKey]));
    return { pendingApiDrivers, pendingApiKeyByDriver };
  }, [drivers, entries, httpApiKeysPresent]);
  const baselineLineup = useMemo<RecommendedLineup | null>(
    () => (lineup && lineup.ready ? buildTieredLineup(lineup, selectableProviders, modelCatalog) : lineup),
    [lineup, modelCatalog, selectableProviders],
  );

  const effectiveLineup = useMemo<RecommendedLineup | null>(() => {
    if (!baselineLineup || !baselineLineup.ready) return baselineLineup;
    if (!customRoles && !customModelOverrides) return baselineLineup;
    const allowed = new Set(selectableProviders);
    const nextRoles: Record<string, string> = {};
    const nextOverrides: Record<string, string> = {};
    for (const [role, defaultProvider] of Object.entries(baselineLineup.roles)) {
      const overrideProvider = customRoles?.[role];
      const chosenProvider = overrideProvider && allowed.has(overrideProvider) ? overrideProvider : defaultProvider;
      nextRoles[role] = chosenProvider;
      const spec = customModelOverrides?.[role];
      const baseSpec = baselineLineup.model_overrides?.[role];
      const parsed = spec ? parseRoleSpec(spec, chosenProvider) : null;
      if (parsed?.provider === chosenProvider) {
        const effort = normalizeRoleEffort(chosenProvider, parsed.model, parsed.effort, modelCatalog.models);
        nextOverrides[role] = formatRoleSpec(chosenProvider, parsed.model, effort, parsed.speed);
      } else if (parsed || chosenProvider !== defaultProvider) {
        const rec = recommendRoleSpec(role, selectableProviders, modelCatalog, chosenProvider);
        if (rec.model) nextOverrides[role] = formatRoleSpec(chosenProvider, rec.model, rec.effort);
      } else if (baseSpec) {
        nextOverrides[role] = baseSpec;
      }
    }
    return { ...baselineLineup, roles: nextRoles, model_overrides: nextOverrides };
  }, [baselineLineup, customModelOverrides, customRoles, modelCatalog, selectableProviders]);

  const lineupCustomized = Boolean(effectiveLineup?.customized) || isLineupCustomized(baselineLineup, effectiveLineup);
  const firstUseActive = firstUse === 'first' && !blueprintCustomized && !lineupCustomized;
  const lineupWithStatus = effectiveLineup ? { ...effectiveLineup, customized: lineupCustomized } : null;
  const isBusy = pendingWrite !== null || busy !== null || scanning;
  const sessionUnavailable = Boolean(guidedSession && !guidedSession.session);

  const matchedProfile = useMemo(() => matchSavedProfile(profiles?.profiles ?? [], effectiveLineup), [effectiveLineup, profiles]);

  const readinessInput = useMemo<SetupReadinessInput>(
    () => ({ workspace, drivers, scan: scanResult, recommended: lineup, configuredProviders }),
    [configuredProviders, drivers, lineup, scanResult, workspace],
  );
  const readiness = workspaceReadiness(readinessInput, effectiveLineup?.roles);
  const canContinue = !retryCheck && readiness !== null && readiness.state !== 'blocked';
  const cannotContinue = isBusy || sessionUnavailable || !workspaceSettled || !canContinue;

  const readinessInputRef = useRef<SetupReadinessInput>(readinessInput);
  readinessInputRef.current = readinessInput;

  const recheck = useCallback((mode?: 'launch') => run(mode ?? 'check', async (current, signal) => {
    gitRead.current = {};
    const data = loaded.current
      ? { ...readinessInputRef.current, workspace: await readWorkspace(signal, workspaceEpoch.current.folder) }
      : await loadSetup(current, signal);
    if (!data?.workspace || !current()) return;
    const scanned = await scanRegistry(data.workspace, { force: true, signal });
    if (!scanned || !current()) return;
    const newer = gitRead.current.info;
    const info = newer && sameFolder(data.workspace, newer) ? newer : data.workspace;
    showWorkspace(info);
    return { ...data, workspace: info, scan: scanned.scan, recommended: scanned.lineup };
  }), [loadSetup, readWorkspace, run, scanRegistry, showWorkspace]);
  const epoch = workspaceEpoch.current;
  const scan = (saved = false) => {
    if (!mounted.current || epoch !== workspaceEpoch.current) return;
    const active = activeRun.current;
    if (saved) {
      if (active && ['workspace', 'browse', 'create'].includes(active.key)) {
        active.refresh = () => void (readinessInputRef.current.workspace ? rescanOrShowError(true) : scan());
        return;
      }
      toolVersion.current += 1;
    }
    if (loaded.current && checkingWorkspace()) return;
    if (latest.current.retryCheck) return latest.current.retryCheck();
    const info = readinessInputRef.current.workspace;
    if (!loaded.current || !info) return recheck();
    if (onReadiness && checkRead.current?.signal.aborted !== false) checkRead.current = new AbortController();
    return run('scan', () => scanRegistry(info, { force: true, signal: onReadiness ? checkRead.current?.signal : undefined }));
  };

  const saveLastUsed = async ({ roles, model_overrides }: RecommendedLineup) => api.saveLastUsedLineup?.({
    roles, model_overrides: model_overrides ?? {}, profile_id: matchedProfile?.id ?? null, profile_name: matchedProfile?.name ?? null,
  });

  // All entry paths flush the same session. Only explicit acceptance persists the first recommendation.
  const confirm = (action: 'auto' | 'continue' | 'accept' | 'manual') => {
    if (!lineupWithStatus?.ready || cannotContinue || firstUse === 'loading') return;
    setRecommendationError(null);
    const consent = lastBlock.current;
    const origin = workspaceEpoch.current.folder;
    void run(action, async active => {
      const current = () => active() && consent === lastBlock.current;
      if (!await rememberWorkspace(workspace) || !current()) return;
      if (action === 'accept') await (onAcceptRecommendation ?? saveLastUsed)(lineupWithStatus);
      else if (firstUse === undefined) void saveLastUsed(lineupWithStatus).catch(() => {});
      if (current()) setHandoff({ action, team: lineupWithStatus, workspace: origin, current });
    });
  };

  // Both the save and the latest check must finish before handing the original choice to the workbench.
  useEffect(() => {
    if (!handoff || isBusy || handoffPaused?.()) return;
    const owner = latest.current.owner;
    const folder = workspaceEpoch.current.folder;
    const owned = handoff.current() && folder && matchesFolder(folder, handoff.workspace)
      && (!owner || sameFolder(handoff.workspace, folder) || matchesFolder(owner, handoff.workspace) && matchesFolder(owner, folder));
    if (owned && (cannotContinue || error) && handoff.action !== 'auto') return;
    setHandoff(undefined);
    if (!owned || cannotContinue || error || (handoff.action === 'auto' && !autoContinue)) return;
    autoContinued.current = true;
    if (handoff.action === 'manual') onConfigureManually?.(handoff.team);
    confirmLineup(handoff.team, onReady);
  }, [handoff, handoffPaused, autoContinue, isBusy, cannotContinue, workspace, error, onConfigureManually, onReady]);

  const readyCount = drivers.filter((driver) => cliEntryReady(entries[driver.id])).length;
  const hasReadyTools = readyCount > 0;
  useEffect(() => setDetailsOpen(false), [hasReadyTools]);
  const visibleDrivers = filterDrivers(drivers, entries, driverFilter);

  const waiting = pendingWrite || !signal || signal.aborted ? undefined
    : busy === 'check' || busy === 'load' ? scanning ? 'tools' : loaded.current ? 'folder' : 'settings'
    : scanning && (busy === 'scan' || busy === 'deferred') ? 'tools' : undefined;
  const checking = isBusy || deferredScan !== null;
  useEffect(() => {
    if (readiness?.state === 'blocked') lastBlock.current += 1;
    onReadiness?.({ input: readinessInput, checking, recheck, waiting, signal, draftAllowed, workspacePending: !workspaceSettled });
  }, [checking, onReadiness, readinessInput, readiness?.state, recheck, waiting, signal, draftAllowed, workspaceSettled]);

  // Continue once per request. Only explicit acceptance saves a team before launch.
  useEffect(() => {
    if (!autoContinue) autoContinued.current = false;
    if (!autoContinue || firstUseActive || firstUse === 'loading' || writeInFlight.current) return;
    if (handoff || handoffPaused?.() || autoContinued.current || readiness?.state !== 'ready' || cannotContinue) return;
    autoContinued.current = true;
    confirm('auto');
  }, [autoContinue, firstUseActive, firstUse, handoff, handoffPaused, readiness?.state, cannotContinue]);

  const historyState = workspaceHistoryState(workspace);
  const needsGit = historyState === 'missing' || historyState === 'no-commits';
  const showDrivers = providersOnly || !hasReadyTools || detailsOpen;
  const lineupReady = effectiveLineup?.ready && canContinue && workspaceSettled;
  const primaryDriver = showDrivers && historyState === 'ready' ? visibleDrivers.find((driver) => {
    const status = entries[driver.id]?.status;
    return status === 'missing' || status === 'installed_unauthenticated';
  }) : undefined;
  const primaryTarget = !activePrimary ? null
    : pathPending ? 'open'
    : needsGit ? 'git'
      : lineupReady ? 'continue'
        : primaryDriver ? 'provider' : 'workspace';
  const teamActions = (
    <div className="guided-setup__team-actions">
      <button type="button" className="guided-setup__button guided-setup__button--primary"
        data-primary={primaryTarget === 'continue' ? 'true' : undefined}
        disabled={cannotContinue || firstUse === 'loading'}
        onClick={() => confirm(firstUseActive ? 'accept' : 'continue')}>
        {firstUseActive ? (pendingWrite === 'accept' ? lineupCopy.firstUse.saving : lineupCopy.firstUse.accept)
          : continueLabel ?? copy.useLineup}
      </button>
      {firstUseActive && <button type="button" className="guided-setup__button"
        disabled={cannotContinue} onClick={() => confirm('manual')}>
        {lineupCopy.firstUse.manual}
      </button>}
      {continueNote ? <p className="guided-setup__git" data-git={false}>{continueNote}</p> : null}
    </div>
  );
  const workspaceBusyLabel = busy === 'browse' ? copy.browsing : busy === 'git' ? copy.initializingGit
    : busy === 'workspace' || busy === 'create' ? copy.switchingFolder : null;
  const folderBusy = isBusy || sessionUnavailable;
  const current = recentPaths?.[0];
  const previous = recentPaths?.slice(1) ?? [];
  const suffix = (value: string) => {
    const parts = value.split(/(?=[\\/])/);
    let start = Math.max(0, parts.length - 3);
    while (start && recentPaths?.some(other => other !== value && other.endsWith(parts.slice(start).join('')))) start--;
    return start ? '…' + parts.slice(start).join('') : value;
  };
  const folderButton = (label: string, action: () => void, target?: 'workspace' | 'open' | 'git' | 'presets', blocked = false) => (
    <button type="button" className={target === 'workspace' || target === 'git'
      ? 'guided-setup__button guided-setup__button--primary' : 'guided-setup__button'}
      data-guided-apply-worktree-presets={target === 'presets' ? 'true' : undefined}
      data-primary={target === primaryTarget ? 'true' : undefined} disabled={folderBusy || blocked} onClick={action}>
      {label}
    </button>
  );
  const wtCopy = MESSAGES[locale].projectDefaults.worktreePresets;
  const candidates = worktreePresets?.candidates;
  const hasUnappliedWorktreeCandidates = hasPresetSuggestions(worktreePresets);
  const showWorktreePresetsCard = !providersOnly && !needsGit && worktreePresets
    && (hasUnappliedWorktreeCandidates || worktreePresets.editable_venv_warnings.length > 0);

  return (
    <BlueprintSetupLanding>
      {!providersOnly && <section className="guided-setup__card">
        <div className="guided-setup__row guided-setup__row--spread guided-setup__row--wrap">
          <h3 className="guided-setup__title">{copy.currentFolder}</h3>
          {folderButton(busy === 'browse' ? copy.browsing : copy.pickFolder,
            () => void selectFolder(api.browseWorkspace ? 'browse' : 'workspace'), 'workspace')}
          {createSource && folderButton(MESSAGES[locale].unattended.create, () => void selectFolder('create'), undefined, !canCreate)}
        </div>
        {current && current === workspace?.path && <details className="recent-path" data-term-skip="true">
          <summary title={current}><bdi dir="ltr">{suffix(current)}</bdi></summary>
          <div>{current}</div>
          {previous.length > 0 && (locale === 'zh' ? '最近打开' : 'Recently opened')}
          {previous.map(value => (
            <button key={value} type="button" className="guided-setup__button" title={value} aria-label={value}
              disabled={folderBusy} onClick={() => editPath(value, 'recent')}>{suffix(value)}</button>
          ))}
        </details>}
        {createSource && <p className="guided-setup__path">
          <strong>{MESSAGES[locale].unattended.create}</strong> · {MESSAGES[locale].unattended.createHint}
        </p>}
        <div className="guided-setup__row">
          <input
            className="guided-setup__input"
            ref={field}
            value={pathInput}
            disabled={busy === 'create'}
            aria-label={copy.currentFolder}
            placeholder={copy.pathPlaceholder}
            onChange={event => editPath(event.target.value)}
            onKeyDown={(event) => {
              if (event.repeat || event.nativeEvent?.isComposing || event.keyCode === 229) return;
              if (event.key === 'Enter' && !folderBusy && path) {
                event.preventDefault();
                void selectFolder();
              }
            }}
          />
          {pathPending && folderButton(copy.resetPath, () => editPath(workspace.path))}
          {folderButton(busy === 'workspace' ? copy.switchingFolder : copy.applyPath, () => void selectFolder(), 'open', !path)}
        </div>
        {pathError && <p ref={alert} className="guided-setup__error" role="alert">{pathError}</p>}
        {pathNote && !workspaceBusyLabel ? <p className="guided-setup__git" data-git={false} role="status">{pathNote}</p> : null}
        {workspaceBusyLabel && progress(workspaceBusyLabel)}
        {workspaceFeedback ? <p className="guided-setup__done-note" role="status">{workspaceFeedback}</p> : null}
        {workspace ? (
          <p className="guided-setup__git" data-git={historyState === 'ready'}>
            {historyState === 'ready' ? copy.gitReady : historyState === 'no-commits' ? copy.firstCommitMissing : copy.gitMissing}
          </p>
        ) : null}
        {needsGit && folderButton(historyState === 'no-commits'
          ? (busy === 'git' ? copy.creatingFirstCommit : copy.createFirstCommit)
          : (busy === 'git' ? copy.initializingGit : copy.initGit), () => void initGit(), 'git', pathPending)}
        {showWorktreePresetsCard ? (
          <div className="guided-setup__presets" data-guided-worktree-presets="true">
            <div className="guided-setup__row guided-setup__row--spread guided-setup__row--wrap">
              <span className="guided-setup__role-label">{wtCopy.title}</span>
              {hasUnappliedWorktreeCandidates && typeof api.updateWorktreePresets === 'function'
                && folderButton(wtCopy.applyRecommended, () => void applyRecommendedWorktreePresets(), 'presets', pathPending)}
            </div>
            {candidates && (candidates.shared_dirs.length || candidates.copy_files.length) ? (
              <p className="guided-setup__reason">
                {wtCopy.candidatesLabel}{' '}
                {[...candidates.shared_dirs, ...candidates.copy_files].join(', ')}
              </p>
            ) : null}
            {(worktreePresets.copy_files.length > 0 || worktreePresets.candidates.copy_files.length > 0) ? (
              <p className="guided-setup__reason">{wtCopy.copyFilesSecurityNote}</p>
            ) : null}
            {worktreePresets.editable_venv_warnings.length > 0 ? (
              <p className="guided-setup__reason" data-guided-editable-warning="true">
                {wtCopy.editableVenvWarning(worktreePresets.editable_venv_warnings.map((w) => w.venv_dir).join(', '))}
              </p>
            ) : null}
          </div>
        ) : null}
      </section>}

      {!providersOnly && hasReadyTools ? (
        <CliSummaryBar scan={scanResult} scanning={scanning} busy={isBusy} onScan={() => void scan()}
          onOpenDetails={() => setDetailsOpen(true)} detailsOpen={showDrivers}
          onCloseDetails={() => { setDetailsOpen(false); setInstallOpen(null); setPrereqOpen(null); }} />
      ) : null}
      <ProviderTools locale={locale} showDrivers={showDrivers} readyCount={readyCount} total={drivers.length}
        isBusy={isBusy} scanning={scanning} onScan={() => void scan()}
        onSyncModels={syncModels}
        syncingModels={busy === 'syncModels'}
        onCollapse={() => { setDetailsOpen(false); setInstallOpen(null); setPrereqOpen(null); }} providersOnly={providersOnly}
        driverFilter={driverFilter} setDriverFilter={setDriverFilter}
        envKeys={drivers.flatMap((driver) => driver.env_keys)} present={httpApiKeysPresent ?? null}
        credentials={onToast && hasCredentialApi(api)
          ? { client: api, onToast, onSaved: () => void scan(true) } : undefined}
        catalogModels={modelCatalog.models}
        configuredProviders={configuredProviders}
        doctorProviders={providersOnly ? configuredProviders?.filter((provider) => !provider.endsWith('_http')) : undefined}
        doctorRole={api.doctorRole?.bind(api)} openCode={openCode} custom={custom}>
            {visibleDrivers.map((driver) => (
              <GuidedDriverRow key={driver.id} locale={locale} driver={driver} entry={entries[driver.id]}
                primary={primaryTarget === 'provider' && driver.id === primaryDriver?.id}
                busy={isBusy} activeAction={pendingWrite ?? busy}
                needsApiKey={pendingApiKeyByDriver[driver.id] ?? null} login={logins[driver.id] ?? null}
                installOpen={installOpen === driver.id}
                installError={installOpen === driver.id || prereqOpen?.driverId === driver.id ? installError : null}
                highlightSignIn={highlightSignIn[driver.id] === true}
                onOpenInstall={() => { setInstallError(null); setPrereqOpen(null); setInstallOpen(driver.id); }}
                onCancelInstall={() => { if (!writeInFlight.current) { setInstallOpen(null); setPrereqOpen(null); } }}
                onInstall={() => install(driver)} onLogin={() => void login(driver)}
                prereqs={prereqOffers(entries[driver.id], registryPrereqs, scanPrereqs, installedPrereqs)}
                prereqInstallOpen={prereqOpen?.driverId === driver.id ? prereqOpen.prereqId : null}
                onOpenPrereqInstall={(prereqId) => {
                  setInstallError(null); setInstallOpen(null); setPrereqOpen({ driverId: driver.id, prereqId });
                }}
                onInstallPrereq={(prereqId) => install(driver, prereqId)} />
            ))}
      </ProviderTools>
      {modelsFeedback ? <p className="guided-setup__done-note" role="status">{modelsFeedback}</p> : null}
      {!providersOnly && effectiveLineup ? (
        <section className="guided-setup__card" data-ready={effectiveLineup.ready}>
          {effectiveLineup.ready ? (
            <>
              {savedCorrections.length ? (
                <p className="guided-setup__done-note" role="status">
                  {copy.savedTeamCorrected(describeCorrections(savedCorrections, locale))}
                </p>
              ) : null}
              {firstUseActive ? (
                <div className="guided-setup__first-use" data-guided-first-use="true">
                  <h4 className="guided-setup__title">{lineupCopy.firstUse.title}</h4>
                  <div className="guided-setup__role-grid-wrap">
                    <table className="guided-setup__role-grid">
                      <thead>
                        <tr>
                          {(['role', 'provider', 'model', 'effort'] as const).map((column) => (
                            <th key={column} scope="col">{lineupCopy[column]}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {Object.entries(effectiveLineup.roles).map(([role, provider]) => {
                          const spec = effectiveLineup.model_overrides?.[role];
                          const parsed = spec ? parseRoleSpec(spec, provider) : null;
                          const model = modelCatalog.models.find((entry) => entry.id === parsed?.model)?.label ?? parsed?.model;
                          const effort = parsed?.effort;
                          return (
                            <tr key={role} data-role={role}>
                              <th scope="row">{translateRole(role, locale)}</th>
                              <td>{formatProviderDisplay(parsed?.provider || provider)}</td>
                              <td>{model || lineupCopy.defaultModel}</td>
                              <td>{effort ? effortDisplayName(effort, EFFORT_LABELS[effort] ?? effort, locale) : lineupCopy.defaultModel}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                  {recommendationError ? <p className="guided-setup__error" role="alert">{recommendationError}</p> : null}
                  {teamActions}
                </div>
              ) : (
                <>
                  <p className="guided-setup__lineup"><MarkdownInline text={lineupNotes(effectiveLineup, locale)} locale={locale} /></p>
                  {continueLabel === undefined ? <p className="guided-setup__reason">{copy.nextStepNote}</p> : null}
                  {teamActions}
                </>
              )}
            </>
          ) : <p className="guided-setup__next"><MarkdownInline text={lineupNotes(effectiveLineup, locale)} locale={locale} /></p>}
          {pendingApiDrivers.length > 0 ? (
            <div className="guided-setup__api-hint" role="note">
              <span>{copy.teamNeedsApiKeyNote(
                pendingApiDrivers.map(({ driver }) => driverDisplayName(driver)).join(locale === 'zh' ? '、' : ', '),
                [...new Set(pendingApiDrivers.map(({ envKey }) => envKey))].join(locale === 'zh' ? '、' : ', '),
              )}</span>
            </div>
          ) : null}
        </section>
      ) : null}
      {guidedSession?.error ? <p className="guided-setup__error" role="alert">{localizeGuidedError(guidedSession.error, locale)}</p> : null}

      {error ? <p className="guided-setup__error" role="alert">{error}</p> : null}
    </BlueprintSetupLanding>
  );
}
