import { useEffect } from 'react';
import type { Locale } from '../../i18n/messages';
import { quotaFreshness, useAssistantStore, useQuotaCooldown, type AssistantStore } from './assistantStore';
import { ASSISTANT_STRINGS, formatDollars, formatQuotaRecovery } from './strings';
import type { QuotaWindow } from './types';
import './assistantMetrics.css';

interface QuotaPopoverProps {
  store: AssistantStore;
  locale: Locale;
  provider?: string | null;
  providerLabel?: string | null;
  onSwitchModel?: () => void;
}

type QuotaCopy = (typeof ASSISTANT_STRINGS)[Locale]['quota'];

function relativeTime(deadline: number, locale: Locale): string {
  const seconds = Math.max(0, deadline - Date.now() / 1000);
  const format = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const relative = seconds >= 86400 ? format.format(Math.ceil(seconds / 86400), 'day')
    : seconds >= 3600 ? format.format(Math.ceil(seconds / 3600), 'hour')
      : format.format(Math.ceil(seconds / 60), 'minute');
  return locale === 'zh' ? relative.replace(/^(\d+)(?=\p{L})/u, '$1 ') : relative;
}

function Meter({ label, value, resetAt, locale, copy }: {
  label: string; value: number; resetAt: number | null; locale: Locale; copy: QuotaCopy;
}) {
  const percent = Math.round(Math.max(0, Math.min(100, value)));
  const low = value <= 25;
  const remaining = copy.remaining.replace('{percent}', String(percent));
  const reset = resetAt != null ? copy.reset.replace('{time}', relativeTime(resetAt, locale)) : '';
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-2 whitespace-nowrap tabular-nums text-[var(--muted-foreground)]">
        <span className="truncate">{label}</span>
        <span className="min-w-0 truncate">{reset ? `${remaining} · ${reset}` : remaining}</span>
      </div>
      <div className="h-1 w-full overflow-hidden rounded-full bg-[var(--secondary)]" role="progressbar"
        aria-label={label} aria-valuenow={percent} aria-valuetext={low ? `${copy.low} · ${remaining}` : remaining}>
        <div className="assistant-quota-meter__fill h-full rounded-full" data-low={low || undefined}
          style={{ width: `${percent}%` }} />
      </div>
    </div>
  );
}

const byWindow = (a: QuotaWindow, b: QuotaWindow) => Number(a.window === 'weekly') - Number(b.window === 'weekly');

export function QuotaPopover({ store, locale, provider, providerLabel, onSwitchModel }: QuotaPopoverProps) {
  const state = useAssistantStore(store);
  const copy = ASSISTANT_STRINGS[locale].quota;
  const entry = provider && Object.hasOwn(state.quotas, provider) ? state.quotas[provider] : undefined;
  const quota = entry?.quota;
  const cooldown = useQuotaCooldown(quota);
  const rawPercent = quota?.remaining_percent;
  const percent = rawPercent != null && Number.isFinite(rawPercent) ? rawPercent : null;
  const groups = (quota?.groups ?? []).filter((group) => group.windows.length > 0);
  const status = cooldown > 0 ? 'cooldown' : quota?.unlimited ? 'unlimited'
    : percent != null && percent <= 25 ? 'low' : 'normal';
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
  const legacy = !groups.length && percent != null && !quota?.unlimited;
  const ledger = quota?.local_ledger;
  const hasLedger = !groups.length && !!ledger
    && (ledger.calls > 0 || ledger.tokens > 0 || ledger.estimated_cost_usd > 0);
  const billingExhaustedLedger = hasLedger && quota?.source === 'local_ledger' && percent === 0 && !quota?.unlimited;
  const showLedger = hasLedger && !notes && (!legacy || billingExhaustedLedger);
  const empty = !groups.length && !legacy && !notes && !showLedger && cooldown <= 0;
  const freshness = quotaFreshness(entry);
  const badge = freshness === 'failed_stale' || freshness === 'failed_empty' ? copy.refreshFailed
    : quota?.probe_timeout ? copy.probeTimeout
      : showLedger ? copy.localUsage : '';

  return (
    <div className="assistant-metrics assistant-metrics--quota space-y-3 overflow-y-auto overflow-x-hidden rounded-xl border border-[var(--border)] bg-[var(--card)] p-3.5 text-xs"
      data-status={status} data-freshness={freshness}>
      <div className="flex items-center justify-between gap-2 whitespace-nowrap border-b border-[var(--card-border)] pb-2">
        <div className="min-w-0 truncate font-semibold text-[var(--foreground)]">{quota?.provider_label || providerLabel || provider || copy.label}</div>
        <span className="assistant-quota__badge shrink-0 text-[var(--muted-foreground)]" data-tone={badge === copy.refreshFailed || badge === copy.probeTimeout ? 'error' : undefined}>{badge}</span>
      </div>
      <div className="space-y-3">
        {cooldown > 0 && <div className="space-y-1">
          <div className="font-medium tabular-nums text-[var(--foreground)]">
            {copy.coolingHeading.replace('{time}', formatQuotaRecovery(cooldown, locale))}
          </div>
          <div className="text-[var(--muted-foreground)]">{copy.windowLimit}</div>
          {onSwitchModel && <button type="button"
            className="assistant-metrics__ui-button mt-1 w-full cursor-pointer rounded-md border border-[var(--card-border)] bg-[var(--secondary)] px-2.5 py-1.5 font-medium text-[var(--foreground)]"
            onClick={onSwitchModel}>{copy.switchModel}</button>}
        </div>}
        {groups.map((group) => <div key={group.id} className="space-y-2" data-group={group.id}>
          {(groups.length > 1 || group.id !== 'default') && <div className="truncate font-medium text-[var(--foreground)]">{group.id}</div>}
          {[...group.windows].sort(byWindow).map((window) => <Meter key={window.window} locale={locale} copy={copy}
            label={copy.windows[window.window]} value={window.remaining_percent} resetAt={window.reset_at} />)}
        </div>)}
        {legacy && percent != null && <Meter label={copy.label} value={percent} resetAt={quota?.reset_at ?? null} locale={locale} copy={copy} />}
        {notes && <div className="truncate tabular-nums text-[var(--muted-foreground)]">{notes}</div>}
        {showLedger && ledger && <div className="grid grid-cols-3 gap-2 tabular-nums" data-ledger="">
          {([[copy.calls, nf.format(ledger.calls)],
            [copy.tokens, new Intl.NumberFormat(locale, { notation: 'compact' }).format(ledger.tokens)],
            [copy.cost, formatDollars(ledger.estimated_cost_usd, locale)]] as const).map(([label, value]) =>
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
