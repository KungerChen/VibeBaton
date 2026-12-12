import { formatDurationSec } from '../../engine/liveClock';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import type { ProviderQuotaEntry } from '../../types/graph';

export type QuotaRowInput = Record<string, unknown> | ProviderQuotaEntry;

export type NormalizedQuotaKind = 'billing_exhausted' | 'reset_window' | 'cooldown';

export interface NormalizedProviderQuota {
  provider: string;
  displayName: string;
  kind: NormalizedQuotaKind;
  targetSec: number | null;
  remainingSec: number;
  summary: string;
}

const BILLING_VISIBILITY_SEC = 86_400;

function readFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/** Local 24-hour clock for a quota reset timestamp, adding MM-DD when > 12h on another day. */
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

/** Return active provider quota entries ordered deterministically by provider name. */
export function activeProviderQuotas(
  quotas: readonly QuotaRowInput[] | null | undefined,
  nowSec: number,
): NormalizedProviderQuota[] {
  if (!quotas || quotas.length === 0) return [];
  const active: NormalizedProviderQuota[] = [];
  for (const rawRow of quotas) {
    const row = rawRow as Record<string, unknown>;
    const provider = typeof row.provider === 'string' ? row.provider.trim() : '';
    if (!provider) continue;
    const quotaKind = typeof row.quota_kind === 'string' ? row.quota_kind : 'unknown';
    const cooldownUntil = readFiniteNumber(row.cooldown_until) ?? 0;
    const resetAt = readFiniteNumber(row.reset_at);
    const lastRateLimitAt = readFiniteNumber(row.updated_at) ?? readFiniteNumber(row.last_rate_limit_at);
    const summary = typeof row.rate_limit_summary === 'string' ? row.rate_limit_summary.trim() : '';
    const displayName = formatProviderDisplay(provider);

    if (quotaKind === 'billing_exhausted') {
      const recentlyHit = lastRateLimitAt !== null && nowSec - lastRateLimitAt < BILLING_VISIBILITY_SEC;
      if (cooldownUntil > nowSec || recentlyHit) {
        active.push({
          provider,
          displayName,
          kind: 'billing_exhausted',
          targetSec: null,
          remainingSec: 0,
          summary,
        });
      }
      continue;
    }

    if (resetAt !== null && resetAt > nowSec) {
      active.push({
        provider,
        displayName,
        kind: 'reset_window',
        targetSec: resetAt,
        remainingSec: Math.max(0, Math.ceil(resetAt - nowSec)),
        summary,
      });
      continue;
    }

    if (cooldownUntil > nowSec) {
      active.push({
        provider,
        displayName,
        kind: 'cooldown',
        targetSec: cooldownUntil,
        remainingSec: Math.max(0, Math.ceil(cooldownUntil - nowSec)),
        summary,
      });
    }
  }
  active.sort((a, b) => a.provider.localeCompare(b.provider));
  return active;
}

export function formatQuotaPillText(entry: NormalizedProviderQuota, locale: Locale, nowSec: number): string {
  const copy = MESSAGES[locale].guided.quota;
  if (entry.kind === 'billing_exhausted') {
    return copy.pillBilling(entry.displayName);
  }
  if (entry.kind === 'reset_window' && entry.targetSec !== null) {
    return copy.pillReset(entry.displayName, formatResetClock(entry.targetSec, nowSec));
  }
  return copy.pillCooldown(entry.displayName, formatDurationSec(entry.remainingSec, locale, true));
}

export function formatQuotaDrawerText(entry: NormalizedProviderQuota, locale: Locale, nowSec: number): string {
  const copy = MESSAGES[locale].guided.quota;
  if (entry.kind === 'billing_exhausted') {
    return copy.drawerBilling(entry.displayName);
  }
  const remaining = formatDurationSec(entry.remainingSec, locale, true);
  if (entry.kind === 'reset_window' && entry.targetSec !== null) {
    return copy.drawerWaitingReset(entry.displayName, remaining, formatResetClock(entry.targetSec, nowSec));
  }
  return copy.drawerCooldown(entry.displayName, remaining);
}

export interface QuotaStatusSectionProps {
  locale: Locale;
  quotas?: readonly QuotaRowInput[] | null;
  nowSec: number;
}

export function QuotaStatusSection({ locale, quotas, nowSec }: QuotaStatusSectionProps) {
  const active = activeProviderQuotas(quotas, nowSec);
  if (active.length === 0) return null;
  const copy = MESSAGES[locale].guided.quota;

  return (
    <section className="context-drawer__section context-drawer__quota-section" data-section="provider-quotas">
      <h3>{copy.sectionTitle}</h3>
      <ul className="context-drawer__rows">
        {active.map((entry) => {
          const text = formatQuotaDrawerText(entry, locale, nowSec);
          const badge = entry.kind === 'billing_exhausted'
            ? copy.pillBilling(entry.displayName)
            : entry.kind === 'reset_window' && entry.targetSec !== null
              ? formatResetClock(entry.targetSec, nowSec)
              : formatDurationSec(entry.remainingSec, locale, true);
          return (
            <li
              key={entry.provider}
              className="context-drawer__row context-drawer__quota-row"
              data-provider={entry.provider}
              data-quota-kind={entry.kind}
              title={entry.summary || undefined}
            >
              <div className="context-drawer__row-main">
                <span>{text}</span>
                {entry.summary ? <span className="context-drawer__meta">{entry.summary}</span> : null}
              </div>
              <span className="context-drawer__row-value context-drawer__quota-badge">{badge}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
