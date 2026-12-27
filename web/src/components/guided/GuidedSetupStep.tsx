import { clearProjectCache, invalidateProjectModelCatalog } from '../settings/projectCache';
import './GuidedSetupStep.css';
import { useCallback, useEffect, useEffectEvent, useMemo, useRef, useState, type ReactNode } from 'react';
import {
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
  type TierRecommendation,
  type WorkspaceInfo,
  type WorktreePresetsResponse,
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
  'browseWorkspace' | 'createWorkspace' | 'getRoles' | 'doctorRole' | 'getModelCatalog' | 'syncModelCatalog'
  | 'getLineupProfiles' | 'saveLineupProfile' | 'deleteLineupProfile' | 'saveLastUsedLineup'
  | 'getGuidedSession' | 'saveGuidedSession' | 'resetGuidedSession'
  | 'getWorktreePresets' | 'updateWorktreePresets'
  | 'listCredentials' | 'saveCredentials' | 'verifyCredential' | 'getAnthropicWorkspace' | 'updateAnthropicWorkspace'
>>;

let defaultApi: GuidedSetupApi | null = null;
function getDefaultApi(): GuidedSetupApi {
  return (defaultApi ??= new BatonApiClient());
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
  status: ModelCatalogEntry['status'],
  cost_tier: ModelCatalogEntry['cost_tier'],
  rank: number,
  default_effort: string,
  efforts: string[] = DEFAULT_EFFORT_IDS,
  provider_efforts?: Record<string, string[]>,
): ModelCatalogEntry {
  return provider_efforts
    ? { id, label, family, providers, status, cost_tier, rank, efforts, default_effort, provider_efforts }
    : { id, label, family, providers, status, cost_tier, rank, efforts, default_effort };
}

/** Offline fallback only: the recommended models. The full, daily-synced list comes from GET /api/models/catalog. */
export const BUILTIN_MODEL_CATALOG: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers' | 'efforts'> = {
  efforts: [
    { id: 'low', label: 'Low' },
    { id: 'medium', label: 'Medium' },
    { id: 'high', label: 'High' },
    { id: 'xhigh', label: 'XHigh' },
    { id: 'max', label: 'Max' },
  ],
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
    builtinEntry('gemini-4-carbon', 'Gemini 4 Carbon', 'gemini', ['agy_sub', 'gemini_http'], 'latest', 'flagship', 1, 'medium'),
    builtinEntry('gemini-4-neon', 'Gemini 4 Neon', 'gemini', ['agy_sub', 'gemini_http'], 'latest', 'standard', 2, 'medium'),
    builtinEntry('gemini-4-hydrogen', 'Gemini 4 Hydrogen', 'gemini', ['agy_sub', 'gemini_http'], 'latest', 'eco', 3, 'high'),
    builtinEntry('claude-fable-5-2', 'Claude Fable 5.2', 'claude', ['claude_sub'], 'latest', 'flagship', 1, 'medium'),
    builtinEntry('claude-opus-5-5', 'Claude Opus 5.5', 'claude', ['claude_sub', 'agy_sub'], 'latest', 'flagship', 2, 'medium'),
    builtinEntry('claude-sonnet-5-5', 'Claude Sonnet 5.5', 'claude', ['claude_sub', 'agy_sub'], 'latest', 'standard', 3, 'high'),
    builtinEntry('claude-haiku-5-5', 'Claude Haiku 5.5', 'claude', ['claude_sub', 'agy_sub'], 'latest', 'eco', 4, 'max'),
    builtinEntry('gpt-6.2-astra', 'GPT-6.2 Astra', 'openai', ['codex_sub', 'openai_http'], 'latest', 'flagship', 1, 'xhigh'),
    builtinEntry('gpt-6.2-sol', 'GPT-6.2 Sol', 'openai', ['codex_sub', 'openai_http'], 'latest', 'standard', 2, 'max'),
    builtinEntry('gpt-6.1-terra', 'GPT-6.1 Terra', 'openai', ['codex_sub', 'openai_http'], 'latest', 'eco', 3, 'max'),
    builtinEntry('gpt-6-luna', 'GPT-6 Luna', 'openai', ['codex_sub', 'openai_http'], 'latest', 'eco', 4, 'max'),
    builtinEntry(
      'deepseek-v4-pro', 'DeepSeek V4 Pro', 'deepseek', ['dsh_deepseek'], 'latest', 'standard', 2, 'high',
      ['low', 'high', 'max'], { dsh_deepseek: ['low', 'high', 'max'] },
    ),
    builtinEntry(
      'deepseek-flash', 'DeepSeek Flash', 'deepseek', ['dsh_deepseek'], 'latest', 'eco', 3, 'max',
      ['low', 'high', 'max'], { dsh_deepseek: ['low', 'high', 'max'] },
    ),
    builtinEntry(
      'deepseek-v4.1-flash',
      'DeepSeek V4.1 Flash',
      'deepseek',
      ['dsh_opencode'],
      'latest',
      'eco',
      1,
      'max',
      ['low', 'high', 'max'],
      { dsh_opencode: ['low', 'high', 'max'] },
    ),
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
  const rank = (id: string) => (EFFORT_ORDER.indexOf(id) < 0 ? 99 : EFFORT_ORDER.indexOf(id));
  const ordered = [...allowed].sort((a, b) => rank(a) - rank(b));
  const lower = EFFORT_ORDER.includes(preferred) ? ordered.filter((id) => rank(id) < rank(preferred)) : [];
  return lower.length ? lower[lower.length - 1] : ordered[0];
}

