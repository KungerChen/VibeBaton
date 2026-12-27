import { formatUsd } from '../components/inspector/billingFormat';
import type {
  RunLimitKey,
  RunLimitReached,
  RunLimits,
  RunLimitState,
} from '../types/graph';
import { MESSAGES, type Locale } from './messages';

const RUN_LIMIT_KEYS: readonly RunLimitKey[] = [
  'max_invocations',
  'max_model_minutes',
  'max_reported_cost_usd',
];

export function isRunLimitKey(value: unknown): value is RunLimitKey {
  return typeof value === 'string' && RUN_LIMIT_KEYS.includes(value as RunLimitKey);
}

export function formatLimitAmount(key: RunLimitKey, value: number, locale: Locale): string {
  if (!Number.isFinite(value)) return '—';
  if (key === 'max_invocations') return String(value);
  if (key === 'max_model_minutes') return String(Number(value.toFixed(2)));
  return formatUsd(value, locale);
}

export function formatRunLimitsSummary(limits: RunLimits, locale: Locale): string {
  const copy = MESSAGES[locale].guided.limits;
  const values = RUN_LIMIT_KEYS.flatMap((key) => {
    const value = limits[key];
    if (!Number.isFinite(value) || value <= 0) return [];
    if (key === 'max_invocations') return [copy.value.max_invocations(value)];
    const formatted = formatLimitAmount(key, value, locale);
    return [key === 'max_model_minutes'
      ? copy.value.max_model_minutes(formatted)
      : copy.value.max_reported_cost_usd(formatted)];
  });
  return values.length > 0 ? values.join(locale === 'en' ? ' | ' : ' · ') : copy.none;
}

export function limitUsageRows(
  state: RunLimitState | null | undefined,
  locale: Locale,
): { key: RunLimitKey; text: string; unreported?: string }[] {
  if (!state?.limits || !state.usage) return [];
  const copy = MESSAGES[locale].guided.limits;
  return RUN_LIMIT_KEYS.flatMap((key) => {
    const maximum = state.limits?.[key] ?? 0;
    if (!Number.isFinite(maximum) || maximum <= 0) return [];
    const measured = key === 'max_invocations'
      ? state.usage.invocations
      : key === 'max_model_minutes'
        ? state.usage.model_minutes
        : state.usage.reported_cost_usd;
    const used = Number.isFinite(measured) ? formatLimitAmount(key, measured, locale) : '—';
    const max = formatLimitAmount(key, maximum, locale);
    const text = copy.usage[key](used, max);
    return [{
      key,
      text,
      ...(key === 'max_reported_cost_usd' && Number.isFinite(state.usage.unreported_cost_invocations)
        ? { unreported: copy.unreported(state.usage.unreported_cost_invocations) }
        : {}),
    }];
  });
}

export function limitPauseNotice(
  meta: Partial<RunLimitReached> | null | undefined,
  locale: Locale,
): string | null {
  if (!isRunLimitKey(meta?.limit)
    || !Number.isFinite(meta?.limit_value)
    || !Number.isFinite(meta?.measured_value)) return null;
  const key = meta.limit;
  const used = formatLimitAmount(key, meta.measured_value as number, locale);
  const max = formatLimitAmount(key, meta.limit_value as number, locale);
  return MESSAGES[locale].guided.limits.pause[key](used, max);
}

export function resumeAllowanceLabel(
  pause: RunLimitReached,
  projectLimits: RunLimits | null | undefined,
  locale: Locale,
): string {
  const copy = MESSAGES[locale].guided.limits;
  const candidate = projectLimits === null || projectLimits === undefined
    ? pause.limit_value
    : projectLimits[pause.limit];
  const allowance = Number.isFinite(candidate) ? candidate : pause.limit_value;
  if (!Number.isFinite(allowance) || allowance <= 0) return copy.resumeRemoved;
  if (pause.limit === 'max_invocations') return copy.resume.max_invocations(allowance);
  const formatted = formatLimitAmount(pause.limit, allowance, locale);
  return pause.limit === 'max_model_minutes'
    ? copy.resume.max_model_minutes(formatted)
    : copy.resume.max_reported_cost_usd(formatted);
}
