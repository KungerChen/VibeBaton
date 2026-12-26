import { lazy, Suspense, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { Clock } from 'lucide-react';
import { useI18n } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { Chevron } from '../ui/Chevron';
import { Popover } from '../ui/Popover';
import '../ui/ModelPicker.css';
import { SETTINGS_COPY } from './copy';

/** A field that opens its choices in Studio's own popover instead of the browser's control. */
function PickerField({ label, value, icon, disabled, className = '', autoFocus, defaultOpen = false, children, ...data }: {
  label: string; value: ReactNode; icon: ReactNode; disabled?: boolean; className?: string; autoFocus?: boolean; defaultOpen?: boolean;
  children(close: () => void): ReactNode; [key: `data-${string}`]: string;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const trigger = useRef<HTMLButtonElement>(null);
  return <>
    <button {...data} ref={trigger} type="button" className={`picker-field ${className}`} aria-label={label} aria-haspopup="dialog" aria-expanded={open}
      disabled={disabled} autoFocus={autoFocus} onClick={() => setOpen(!open)}><span>{value}</span>{icon}</button>
    <Popover open={open} anchorRef={trigger} onClose={() => setOpen(false)} aria-label={label} className="picker-popover">
      {children(() => { setOpen(false); trigger.current?.focus(); })}
    </Popover>
  </>;
}

const pad = (value: number) => String(value).padStart(2, '0');
const HOURS = Array.from({ length: 24 }, (_, hour) => pad(hour));
const MINUTES = Array.from({ length: 12 }, (_, step) => pad(step * 5));

function Column({ label, values, value, focus, onChange, onDone }: {
  label: string; values: readonly string[]; value: string; focus?: boolean; onChange(value: string): void; onDone(): void;
}) {
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    list.current?.children?.[values.indexOf(value)]?.scrollIntoView?.({ block: 'center' });
    if (focus) list.current?.focus?.({ preventScroll: true });
  }, []);
  function onKeyDown(event: KeyboardEvent) {
    const step = event.key === 'ArrowDown' ? 1 : event.key === 'ArrowUp' ? -1 : 0;
    if (event.key === 'Enter') { event.preventDefault(); onDone(); }
    if (!step) return;
    event.preventDefault();
    const next = values[(values.indexOf(value) + step + values.length) % values.length];
    onChange(next);
    list.current?.children?.[values.indexOf(next)]?.scrollIntoView?.({ block: 'nearest' });
  }
  return <div className="time-picker__column">
    <span aria-hidden="true">{label}</span>
    <div ref={list} role="listbox" aria-label={label} tabIndex={0} onKeyDown={onKeyDown}>
      {values.map((item) => <div key={item} role="option" aria-selected={item === value} onClick={() => onChange(item)}>{item}</div>)}
    </div>
  </div>;
}

export function TimePicker({ label, value, disabled, onChange, ...data }: {
  label: string; value: string; disabled?: boolean; onChange(value: string): void; [key: `data-${string}`]: string;
}) {
  const copy = SETTINGS_COPY[useI18n().locale].notify;
  const [hour = '00', minute = '00'] = value.split(':');
  // A minute typed into baton.toml, such as 22:47, stays available.
  const minutes = MINUTES.includes(minute) ? MINUTES : [...MINUTES, minute].sort();
  return <PickerField {...data} label={`${label} ${value}`} value={value} disabled={disabled} className="picker-field--time" icon={<Clock size={14} aria-hidden="true" />}>
    {(close) => <div className="time-picker">
      <Column label={copy.hour} values={HOURS} value={hour} focus onChange={(next) => onChange(`${next}:${minute}`)} onDone={close} />
      <Column label={copy.minute} values={minutes} value={minute} onChange={(next) => onChange(`${hour}:${next}`)} onDone={close} />
    </div>}
  </PickerField>;
}

interface Zone { id: string; label: string; name: string; offset: string; minutes: number }

function zoneText(id: string, locale: string, style: 'longGeneric' | 'longOffset'): string {
  try {
    return new Intl.DateTimeFormat(locale, { timeZone: id || undefined, timeZoneName: style }).formatToParts(new Date())
      .find(({ type }) => type === 'timeZoneName')?.value ?? '';
  } catch { return ''; }
}

function describeZone(id: string, locale: string): Zone {
  const offset = zoneText(id, 'en', 'longOffset').replace('GMT', 'UTC') || 'UTC';
  const [, sign, hours = '0', minutes = '0'] = /([+-])(\d+):(\d+)/.exec(offset) ?? [];
  return { id, label: id.replaceAll('_', ' '), name: zoneText(id, locale, 'longGeneric'), offset, minutes: (sign === '-' ? -1 : 1) * (Number(hours) * 60 + Number(minutes)) };
}

