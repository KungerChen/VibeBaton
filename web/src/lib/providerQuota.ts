import { ASSISTANT_STRINGS, formatQuotaRecovery } from '../components/assistant/strings';
import type { QuotaRowInput } from '../components/guided/QuotaStatus';
import { formatLiveDuration } from '../engine/liveClock';
import { MESSAGES, type Locale } from '../i18n/messages';
import { formatProviderDisplay } from '../i18n/presets';
import type { ProviderQuotaEntry } from '../types/graph';

// 三域只按 provider 关联，不得互相推导。账户剩余 0% 不代表渠道冷却，本机用量也不能推算账户余额。
export interface AccountQuota {
  domain: 'account_quota';
  provider: string;
  windows: Array<{ window: string; remainingPercent: number | null; resetAt: number | null }>;
  source: 'official_cli' | 'none';
}

export interface ChannelCooldown {
  domain: 'channel_cooldown';
  provider: string;
  kind: 'billing_exhausted' | 'reset_window' | 'cooldown';
  until: number | null;
  consecutive429s: number;
  summary: string;
}

export interface AssistantLocalUsage {
  domain: 'assistant_local';
  provider: string;
  calls: number;
  tokens: number;
  estimatedCostUsd: number;
}

export interface LedgerLike {
  calls: number;
  tokens: number;
  estimated_cost_usd: number;
  period?: string;
}

interface ProviderDomains {
  account?: AccountQuota;
  cooldown?: ChannelCooldown;
  local?: AssistantLocalUsage;
}

export interface ProviderQuotaView {
  byProvider: Map<string, ProviderDomains>;
}

function finite(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function normalizeChannelCooldown(entry: ProviderQuotaEntry, nowSec: number): ChannelCooldown | null {
  const provider = typeof entry.provider === 'string' ? entry.provider.trim() : '';
  if (!provider) return null;
  const reset = finite(entry.reset_at);
  let until = finite(entry.cooldown_until);
  let kind: ChannelCooldown['kind'] = 'cooldown';
  if (entry.quota_kind === 'billing_exhausted') {
    // 无明确截止时间时，近期余额告警展示一天。展示结束并不表示余额已恢复。
    kind = 'billing_exhausted';
    const updated = finite(entry.updated_at) ?? finite(entry.last_rate_limit_at);
    if (!until && updated !== null) until = updated + 86_400;
  } else if (reset !== null && reset > nowSec) {
    kind = 'reset_window';
    until = reset;
  }
  if (until === null || until <= nowSec) return null;
  return {
    domain: 'channel_cooldown', provider, kind, until,
    consecutive429s: finite(entry.consecutive_429s) ?? 0,
    summary: typeof entry.rate_limit_summary === 'string' ? entry.rate_limit_summary.trim() : '',
  };
}

export function normalizeAccountQuota(raw: unknown): AccountQuota | null {
  if (!record(raw) || typeof raw.provider !== 'string' || raw.source === 'local_ledger') return null;
  const provider = raw.provider.trim();
  if (!provider) return null;
  const windows: AccountQuota['windows'] = [];
  function append(row: Record<string, unknown>, window: string) {
    const remainingPercent = finite(row.remaining_percent);
    const resetAt = finite(row.reset_at);
    if (window && (remainingPercent !== null || resetAt !== null)) {
      windows.push({ window, remainingPercent, resetAt });
    }
  }
  for (const group of Array.isArray(raw.groups) ? raw.groups : []) {
    if (!record(group) || !Array.isArray(group.windows)) continue;
    for (const row of group.windows) {
      if (record(row) && typeof row.window === 'string') append(row, row.window.trim());
    }
  }
  // agy 顶层是最小剩余窗口的摘要，只有缺少明细时才单独展示。
  if (!windows.length) append(raw, typeof raw.window === 'string' ? raw.window.trim() : 'overall');
  if (!windows.length) return null;
  return { domain: 'account_quota', provider, windows, source: raw.source === 'official_cli' ? 'official_cli' : 'none' };
}

export function normalizeAssistantLocal(
  ledger: (LedgerLike & { provider: string }) | null | undefined,
): AssistantLocalUsage | null {
  if (!ledger?.provider?.trim()) return null;
  const { calls, tokens, estimated_cost_usd: estimatedCostUsd } = ledger;
  const values = [calls, tokens, estimatedCostUsd];
  if (!values.every(value => Number.isFinite(value) && value >= 0) || !values.some(value => value > 0)) return null;
  return { domain: 'assistant_local', provider: ledger.provider.trim(), calls, tokens, estimatedCostUsd };
}

/** 时间推进时用同一批原始输入和新的 nowSec 重建快照。 */
export function buildProviderQuotaView(input: {
  cooldowns?: readonly ProviderQuotaEntry[];
  accounts?: readonly unknown[];
  ledgers?: Record<string, LedgerLike>;
  nowSec: number;
}): ProviderQuotaView {
  const byProvider = new Map<string, ProviderDomains>();
  function domains(provider: string): ProviderDomains {
    const existing = byProvider.get(provider);
    if (existing) return existing;
    const row: ProviderDomains = {};
    byProvider.set(provider, row);
    return row;
  }
  for (const raw of input.cooldowns ?? []) {
    const cooldown = normalizeChannelCooldown(raw, input.nowSec);
    if (cooldown) domains(cooldown.provider).cooldown = cooldown;
  }
  for (const raw of input.accounts ?? []) {
    const account = normalizeAccountQuota(raw);
    if (account) domains(account.provider).account = account;
  }
  for (const [provider, ledger] of Object.entries(input.ledgers ?? {})) {
    const local = normalizeAssistantLocal({ ...ledger, provider });
    if (local) domains(local.provider).local = local;
  }
  return { byProvider };
}

export function activeCooldowns(view: ProviderQuotaView): ChannelCooldown[] {
  return Array.from(view.byProvider.values()).flatMap(row => row.cooldown ?? [])
    .sort((a, b) => a.provider.localeCompare(b.provider));
}

export function cooldownProviderSet(quotas: readonly QuotaRowInput[] | null | undefined, nowSec: number): Set<string> {
  const numeric = (value: unknown) => typeof value === 'number' ? value : null;
  const cooldowns = (quotas ?? []).map((row): ProviderQuotaEntry => ({
    provider: typeof row.provider === 'string' ? row.provider : '',
    cooldown_until: numeric(row.cooldown_until) ?? 0,
    consecutive_429s: numeric(row.consecutive_429s) ?? 0,
    reset_at: numeric(row.reset_at),
    updated_at: numeric(row.updated_at),
    last_rate_limit_at: numeric(row.last_rate_limit_at),
    quota_kind: typeof row.quota_kind === 'string' ? row.quota_kind : '',
    rate_limit_summary: typeof row.rate_limit_summary === 'string' ? row.rate_limit_summary : '',
  }));
  return new Set(activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec })).map((entry) => entry.provider));
}

