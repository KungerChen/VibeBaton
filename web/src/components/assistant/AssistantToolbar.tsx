import './AssistantToolbar.css';
import { useReducedMotion } from '../../lib/motion';
import { useEffect, useId, useLayoutEffect, useRef, useState, type MouseEvent, type RefObject } from 'react';
import { Menu } from '../ui/Menu';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { Popover } from '../ui/Popover';
import { useLiveClock } from '../../engine/liveClock';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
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

function choiceKey(option: Choice) {
  return JSON.stringify([option.channel, option.provider, option.id]);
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
      const modelWindow = (row as AssistantModelOption & { provider_context_windows?: Record<string, number> })
        .provider_context_windows?.[provider] ?? row.context_window;
      const window = modelWindow ? (limit === 128_000 ? modelWindow : Math.min(modelWindow, limit)) : limit;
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

type Popup = 'effort' | 'context' | 'quota';
const widths = { effort: 260, context: 356, quota: 320 } satisfies Record<Popup, number>;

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

// Menu 聚焦选中项时不滚动，这里把它滚进可见区；对话框弹层打开即聚焦，键盘可从 portal 外直接进入。
function revealChecked(node: HTMLElement | null) {
  node?.querySelector?.('[aria-checked="true"]')?.scrollIntoView?.({ block: 'nearest', behavior: 'instant' });
}

function focusSurface(node: HTMLElement | null) {
  node?.closest<HTMLElement>('[role="dialog"]')?.focus({ preventScroll: true });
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
  const cooldowns = Object.values(state.quotas).flatMap((entry) => {
    const quota = entry?.quota;
    return quota ? [{
      provider: quota.provider, cooldown_until: quota.cooldown_until ?? 0, consecutive_429s: 0,
      reset_at: null, quota_kind: 'window_cooldown', rate_limit_summary: '',
    }] : [];
  });
  const rawNowSec = Date.now() / 1000;
  const clockSec = useLiveClock(
    activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec: rawNowSec })).length > 0,
  );
  const nowSec = Math.max(clockSec, rawNowSec);
  const sortContext = {
    cooldownProviders: activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec }))
      .map((entry) => entry.provider),
    nowSec,
  };
  const zh = locale === 'zh';
  const [popup, setPopup] = useState<Popup | null>(null);
  const [pickerKey, setPickerKey] = useState(0);
  const reduced = useReducedMotion();
  const [error, setError] = useState(false);
  const [pending, setPending] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const anchorRef = useRef<HTMLElement | null>(null);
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

  function open(name: Popup | null, anchor = name && trigger(name)) {
    if (name) setPickerKey((value) => value + 1);
    anchorRef.current = anchor || null;
    setPopup(name);
  }

  // Popover 不处理外部点击；弹层已 portal 出工具栏，按标记属性判断是否仍在弹层内。
  useLayoutEffect(() => {
    const doc = root.current?.ownerDocument;
    if (!popup || !doc) return;
    const outside = (event: Event) => {
      const target = event.target as Element | null;
      if (!root.current?.contains(target) && !target?.closest?.('[data-assistant-popup]')) setPopup(null);
    };
    doc.addEventListener('pointerdown', outside, true);
    doc.addEventListener('focusin', outside, true);
    return () => {
      doc.removeEventListener('pointerdown', outside, true);
      doc.removeEventListener('focusin', outside, true);
    };
  }, [popup]);

  useEffect(() => { setPopup(null); setError(false); }, [state.currentWorkspace, connection?.model, provider]);

  async function choose(option: Choice, effort: string | null) {
    if (!controls || disabled || pending) return;
    setError(false);
    setPending(true);
    try {
      await controls.select(option, effort);
      setPopup(null);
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
      'aria-haspopup': name === 'effort' ? 'menu' as const : 'dialog' as const,
      onClick: (event: MouseEvent<HTMLButtonElement>) => {
        setError(false);
        open(popup === name ? null : name, event.currentTarget);
      },
    };
  }
  const locked = disabled || pending;
  const menu = popup === 'effort';
  const Surface = menu ? Menu : Popover;
  const panelWidth = () => root.current?.closest?.('.assistant-panel')?.getBoundingClientRect?.().width ?? Infinity;
  useLayoutEffect(() => {
    if (!modelTriggerRef) return;
    const button = root.current?.querySelector?.<HTMLButtonElement>('.assistant-tools__model') ?? null;
    modelTriggerRef.current = button;
    return () => { if (modelTriggerRef.current === button) modelTriggerRef.current = null; };
  });
  function openModelPicker() {
    setPopup(null);
    setError(false);
    const target = modelTriggerRef?.current ?? root.current?.querySelector?.<HTMLButtonElement>('.assistant-tools__model');
    if (typeof target?.click === 'function') target.click();
    else target?.dispatchEvent?.(new Event('click', { bubbles: true, cancelable: true }));
  }
  function pickModel(value: string) {
    const option = controls?.choices.find((choice) => choiceKey(choice) === value);
    if (!option || isSelected(option, connection)) return;
    void choose(option, option.efforts.includes(currentEffort) ? currentEffort : null);
  }
  const modelOptions: ModelPickerOption[] = (controls?.choices ?? []).map((option) => {
    const forecast = contextPercent(used, option.window);
    const warn = used != null && used >= option.window * autoCompactRatio(state) && !state.activeAnswer && state.compactPhase === 'idle';
    const pct = forecast == null ? '—' : forecast + '%';
    return {
      id: choiceKey(option),
      label: option.label || option.id,
      provider: option.provider,
      model: option.id,
      group: [formatProviderDisplay(option.provider), option.destination].filter(Boolean).join(' · '),
      contextWindow: option.window,
      warning: warn ? '≈' + pct + (zh ? ' · 将触发压缩' : ' · Will compact') : null,
      badge: !warn && forecast != null ? pct : undefined,
    };
  });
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
  return <div ref={root} className="assistant-tools"
    onClickCapture={(event) => {
      if (!popup || (event.target as Element | null)?.closest?.('[data-assistant-popup]')) return;
      setPopup(null);
      setError(false);
    }}>
    <div className="assistant-tools__choices">
      <ModelPicker
        key={pickerKey}
        className="assistant-tools__model"
        options={modelOptions}
        sortContext={sortContext}
        value={selected ? choiceKey(selected) : ''}
        placeholder={copy.model}
        ariaLabel={[copy.model, connection?.model, connection?.dataDestination].filter(Boolean).join(' · ')}
        disabled={disabled || pending || !connection}
        compact
        locale={locale}
        data-assistant-popup="model"
        onChange={pickModel}
      />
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
    {/* 弹层 portal 到 body；标记留在面板内，供 AssistantRoot、AssistantPanel、ComposerGhostInput 按 [data-assistant-popup] 查询。 */}
    {popup && <span className="assistant-tools__popup-mark" data-assistant-popup={popup} />}
    {popup && <Surface key={popup} open anchorRef={anchorRef} onClose={() => setPopup(null)}
      className="assistant-tools__popup" id={id} data-assistant-popup={popup} data-reduced-motion={reduced || undefined}
      aria-label={copy[popup]} aria-busy={pending} style={{ width: Math.min(widths[popup], panelWidth() - 16) }}>
      {menu ? <div className="assistant-tools__list" ref={revealChecked}>
        {selected && <>
          <div className="assistant-tools__rows">
            {effortRows.map((effort) => <button key={effort} type="button" role="menuitemradio"
              aria-checked={effort === currentEffort} tabIndex={effort === currentEffort ? 0 : -1} disabled={locked}
              onClick={() => effort === currentEffort ? setPopup(null) : void choose(selected, effort || null)}>
              <span><MenuMark active={effort === currentEffort} />{effortLabel(effort)}{zh && effort === 'max' && '（Max）'}</span>
              <span>{Object.hasOwn(descriptions, effort) ? descriptions[effort] : null}</span>
            </button>)}
          </div>
          <div className="assistant-tools__hint">{zh ? '循环切换' : 'Cycle effort'}
            <kbd>{/Mac|iPhone|iPad/i.test(globalThis.navigator?.platform ?? '') ? '⌘⇧.' : 'Ctrl+Shift+.'}</kbd>
          </div>
        </>}
        {error && <p role="alert">{copy.failed}</p>}
      </div> : <div className="assistant-tools__dialog" ref={focusSurface}>
        {popup === 'context' ? <ContextPopover store={store} locale={locale} windowTokens={windowTokens ?? undefined} />
          : <QuotaPopover store={store} locale={locale} provider={provider}
            providerLabel={providerLabel} onSwitchModel={() => openModelPicker()} />}
      </div>}
    </Surface>}
  </div>;
}
