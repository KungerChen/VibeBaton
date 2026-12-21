import { useEffect } from 'react';
import { useLiveClock } from '../../engine/liveClock';
import type { Locale } from '../../i18n/messages';
import {
  formatRemainingPercent, normalizeAccountQuota, normalizeAssistantLocal, normalizeChannelCooldown,
  type AccountQuota,
} from '../../lib/providerQuota';
import type { ProviderQuotaEntry } from '../../types/graph';
import { quotaFreshness, useAssistantStore, type AssistantStore } from './assistantStore';
import { ASSISTANT_STRINGS, formatDollars, formatQuotaRecovery } from './strings';
import type { AssistantQuota, QuotaWindowName } from './types';
import './assistantMetrics.css';

interface QuotaPopoverProps {
  store: AssistantStore;
  locale: Locale;
  provider?: string | null;
  providerLabel?: string | null;
  onSwitchModel?: () => void;
}

type QuotaCopy = (typeof ASSISTANT_STRINGS)[Locale]['quota'];
type AccountWindow = AccountQuota['windows'][number];

function relativeTime(deadline: number, locale: Locale, nowSec: number): string {
  const seconds = Math.max(0, deadline - nowSec);
  const format = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const relative = seconds >= 86400 ? format.format(Math.ceil(seconds / 86400), 'day')
    : seconds >= 3600 ? format.format(Math.ceil(seconds / 3600), 'hour')
      : format.format(Math.ceil(seconds / 60), 'minute');
  return locale === 'zh' ? relative.replace(/^(\d+)(?=\p{L})/u, '$1 ') : relative;
}

function Meter({ label, value, resetAt, locale, copy, nowSec }: {
  label: string; value: number | null; resetAt: number | null; locale: Locale; copy: QuotaCopy; nowSec: number;
}) {
  const percent = value === null ? null : Math.round(Math.max(0, Math.min(100, value)));
  const low = percent !== null && percent <= 25;
  const remaining = percent === null ? formatRemainingPercent(value)
    : copy.remaining.replace('{percent}', String(percent));
  const reset = resetAt != null ? copy.reset.replace('{time}', relativeTime(resetAt, locale, nowSec)) : '';
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-2 whitespace-nowrap tabular-nums text-[var(--muted-foreground)]">
        <span className="truncate">{label}</span>
        <span className="min-w-0 truncate">{reset ? `${remaining} · ${reset}` : remaining}</span>
      </div>
      <div className="h-1 w-full overflow-hidden rounded-full bg-[var(--secondary)]" role="progressbar"
        aria-label={label} aria-valuenow={percent ?? undefined}
        aria-valuetext={percent === null ? undefined : low ? `${copy.low} · ${remaining}` : remaining}>
        <div className="assistant-quota-meter__fill h-full rounded-full" data-low={low || undefined}
          style={{ width: `${percent ?? 0}%` }} />
      </div>
    </div>
  );
}

const byWindow = (a: AccountWindow, b: AccountWindow) => Number(a.window === 'weekly') - Number(b.window === 'weekly');

function accountGroups(quota: AssistantQuota, account: AccountQuota) {
  const groups: Array<{ id: string; windows: AccountWindow[] }> = [];
  for (const group of quota.groups ?? []) {
    if (!group.windows.length) continue;
    const normalized = normalizeAccountQuota({
      provider: account.provider, source: quota.source, groups: [group],
      remaining_percent: null, reset_at: null,
    });
    if (normalized?.windows.length) groups.push({ id: group.id, windows: normalized.windows });
  }
  return groups;
}

function cooldownEntry(quota: AssistantQuota): ProviderQuotaEntry {
  return {
    provider: quota.provider,
    cooldown_until: quota.cooldown_until ?? 0,
    consecutive_429s: 0,
    reset_at: null,
    quota_kind: 'window_cooldown',
    rate_limit_summary: '',
  };
}

