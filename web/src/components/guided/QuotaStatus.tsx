import { formatDurationSec } from '../../engine/liveClock';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import {
  activeCooldowns, buildProviderQuotaView, cooldownRemainingSec, formatCountdownLabel, formatResetClock,
  type ChannelCooldown,
} from '../../lib/providerQuota';
import type { ProviderQuotaEntry } from '../../types/graph';

export type QuotaRowInput = ProviderQuotaEntry | Record<string, unknown>;
export type NormalizedQuotaKind = ChannelCooldown['kind'];

export interface NormalizedProviderQuota {
  provider: string;
  displayName: string;
  kind: NormalizedQuotaKind;
  targetSec: number | null;
  remainingSec: number;
  summary: string;
}

export { formatResetClock };

function toNormalizedQuota(entry: ChannelCooldown, nowSec: number): NormalizedProviderQuota {
  const billing = entry.kind === 'billing_exhausted';
  return {
    provider: entry.provider, displayName: formatProviderDisplay(entry.provider),
    kind: entry.kind, targetSec: billing ? null : entry.until,
    remainingSec: cooldownRemainingSec(entry, nowSec),
    summary: entry.summary,
  };
}

/** Return active provider quota entries ordered deterministically by provider name. */
export function activeProviderQuotas(
  quotas: readonly QuotaRowInput[] | null | undefined,
  nowSec: number,
): NormalizedProviderQuota[] {
  const numeric = (value: unknown) => typeof value === 'number' ? value : null;
  const cooldowns = quotas?.map((row): ProviderQuotaEntry => ({
    provider: typeof row.provider === 'string' ? row.provider : '',
    cooldown_until: numeric(row.cooldown_until) ?? 0,
    consecutive_429s: numeric(row.consecutive_429s) ?? 0,
    reset_at: numeric(row.reset_at),
    updated_at: numeric(row.updated_at),
    last_rate_limit_at: numeric(row.last_rate_limit_at),
    quota_kind: typeof row.quota_kind === 'string' ? row.quota_kind : '',
    rate_limit_summary: typeof row.rate_limit_summary === 'string' ? row.rate_limit_summary : '',
  }));
  return activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec })).map(entry => toNormalizedQuota(entry, nowSec));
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
  if (entry.kind === 'reset_window' && entry.targetSec !== null) {
    const remaining = formatDurationSec(entry.remainingSec, locale, true);
    return copy.drawerWaitingReset(entry.displayName, remaining, formatResetClock(entry.targetSec, nowSec));
  }
  return formatCountdownLabel(entry.displayName, entry.remainingSec, locale);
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
