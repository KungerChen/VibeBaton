import { useEffect } from 'react';
import type { Locale } from '../../i18n/messages';
import { useAssistantStore, useQuotaCooldown, type AssistantStore } from './assistantStore';
import { ASSISTANT_STRINGS, formatDollars, formatQuotaRecovery } from './strings';
import './assistantMetrics.css';

interface QuotaPopoverProps {
  store: AssistantStore;
  locale: Locale;
  provider?: string | null;
  providerLabel?: string | null;
  onSwitchModel?: () => void;
}

function relativeTime(deadline: number, locale: Locale): string {
  const seconds = Math.max(0, deadline - Date.now() / 1000);
  const format = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const relative = seconds >= 86400 ? format.format(Math.ceil(seconds / 86400), 'day')
    : seconds >= 3600 ? format.format(Math.ceil(seconds / 3600), 'hour')
      : format.format(Math.ceil(seconds / 60), 'minute');
  return locale === 'zh' ? relative.replace(/^(\d+)(?=\p{L})/u, '$1 ') : relative;
}

export function QuotaPopover({ store, locale, provider, providerLabel, onSwitchModel }: QuotaPopoverProps) {
  const state = useAssistantStore(store);
  const copy = ASSISTANT_STRINGS[locale].quota;
  const entry = provider && Object.hasOwn(state.quotas, provider) ? state.quotas[provider] : undefined;
  const quota = entry?.quota;
  const cooldown = useQuotaCooldown(quota);
  const rawPercent = quota?.remaining_percent;
  const percent = rawPercent == null || !Number.isFinite(rawPercent)
    ? null : Math.round(Math.max(0, Math.min(100, rawPercent)));
  const status = cooldown > 0 ? 'cooldown' : quota?.unlimited ? 'unlimited'
    : rawPercent != null && Number.isFinite(rawPercent) && rawPercent <= 25 ? 'low' : 'normal';
  const destination = state.connection?.provider === provider ? state.connection?.dataDestination : null;
  const hasEntry = entry !== undefined;
  useEffect(() => {
    if (provider && !hasEntry) void store.refreshQuota(provider);
  }, [provider, hasEntry, store]);

  const remaining = percent == null ? '' : copy.remaining.replace('{percent}', String(percent));
  let heading = remaining;
  let left = quota?.reset_at != null ? copy.reset.replace('{time}', relativeTime(quota.reset_at, locale)) : '';
  let right = quota?.requests != null
    ? copy.requests.replace('{count}', new Intl.NumberFormat(locale).format(quota.requests)) : '';
  if (status === 'cooldown') {
    heading = copy.coolingHeading.replace('{time}', formatQuotaRecovery(cooldown, locale));
    left = copy.windowLimit;
    right = onSwitchModel ? copy.switchHint : '';
  } else if (status === 'unlimited' || (!remaining && quota?.monthly_cost_usd != null)) {
    heading = quota?.monthly_cost_usd != null ? copy.month.replace('{cost}', formatDollars(quota.monthly_cost_usd, locale)) : '';
    if (status === 'unlimited') left = copy.unlimited;
  } else if (!remaining && !left && !right && !entry?.loading && !entry?.error) {
    left = copy.unavailable;
  }
  const sync = entry?.loading ? copy.loading : entry?.error ? copy.syncFailed : quota ? copy.synced : copy.refresh;

  return (
    <div className="assistant-metrics assistant-metrics--quota space-y-3 overflow-y-auto rounded-xl border border-[var(--border)] bg-[var(--card)] p-3.5 text-xs"
      data-status={status}>
      <div className="flex items-center justify-between gap-2 border-b border-[var(--card-border)] pb-2">
        <div className="font-semibold text-[var(--foreground)]">{quota?.provider_label || providerLabel || provider || copy.label}</div>
        <span className="tabular-nums text-[var(--muted-foreground)]">{heading}</span>
      </div>
      <div className="space-y-2">
        {(status === 'normal' || status === 'low') && percent !== null && (
          <div className="h-2 w-full overflow-hidden rounded-full border border-[var(--card-border)] bg-[var(--background)]"
            role="progressbar" aria-label={copy.label} aria-valuenow={percent}
            aria-valuetext={status === 'low' ? `${copy.low} · ${remaining}` : remaining}>
            <div className="assistant-quota-meter__fill h-full rounded-full" style={{ width: `${percent}%` }} />
          </div>
        )}
        <div className="flex items-center justify-between gap-2 tabular-nums text-[var(--muted-foreground)]">
          <span>{left}</span>
          <span>{right}</span>
        </div>
        {status === 'cooldown' && onSwitchModel && (
          <div className="pt-1">
            <button type="button"
              className="assistant-metrics__ui-button w-full cursor-pointer rounded-md border border-[var(--card-border)] bg-[var(--secondary)] px-2.5 py-1.5 font-medium text-[var(--foreground)]"
              onClick={onSwitchModel}>{copy.switchModel}</button>
          </div>
        )}
      </div>
      <div className="flex items-center justify-between gap-2 border-t border-[var(--card-border)] pt-2 text-[var(--muted-foreground)]">
        <span>{destination ? copy.dataDestination.replace('{destination}', destination) : ''}</span>
        {provider && (
          <button type="button" className="assistant-metrics__ui-button assistant-metrics__flat inline-flex shrink-0 cursor-pointer items-center gap-1 text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
            aria-label={copy.refresh} aria-busy={entry?.loading || undefined} title={entry?.error ? copy.failed : undefined}
            disabled={entry?.loading} onClick={() => { void store.refreshQuota(provider, true); }}>
            <span aria-live="polite">{sync}</span>
            <svg className={entry?.loading ? 'assistant-metrics__spinner size-3' : 'size-3'} viewBox="0 0 16 16"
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