/**
 * Finds time zones by city, name or offset: "UTC+8" finds UTC+08:00. An empty query gives them all, by offset, after the choice
 * that follows this computer, whose id is empty. Building the list takes a moment, so it waits for the first query.
 */
export function zoneSearch(locale: Locale): (query: string) => Zone[] {
  let zones: Zone[] | undefined;
  return (query) => {
    const own = Intl.DateTimeFormat().resolvedOptions().timeZone;
    zones ??= (Intl.supportedValuesOf?.('timeZone') ?? [own]).map((id) => describeZone(id, locale)).sort((a, b) => a.minutes - b.minutes || a.id.localeCompare(b.id));
    const text = query.trim().toLowerCase();
    if (text) return zones.filter((zone) => `${zone.label} ${zone.id} ${zone.name} ${zone.offset} ${zone.offset.replace(/([+-])0?(\d+)(:00)?/, '$1$2')}`.toLowerCase().includes(text));
    const local = describeZone(own, locale);
    return [{ ...local, id: '', label: `${SETTINGS_COPY[locale].notify.zoneLocal} · ${local.label}` }, ...zones];
  };
}

export interface ZonePickerProps {
  label: string; text: string; value: string; copy: typeof SETTINGS_COPY['en']['notify']; search(query: string): Zone[];
  disabled?: boolean; autoFocus?: boolean; defaultOpen?: boolean; onChange(value: string): void; [key: `data-${string}`]: string;
}

const ZonePicker = lazy(() => import('./ZonePicker').catch(() => ({ default: PlainZonePicker })));

/** Pick a time zone by city, name or offset. An empty value follows this computer. */
export function TimeZonePicker({ label, value, disabled, onChange, ...data }: {
  label: string; value: string; disabled?: boolean; onChange(value: string): void; [key: `data-${string}`]: string;
}) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].notify;
  const search = useMemo(() => zoneSearch(locale), [locale]);
  // Until the picker has loaded, a plain button holds its place. A press it gets meanwhile, or the focus, carries over.
  const [early, setEarly] = useState<'focus' | 'press'>();
  const press = () => setEarly('press');
  const name = `${label} ${value || copy.zoneLocal}`;
  const text = value ? `${value.replaceAll('_', ' ')} (${describeZone(value, locale).offset})` : copy.zoneLocal;
  const Picker = typeof IntersectionObserver === 'undefined' ? PlainZonePicker : ZonePicker;
  return <Suspense fallback={<button {...data} type="button" role="combobox" aria-haspopup="dialog" aria-expanded={false} aria-label={name} className="picker-field picker-field--zone" disabled={disabled}
    onMouseDown={press} onClick={press} onFocus={() => setEarly((was) => was ?? 'focus')} onBlur={() => setEarly(undefined)}><span>{text}</span><Chevron /></button>}>
    <Picker {...data} label={name} {...{ text, value, copy, search, disabled, onChange }} autoFocus={!!early} defaultOpen={early === 'press'} />
  </Suspense>;
}

/** For when the picker cannot load, or run in this browser: the same search and rows, with Tab instead of the arrow keys. */
function PlainZonePicker({ label, text, value, copy, search, onChange, ...field }: ZonePickerProps) {
  return <PickerField {...field} label={label} value={text} className="picker-field--zone" icon={<Chevron />}>
    {(close) => <PlainZones {...{ value, copy, search }} onChange={(id) => { onChange(id); close(); }} />}
  </PickerField>;
}

function PlainZones({ value, copy, search, onChange }: Pick<ZonePickerProps, 'value' | 'copy' | 'search' | 'onChange'>) {
  const [query, setQuery] = useState('');
  const zones = search(query);
  return <div className="zone-picker">
    <input className="model-picker__search" autoFocus aria-label={copy.zoneSearch} placeholder={copy.zoneSearch} value={query} onChange={(event) => setQuery(event.currentTarget.value)} />
    <div role="listbox" aria-label={copy.zone} className="model-picker__list">
      {zones.map((zone) => <button key={zone.id} type="button" role="option" aria-selected={zone.id === value} data-zone={zone.id}
        className="model-picker__option zone-picker__option w-full text-start" onClick={() => onChange(zone.id)}>
        <span className="model-picker__label">{zone.label}</span><small>{zone.name} · {zone.offset}</small>
      </button>)}
    </div>
    {!zones.length && <p role="status" className="model-picker__empty">{copy.zoneNone}</p>}
  </div>;
}