/** The allowed level nearest to `effort` (ties go to the lower, cheaper one); null for an unknown level. */
export function closestEffort(effort: string, allowed: readonly string[]): string | null {
  const rank = EFFORT_ORDER.indexOf(effort);
  const known = allowed.filter((id) => EFFORT_ORDER.includes(id));
  if (rank < 0 || known.length === 0) return null;
  return [...known].sort((a, b) => {
    const da = Math.abs(EFFORT_ORDER.indexOf(a) - rank);
    const db = Math.abs(EFFORT_ORDER.indexOf(b) - rank);
    return da - db || EFFORT_ORDER.indexOf(a) - EFFORT_ORDER.indexOf(b);
  })[0];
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
  if (!entry || !model) return effort;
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

/** Mirrors the server's fallback effort table: a provider's effort for a tier no recommendation lists it in. */
const FALLBACK_TIER_EFFORTS: Record<string, Record<string, string>> = {
  dsh_deepseek: { L0: 'high', L1: 'high' },
};

/** The table's effort, else medium for L0/L1 and max otherwise (normalized to a legal level afterwards). */
function fallbackTierEffort(provider: string, tier: string): string {
  return FALLBACK_TIER_EFFORTS[provider]?.[tier] ?? (tier === 'L0' || tier === 'L1' ? 'medium' : 'max');
}

/** Recommend `{provider, model, effort}` for `role` filtered to `selectableProviders`. */
export function recommendRoleSpec(
  role: string,
  selectableProviders: readonly string[],
  catalog: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers'> = BUILTIN_MODEL_CATALOG,
  preferredProvider?: string,
): { provider: string; model: string; effort: string } {
  const pick = rawRoleSpec(role, selectableProviders, catalog, preferredProvider);
  return pick.model ? { ...pick, effort: normalizeRoleEffort(pick.provider, pick.model, pick.effort, catalog.models) } : pick;
}

function rawRoleSpec(
  role: string,
  selectableProviders: readonly string[],
  catalog: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers'> = BUILTIN_MODEL_CATALOG,
  preferredProvider?: string,
): { provider: string; model: string; effort: string } {
  const tier = catalog.role_tiers[role] ?? 'L2';
  const recs: readonly TierRecommendation[] = catalog.tier_recommendations[tier] ?? [];

  if (preferredProvider) {
    const choices = modelsForProvider(catalog.models, preferredProvider)
      .filter(entry => entry.status !== 'synced' || entry.provider_listed?.includes(preferredProvider));
    const rec = recs.find((item) => item.providers.includes(preferredProvider));
    // Mirrors the backend's recommend_role_assignment: a recommended model the provider does not offer
    // falls back to the provider's best model of the same cost tier.
    if (rec && choices.some((m) => m.id === rec.model)) {
      return { provider: preferredProvider, model: rec.model, effort: rec.efforts_by_provider?.[preferredProvider] ?? rec.effort };
    }
    if (choices.length > 0) {
      const targetTier = tier === 'L0' ? 'flagship' : tier === 'L3' ? 'eco' : 'standard';
      const chosen = choices.find((m) => m.cost_tier === targetTier) ?? choices[0];
      return {
        provider: preferredProvider,
        model: chosen.id,
        effort: fallbackTierEffort(preferredProvider, tier),
      };
    }
    return { provider: preferredProvider, model: '', effort: fallbackTierEffort(preferredProvider, tier) };
  }

  const readySet = new Set(selectableProviders);
  for (const rec of recs) {
    const matched = rec.providers.find((pid) => readySet.has(pid));
    if (matched) return rawRoleSpec(role, selectableProviders, catalog, matched);
  }

  const fallback = selectableProviders[0] ?? '';
  return fallback ? rawRoleSpec(role, selectableProviders, catalog, fallback) : { provider: '', model: '', effort: 'medium' };
}

/** Build the tiered default lineup (with L0..L3 market-rank model@effort specs) for a ready team. */
export function buildTieredLineup(
  base: RecommendedLineup,
  selectableProviders: readonly string[],
  catalog: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers'> = BUILTIN_MODEL_CATALOG,
): RecommendedLineup {
  if (!base.ready || Object.keys(base.roles).length === 0) return base;
  const effectiveProviders = selectableProviders.length > 0 ? selectableProviders : [...new Set(Object.values(base.roles))];
  const roles: Record<string, string> = {};
  const model_overrides: Record<string, string> = {};
  for (const role of Object.keys(base.roles)) {
    const rec = recommendRoleSpec(role, effectiveProviders, catalog);
    const chosenProvider = rec.provider || base.roles[role];
    roles[role] = chosenProvider;
    if (rec.model) {
      model_overrides[role] = formatRoleSpec(chosenProvider, rec.model, rec.effort);
    }
  }
  return { ...base, roles, model_overrides };
}

/** Build a new lineup assigning every role to `providerId` with each role's tier-appropriate model & effort. */
export function assignAllRoles(
  lineup: RecommendedLineup,
  providerId: string,
  catalog: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers'> = BUILTIN_MODEL_CATALOG,
): RecommendedLineup {
  const roles: Record<string, string> = {};
  const model_overrides: Record<string, string> = {};
  for (const role of Object.keys(lineup.roles)) {
    roles[role] = providerId;
    const rec = recommendRoleSpec(role, [providerId], catalog, providerId);
    if (rec.model) {
      model_overrides[role] = formatRoleSpec(providerId, rec.model, rec.effort);
    }
  }
  return { ...lineup, roles, model_overrides };
}

/** Build a new lineup overriding one role's provider (plus auto-picking its best tier model under that provider). */
export function assignRoleProvider(
  lineup: RecommendedLineup,
  role: string,
  providerId: string,
  catalog: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers'> = BUILTIN_MODEL_CATALOG,
): RecommendedLineup {
  const rec = recommendRoleSpec(role, [providerId], catalog, providerId);
  const model_overrides = { ...(lineup.model_overrides ?? {}) };
  if (rec.model) {
    model_overrides[role] = formatRoleSpec(providerId, rec.model, rec.effort);
  } else {
    delete model_overrides[role];
  }
  return { ...lineup, roles: { ...lineup.roles, [role]: providerId }, model_overrides };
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
  catalog: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers'> = BUILTIN_MODEL_CATALOG,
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
): Promise<WorkspaceInfo> {
  // The folder the page shows: the server refuses if another tab switched the workspace since.
  await api.initGitWorkspace(shown?.generation ? { path: shown.path, generation: shown.generation } : undefined);
  return api.getWorkspaceInfo();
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
  /** Reads the folder and scans the tools again; null when that check failed (the step shows why). */
  recheck(): Promise<SetupReadinessInput | null>;
}

/** Hands the lineup to the next step only when it is ready; returns whether `onReady` fired. */
export function confirmLineup(lineup: RecommendedLineup | null, onReady: (lineup: RecommendedLineup) => void): boolean {
  if (!lineup?.ready) return false;
  onReady(lineup);
  return true;
}

function errorText(error: unknown, locale: Locale): string {
  return localizeGuidedError(error, locale);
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
      {isInstalling || isLoggingIn ? (
        <div className="guided-setup__progress-wrap" role="status" aria-live="polite">
          <div className="guided-setup__progress" aria-hidden="true"><div className="guided-setup__progress-bar" /></div>
          <span className="guided-setup__progress-text">{isInstalling ? copy.installing : copy.openingLogin}</span>
        </div>
      ) : null}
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
  guidedSession?: GuidedSessionState;
  /** Reports the active workspace and any failure to save the selected path. */
  onWorkspaceChanged?(workspace: WorkspaceInfo, saveError?: string): void;
  /** Receives what readiness is computed from whenever it changes. */
  onReadiness?(report: SetupReadinessReport): void;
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
export function GuidedSetupStep(props: GuidedSetupStepProps) {
  const api = props.api ?? getDefaultApi();
  if (props.providersOnly) return <GuidedSetupBody {...props} api={api} guidedSession={null} />;
  if (props.guidedSession) return <GuidedSetupBody {...props} api={api} guidedSession={props.guidedSession} />;
  if (props.apiMode !== null && hasSessionApi(api)) {
    return <GuidedSetupWithSession {...props} api={api} />;
  }
  return <GuidedSetupBody {...props} api={api} guidedSession={null} />;
}

function GuidedSetupWithSession(props: GuidedSetupStepProps & { api: GuidedSetupApi & GuidedSessionApi }) {
  const guidedSession = useGuidedSession(props.api);
  return <GuidedSetupBody {...props} guidedSession={guidedSession} />;
}

function GuidedSetupBody({
  locale, onReady, apiMode, deferInitialScan = false, initialRoles = null, initialModelOverrides = null,
  api, guidedSession, onWorkspaceChanged,
  onReadiness, autoContinue = false, continueLabel, activePrimary = true, providersOnly = false, onCatalogSynced, catalogVersion, onToast, openCode, custom,
  blueprintCustomized, firstUse, onFirstUseRead, onAcceptRecommendation, onConfigureManually,
}: Omit<GuidedSetupStepProps, 'api' | 'guidedSession'> & { api: GuidedSetupApi; guidedSession: GuidedSessionState | null }) {
  const copy = MESSAGES[locale].guided.setup;
  const [workspace, setWorkspace] = useState<WorkspaceInfo | null>(null);
  // The assistant can initialize Git for this workspace; reread its readiness instead of waiting for a recheck.
  useEffect(() => subscribeWorkspaceReadinessChanged(() => {
    void api.getWorkspaceInfo()
      .then((info) => setWorkspace(current =>
        current?.path === info.path && current.generation === info.generation ? info : current))
      .catch(() => {});
  }), [api]);
  const [pathInput, setPathInput] = useState('');
  const [drivers, setDrivers] = useState<CliDriver[]>([]);
  const [entries, setEntries] = useState<Record<string, CliScanEntry>>({});
  const [httpApiKeysPresent, setHttpApiKeysPresent] = useState<string[]>([]);
  const [lineup, setLineup] = useState<RecommendedLineup | null>(null);
  const [configuredProviders, setConfiguredProviders] = useState<string[] | undefined>(undefined);
  const [modelCatalog, setModelCatalog] = useState<Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers' | 'efforts'>>(
    () => BUILTIN_MODEL_CATALOG,
  );
  const cancelCatalogRefetch = useRef<(() => void) | null>(null);
  const [customRoles, setCustomRoles] = useState<Record<string, string> | null>(() => initialRoles);
  const [customModelOverrides, setCustomModelOverrides] = useState<Record<string, string> | null>(() => initialModelOverrides);
  // Saved settings the server just corrected (shown once; the server already saved the fix).
  const [savedCorrections, setSavedCorrections] = useState<EffortCorrection[]>([]);
  // Restoring the session can supply initialRoles while the first profile read is still pending.
  const readProfiles = useMemo(() => {
    let pending: ReturnType<BatonApiClient['getLineupProfiles']> | undefined;
    return () => {
      if (providersOnly || !api.getLineupProfiles) return Promise.resolve(null);
      pending ??= api.getLineupProfiles().finally(() => { pending = undefined; });
      return pending.catch(() => null);
    };
  }, [api, apiMode, providersOnly]);
  const [savedProfiles, setSavedProfiles] = useState<SavedLineupProfile[]>([]);
  const [driverFilter, setDriverFilter] = useState<DriverFilter>('all');
  const [scanResult, setScanResult] = useState<CliScanResult | null>(null);
  const [deferredScan, setDeferredScan] = useState<{ api: GuidedSetupApi; path: string } | null>(null);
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
    path: string | undefined; generation: number; force: boolean; promise: Promise<CliRegistryScanResponse | undefined>;
  } | null>(null);
  const scanGeneration = useRef(0);
  const mounted = useRef(true);
  // An external switch can win before React unmounts the old workbench.
  const workspaceEpoch = useRef(0);
  useEffect(() => subscribeWorkspaceChanged(() => { workspaceEpoch.current += 1; }), []);
  const workspacePath = useRef<string | undefined>(undefined);
  const signInRefresh = useRef<{ driverId: string; state: 'starting' | 'waiting' | 'requested' } | null>(null);
  const installInFlight = useRef(false);
  const [logins, setLogins] = useState<Record<string, CliLoginResult>>({});
  const [workspaceFeedback, setWorkspaceFeedback] = useState<string | null>(null);
  const [createError, setCreateError] = useState<string | null>(null);
  const [worktreePresets, setWorktreePresets] = useState<WorktreePresetsResponse | null>(null);
  const [modelsFeedback, setModelsFeedback] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const busyGeneration = useRef(0);
  const [error, setError] = useState<string | null>(null);
  const [acceptingRecommendation, setAcceptingRecommendation] = useState(false);
  const [recommendationError, setRecommendationError] = useState<string | null>(null);
  const acceptInFlight = useRef(false);
  const manualInFlight = useRef(false);
  const autoContinued = useRef(false);

  const localeRef = useRef(locale);
  localeRef.current = locale;
  const initialRolesRef = useRef(initialRoles);
  initialRolesRef.current = initialRoles;
  const initialModelOverridesRef = useRef(initialModelOverrides);
  initialModelOverridesRef.current = initialModelOverrides;
  const onFirstUseReadRef = useRef(onFirstUseRead);
  onFirstUseReadRef.current = onFirstUseRead;

  const run = useCallback(async (key: string, task: () => Promise<void>) => {
    const generation = ++busyGeneration.current;
    const epoch = workspaceEpoch.current;
    setBusy(key);
    setError(null);
    setCreateError(null);
    try {
      await task();
    } catch (failure) {
      if (!mounted.current || epoch !== workspaceEpoch.current) return;
      if (key === 'create') setCreateError(errorText(failure, localeRef.current));
      else setError(errorText(failure, localeRef.current));
    } finally {
      if (mounted.current && generation === busyGeneration.current) setBusy(null);
    }
  }, []);

  const applyRemoteCatalog = useCallback((catalog: ModelCatalogResponse) => {
    setModelCatalog(catalog);
  }, []);

  /** Shows a scan's tools, prerequisites and lineup; `refreshCatalog` also re-reads the model catalog. */
  const applyScan = useCallback((result: CliRegistryScanResponse, refreshCatalog: boolean) => {
    if (signInRefresh.current && result.scan.drivers.some((entry) =>
      entry.id === signInRefresh.current?.driverId && entry.status === 'ready')) signInRefresh.current = null;
    setScanResult(result.scan);
    setEntries(Object.fromEntries(result.scan.drivers.map((entry) => [entry.id, entry])));
    setInstallOpen((current) => current && result.scan.drivers.some((entry) => entry.id === current && entry.status === 'missing') ? current : null);
    setPrereqOpen((current) => current && result.scan.drivers.some((entry) =>
      entry.id === current.driverId && entry.prereq_missing.includes(current.prereqId)) ? current : null);
    setScanPrereqs(result.prereqs ?? []);
    setHttpApiKeysPresent(result.scan.http_api_keys_present);
    setLineup(result.lineup);
    if (refreshCatalog) {
      invalidateProjectModelCatalog(api);
      const catalogPromise = api.getModelCatalog?.();
      if (catalogPromise) {
        void catalogPromise.then((catalog) => {
          if (mounted.current && catalog) applyRemoteCatalog(catalog);
        }).catch(() => {});
      }
    }
  }, [api, applyRemoteCatalog]);

  /** Resolves with the scan it applied, or undefined when a newer scan or an unmount replaced it. */
  /** `force` asks the server for a fresh scan instead of a recent one (explicit rescans and sign-in refreshes). */
  /** A forced scan also re-reads the model catalog unless `refreshCatalog` is false (rescans after an install). */
  /** A forced request never reuses an unforced scan in flight: that one may predate what the caller just changed. */
  const scanRegistry = useCallback((repoPath?: string, force = false, refreshCatalog = force): Promise<CliRegistryScanResponse | undefined> => {
    const inFlight = scanInFlight.current;
    if (inFlight && inFlight.path === repoPath && inFlight.generation === scanGeneration.current
      && (inFlight.force || !force)) return inFlight.promise;
    const generation = ++scanGeneration.current;
    setScanning(true);
    const promise = (force ? api.scanCliRegistry(repoPath, true) : api.scanCliRegistry(repoPath)).then((result) => {
      if (!mounted.current || generation !== scanGeneration.current) return undefined;
      applyScan(result, refreshCatalog);
      return result;
    }).finally(() => {
      if (scanInFlight.current?.promise === promise) {
        scanInFlight.current = null;
        if (mounted.current) setScanning(false);
      }
    });
    scanInFlight.current = { path: repoPath, generation, force, promise };
    return promise;
  }, [api, applyScan]);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; scanGeneration.current += 1; signInRefresh.current = null; };
  }, []);

  useEffect(() => {
    workspacePath.current = workspace?.path;
  }, [workspace?.path]);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onFocus = () => {
      const pending = signInRefresh.current;
      if (pending?.state === 'starting') {
        pending.state = 'requested';
      } else if (pending?.state === 'waiting') {
        void scanRegistry(workspacePath.current, true).catch((failure: unknown) => {
          if (mounted.current) setError(errorText(failure, locale));
        });
      }
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [locale, scanRegistry]);

  const syncModels = useCallback(() => {
    if (typeof api.syncModelCatalog !== 'function') return Promise.resolve();
    const syncCatalog = api.syncModelCatalog;
    return run('syncModels', async () => {
      setModelsFeedback(null);
      try {
        const res = await syncCatalog(true);
        if (!mounted.current) return;
        if (res.catalog) applyRemoteCatalog(res.catalog);
        invalidateProjectModelCatalog(api);
        onCatalogSynced?.();
        setModelsFeedback(res.ok ? copy.modelsSyncedDone(res.added_count) : copy.modelsSyncFailed);
      } catch {
        if (!mounted.current) return;
        setModelsFeedback(copy.modelsSyncFailed);
      }
    });
  }, [api, applyRemoteCatalog, copy, locale, onCatalogSynced, run]);

  const scan = useCallback((repoPath?: string) => run('scan', async () => { await scanRegistry(repoPath, true); }), [run, scanRegistry]);

  const scanAfterLoad = useEffectEvent((path: string) => {
    if (!deferInitialScan) return scanRegistry(path);
    setDeferredScan({ api, path });
  });
  useEffect(() => {
    if (deferInitialScan || !deferredScan) return;
    setDeferredScan(null);
    if (deferredScan.api === api && deferredScan.path === workspace?.path) {
      void run('load', async () => { await scanRegistry(deferredScan.path); });
    }
  }, [api, deferInitialScan, deferredScan, run, scanRegistry, workspace?.path]);

  useEffect(() => {
    if (apiMode === null) return;
    let active = true;
    void run('load', async () => {
      const profiles = readProfiles();
      void profiles.then(store => {
        if (active) onFirstUseReadRef.current?.(!store ? 'failed' : store.last_used === null ? 'first' : 'configured');
      });
      const [info, registry, rolesCfg, remoteCatalog, lineupStore, presetsInfo] = await Promise.all([
        api.getWorkspaceInfo(),
        api.getCliRegistry(),
        api.getRoles ? api.getRoles().catch(() => null) : Promise.resolve(null),
        api.getModelCatalog ? api.getModelCatalog().catch(() => null) : Promise.resolve(null),
        profiles,
        !providersOnly && typeof api.getWorktreePresets === 'function'
          ? api.getWorktreePresets().catch(() => null)
          : Promise.resolve(null),
      ]);
      if (!active) return;
      setWorkspace(info);
      setPathInput(info.path);
      setDrivers(registry.drivers);
      setRegistryPrereqs(registry.prereqs ?? []);
      setConfiguredProviders(rolesCfg ? Object.keys(rolesCfg.providers) : undefined);
      setWorktreePresets(presetsInfo);
      if (lineupStore) {
        setSavedProfiles(lineupStore.profiles);
        setSavedCorrections(lineupStore.corrections ?? []);
        if (
          initialRolesRef.current === null
          && initialModelOverridesRef.current === null
          && lineupStore.last_used
          && Object.keys(lineupStore.last_used.roles).length > 0
        ) {
          setCustomRoles(lineupStore.last_used.roles);
          setCustomModelOverrides(lineupStore.last_used.model_overrides);
        }
      }
      if (remoteCatalog) {
        applyRemoteCatalog(remoteCatalog);
        cancelCatalogRefetch.current?.();
        cancelCatalogRefetch.current = scheduleStaleCatalogRefetch(remoteCatalog, () => {
          void api.getModelCatalog?.().then((catalog) => {
            if (active && catalog) applyRemoteCatalog(catalog);
          }).catch(() => {});
        });
      }
      await scanAfterLoad(info.path);
    });
    return () => { active = false; cancelCatalogRefetch.current?.(); };
  }, [api, apiMode, providersOnly, applyRemoteCatalog, readProfiles, run]);

  useEffect(() => () => cancelCatalogRefetch.current?.(), []);

  const initialCatalogVersion = useRef(catalogVersion);
  useEffect(() => {
    if (catalogVersion === undefined || catalogVersion === initialCatalogVersion.current) return;
    initialCatalogVersion.current = catalogVersion;
    if (typeof api.getModelCatalog !== 'function') return;
    let active = true;
    void api.getModelCatalog().then((catalog) => {
      if (active && catalog) applyRemoteCatalog(catalog);
    }).catch(() => {});
    return () => { active = false; };
  }, [api, applyRemoteCatalog, catalogVersion]);

  const refreshRolesConfig = useCallback(async (epoch = workspaceEpoch.current) => {
    if (!api.getRoles) return;
    const rolesCfg = await api.getRoles().catch(() => null);
    if (!mounted.current || epoch !== workspaceEpoch.current) return;
    setConfiguredProviders(rolesCfg ? Object.keys(rolesCfg.providers) : undefined);
  }, [api]);

  const refreshWorktreePresets = useCallback(async (epoch = workspaceEpoch.current) => {
    if (providersOnly || typeof api.getWorktreePresets !== 'function') {
      setWorktreePresets(null);
      return;
    }
    const info = await api.getWorktreePresets().catch(() => null);
    if (!mounted.current || epoch !== workspaceEpoch.current) return;
    setWorktreePresets(info);
  }, [api, providersOnly]);

  const rememberWorkspace = async ({ path, generation }: WorkspaceInfo) => {
    if (!guidedSession) return;
    const patch = { workspace_path: path };
    if (generation !== undefined && api.saveGuidedSession) {
      // The setup form can already show the selected folder while the session owner still belongs to the source.
      await api.saveGuidedSession(patch, { path, generation });
    } else {
      guidedSession.save(patch);
      await guidedSession.flush();
    }
  };

  const applyWorkspace = async (info: WorkspaceInfo, epoch: number) => {
    const currentSwitch = () => mounted.current && epoch === workspaceEpoch.current;
    if (!currentSwitch()) return;
    if (workspacePath.current !== info.path) clearProjectCache(api);
    setWorkspaceSaved(false);
    scanGeneration.current += 1;
    workspacePath.current = info.path;
    setWorkspace(info);
    setPathInput(info.path);
    setCustomRoles(null);
    setCustomModelOverrides(null);
    setWorktreePresets(null);
    setConfiguredProviders(undefined);
    setLineup(null);
    setRecommendationError(null);
    setEntries({});
    setScanResult(null);
    setDetailsOpen(false);
    signInRefresh.current = null;
    try {
      await rememberWorkspace(info);
    } catch (failure) {
      if (!currentSwitch()) return;
      const current = await api.getWorkspaceInfo().catch(() => info);
      if (!currentSwitch()) return;
      workspacePath.current = current.path;
      setWorkspace(current);
      setPathInput(current.path);
      onWorkspaceChanged?.(current, errorText(failure, locale));
      throw failure;
    }
    if (!currentSwitch()) return;
    setWorkspaceSaved(true);
    onWorkspaceChanged?.(info);
    // The keyed workbench reloads the destination itself after dispatch.
    if (!currentSwitch()) return;
    await Promise.all([scanRegistry(info.path), refreshRolesConfig(epoch), refreshWorktreePresets(epoch)]);
    if (!currentSwitch()) return;
    setWorkspaceFeedback(copy.folderSelected);
  };

  const createSource = apiMode !== null && apiMode !== 'demo' && typeof api.createWorkspace === 'function'
    && isWorkspaceIdentity(workspace) && (!guidedSession?.workspace || sameWorkspace(workspace, guidedSession.workspace))
    ? { path: workspace.path, generation: workspace.generation } : null;
  const path = pathInput.trim();
  // A typed path changes nothing until it is opened, so nothing may act on the current project meanwhile.
  const pathPending = !providersOnly && workspace !== null && path !== workspace.path;
  const workspaceSettled = workspaceSaved && !pathPending;
  const pathNote = pathPending ? copy.pathPending.replace('{path}', workspace.path) : null;
  const continueNote = pathNote ?? (historyAllowsBuild(workspace) ? null : copy.continueNeedsHistory);
  const canCreate = createSource && path !== createSource.path && /^(?:\/|[a-z]:[\\/]|\\\\)/i.test(path);
  const selectFolder = (action: 'workspace' | 'browse' | 'create' = 'workspace') => run(action, async () => {
    const epoch = workspaceEpoch.current;
    setWorkspaceFeedback(null);
    if (guidedSession) await guidedSession.flush();
    if (!mounted.current || epoch !== workspaceEpoch.current) return;
    if (action === 'create') {
      if (!createSource || !canCreate || !api.createWorkspace) return;
      await applyWorkspace(await api.createWorkspace(path, createSource), epoch);
    } else if (action === 'browse' && api.browseWorkspace) {
      const picked = await api.browseWorkspace();
      if (!picked.cancelled) await applyWorkspace(picked.workspace, epoch);
    } else {
      await applyWorkspace(await api.selectWorkspace(path), epoch);
    }
  });

  const initGit = () => run('git', async () => {
    const epoch = workspaceEpoch.current;
    const repairing = workspaceHistoryState(workspace) === 'no-commits';
    setWorkspaceFeedback(null);
    const next = await initGitAndRefresh(api, workspace);
    if (!mounted.current || epoch !== workspaceEpoch.current) return;
    setWorkspace(next);
    setWorkspaceFeedback(repairing ? copy.firstCommitDone : copy.gitEnabledDone);
  });

  const applyRecommendedWorktreePresets = () => run('worktreePresets', async () => {
    if (!worktreePresets || typeof api.updateWorktreePresets !== 'function') return;
    const nextShared = [...new Set([...worktreePresets.shared_dirs, ...worktreePresets.candidates.shared_dirs])];
    const nextCopy = [...new Set([...worktreePresets.copy_files, ...worktreePresets.candidates.copy_files])];
    const updated = await api.updateWorktreePresets(
      { shared_dirs: nextShared, copy_files: nextCopy },
      worktreePresets.workspace,
    );
    if (!mounted.current) return;
    setWorktreePresets(updated);
    clearProjectCache(api);
    setWorkspaceFeedback(MESSAGES[locale].projectDefaults.worktreePresets.applySuccess);
  });

  const install = (driver: CliDriver) => {
    if (installOpen !== driver.id || installInFlight.current || busy !== null || scanning) return;
    const currentEntry = entries[driver.id];
    if (!canInstall(currentEntry, true)) return;
    installInFlight.current = true;
    setInstallError(null);
    setBusy(`install:${driver.id}`);
    void (async () => {
      try {
        await installWithConsent(api, currentEntry, true);
        if (!mounted.current) return;
        setInstallOpen(null);
        // Rescan once, without the model catalog. Only a tool that still needs a key takes that scan; otherwise
        // nothing from it is used and the row waits for sign-in as before, until the next scan.
        const generation = scanGeneration.current;
        const fresh = await api.scanCliRegistry(workspacePath.current, true).catch(() => undefined);
        if (!mounted.current) return;
        if (fresh && generation === scanGeneration.current
          && fresh.scan.drivers.find((item) => item.id === driver.id)?.keys_needed?.length) {
          applyScan(fresh, false);
          return;
        }
        const installed = { ...currentEntry!, status: 'installed_unauthenticated' as const, reason_en: '', reason_zh: '' };
        setEntries((current) => ({ ...current, [driver.id]: installed }));
        setScanResult((current) => current ? {
          ...current, drivers: current.drivers.map((item) => item.id === driver.id ? installed : item),
        } : current);
        setHighlightSignIn((current) => ({ ...current, [driver.id]: true }));
      } catch (failure) {
        if (mounted.current) setInstallError(errorText(failure, locale));
      } finally {
        installInFlight.current = false;
        if (mounted.current) setBusy(null);
      }
    })();
  };

  /** One fresh scan after an install, without re-reading the model catalog; a failure shows as the step's error. */
  const rescanAfterInstall = () => scanRegistry(workspacePath.current, true, false).catch((failure: unknown) => {
    if (mounted.current) setError(errorText(failure, locale));
    return undefined;
  });

  const installPrereq = (driverId: string, prereqId: string) => {
    if (prereqOpen?.driverId !== driverId || prereqOpen.prereqId !== prereqId) return;
    if (installInFlight.current || busy !== null || scanning) return;
    installInFlight.current = true;
    setInstallError(null);
    setBusy(`prereq:${prereqId}`);
    void (async () => {
      try {
        await runInstall(api, { prereq: prereqId, confirmed: true });
        if (!mounted.current) return;
        setPrereqOpen(null);
        const result = await rescanAfterInstall();
        if (!mounted.current) return;
        // Only a rescan that still lacks it calls for a restart; a failed rescan shows its own error instead.
        if (result?.scan.drivers.some((entry) => entry.prereq_missing.includes(prereqId))) {
          setInstalledPrereqs((current) => current.includes(prereqId) ? current : [...current, prereqId]);
        }
      } catch (failure) {
        if (mounted.current) setInstallError(errorText(failure, locale));
      } finally {
        installInFlight.current = false;
        if (mounted.current) setBusy(null);
      }
    })();
  };

  const login = (driver: CliDriver) => run(`login:${driver.id}`, async () => {
    signInRefresh.current = { driverId: driver.id, state: 'starting' };
    let result: CliLoginResult;
    try {
      result = await api.loginCli(driver.id);
    } catch (failure) {
      signInRefresh.current = null;
      throw failure;
    }
    if (!mounted.current) return;
    setLogins((current) => ({ ...current, [driver.id]: result }));
    if (result.launched) setHighlightSignIn((current) => ({ ...current, [driver.id]: false }));
    if (!result.launched) {
      signInRefresh.current = null;
    } else if (signInRefresh.current?.state === 'requested') {
      signInRefresh.current.state = 'waiting';
      await scanRegistry(workspacePath.current, true);
    } else if (signInRefresh.current) {
      signInRefresh.current.state = 'waiting';
    }
  });

  const selectableProviders = useMemo(
    () => availableLineupProviders(lineup, drivers, entries, configuredProviders, httpApiKeysPresent),
    [configuredProviders, drivers, entries, httpApiKeysPresent, lineup],
  );

  const pendingApiDrivers = useMemo(
    () => driversNeedingApiKey(drivers, entries, httpApiKeysPresent),
    [drivers, entries, httpApiKeysPresent],
  );
  const pendingApiKeyByDriver = useMemo(
    () => Object.fromEntries(pendingApiDrivers.map(({ driver, envKey }) => [driver.id, envKey])),
    [pendingApiDrivers],
  );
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
      if (spec) {
        const parsed = parseRoleSpec(spec, chosenProvider);
        if (parsed.provider === chosenProvider) {
          const effort = normalizeRoleEffort(chosenProvider, parsed.model, parsed.effort, modelCatalog.models);
          nextOverrides[role] = formatRoleSpec(chosenProvider, parsed.model, effort, parsed.speed);
        } else {
          const rec = recommendRoleSpec(role, selectableProviders, modelCatalog, chosenProvider);
          if (rec.model) nextOverrides[role] = formatRoleSpec(chosenProvider, rec.model, rec.effort);
        }
      } else if (chosenProvider !== defaultProvider) {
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
  const firstUseLoading = firstUse === 'loading';
  const firstUseBlocksAutoContinue = firstUseLoading || firstUseActive;
  const lineupWithStatus = effectiveLineup ? { ...effectiveLineup, customized: lineupCustomized } : null;
  const isBusy = busy !== null || scanning;
  const sessionUnavailable = Boolean(guidedSession && !guidedSession.session);

  const matchedProfile = useMemo(
    () => matchSavedProfile(savedProfiles, effectiveLineup),
    [effectiveLineup, savedProfiles],
  );

  const readinessInput = useMemo<SetupReadinessInput>(
    () => ({ workspace, drivers, scan: scanResult, recommended: lineup, configuredProviders }),
    [configuredProviders, drivers, lineup, scanResult, workspace],
  );
  const readiness = workspaceReadiness(readinessInput, effectiveLineup?.roles);
  const canContinue = readiness !== null && readiness.state !== 'blocked';

  const recheck = useCallback(async (): Promise<SetupReadinessInput | null> => {
    let fresh: SetupReadinessInput | null = null;
    await run('scan', async () => {
      const info = await api.getWorkspaceInfo();
      const scanned = await scanRegistry(info.path, true);
      if (!scanned) return;
      setWorkspace(info);
      fresh = { workspace: info, drivers, scan: scanned.scan, recommended: scanned.lineup, configuredProviders };
    });
    return fresh;
  }, [api, configuredProviders, drivers, run, scanRegistry]);

  const handleConfirmLineup = () => {
    if (firstUseBlocksAutoContinue || !effectiveLineup || !canContinue || !workspaceSettled) return;
    void run('continue', async () => {
      if (workspace?.path) await rememberWorkspace(workspace);
      // Standalone setup owns persistence. The workbench saves on acceptance or launch.
      if (firstUse === undefined && api.saveLastUsedLineup) {
        void api.saveLastUsedLineup({
          roles: effectiveLineup.roles,
          model_overrides: effectiveLineup.model_overrides ?? {},
          profile_id: matchedProfile?.id ?? null,
          profile_name: matchedProfile?.name ?? null,
        }).catch(() => {});
      }
      // A hand-changed team is kept by the Blueprint recommendation; an untouched one follows the project size.
      confirmLineup({ ...effectiveLineup, customized: lineupCustomized }, onReady);
    });
  };

  const acceptRecommendedLineup = () => {
    const chosen = lineupWithStatus;
    if (!chosen || !chosen.ready || !canContinue || !workspaceSettled || sessionUnavailable || isBusy) return;
    if (acceptInFlight.current) return;
    acceptInFlight.current = true;
    setAcceptingRecommendation(true);
    setRecommendationError(null);
    setError(null);
    void (async (selected: RecommendedLineup) => {
      try {
        if (workspace?.path) await rememberWorkspace(workspace);
        if (onAcceptRecommendation) {
          await onAcceptRecommendation(selected);
        } else if (typeof api.saveLastUsedLineup === 'function') {
          await api.saveLastUsedLineup({
            roles: selected.roles,
            model_overrides: selected.model_overrides ?? {},
            profile_id: matchedProfile?.id ?? null,
            profile_name: matchedProfile?.name ?? null,
          });
        }
        if (!mounted.current) return;
        autoContinued.current = true;
        confirmLineup(selected, onReady);
      } catch {
        if (mounted.current) setRecommendationError(MESSAGES[locale].guided.m3.lineup.firstUse.failed);
      } finally {
        acceptInFlight.current = false;
        if (mounted.current) setAcceptingRecommendation(false);
      }
    })(chosen);
  };

  const configureManually = () => {
    const chosen = lineupWithStatus;
    if (!chosen || !chosen.ready || !canContinue || !workspaceSettled || sessionUnavailable || isBusy) return;
    if (manualInFlight.current || acceptInFlight.current) return;
    manualInFlight.current = true;
    setRecommendationError(null);
    void (async (selected: RecommendedLineup) => {
      try {
        if (workspace?.path) await rememberWorkspace(workspace);
        if (!mounted.current) return;
        autoContinued.current = true;
        onConfigureManually?.(selected);
        confirmLineup(selected, onReady);
      } catch (failure) {
        if (mounted.current) setError(errorText(failure, locale));
      } finally {
        manualInFlight.current = false;
      }
    })(chosen);
  };

  const readyCount = drivers.filter((driver) => cliEntryReady(entries[driver.id])).length;
  const previousReadyCount = useRef(0);
  useEffect(() => {
    if (readyCount === 0 || previousReadyCount.current === 0) setDetailsOpen(false);
    previousReadyCount.current = readyCount;
  }, [readyCount]);
  const visibleDrivers = filterDrivers(drivers, entries, driverFilter);

  // Until the first load has read the folder (or failed), the check is still running.
  const checking = isBusy || deferredScan !== null || (workspace === null && error === null);
  useEffect(() => {
    onReadiness?.({ input: readinessInput, checking, recheck });
  }, [checking, onReadiness, readinessInput, recheck]);

  // Continue once per request. Only explicit acceptance saves a team before launch.
  useEffect(() => {
    if (!autoContinue) {
      autoContinued.current = false;
      return;
    }
    if (firstUseBlocksAutoContinue) return;
    if (autoContinued.current || readiness?.state !== 'ready' || isBusy || sessionUnavailable || !workspaceSettled) return;
    autoContinued.current = true;
    handleConfirmLineup();
  }, [autoContinue, firstUseBlocksAutoContinue, readiness?.state, isBusy, sessionUnavailable, workspaceSettled]);

  const historyState = workspaceHistoryState(workspace);
  const needsGit = historyState === 'missing' || historyState === 'no-commits';
  const showDrivers = providersOnly || readyCount === 0 || detailsOpen;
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
  const workspaceBusyLabel = busy === 'browse'
    ? copy.browsing
    : busy === 'workspace' || busy === 'create'
      ? copy.switchingFolder
      : busy === 'git'
        ? copy.initializingGit
        : null;
  const wtCopy = MESSAGES[locale].projectDefaults.worktreePresets;
  const hasWorktreeCandidates = Boolean(
    worktreePresets && (worktreePresets.candidates.shared_dirs.length > 0 || worktreePresets.candidates.copy_files.length > 0),
  );
  const hasUnappliedWorktreeCandidates = Boolean(
    worktreePresets && hasWorktreeCandidates && (
      !worktreePresets.explicit
      || worktreePresets.candidates.shared_dirs.some((item) => !worktreePresets.shared_dirs.includes(item))
      || worktreePresets.candidates.copy_files.some((item) => !worktreePresets.copy_files.includes(item))
    ),
  );
  const showWorktreePresetsCard = Boolean(
    !providersOnly && !needsGit && worktreePresets && (
      hasUnappliedWorktreeCandidates || worktreePresets.editable_venv_warnings.length > 0
    ),
  );

  return (
    <BlueprintSetupLanding>
      {!providersOnly && <section className="guided-setup__card">
        <div className="guided-setup__row guided-setup__row--spread guided-setup__row--wrap">
          <h3 className="guided-setup__title">{copy.currentFolder}</h3>
          <button
            type="button"
            className="guided-setup__button guided-setup__button--primary"
            data-primary={primaryTarget === 'workspace' ? 'true' : undefined}
            disabled={isBusy || sessionUnavailable}
            onClick={() => void selectFolder(api.browseWorkspace ? 'browse' : 'workspace')}
          >
            {busy === 'browse' ? copy.browsing : copy.pickFolder}
          </button>
          {createSource && (
            <button type="button" className="guided-setup__button"
              disabled={isBusy || sessionUnavailable || !canCreate}
              onClick={() => void selectFolder('create')}>
              {MESSAGES[locale].unattended.create}
            </button>
          )}
        </div>
        {createSource && <p className="guided-setup__path">
          <strong>{MESSAGES[locale].unattended.create}</strong> · {MESSAGES[locale].unattended.createHint}
        </p>}
        <div className="guided-setup__row">
          <input
            className="guided-setup__input"
            value={pathInput}
            disabled={busy === 'create'}
            aria-label={copy.currentFolder}
            placeholder={copy.pathPlaceholder}
            onChange={(event) => {
              setCreateError(null);
              setPathInput(event.target.value);
            }}
            onKeyDown={(event) => {
              if (event.nativeEvent?.isComposing || event.keyCode === 229) return;
              if (event.key === 'Enter' && !isBusy && !sessionUnavailable && pathInput.trim() !== '') {
                event.preventDefault();
                void selectFolder();
              }
            }}
          />
          {pathPending ? (
            <button
              type="button"
              className="guided-setup__button"
              disabled={isBusy || sessionUnavailable}
              onClick={() => {
                setCreateError(null);
                setPathInput(workspace.path);
              }}
            >
              {copy.resetPath}
            </button>
          ) : null}
          <button
            type="button"
            className="guided-setup__button"
            data-primary={primaryTarget === 'open' ? 'true' : undefined}
            disabled={isBusy || sessionUnavailable || pathInput.trim() === ''}
            onClick={() => void selectFolder()}
          >
            {busy === 'workspace' ? copy.switchingFolder : copy.applyPath}
          </button>
        </div>
        {createError && <p className="guided-setup__error" role="alert">{createError}</p>}
        {pathNote && !workspaceBusyLabel ? <p className="guided-setup__git" data-git={false} role="status">{pathNote}</p> : null}
        {workspaceBusyLabel ? (
          <div className="guided-setup__progress-wrap" role="status" aria-live="polite">
            <div className="guided-setup__progress" aria-hidden="true"><div className="guided-setup__progress-bar" /></div>
            <span className="guided-setup__progress-text">{workspaceBusyLabel}</span>
          </div>
        ) : null}
        {workspaceFeedback ? <p className="guided-setup__done-note" role="status">{workspaceFeedback}</p> : null}
        {workspace ? (
          <p className="guided-setup__git" data-git={historyState === 'ready'}>
            {historyState === 'ready' ? copy.gitReady : historyState === 'no-commits' ? copy.firstCommitMissing : copy.gitMissing}
          </p>
        ) : null}
        {needsGit ? (
          <button type="button" className="guided-setup__button guided-setup__button--primary"
            data-primary={primaryTarget === 'git' ? 'true' : undefined} disabled={isBusy || sessionUnavailable || pathPending}
            onClick={() => void initGit()}>
            {historyState === 'no-commits'
              ? (busy === 'git' ? copy.creatingFirstCommit : copy.createFirstCommit)
              : (busy === 'git' ? copy.initializingGit : copy.initGit)}
          </button>
        ) : null}
        {showWorktreePresetsCard && worktreePresets ? (
          <div className="guided-setup__presets" data-guided-worktree-presets="true">
            <div className="guided-setup__row guided-setup__row--spread guided-setup__row--wrap">
              <span className="guided-setup__role-label">{wtCopy.title}</span>
              {hasUnappliedWorktreeCandidates && typeof api.updateWorktreePresets === 'function' ? (
                <button
                  type="button"
                  className="guided-setup__button"
                  data-guided-apply-worktree-presets="true"
                  disabled={isBusy || sessionUnavailable || pathPending}
                  onClick={() => void applyRecommendedWorktreePresets()}
                >
                  {wtCopy.applyRecommended}
                </button>
              ) : null}
            </div>
            {hasWorktreeCandidates ? (
              <p className="guided-setup__reason">
                {wtCopy.candidatesLabel}{' '}
                {[...worktreePresets.candidates.shared_dirs, ...worktreePresets.candidates.copy_files].join(', ')}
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

      {!providersOnly && readyCount > 0 ? (
        <CliSummaryBar scan={scanResult} scanning={isBusy} onScan={() => void scan(workspace?.path)}
          onOpenDetails={() => setDetailsOpen(true)} detailsOpen={showDrivers}
          onCloseDetails={() => { setDetailsOpen(false); setInstallOpen(null); setPrereqOpen(null); }} />
      ) : null}
      <ProviderTools locale={locale} showDrivers={showDrivers} readyCount={readyCount} total={drivers.length}
        isBusy={isBusy} scanning={scanning || busy === 'load'} onScan={() => void scan(workspace?.path)}
        onSyncModels={typeof api.syncModelCatalog === 'function' ? () => void syncModels() : undefined}
        syncingModels={busy === 'syncModels'}
        onCollapse={() => { setDetailsOpen(false); setInstallOpen(null); setPrereqOpen(null); }} providersOnly={providersOnly}
        driverFilter={driverFilter} setDriverFilter={setDriverFilter}
        envKeys={drivers.flatMap((driver) => driver.env_keys)} present={scanResult ? httpApiKeysPresent : null}
        credentials={onToast && hasCredentialApi(api)
          ? { client: api, onToast, onSaved: () => void scan(workspacePath.current) } : undefined}
        catalogModels={modelCatalog.models}
        configuredProviders={configuredProviders}
        doctorProviders={providersOnly ? configuredProviders?.filter((provider) => !provider.endsWith('_http')) : undefined}
        doctorRole={api.doctorRole?.bind(api)} openCode={openCode} custom={custom}>
            {visibleDrivers.map((driver) => (
              <GuidedDriverRow key={driver.id} locale={locale} driver={driver} entry={entries[driver.id]}
                primary={primaryTarget === 'provider' && driver.id === primaryDriver?.id}
                busy={isBusy} activeAction={busy}
                needsApiKey={pendingApiKeyByDriver[driver.id] ?? null} login={logins[driver.id] ?? null}
                installOpen={installOpen === driver.id}
                installError={installOpen === driver.id || prereqOpen?.driverId === driver.id ? installError : null}
                highlightSignIn={highlightSignIn[driver.id] === true}
                onOpenInstall={() => { setInstallError(null); setPrereqOpen(null); setInstallOpen(driver.id); }}
                onCancelInstall={() => { if (!installInFlight.current) { setInstallOpen(null); setPrereqOpen(null); } }}
                onInstall={() => install(driver)} onLogin={() => void login(driver)}
                prereqs={prereqOffers(entries[driver.id], registryPrereqs, scanPrereqs, installedPrereqs)}
                prereqInstallOpen={prereqOpen?.driverId === driver.id ? prereqOpen.prereqId : null}
                onOpenPrereqInstall={(prereqId) => {
                  setInstallError(null); setInstallOpen(null); setPrereqOpen({ driverId: driver.id, prereqId });
                }}
                onInstallPrereq={(prereqId) => installPrereq(driver.id, prereqId)} />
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
                  <h4 className="guided-setup__title">{MESSAGES[locale].guided.m3.lineup.firstUse.title}</h4>
                  <div className="guided-setup__role-grid-wrap">
                    <table className="guided-setup__role-grid">
                      <thead>
                        <tr>
                          <th scope="col">{MESSAGES[locale].guided.m3.lineup.role}</th>
                          <th scope="col">{MESSAGES[locale].guided.m3.lineup.provider}</th>
                          <th scope="col">{MESSAGES[locale].guided.m3.lineup.model}</th>
                          <th scope="col">{MESSAGES[locale].guided.m3.lineup.effort}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {Object.entries(effectiveLineup.roles).map(([role, provider]) => {
                          const spec = effectiveLineup.model_overrides?.[role];
                          const parsed = spec ? parseRoleSpec(spec, provider) : null;
                          const modelId = parsed?.model ?? '';
                          const modelLabel = modelId
                            ? modelCatalog.models.find((entry) => entry.id === modelId)?.label ?? modelId
                            : MESSAGES[locale].guided.m3.lineup.defaultModel;
                          const effortId = parsed?.effort ?? '';
                          const effortLabel = effortId
                            ? effortDisplayName(effortId, EFFORT_LABELS[effortId] ?? effortId, locale)
                            : MESSAGES[locale].guided.m3.lineup.defaultModel;
                          return (
                            <tr key={role} data-role={role}>
                              <th scope="row">{translateRole(role, locale)}</th>
                              <td>{formatProviderDisplay(parsed?.provider || provider)}</td>
                              <td>{modelLabel}</td>
                              <td>{effortLabel}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                  {recommendationError ? <p className="guided-setup__error" role="alert">{recommendationError}</p> : null}
                  <div className="guided-setup__team-actions">
                    <button type="button" className="guided-setup__button guided-setup__button--primary"
                      data-primary={primaryTarget === 'continue' ? 'true' : undefined}
                      disabled={acceptingRecommendation || isBusy || sessionUnavailable || !workspaceSettled || !canContinue}
                      onClick={acceptRecommendedLineup}>
                      {acceptingRecommendation
                        ? MESSAGES[locale].guided.m3.lineup.firstUse.saving
                        : MESSAGES[locale].guided.m3.lineup.firstUse.accept}
                    </button>
                    <button type="button" className="guided-setup__button"
                      disabled={acceptingRecommendation || isBusy || sessionUnavailable || !workspaceSettled || !canContinue}
                      onClick={configureManually}>
                      {MESSAGES[locale].guided.m3.lineup.firstUse.manual}
                    </button>
                    {continueNote ? <p className="guided-setup__git" data-git={false}>{continueNote}</p> : null}
                  </div>
                </div>
              ) : (
                <>
                  <p className="guided-setup__lineup"><MarkdownInline text={lineupNotes(effectiveLineup, locale)} locale={locale} /></p>
                  {continueLabel === undefined ? <p className="guided-setup__reason">{copy.nextStepNote}</p> : null}
                  <div className="guided-setup__team-actions">
                    <button type="button" className="guided-setup__button guided-setup__button--primary"
                      data-primary={primaryTarget === 'continue' ? 'true' : undefined}
                      disabled={firstUseLoading || isBusy || sessionUnavailable || !workspaceSettled || !canContinue}
                      onClick={handleConfirmLineup}>
                      {continueLabel ?? copy.useLineup}
                    </button>
                    {continueNote ? <p className="guided-setup__git" data-git={false}>{continueNote}</p> : null}
                  </div>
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
      {guidedSession?.error ? <p className="guided-setup__error" role="alert">{errorText(guidedSession.error, locale)}</p> : null}

      {error ? <p className="guided-setup__error" role="alert">{error}</p> : null}
    </BlueprintSetupLanding>
  );
}
