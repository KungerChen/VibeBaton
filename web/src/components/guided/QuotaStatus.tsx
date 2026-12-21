import { formatDurationSec } from '../../engine/liveClock';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import {
  activeCooldowns,
  formatResetClock,
  normalizeChannelCooldown,
  type ChannelCooldown,
  type ProviderQuotaView,
} from '../../lib/providerQuota';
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

export { formatResetClock };

function toProviderQuotaEntry(row: QuotaRowInput): ProviderQuotaEntry {
  const raw = row as Record<string, unknown>;
  return {
    ...raw,
    provider: typeof raw.provider === 'string' ? raw.provider : '',
    rate_limit_summary: typeof raw.rate_limit_summary === 'string' ? raw.rate_limit_summary : '',
  } as ProviderQuotaEntry;
}

function toNormalizedQuota(entry: ChannelCooldown, nowSec: number): NormalizedProviderQuota {
  const billing = entry.kind === 'billing_exhausted';
  return {
    provider: entry.provider,
    displayName: formatProviderDisplay(entry.provider),
    kind: entry.kind,
    targetSec: billing ? null : entry.until,
    remainingSec: billing || entry.until === null ? 0 : Math.max(0, Math.ceil(entry.until - nowSec)),
    summary: entry.summary,
  };
}

/** Return active provider quota entries ordered deterministically by provider name. */
export function activeProviderQuotas(
  quotas: readonly QuotaRowInput[] | null | undefined,
  nowSec: number,
): NormalizedProviderQuota[] {
  const view: ProviderQuotaView = { byProvider: new Map() };
  for (const row of quotas ?? []) {
    const cooldown = normalizeChannelCooldown(toProviderQuotaEntry(row), nowSec);
    if (cooldown) view.byProvider.set(cooldown.provider, { cooldown });
  }
  return activeCooldowns(view).map((entry) => toNormalizedQuota(entry, nowSec));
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
