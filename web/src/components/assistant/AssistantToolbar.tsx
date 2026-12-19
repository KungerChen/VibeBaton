import './AssistantToolbar.css';
import { useReducedMotion } from '../../lib/motion';
import { useEffect, useId, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { ContextPopover, useAnimatedPercent } from './ContextPopover';
import { QuotaPopover } from './QuotaPopover';
import { formatCooldown, formatTokenCount } from './strings';
import {
  autoCompactRatio, contextPercent, contextWindowTokens, useAssistantStore, useQuotaCooldown,
  type AssistantConnection, type AssistantStore,
} from './assistantStore';
import type { AssistantConfig, AssistantModelOption, AssistantModelsResponse } from './types';

type Choice = AssistantModelOption & {
  channel: 'api' | 'cli';
  provider: string;
  destination: string;
  window: number;
};

export interface AssistantControls {
  choices: Choice[];
  select(choice: Choice, effort: string | null): Promise<void>;
}

function isSelected(option: Choice, current: AssistantConnection | null) {
  return option.channel === current?.channel && option.provider === current.provider && option.id === current.model;
}

/** Keep the same data destinations and probe prerequisites as the settings picker. */
export function assistantChoices(config: AssistantConfig, options: AssistantModelsResponse, current: AssistantConnection | null) {
  const choices: Choice[] = [];
  function add(channel: Choice['channel'], provider: string, destination: string, models: AssistantModelOption[]) {
    const rows = models.slice();
    if (current?.channel === channel && current.provider === provider && !rows.some((row) => row.id === current.model)) {
      rows.unshift({ id: current.model, label: current.model, efforts: [] });
    }
    for (const row of rows) {
      if (channel === 'api' && !config.probes[destination]?.[row.id]?.plain) continue;
      const limit = config.advanced.context_window_tokens;
      const window = row.context_window ? (limit === 128_000 ? row.context_window : Math.min(row.context_window, limit)) : limit;
      choices.push({ ...row, window, channel, provider, destination: channel === 'api' && URL.canParse(destination)
        ? new URL(destination).hostname : destination });
    }
  }
  if (options.source === 'custom' && config.api.base_url) add('api', 'custom', config.api.base_url, options.models);
  for (const item of options.providers) add('api', item.name, item.base_url ?? '', item.models);
  for (const item of options.clis ?? []) add('cli', item.name, item.tool, item.models);
  return choices;
}

export function withModelLimits(current: AssistantConnection | null, config: AssistantConfig, options: AssistantModelsResponse) {
  if (!current) return null;
  const model = assistantChoices(config, options, current).find((entry) => isSelected(entry, current));
  return { ...current, window_tokens: model?.window ?? config.advanced.context_window_tokens,
    compact_ratio: config.advanced.compact_ratio };
}

type Popup = 'model' | 'effort' | 'context' | 'quota';
const widths = { model: 320, effort: 260, context: 356, quota: 320 };

function Chevron() {
  return <svg width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    <path d="M4.5 6.5L8 10l3.5-3.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
  </svg>;
}

function MenuMark({ active }: { active: boolean }) {
  return <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
    {active && <path d="M3.5 8.5l3 3 6-6.5" stroke="var(--primary)" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />}
  </svg>;
}

interface Props {
  store: AssistantStore;
  controls?: AssistantControls;
  locale: Locale;
  disabled: boolean;
  modelTriggerRef?: RefObject<HTMLButtonElement | null>;
}

export function AssistantToolbar({ store, controls, locale, disabled, modelTriggerRef }: Props) {
  const state = useAssistantStore(store);
  const { connection, telemetry } = state;
  const zh = locale === 'zh';
  const [popup, setPopup] = useState<Popup | null>(null);
  const reduced = useReducedMotion();
  const [lastPopup, setLastPopup] = useState<Popup | null>(null);
  const shown = popup ?? lastPopup;
  useLayoutEffect(() => {
    if (popup || reduced) {
      setLastPopup(popup);
    } else if (lastPopup) {
      const timer = setTimeout(() => setLastPopup(null), 120);
      return () => clearTimeout(timer);
    }
  }, [popup, reduced, lastPopup]);
  const [error, setError] = useState(false);
  const [pending, setPending] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const id = useId();
  const selected = controls?.choices.find((option) => isSelected(option, connection));
  const provider = connection?.provider ?? '';
  const quota = state.quotas[provider]?.quota;
  const providerLabel = quota?.provider_label || formatProviderDisplay(provider);
  const seconds = useQuotaCooldown(quota);
  const remaining = quota?.remaining_percent;
  const low = remaining != null && remaining <= 25;
  const windowTokens = contextWindowTokens(state);
  const used = telemetry?.context_prompt_tokens ?? (state.messages.length === 0 ? 0 : null);
  const percent = state.messages.length === 0 ? 0 : contextPercent(used, windowTokens);
  const shownPercent = useAnimatedPercent(percent);
  const compacting = state.compactPhase === 'compacting';
  const quotaLabel = seconds > 0 ? formatCooldown(seconds) : quota?.unlimited && quota.monthly_cost_usd != null
    ? '$' + Number(quota.monthly_cost_usd.toFixed(2)) : remaining == null ? '—' : Math.round(remaining) + '%';
  const usageLabel = percent == null ? '—' : percent + '%';
  const copy = zh
    ? { model: '选择模型', effort: '思考强度', context: '上下文与费用', quota: '订阅额度', default: '默认', failed: '切换失败，请重试' }
    : { model: 'Select model', effort: 'Reasoning', context: 'Context and cost', quota: 'Quota', default: 'Default', failed: 'Could not switch. Retry.' };
  const effortNames = MESSAGES[locale].settings.effortNames as Record<string, string>;
  const effortLabel = (name: string) => {
    if (!name) return copy.default;
    if (name === 'none') return zh ? '关闭' : 'None';
    return Object.hasOwn(effortNames, name) ? effortNames[name] : name;
  };
  const descriptions: Record<string, string> = zh
    ? { '': '由模型决定', low: '更快，适合简单查询', medium: '均衡', high: '更深入，耗时与费用更高',
        none: 'None', minimal: 'Minimal', xhigh: 'XHigh', max: '适合复杂推理', ultra: 'Ultra' }
    : { '': 'Model decides', low: 'Faster for simple queries', medium: 'Balanced', high: 'More time and cost', max: 'For complex reasoning' };
  const currentEffort = connection?.effort ?? '';
  // Keep the provider's order, including model-specific options and an explicit 'none'.
  const effortRows = [...new Set(['', ...(selected?.efforts ?? [])])];
  const hasEffortChoice = !!selected && (effortRows.length > 1 || !!currentEffort);
  const level = !currentEffort ? 0 : currentEffort === 'medium' ? 2
    : ['high', 'xhigh', 'max', 'ultra'].includes(currentEffort) ? 3 : 1;
  const trigger = (name: Popup) => root.current?.querySelector?.<HTMLButtonElement>('[data-assistant-control="' + name + '"]');

  function close(restore = true) {
    setPopup(null);
    if (restore && popup) trigger(popup)?.focus({ preventScroll: true });
  }

  useLayoutEffect(() => {
    const box = panel.current;
    const anchor = popup && trigger(popup);
    const card = root.current?.closest?.('.assistant-panel__composer-card');
    if (!popup || !box || !anchor || !card) return;
    function align() {
      if (!card || !anchor || !popup || !box || !card.getBoundingClientRect) return;
      const frame = card.getBoundingClientRect();
      const outer = card.closest('.assistant-panel')?.getBoundingClientRect();
      if (!outer) return;
      const menu = popup === 'model' || popup === 'effort';
      const at = menu ? anchor.getBoundingClientRect() : frame;
      const width = Math.min(outer.width - 16, widths[popup]);
      const desired = menu ? at.left : at.right - width;
      const left = Math.max(outer.left + 8, Math.min(desired, outer.right - 8 - width));
      // The card is the containing block. Clamp to the panel's inner edges, including on resize.
      box.style.width = width + 'px';
      box.style.left = left - frame.left - card.clientLeft + 'px';
      box.style.bottom = frame.bottom - card.clientTop - at.top + 6 + 'px';
      box.style.maxHeight = Math.min(480, Math.max(0, at.top - outer.top - 14)) + 'px';
    }
    align();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(align);
    observer?.observe(card);
    if (root.current) observer?.observe(root.current);
    const assistant = card.closest('.assistant-panel');
    if (assistant) observer?.observe(assistant);
    const first = box.querySelector?.<HTMLElement>('[aria-checked="true"]') ?? box;
    first.focus({ preventScroll: true });
    first.scrollIntoView?.({ block: 'nearest', behavior: 'instant' });
    const doc = box.ownerDocument;
    const outside = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) setPopup(null);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      event.stopPropagation();
      setPopup(null);
      anchor.focus({ preventScroll: true });
    };
    doc.addEventListener('pointerdown', outside, true);
    doc.addEventListener('focusin', outside, true);
    doc.addEventListener('keydown', escape, true);
    return () => {
      observer?.disconnect();
      doc.removeEventListener('pointerdown', outside, true);
      doc.removeEventListener('focusin', outside, true);
      doc.removeEventListener('keydown', escape, true);
    };
  }, [popup]);

  useEffect(() => { setPopup(null); setError(false); }, [state.currentWorkspace, connection?.model, provider]);

  async function choose(option: Choice, effort: string | null) {
    if (!controls || disabled || pending) return;
    setError(false);
    setPending(true);
    try {
      await controls.select(option, effort);
      close();
    } catch {
      setError(true);
    } finally {
      setPending(false);
    }
  }

  function button(name: Popup, title: string) {
    return {
      type: 'button' as const, title, 'aria-label': title, 'data-assistant-control': name,
      'aria-expanded': popup === name, 'aria-controls': popup === name ? id : undefined,
      'aria-haspopup': name === 'model' || name === 'effort' ? 'menu' as const : 'dialog' as const,
      onClick: () => { setError(false); setPopup(popup === name ? null : name); },
    };
  }
  const locked = disabled || pending;
  const menu = shown === 'model' || shown === 'effort';
  useEffect(() => {
    const doc = root.current?.ownerDocument;
    function cycle(event: KeyboardEvent) {
      if (!selected || locked || !hasEffortChoice || event.isComposing || event.repeat || event.defaultPrevented
          || !(event.ctrlKey || event.metaKey) || !event.shiftKey || event.code !== 'Period') return;
      event.preventDefault();
      const next = effortRows[(effortRows.indexOf(currentEffort) + 1) % effortRows.length];
      void choose(selected, next || null);
    }
    doc?.addEventListener('keydown', cycle);
    return () => doc?.removeEventListener('keydown', cycle);
  });
  const contextTitle = copy.context + ' · ' + usageLabel + ' · ' + formatTokenCount(used, locale, true)
    + ' / ' + formatTokenCount(windowTokens, locale);
  return <div ref={root} className="assistant-tools">
    <div className="assistant-tools__choices">
      <button {...button('model', [copy.model, connection?.model, connection?.dataDestination].filter(Boolean).join(' · '))}
        className="assistant-tools__model" ref={modelTriggerRef} disabled={disabled || !connection}>
        <span>{connection?.model ?? copy.model}</span><Chevron />
      </button>
      <button {...button('effort', copy.effort + ' · ' + effortLabel(currentEffort))}
        className="assistant-tools__effort" disabled={disabled || !hasEffortChoice}>
        <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <rect x="2.5" y="10" width="2.2" height="3.5" rx=".6" opacity=".9" />
          <rect x="6.9" y="6.5" width="2.2" height="7" rx=".6" opacity={level >= 2 ? .9 : !level ? .55 : .25} />
          <rect x="11.3" y="3" width="2.2" height="10.5" rx=".6" opacity={level === 3 ? .9 : !level ? .55 : .25} />
        </svg>
        <span>{zh ? '思考' + (currentEffort ? '·' + effortLabel(currentEffort) : '') : currentEffort ? effortLabel(currentEffort) : 'Think'}</span>
        <Chevron />
      </button>
    </div>
    <div className="assistant-tools__meters">
      <button {...button('context', contextTitle)} data-alert={(percent ?? 0) >= 70 || undefined} data-compacting={compacting || undefined}>
        <svg width="14" height="14" viewBox="0 0 20 20" fill="none" strokeWidth="2.5" aria-hidden="true">
          <circle cx="10" cy="10" r="7" stroke="var(--muted-foreground)" opacity=".28" />
          <circle className="assistant-tools__arc" cx="10" cy="10" r="7" transform="rotate(-90 10 10)"
            stroke="currentColor" strokeLinecap="round" strokeDasharray="43.98"
            strokeDashoffset={Math.PI * 14 * (1 - (percent ?? 0) / 100)} />
        </svg>
        <span>{shownPercent === null ? '—' : shownPercent + '%'}</span>
      </button>
      <button {...button('quota', [providerLabel, copy.quota, quotaLabel].filter(Boolean).join(' · '))}
        disabled={!provider} data-alert={low || undefined} data-unlimited={quota?.unlimited || undefined}
        data-cooling={seconds > 0 || undefined}>
        {seconds > 0 ? <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <circle cx="8" cy="8" r="6" stroke="currentColor" strokeWidth="1.4" />
          <path d="M8 4.5V8l2.5 1.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg> : !quota?.unlimited && <span className="assistant-tools__gauge" aria-hidden="true">
          <span style={{ height: (remaining ?? 0) + '%' }} />
        </span>}
        <span>{quotaLabel}</span>
      </button>
    </div>
    {shown && <div key={shown} className="assistant-tools__popup" id={id} ref={panel} role={menu ? 'menu' : 'dialog'}
      data-assistant-popup={popup ?? undefined} inert={!popup} aria-hidden={!popup} aria-label={copy[shown]} tabIndex={-1} aria-busy={pending}
      onKeyDown={(event) => {
        if (!menu || !['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
        const rows = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]:not(:disabled)'));
        if (!rows.length) return;
        event.preventDefault();
        const current = rows.indexOf(event.target as HTMLButtonElement);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1 : current + (event.key === 'ArrowUp' ? -1 : 1);
        rows[(next + rows.length) % rows.length].focus();
      }}>
      {menu && <div className="assistant-tools__list">
        {shown === 'model' ? <>
          <div className="assistant-tools__privacy">{zh ? '数据发送至 ' : 'Data sent to '}{connection?.dataDestination || providerLabel}</div>
          <div className="assistant-tools__rows">
            {controls?.choices.map((option) => {
              const active = isSelected(option, connection);
              const forecast = contextPercent(used, option.window);
              const warn = used != null && used >= option.window * autoCompactRatio(state) && !state.activeAnswer && state.compactPhase === 'idle';
              const label = formatProviderDisplay(option.provider) + ' · ' + option.destination;
              const pct = forecast == null ? '—' : forecast + '%';
              return <button type="button" role="menuitemradio" aria-checked={active} disabled={locked}
                title={label} aria-label={option.id + ' · ' + label}
                key={JSON.stringify([option.channel, option.provider, option.id])} tabIndex={active ? 0 : -1}
                onClick={() => active ? close() : void choose(option, option.efforts.includes(currentEffort) ? currentEffort : null)}>
                <span><MenuMark active={active} /><span>{option.id}</span></span>
                <span data-warning={warn || undefined}>{warn ? '≈' + pct + (zh ? ' · 将触发压缩' : ' · Will compact')
                  : formatTokenCount(option.window, locale) + ' · ' + pct}</span>
              </button>;
            })}
          </div>
          <div className="assistant-tools__hint">{zh ? '切换模型会使当前缓存失效' : 'Switching models invalidates the current cache'}</div>
        </> : selected && <>
          <div className="assistant-tools__rows">
            {effortRows.map((effort) => <button key={effort} type="button" role="menuitemradio"
              aria-checked={effort === currentEffort} tabIndex={effort === currentEffort ? 0 : -1} disabled={locked}
              onClick={() => effort === currentEffort ? close() : void choose(selected, effort || null)}>
              <span><MenuMark active={effort === currentEffort} />{effortLabel(effort)}{zh && effort === 'max' && '（Max）'}</span>
              <span>{Object.hasOwn(descriptions, effort) ? descriptions[effort] : null}</span>
            </button>)}
          </div>
          <div className="assistant-tools__hint">{zh ? '循环切换' : 'Cycle effort'}
            <kbd>{/Mac|iPhone|iPad/i.test(globalThis.navigator?.platform ?? '') ? '⌘⇧.' : 'Ctrl+Shift+.'}</kbd>
          </div>
        </>}
        {error && <p role="alert">{copy.failed}</p>}
      </div>}
      {shown === 'context' && <ContextPopover store={store} locale={locale} windowTokens={windowTokens ?? undefined} />}
      {shown === 'quota' && <QuotaPopover store={store} locale={locale} provider={provider}
        providerLabel={providerLabel} onSwitchModel={() => setPopup('model')} />}
    </div>}
  </div>;
}
