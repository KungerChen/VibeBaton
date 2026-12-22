/**
 * 统一模型选择器：Popover 内的可搜索 listbox，按渠道分组并显示该渠道自己的上下文窗口。
 * 自动选择发出空串；自定义模型取搜索框文本。禁用项可被方向键访问并显示原因，但点击和 Enter 都不会选中。
 * Escape 交给浮层栈关闭并回焦触发器。
 */
import { Fragment, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { useI18n } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { Popover } from './Popover';
import { classifyOption, sortModelPickerOptions, type ModelPickerSortContext } from './modelPickerSort';
import './ModelPicker.css';

export interface ModelPickerOption {
  id: string;
  label: string;
  provider: string;
  model: string;
  effort?: string;
  speed?: string;
  contextWindow?: number | null;
  provider_context_windows?: Readonly<Record<string, number>>;
  group?: string;
  /** 分组标题右侧的次要说明，例如数据发送到哪里。 */
  groupDetail?: string;
  badge?: string;
  disabledReason?: string | null;
  warning?: string | null;
}

export interface ModelPickerProps {
  options: readonly ModelPickerOption[];
  sortContext?: ModelPickerSortContext;
  value: string;
  onChange: (value: string, option?: ModelPickerOption) => void;
  getOptionDisabledReason?: (option: ModelPickerOption) => string | null;
  placeholder?: string;
  ariaLabel?: string;
  disabled?: boolean;
  allowAuto?: boolean;
  autoLabel?: string;
  allowCustom?: boolean;
  customPlaceholder?: string;
  locale?: Locale;
  id?: string;
  className?: string;
  compact?: boolean;
  'data-assistant-popup'?: string;
}

type Row =
  | { kind: 'auto'; key: string; label: string }
  | { kind: 'option'; key: string; option: ModelPickerOption; reason: string | null; hint: string | null }
  | { kind: 'custom'; key: string; label: string; value: string };

/** 渠道隔离的上下文窗口：同一模型 ID 在不同渠道可以不同。 */
export function optionContextWindow(option: ModelPickerOption): number | null {
  return option.provider_context_windows?.[option.provider] ?? option.contextWindow ?? null;
}

export function formatWindow(tokens: number | null): string | null {
  if (!tokens || !Number.isFinite(tokens) || tokens <= 0) return null;
  if (tokens >= 1_000_000) return `${Number((tokens / 1_000_000).toFixed(1))}M`;
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}K`;
  return String(tokens);
}

let activeDismiss: (() => void) | null = null;

function focusOnMount(node: HTMLInputElement | null) {
  node?.focus();
}

export function ModelPicker({
  options, sortContext, value, onChange, getOptionDisabledReason, placeholder, ariaLabel, disabled, allowAuto,
  autoLabel, allowCustom, customPlaceholder, locale, id, className = '', compact,
  'data-assistant-popup': assistantPopup,
}: ModelPickerProps) {
  const context = useI18n();
  const copy = MESSAGES[locale ?? context.locale].modelPicker;
  const baseId = useId();
  const listId = `${baseId}-list`;
  const triggerRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);

  const selected = options.find(option => option.id === value);
  const triggerText = selected?.label
    ?? (value ? value : allowAuto ? autoLabel ?? copy.auto : placeholder ?? copy.placeholder);

  const rows = useMemo<Row[]>(() => {
    const needle = query.trim().toLowerCase();
    const result: Row[] = [];
    if (allowAuto && !needle) result.push({ kind: 'auto', key: 'auto', label: autoLabel ?? copy.auto });
    const matches = !needle ? options : options.filter(option => {
      const haystack = [option.label, option.model, option.provider, formatProviderDisplay(option.provider), option.effort, option.group, option.groupDetail]
        .filter(Boolean).join(' ').toLowerCase();
      return haystack.includes(needle);
    });
    for (const option of sortModelPickerOptions(matches, sortContext)) {
      const reason = getOptionDisabledReason?.(option) || option.disabledReason || null;
      const hint = sortContext && !reason ? classifyOption(option, sortContext).hint : null;
      result.push({ kind: 'option', key: `option-${option.id}`, option, reason, hint: hint && copy[hint] });
    }
    const custom = query.trim();
    if (allowCustom && custom && !options.some(option => option.model === custom || option.id === custom)) {
      result.push({ kind: 'custom', key: 'custom', label: copy.custom(custom), value: custom });
    }
    return result;
  }, [query, options, sortContext, allowAuto, allowCustom, autoLabel, copy, getOptionDisabledReason]);

  const activeIndex = Math.min(active, rows.length - 1);
  const activeId = activeIndex >= 0 ? `${baseId}-${rows[activeIndex].key}` : undefined;
  useEffect(() => {
    if (open && activeId) document.getElementById?.(activeId)?.scrollIntoView?.({ block: 'nearest' });
  }, [open, activeId]);

  function show() {
    if (activeDismiss && activeDismiss !== dismiss) activeDismiss();
    activeDismiss = dismiss;
    const current = rows.findIndex(row => row.kind === 'option' ? row.option.id === value : row.kind === 'auto' && !value);
    setActive(Math.max(0, current));
    setOpen(true);
  }

  function dismiss() {
    if (activeDismiss === dismiss) activeDismiss = null;
    setOpen(false);
    setQuery('');
  }

  useEffect(() => {
    if (!open) return;
    function onPointerDown(event: Event) {
      const target = event.target as Node | null;
      const popover = searchRef.current?.parentElement;
      if (target && (triggerRef.current?.contains(target) || popover?.contains(target))) return;
      dismiss();
    }
    document.addEventListener?.('pointerdown', onPointerDown, true);
    return () => {
      document.removeEventListener?.('pointerdown', onPointerDown, true);
      if (activeDismiss === dismiss) activeDismiss = null;
    };
  }, [open]);

  function close() {
    dismiss();
    triggerRef.current?.focus();
  }

  function choose(row: Row | undefined) {
    if (!row || (row.kind === 'option' && row.reason)) return;
    if (row.kind === 'auto') onChange('');
    else if (row.kind === 'custom') onChange(row.value);
    else onChange(row.option.id, row.option);
    close();
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    const last = rows.length - 1;
    const moves: Record<string, number> = {
      ArrowDown: activeIndex >= last ? 0 : activeIndex + 1,
      ArrowUp: activeIndex <= 0 ? last : activeIndex - 1,
      Home: 0,
      End: last,
    };
    if (event.key in moves) {
      event.preventDefault();
      setActive(Math.max(0, moves[event.key]));
    } else if (event.key === 'Enter') {
      event.preventDefault();
      choose(rows[activeIndex]);
    }
  }

  let lastGroup: string | null = null;
  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        className={`model-picker${compact ? ' model-picker--compact' : ''} ${className}`.trim()}
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        disabled={disabled}
        data-empty={!selected && !value ? 'true' : undefined}
        onClick={() => (open ? close() : show())}
      >
        <span className="model-picker__value">{triggerText}</span>
        <span className="model-picker__caret" aria-hidden="true">▾</span>
      </button>
      <Popover open={open} anchorRef={triggerRef} onClose={dismiss} className="model-picker__popover"
        data-assistant-popup={assistantPopup} aria-label={ariaLabel ?? copy.placeholder}>
        <input
          ref={node => { searchRef.current = node; focusOnMount(node); }}
          className="model-picker__search"
          type="text"
          role="combobox"
          aria-label={copy.search}
          aria-expanded="true"
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={activeId}
          placeholder={allowCustom && customPlaceholder ? customPlaceholder : copy.search}
          value={query}
          onChange={event => { setQuery(event.target.value); setActive(0); }}
          onKeyDown={onKeyDown}
        />
        <div id={listId} role="listbox" aria-label={ariaLabel ?? copy.placeholder} className="model-picker__list">
          {rows.length === 0 && <p className="model-picker__empty">{copy.empty}</p>}
          {rows.map((row, index) => {
            const rowId = `${baseId}-${row.key}`;
            const common = {
              id: rowId,
              role: 'option',
              className: 'model-picker__option',
              'data-active': index === activeIndex ? 'true' : undefined,
              onMouseMove: () => setActive(index),
              onMouseDown: (event: { preventDefault(): void }) => event.preventDefault(),
              onClick: () => choose(row),
            } as const;
            if (row.kind !== 'option') {
              const isSelected = row.kind === 'auto' && !value;
              return (
                <div key={row.key} {...common} aria-selected={isSelected} data-model-picker-row={row.kind}>
                  <span className="model-picker__label">{row.label}</span>
                </div>
              );
            }
            const { option, reason } = row;
            const group = option.group ?? formatProviderDisplay(option.provider);
            const groupKey = `${group}\n${option.groupDetail ?? ''}`;
            const header = groupKey !== lastGroup;
            lastGroup = groupKey;
            const windowText = formatWindow(optionContextWindow(option));
            return (
              <Fragment key={row.key}>
                {header && (
                  <div className="model-picker__group" role="presentation">
                    <span>{group}</span>
                    {option.groupDetail && <span className="model-picker__group-detail" title={option.groupDetail}>{option.groupDetail}</span>}
                  </div>
                )}
                <div {...common} aria-selected={option.id === value} aria-disabled={reason ? true : undefined}
                  aria-describedby={reason ? `${rowId}-reason` : undefined} data-model-picker-option={option.id}>
                  <span className="model-picker__label">{option.label}</span>
                  <span className="model-picker__meta">
                    <code className="model-picker__model">{option.model}</code>
                    {windowText && <span className="model-picker__chip" data-model-picker-window>{windowText}</span>}
                    {option.effort && <span className="model-picker__chip">{option.effort}</span>}
                    {option.speed === 'fast' && <span className="model-picker__chip" data-model-picker-fast>+fast</span>}
                    {option.badge && <span className="model-picker__chip">{option.badge}</span>}
                    {row.hint && <span className="model-picker__chip model-picker__chip--hint">{row.hint}</span>}
                    {option.warning && (
                      <span className="model-picker__chip model-picker__chip--warning" title={option.warning}
                        data-model-picker-warning>{option.warning}</span>
                    )}
                  </span>
                  {reason && <span id={`${rowId}-reason`} className="model-picker__reason">{reason}</span>}
                </div>
              </Fragment>
            );
          })}
        </div>
      </Popover>
    </>
  );
}
