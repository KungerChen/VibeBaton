import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { ChevronDown, Clock } from 'lucide-react';
import { useI18n } from '../../i18n';
import { Popover } from '../ui/Popover';
import '../ui/ModelPicker.css';
import { SETTINGS_COPY } from './copy';

/** A field that opens its choices in Studio's own popover instead of the browser's control. */
function PickerField({ label, value, icon, disabled, className = '', children, ...data }: {
  label: string; value: ReactNode; icon: ReactNode; disabled?: boolean; className?: string; children(close: () => void): ReactNode; [key: `data-${string}`]: string;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (event: Event) => {
      const target = event.target as Node | null;
      if (!trigger.current?.contains(target) && !panel.current?.contains(target)) setOpen(false);
    };
    document.addEventListener('pointerdown', outside, true);
    return () => document.removeEventListener('pointerdown', outside, true);
  }, [open]);
  return <>
    <button {...data} ref={trigger} type="button" className={`picker-field ${className}`} aria-label={label} aria-haspopup="dialog" aria-expanded={open}
      disabled={disabled} onClick={() => setOpen(!open)}><span>{value}</span>{icon}</button>
    <Popover open={open} anchorRef={trigger} onClose={() => setOpen(false)} aria-label={label} className="picker-popover">
      <div ref={panel}>{children(() => { setOpen(false); trigger.current?.focus(); })}</div>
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

interface Zone { id: string; name: string; offset: string; minutes: number }

function zoneText(id: string, locale: string, style: 'longGeneric' | 'longOffset'): string {
  try {
    return new Intl.DateTimeFormat(locale, { timeZone: id || undefined, timeZoneName: style }).formatToParts(new Date())
      .find(({ type }) => type === 'timeZoneName')?.value ?? '';
  } catch { return ''; }
}

function describeZone(id: string, locale: string): Zone {
  const offset = zoneText(id, 'en', 'longOffset').replace('GMT', 'UTC') || 'UTC';
  const [, sign, hours = '0', minutes = '0'] = /([+-])(\d+):(\d+)/.exec(offset) ?? [];
  return { id, name: zoneText(id, locale, 'longGeneric'), offset, minutes: (sign === '-' ? -1 : 1) * (Number(hours) * 60 + Number(minutes)) };
}

/** Pick a time zone by city, name or offset. An empty value follows this computer. */
export function TimeZonePicker({ label, value, disabled, onChange, ...data }: {
  label: string; value: string; disabled?: boolean; onChange(value: string): void; [key: `data-${string}`]: string;
}) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].notify;
  const own = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return <PickerField {...data} label={`${label} ${value || copy.zoneLocal}`} disabled={disabled} className="picker-field--zone" icon={<ChevronDown size={14} aria-hidden="true" />}
    value={value ? `${value.replaceAll('_', ' ')} (${describeZone(value, locale).offset})` : copy.zoneLocal}>
    {(close) => <ZoneList own={own} value={value} onPick={(id) => { onChange(id); close(); }} />}
  </PickerField>;
}

function ZoneList({ own, value, onPick }: { own: string; value: string; onPick(id: string): void }) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].notify;
  const id = useId();
  const list = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState('');
  const zones = useMemo(() => (Intl.supportedValuesOf?.('timeZone') ?? [own]).map((zone) => describeZone(zone, locale))
    .sort((a, b) => a.minutes - b.minutes || a.id.localeCompare(b.id)), [locale, own]);
  const text = query.trim().toLowerCase();
  // "UTC+8" finds UTC+08:00.
  const found = zones.filter((zone) => `${zone.id.replaceAll('_', ' ')} ${zone.id} ${zone.name} ${zone.offset} ${zone.offset.replace(/([+-])0?(\d+):00/, '$1$2')}`.toLowerCase().includes(text));
  const rows: Zone[] = text ? found : [{ ...describeZone(own, locale), id: '' }, ...found];
  const [active, setActive] = useState(() => Math.max(0, rows.findIndex((zone) => zone.id === value)));
  const current = Math.min(active, rows.length - 1);
  useEffect(() => { list.current?.children?.[current]?.scrollIntoView?.({ block: 'nearest' }); }, [current, text]);
  return <div className="zone-picker">
    <input className="model-picker__search" autoFocus role="combobox" aria-expanded="true" aria-controls={`${id}-list`} aria-activedescendant={rows.length ? `${id}-${current}` : undefined}
      aria-label={copy.zoneSearch} placeholder={copy.zoneSearch} value={query} onChange={(event) => { setQuery(event.currentTarget.value); setActive(0); }}
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing) return;
        if (event.key === 'Enter' && rows[current]) onPick(rows[current].id);
        else if (event.key === 'ArrowDown') setActive(Math.min(current + 1, rows.length - 1));
        else if (event.key === 'ArrowUp') setActive(Math.max(current - 1, 0));
        else return;
        event.preventDefault();
      }} />
    <div ref={list} id={`${id}-list`} role="listbox" aria-label={copy.zone} className="model-picker__list">
      {rows.map((zone, index) => <div key={zone.id} id={`${id}-${index}`} role="option" className="model-picker__option zone-picker__option" data-zone={zone.id}
        aria-selected={zone.id === value} data-active={index === current} onClick={() => onPick(zone.id)}>
        <span className="model-picker__label">{zone.id ? zone.id.replaceAll('_', ' ') : `${copy.zoneLocal} · ${own.replaceAll('_', ' ')}`}</span>
        <small>{zone.name} · {zone.offset}</small>
      </div>)}
      {!rows.length && <p role="status">{copy.zoneNone}</p>}
    </div>
  </div>;
}
