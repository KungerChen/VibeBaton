import { Fragment, useEffect, useId, useRef, useState } from 'react';
import type { Locale } from '../../i18n/messages';
import { useReducedMotion } from '../../lib/motion';
import {
  autoCompactRatio, canCompact, contextPercent, contextWindowTokens, isGenerating, useAssistantStore, useQuotaCooldown,
  type AssistantStore,
} from './assistantStore';
import { CompactSpinner } from './CompactBanner';
import { ASSISTANT_STRINGS, formatDollars, formatQuotaRecovery, formatTokenCount } from './strings';
import './assistantMetrics.css';

interface ContextPopoverProps {
  store: AssistantStore;
  locale: Locale;
  windowTokens?: number | null;
}

const partKeys = ['messages', 'tools', 'system', 'memory'] as const;

export function useAnimatedPercent(percent: number | null): number | null {
  const reduced = useReducedMotion();
  const current = useRef(percent);
  const [shown, setShown] = useState(percent);
  useEffect(() => {
    const from = current.current;
    const update = (value: number | null) => {
      current.current = value;
      setShown(value);
    };
    if (reduced || from === null || percent === null || from === percent || typeof requestAnimationFrame !== 'function') {
      update(percent);
      return;
    }
    const started = performance.now();
    let frame: number;
    const step = (now: number) => {
      const progress = Math.max(0, Math.min(1, (now - started) / 480));
      update(Math.round(from + (percent - from) * (1 - Math.pow(1 - progress, 3))));
      if (progress < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [percent, reduced]);
  return shown;
}

export function ContextPopover({ store, locale, windowTokens }: ContextPopoverProps) {
  const state = useAssistantStore(store);
  const { context: copy, quota: quotaCopy } = ASSISTANT_STRINGS[locale];
  const usage = state.telemetry;
  const window = contextWindowTokens(state, windowTokens);
  const empty = state.messages.length === 0;
  const used = usage?.context_prompt_tokens ?? (empty ? 0 : null);
  const percent = empty ? 0 : contextPercent(used, window);
  const shownPercent = useAnimatedPercent(percent);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const detailsId = useId();
  const provider = state.connection?.provider;
  const quota = provider && Object.hasOwn(state.quotas, provider) ? state.quotas[provider]?.quota : null;
  const cooldown = useQuotaCooldown(quota);
  const threshold = autoCompactRatio(state) * 100;
  const thresholdLabel = copy.automatic.replace('{percent}', String(Math.round(threshold)));
  const isCompacting = state.compactPhase === 'compacting';
  const released = state.compaction?.released_tokens;
  const tokenText = (value?: number | null, keepDecimal = false) => formatTokenCount(value, locale, keepDecimal);
  const costText = (value?: number | null) => formatDollars(value, locale);
  const numberText = (value: number) => new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(value);
  const seconds = (value: number) => value < 1000 ? `${numberText(value)}ms` : `${numberText(value / 1000)}s`;
  const tokenRange = `${tokenText(used, locale === 'zh')} / ${tokenText(window)}`;
  const parts = partKeys.map((part) => {
    const value = usage?.context_parts?.[part];
    return { part, value, share: value != null && Number.isFinite(value) && value > 0 ? value : 0 };
  });
  const estimatedTokens = parts.reduce((total, { share }) => total + share, 0);
  // Use one scale for the ring, legend and bar. Round cumulative boundaries so the parts sum exactly.
  if (estimatedTokens > 0 && used != null) {
    let sum = 0;
    for (const part of parts) {
      const before = Math.round(sum * used / estimatedTokens);
      sum += part.share;
      if (part.value != null) part.value = Math.round(sum * used / estimatedTokens) - before;
    }
  }
  const barPercent = used != null && window != null ? Math.max(0, Math.min(100, used / window * 100)) : 0;
  let compactStatus = thresholdLabel;
  let compactLabel = copy.compact;
  if (cooldown > 0) {
    compactStatus = quotaCopy.cooldown.replace('{time}', formatQuotaRecovery(cooldown, locale));
  } else if (isCompacting) {
    compactStatus = copy.compactingDetail;
    compactLabel = copy.compactingButton;
  } else if (isGenerating(state)) {
    compactStatus = copy.generating;
  } else if (state.compactPhase === 'done') {
    compactStatus = released ? copy.compressedTokens.replace('{tokens}', tokenText(released, locale === 'zh')) : copy.nothingToCompact;
    compactLabel = copy.compacted;
  } else if (state.compactPhase === 'error') compactStatus = copy.failed;

  const cachePercent = usage?.cached_tokens != null && usage.total_input_tokens
    ? Math.min(100, Math.max(0, Math.round(usage.cached_tokens / usage.total_input_tokens * 100))) : null;
  const totalTokens = empty ? 0 : usage?.total_input_tokens != null && usage.output_tokens != null
    ? usage.total_input_tokens + usage.output_tokens : null;
  const detailSummary = [
    totalTokens != null ? `${tokenText(totalTokens)} tok` : '—',
    cachePercent != null && copy.cacheHitShort.replace('{percent}', numberText(cachePercent)),
  ].filter(Boolean).join(' · ');
  const performance = [
    usage?.steps != null && (locale === 'zh' ? `${numberText(usage.steps)} 步` : `Steps ${numberText(usage.steps)}`),
    usage?.model_ms != null && `${copy.modelTime} ${seconds(usage.model_ms)}`,
    usage?.tool_ms != null && `${copy.toolTime} ${seconds(usage.tool_ms)}`,
    usage?.ttft_ms != null && `${copy.ttft} ${seconds(usage.ttft_ms)}`,
    usage?.tps != null && (locale === 'zh' ? `${numberText(usage.tps)} tok/s` : `${numberText(usage.tps)} ${copy.tps.toLowerCase()}`),
    usage?.cache_creation_tokens != null && `${copy.cacheWrite} ${tokenText(usage.cache_creation_tokens)}`,
  ].filter((fact): fact is string => typeof fact === 'string');
  const details = [
    [copy.input, empty ? 0 : usage?.total_input_tokens],
    [copy.cacheRead, empty ? 0 : usage?.cached_tokens],
    [copy.output, empty ? 0 : usage?.output_tokens],
  ] as const;

  const costs = [
    [copy.turn, usage?.turn_cost_usd, usage?.cost_source],
    [copy.session, empty ? 0 : usage?.session_cost_usd, usage?.session_cost_source],
    [copy.total, usage?.total_cost_usd, usage?.total_cost_source],
  ] as const;
  const sources = [
    ['billed', copy.billed],
    ['api_estimate', copy.apiEstimate],
  ] as const;
  const knownCosts = costs.filter(([, value]) => value != null);
  const costNote = [
    ...sources.flatMap(([source, label]) => {
      const labels = knownCosts.filter(([, , costSource]) => costSource === source).map(([title]) => title);
      if (labels.length === 0) return [];
      return [labels.length === knownCosts.length ? label : `${label} (${labels.join(locale === 'zh' ? '、' : ', ')})`];
    }),
    usage?.cache_savings_usd != null && copy.cacheSavings.replace('{cost}', costText(usage.cache_savings_usd)),
  ].filter(Boolean).join(' · ') || (empty ? copy.noUsage : '');

  return (
    <div className="assistant-metrics assistant-metrics--context overflow-y-auto overscroll-contain rounded-xl border border-[var(--border)] bg-[var(--card)] text-xs">
      <div className="space-y-4 p-4">
        <div className="space-y-2.5">
          <div className="flex items-baseline justify-between gap-2">
            <span className="inline-flex items-baseline gap-1.5">
              <span className="text-[var(--muted-foreground)]">{copy.label}</span>
              <span className="text-xl font-semibold tabular-nums text-[var(--foreground)]">{shownPercent == null ? '—' : `${shownPercent}%`}</span>
            </span>
            <span className="tabular-nums text-[var(--muted-foreground)]">{tokenRange}</span>
          </div>
          <div className="relative py-0.5">
            <div className="assistant-context-meter__track flex h-1.5 w-full gap-px overflow-hidden rounded-full border border-[var(--card-border)] bg-[var(--background)]"
              role="progressbar" aria-label={copy.label} aria-valuenow={percent ?? undefined} aria-valuetext={tokenRange}>
              {estimatedTokens > 0 ? parts.map(({ part, share }) => (
                <span key={part} className="assistant-context-meter__part h-full" data-part={part}
                  hidden={share === 0}
                  data-dimming={part === 'messages' && isCompacting}
                  style={{ width: `${share / estimatedTokens * barPercent}%` }} />
              )) : percent !== null && (
                <span className="assistant-context-meter__part h-full" data-part="unknown" style={{ width: `${barPercent}%` }} />
              )}
            </div>
            <span className="assistant-context-meter__tick absolute inset-y-0 w-0.5 rounded-full bg-[var(--warning)]"
              style={{ left: `${threshold}%` }} title={thresholdLabel} />
          </div>
          <dl className="space-y-0.5 pt-0.5 text-[var(--muted-foreground)]"
            title={estimatedTokens > 0 ? copy.partsEstimated : undefined}
            aria-label={estimatedTokens > 0 ? copy.partsEstimated : undefined}>
            {parts.map(({ part, value }) => (
              <div className="flex h-6 items-center justify-between" key={part}>
                <dt className="inline-flex items-center gap-2">
                  <span className="assistant-context-meter__dot size-2 rounded-full" data-part={part} aria-hidden="true" />
                  {copy.parts[part]}
                </dt>
                <dd className="tabular-nums text-[var(--foreground)]">{tokenText(value, locale === 'zh')}</dd>
              </div>
            ))}
          </dl>
          <div className="flex items-center justify-between gap-2 pt-1 text-[var(--muted-foreground)]">
            <span aria-live={cooldown > 0 ? 'off' : 'polite'}>{compactStatus}</span>
            <button type="button"
              className="assistant-metrics__compact assistant-metrics__ui-button inline-flex shrink-0 cursor-pointer items-center justify-center gap-1.5 whitespace-nowrap rounded-md border border-[var(--card-border)] bg-[var(--secondary)] px-2.5 py-1 font-medium text-[var(--secondary-foreground)] hover:opacity-90"
              data-compacting={isCompacting} disabled={!canCompact(state, windowTokens)} onClick={() => { void store.compact(windowTokens); }}>
              {isCompacting && <CompactSpinner />}
              <span>{compactLabel}</span>
            </button>
          </div>
        </div>
        <div className="space-y-2 border-t border-[var(--card-border)] pt-3.5">
          <dl className="grid grid-cols-3 gap-2">
            {costs.map(([label, value]) => (
              <div key={label}>
                <dt className="text-[var(--muted-foreground)]">{label}</dt>
                <dd className="mt-0.5 text-sm font-semibold tabular-nums text-[var(--foreground)]">{costText(value)}</dd>
              </div>
            ))}
          </dl>
          {costNote && <div className="tabular-nums text-[var(--muted-foreground)]">{costNote}</div>}
        </div>
        <div className="border-t border-[var(--card-border)] pt-3.5">
          <button type="button" className="assistant-metrics__flat flex w-full cursor-pointer items-center justify-between gap-2 text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
            aria-expanded={detailsOpen} aria-controls={detailsId} onClick={() => setDetailsOpen((open) => !open)}>
            <span className="inline-flex items-center gap-1.5">
              <svg className="assistant-metrics__chevron size-3 shrink-0" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M6 4l4 4-4 4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
              <span>{copy.details}</span>
            </span>
            <span className="tabular-nums text-[var(--foreground)]" title={cachePercent == null ? undefined : `${copy.cacheHit} ${cachePercent}%`}>
              {detailSummary}
            </span>
          </button>
          <div id={detailsId} className="assistant-metrics__collapse" data-open={detailsOpen} inert={!detailsOpen} aria-hidden={!detailsOpen}>
            <div className="assistant-metrics__collapse-inner">
              <div className="space-y-1.5 pt-2.5 tabular-nums text-[var(--muted-foreground)]">
                <div className="grid grid-cols-3 gap-2">
                  {details.map(([label, value]) => (
                    <div key={label}>{label} <span className="text-[var(--foreground)]">{tokenText(value)}</span></div>
                  ))}
                </div>
                <div className="flex flex-wrap gap-x-2 gap-y-0.5">
                  {performance.length > 0 ? performance.map((fact, index) => (
                    <Fragment key={fact}>
                      {index > 0 && <span aria-hidden="true">·</span>}
                      <span>{fact}</span>
                    </Fragment>
                  )) : <span>{copy.noCallStats}</span>}
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
