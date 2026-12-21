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
  const provider = entry.provider.trim();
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
    summary: entry.rate_limit_summary.trim(),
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

export function formatResetClock(epochSec: number, nowSec?: number): string {
  const target = new Date(epochSec * 1000);
  const hh = String(target.getHours()).padStart(2, '0');
  const mm = String(target.getMinutes()).padStart(2, '0');
  const hhmm = `${hh}:${mm}`;
  if (nowSec === undefined) return hhmm;
  const now = new Date(nowSec * 1000);
  const sameDay =
    target.getFullYear() === now.getFullYear()
    && target.getMonth() === now.getMonth()
    && target.getDate() === now.getDate();
  if (sameDay || epochSec - nowSec <= 43_200) return hhmm;
  const mon = String(target.getMonth() + 1).padStart(2, '0');
  const day = String(target.getDate()).padStart(2, '0');
  return `${mon}-${day} ${hhmm}`;
}

export function formatCooldownText(entry: ChannelCooldown, locale: Locale, nowSec: number): string {
  const copy = MESSAGES[locale].guided.quota;
  const name = formatProviderDisplay(entry.provider);
  if (entry.until !== null && entry.until <= nowSec) return '';
  if (entry.kind === 'billing_exhausted') return copy.pillBilling(name);
  if (entry.until === null) return '';
  if (entry.kind === 'reset_window') return copy.pillReset(name, formatResetClock(entry.until, nowSec));

  const total = Math.ceil(entry.until - nowSec);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  const seconds = String(total % 60).padStart(total >= 60 ? 2 : 1, '0');
  const en = locale === 'en';
  const h = hours ? hours + (en ? 'h ' : '小时') : '';
  const m = total >= 60 ? String(minutes).padStart(hours ? 2 : 1, '0') + (en ? 'm ' : '分') : '';
  return copy.pillCooldown(name, h + m + seconds + (en ? 's' : '秒'));
}

export function formatRemainingPercent(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? '—' : Math.round(Math.max(0, Math.min(100, value))) + '%';
}
