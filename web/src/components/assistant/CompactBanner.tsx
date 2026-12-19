import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { Locale } from '../../i18n/messages';
import {
  canCompact, contextPercent, contextWindowTokens, isGenerating, useAssistantStore, useQuotaCooldown, type AssistantStore,
} from './assistantStore';
import { ASSISTANT_STRINGS, formatQuotaRecovery, formatTokenCount } from './strings';
import type { AssistantCompaction } from './types';
import './assistantMetrics.css';

interface CompactBannerProps {
  store: AssistantStore;
  locale: Locale;
  windowTokens?: number | null;
  onLocate: () => void;
  onSwitchModel?: () => void;
}

const SUCCESS_DURATION = 2500;

export function CompactSpinner() {
  return (
    <svg className="assistant-metrics__spinner size-3 shrink-0" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8" r="6" stroke="currentColor" strokeOpacity="0.25" strokeWidth="2" />
      <path d="M14 8a6 6 0 0 0-6-6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}

export function CompactBanner({ store, locale, windowTokens, onLocate, onSwitchModel }: CompactBannerProps) {
  const state = useAssistantStore(store);
  const { compaction, compactPhase } = state;
  const copy = ASSISTANT_STRINGS[locale];
  const provider = state.connection?.provider;
  const quota = provider && Object.hasOwn(state.quotas, provider) ? state.quotas[provider]?.quota : null;
  const cooldown = useQuotaCooldown(quota);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [dismissed, setDismissed] = useState<AssistantCompaction | null>(null);
  const remaining = useRef(SUCCESS_DURATION);
  const paused = hovered || focused || cooldown > 0;

  useEffect(() => { remaining.current = SUCCESS_DURATION; }, [compaction]);
  useEffect(() => {
    if (!compaction || compactPhase !== 'done' || paused || dismissed === compaction) return;
    const started = Date.now();
    const timer = setTimeout(() => setDismissed(compaction), remaining.current);
    return () => {
      clearTimeout(timer);
      remaining.current = Math.max(0, remaining.current - (Date.now() - started));
    };
  }, [compactPhase, compaction, dismissed, paused]);

  const window = contextWindowTokens(state, windowTokens);
  const used = state.telemetry?.context_prompt_tokens;
  const high = window != null && used != null && used / window >= 0.7;
  const usePercent = contextPercent(used, window);
  const released = compaction?.released_tokens;
  const after = compaction?.after_tokens;
  const before = after != null && released != null ? after + released : compaction?.before_tokens;
  const beforePercent = contextPercent(before, window);
  const afterPercent = contextPercent(after, window);
  const hasDivider = !!released && state.dividers.at(-1)?.released_tokens === released;
  let status: 'cooldown' | 'compacting' | 'done' | 'error' | 'high' | 'closed' = 'closed';
  let message = '';
  let label = '';
  let action: (() => void) | undefined;
  let disabled = false;
  if (cooldown > 0) {
    status = 'cooldown';
    message = copy.quota.cooldown.replace('{time}', formatQuotaRecovery(cooldown, locale));
    label = copy.quota.switchModel;
    action = onSwitchModel;
  } else if (compactPhase === 'compacting') {
    status = 'compacting';
    message = copy.context.compactingDetail;
    label = copy.context.compacting;
    disabled = true;
  } else if (compactPhase === 'done' && compaction && dismissed !== compaction) {
    status = 'done';
    const tokens = formatTokenCount(released, locale, locale === 'zh');
    message = released && beforePercent !== null && afterPercent !== null
      ? copy.context.compressed.replace('{tokens}', tokens).replace('{before}', String(beforePercent))
        .replace('{after}', String(afterPercent))
      : released ? copy.context.compressedTokens.replace('{tokens}', tokens) : copy.context.nothingToCompact;
    label = copy.context.locate;
    action = hasDivider ? onLocate : undefined;
  } else if (compactPhase === 'error' || (high && compactPhase !== 'done' && !isGenerating(state))) {
    status = compactPhase === 'error' ? 'error' : 'high';
    message = compactPhase === 'error' ? copy.context.failed : copy.context.high.replace('{percent}', String(usePercent));
    label = copy.context.compact;
    disabled = !canCompact(state, windowTokens);
    action = () => { void store.compact(windowTokens); };
  }

  const open = status !== 'closed';
  const last = useRef({ status, message, label, disabled, showAction: false });
  const current = { status, message, label, disabled, showAction: !!action || status === 'compacting' };
  const display = open ? current : last.current;
  useLayoutEffect(() => {
    if (open) last.current = { status, message, label, disabled, showAction: !!action || status === 'compacting' };
  }, [action, disabled, label, message, open, status]);

  return (
    <div className="assistant-compact-banner assistant-metrics__collapse" data-status={status} data-open={open}
      aria-hidden={!open} inert={!open} onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)} onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false);
      }}>
      <div className="assistant-metrics__collapse-inner">
        <div className="assistant-compact-banner__bar mb-2 overflow-hidden rounded-lg border border-[var(--card-border)] bg-[var(--background)] text-xs"
          data-presentation={display.status}>
          <div className="flex items-center justify-between gap-2 px-3 py-1.5">
            <span className="inline-flex min-w-0 items-center gap-1.5 truncate text-[var(--foreground)]"
              role={status === 'cooldown' ? undefined : 'status'}>
              <span className="assistant-compact-banner__dot size-1.5 shrink-0 rounded-full" aria-hidden="true" />
              <span className="truncate">{display.message}</span>
            </span>
            {display.showAction && (
              <button type="button" className="assistant-metrics__ui-button assistant-compact-banner__action inline-flex shrink-0 cursor-pointer items-center justify-end gap-1.5 font-medium text-[var(--foreground)] hover:underline"
                disabled={display.disabled} onClick={action}>
                {display.status === 'compacting' && <CompactSpinner />}
                <span>{display.label}</span>
              </button>
            )}
          </div>
          {display.status === 'compacting' && (
            <div className="assistant-compact-banner__shimmer-track" aria-hidden="true">
              <div className="assistant-compact-banner__shimmer" />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