export function QuotaPopover({ store, locale, provider, providerLabel, onSwitchModel }: QuotaPopoverProps) {
  const state = useAssistantStore(store);
  const copy = ASSISTANT_STRINGS[locale].quota;
  const entry = provider && Object.hasOwn(state.quotas, provider) ? state.quotas[provider] : undefined;
  const quota = entry?.quota;
  const wallNowSec = Date.now() / 1000;
  const cooldownDeadline = quota?.cooldown_until;
  const liveCooldown = cooldownDeadline != null && Number.isFinite(cooldownDeadline) && cooldownDeadline > wallNowSec;
  // The shared live clock ticks active countdowns; wall time also applies clock jumps on rerender.
  const liveNowSec = useLiveClock(liveCooldown);
  const nowSec = Math.max(liveNowSec, wallNowSec);

  const account = quota ? normalizeAccountQuota(quota) : null;
  const cooldown = quota ? normalizeChannelCooldown(cooldownEntry(quota), nowSec) : null;
  const local = quota?.local_ledger && quota.provider.trim()
    ? normalizeAssistantLocal({ ...quota.local_ledger, provider: quota.provider }) : null;

  const groups = account && quota ? accountGroups(quota, account) : [];
  const legacy = account && !groups.length && !quota?.unlimited
    ? account.windows.find((window) => window.remainingPercent !== null) ?? null : null;
  // Keep the legacy billing-exhausted placeholder when no official account windows exist.
  const legacyBilling = !account && local && !quota?.unlimited && quota?.source === 'local_ledger'
    && quota.remaining_percent === 0 && quota.cooldown_until == null
    ? { remainingPercent: 0, resetAt: null } : null;
  const legacyMeter = legacy ?? legacyBilling;
  // Resolved official API zero snapshots keep the legacy meter-only fallback until a cooldown arrives.
  const showLocal = local && !(legacy && quota?.source === 'official_api' && legacy.remainingPercent === 0
    && quota.cooldown_until == null);
  const cooldownSeconds = cooldown?.until != null ? Math.max(0, Math.ceil(cooldown.until - nowSec)) : 0;
  const low = legacyBilling !== null
    || (account?.windows.some((window) => window.remainingPercent !== null && window.remainingPercent <= 25) ?? false);
  const status = cooldown ? 'cooldown' : quota?.unlimited ? 'unlimited' : low ? 'low' : 'normal';
  const destination = state.connection?.provider === provider ? state.connection?.dataDestination : null;
  useEffect(() => {
    if (provider) void store.reopenQuota(provider);
  }, [provider, store]);

  const nf = new Intl.NumberFormat(locale);
  const notes = [
    quota?.monthly_cost_usd != null ? copy.month.replace('{cost}', formatDollars(quota.monthly_cost_usd, locale)) : '',
    quota?.unlimited ? copy.unlimited : '',
    quota?.requests != null ? copy.requests.replace('{count}', nf.format(quota.requests)) : '',
  ].filter(Boolean).join(' · ');
  const empty = !account && !legacyBilling && !notes && !showLocal && !cooldown;
  const freshness = quotaFreshness(entry);
  const badge = freshness === 'failed_stale' || freshness === 'failed_empty' ? copy.refreshFailed
    : showLocal ? copy.localUsage : '';

  return (
    <div className="assistant-metrics assistant-metrics--quota space-y-3 overflow-y-auto overflow-x-hidden rounded-xl border border-[var(--border)] bg-[var(--card)] p-3.5 text-xs"
      data-status={status} data-freshness={freshness}>
      <div className="flex items-center justify-between gap-2 whitespace-nowrap border-b border-[var(--card-border)] pb-2">
        <div className="min-w-0 truncate font-semibold text-[var(--foreground)]">{quota?.provider_label || providerLabel || provider || copy.label}</div>
        <span className="assistant-quota__badge shrink-0 text-[var(--muted-foreground)]" data-tone={badge === copy.refreshFailed ? 'error' : undefined}>{badge}</span>
      </div>
      <div className="space-y-3">
        {cooldown && <div className="space-y-1">
          <div className="font-medium tabular-nums text-[var(--foreground)]">
            {copy.coolingHeading.replace('{time}', formatQuotaRecovery(cooldownSeconds, locale))}
          </div>
          <div className="text-[var(--muted-foreground)]">{copy.windowLimit}</div>
          {onSwitchModel && <button type="button"
            className="assistant-metrics__ui-button mt-1 w-full cursor-pointer rounded-md border border-[var(--card-border)] bg-[var(--secondary)] px-2.5 py-1.5 font-medium text-[var(--foreground)]"
            onClick={onSwitchModel}>{copy.switchModel}</button>}
        </div>}
        {groups.map((group) => <div key={group.id} className="space-y-2" data-group={group.id}>
          {(groups.length > 1 || group.id !== 'default') && <div className="truncate font-medium text-[var(--foreground)]">{group.id}</div>}
          {[...group.windows].sort(byWindow).map((window) => <Meter key={window.window} locale={locale} copy={copy} nowSec={nowSec}
            label={copy.windows[window.window as QuotaWindowName] ?? window.window}
            value={window.remainingPercent} resetAt={window.resetAt} />)}
        </div>)}
        {legacyMeter && <Meter label={copy.label} value={legacyMeter.remainingPercent} resetAt={legacyMeter.resetAt}
          locale={locale} copy={copy} nowSec={nowSec} />}
        {notes && <div className="truncate tabular-nums text-[var(--muted-foreground)]">{notes}</div>}
        {showLocal && local && <div className="grid grid-cols-3 gap-2 tabular-nums" data-ledger="">
          {([[copy.calls, nf.format(local.calls)],
            [copy.tokens, new Intl.NumberFormat(locale, { notation: 'compact' }).format(local.tokens)],
            [copy.cost, formatDollars(local.estimatedCostUsd, locale)]] as const).map(([label, value]) =>
            <div key={label} className="min-w-0">
              <div className="truncate text-[var(--muted-foreground)]">{label}</div>
              <div className="truncate font-medium text-[var(--foreground)]">{value}</div>
            </div>)}
        </div>}
        {empty && !entry?.loading && <div className="text-[var(--muted-foreground)]">{copy.unavailable}</div>}
      </div>
      <div className="assistant-quota__footer flex items-center justify-between gap-2 whitespace-nowrap border-t border-[var(--card-border)] pt-2 text-[var(--muted-foreground)]">
        <span className="min-w-0 truncate">{destination ? copy.dataDestination.replace('{destination}', destination) : ''}</span>
        {provider && (
          <button type="button" className="assistant-metrics__ui-button assistant-metrics__flat assistant-quota__refresh inline-flex shrink-0 cursor-pointer items-center text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
            aria-label={copy.refresh} title={copy.refresh} aria-busy={entry?.loading || undefined}
            disabled={entry?.loading} onClick={() => { void store.refreshQuota(provider, true); }}>
            <svg className={entry?.loading ? 'assistant-metrics__spinner size-3.5' : 'size-3.5'} viewBox="0 0 16 16"
              fill="none" aria-hidden="true">
              <path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9L13.5 5.7M13.5 2.5v3.2h-3.2"
                stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        )}
      </div>
    </div>
  );
}