export function formatResetClock(epochSec: number, nowSec?: number): string {
  const target = new Date(epochSec * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  const time = `${pad(target.getHours())}:${pad(target.getMinutes())}`;
  if (nowSec === undefined || epochSec - nowSec <= 43_200
    || target.toDateString() === new Date(nowSec * 1000).toDateString()) return time;
  return `${pad(target.getMonth() + 1)}-${pad(target.getDate())} ${time}`;
}

export function cooldownRemainingSec(entry: ChannelCooldown, nowSec: number): number {
  return entry.kind === 'billing_exhausted' || entry.until === null
    ? 0 : Math.max(0, Math.ceil(entry.until - nowSec));
}

// 三处状态正文沿用助手的英文时钟格式，紧凑标签保留原有的时长格式。
export function formatCountdownLabel(name: string, seconds: number, locale: Locale): string {
  if (locale === 'en') {
    const heading = ASSISTANT_STRINGS.en.quota.coolingHeading.replace('{time}', formatQuotaRecovery(seconds, locale));
    return `${name}: ${heading}`;
  }
  return MESSAGES[locale].guided.quota.pillCooldown(name, formatLiveDuration(seconds, locale));
}

export function formatChannelStatus(entry: ChannelCooldown, locale: Locale, nowSec: number): string {
  if (entry.kind !== 'cooldown') return formatCooldownText(entry, locale, nowSec);
  const seconds = cooldownRemainingSec(entry, nowSec);
  return seconds ? formatCountdownLabel(formatProviderDisplay(entry.provider), seconds, locale) : '';
}

export function formatCooldownText(entry: ChannelCooldown, locale: Locale, nowSec: number): string {
  const copy = MESSAGES[locale].guided.quota;
  const name = formatProviderDisplay(entry.provider);
  if (entry.until !== null && entry.until <= nowSec) return '';
  if (entry.kind === 'billing_exhausted') return copy.pillBilling(name);
  if (entry.until === null) return '';
  if (entry.kind === 'reset_window') return copy.pillReset(name, formatResetClock(entry.until, nowSec));

  return copy.pillCooldown(name, formatLiveDuration(cooldownRemainingSec(entry, nowSec), locale));
}

export function formatRemainingPercent(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? '—' : Math.round(Math.max(0, Math.min(100, value))) + '%';
}
