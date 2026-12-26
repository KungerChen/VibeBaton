import { Calendar } from 'lucide-react';
import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from 'react';
import { useI18n } from '../../i18n';
import { formatProviderDisplay } from '../../i18n/presets';
import { containTabFocus } from '../../lib/focusTrap';
import type { AssistantApiClient } from '../assistant/api';
import { formatDollars, formatTokenCount } from '../assistant/strings';
import type { AssistantUsage } from '../assistant/types';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { Popover } from '../ui/Popover';
import { RollingNumber } from '../ui/RollingNumber';
import { Segmented } from '../ui/Segmented';
import { SETTINGS_COPY } from './copy';
import { SettingsGroup, SettingsLoadState } from './SettingsLayout';

const RANGES = ['7', '30', 'all'] as const;
type Range = (typeof RANGES)[number];
const SHOWN = 6;
/** Not in copy.ts: the setup step brings that file into the first download. */
const DATES = {
  en: { title: 'Date range', custom: 'Custom', from: 'Start date', to: 'End date', apply: 'Apply' },
  zh: { title: '日期范围', custom: '自定义', from: '开始日期', to: '结束日期', apply: '应用' },
};

/** The first and the last day, both included. */
interface DayRange { from: Date; to: Date }
export interface DayRangePickerProps { value?: DayRange; format(range: DayRange): string; onPick(range: DayRange, stay?: boolean): void }

/** From the local midnight that opens the first day to the one that closes the last. Counted on the calendar: a day the clocks change is not 24 hours long. */
export function rangeSeconds({ from, to }: DayRange) {
  const midnight = (day: Date, after = 0) => `${new Date(day.getFullYear(), day.getMonth(), day.getDate() + after).getTime() / 1000}`;
  return { since: midnight(from), until: midnight(to, 1) };
}

/** Swedish dates look like 2026-12-08, the form a date field takes. */
const fieldDay = (date?: Date) => date?.toLocaleDateString('sv') ?? '';

/** The browser's own date fields, in case the calendar cannot be loaded. Here too, either day may come first. */
export function DateFields({ value, onPick }: DayRangePickerProps) {
  const copy = DATES[useI18n().locale];
  const [days, setDays] = useState({ from: fieldDay(value?.from), to: fieldDay(value?.to) });
  function submit(event: FormEvent) {
    event.preventDefault();
    const [from, to] = [days.from, days.to].sort().map((day) => new Date(`${day}T00:00`));
    onPick({ from, to });
  }
  return <form className="usage-date-fields" onSubmit={submit}>
    {(['from', 'to'] as const).map((name) => <label key={name}>{copy[name]}
      <Input type="date" required autoFocus={name === 'from'} min="2026-01-01" max={fieldDay(new Date())} value={days[name]}
        onChange={({ currentTarget }) => setDays({ ...days, [name]: currentTarget.value })} /></label>)}
    <Button type="submit" size="sm">{copy.apply}</Button>
  </form>;
}

const UsageCalendar = lazy(() => import('./UsageCalendar').catch(() => ({ default: DateFields })));

/** What the assistant used in every project on this computer, model by model. */
export function AssistantUsageGroup({ client, version }: { client: Pick<AssistantApiClient, 'getUsage'>; /** Changes after a billed request. */ version: number }) {
  const { locale, messages } = useI18n();
  const copy = SETTINGS_COPY[locale].usage;
  const [range, setRange] = useState<Range | DayRange>('30');
  const dates = typeof range === 'object' ? range : undefined;
  /** The text of the button when it opened the calendar. It keeps it meanwhile: another width would move the calendar along. */
  const [picking, setPicking] = useState<string>();
  const period = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [usage, setUsage] = useState<AssistantUsage | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [all, setAll] = useState(false);
  useEffect(() => {
    let active = true;
    setFailed(false);
    client.getUsage(typeof range === 'object' ? rangeSeconds(range) : range === 'all' ? undefined : Number(range))
      .then((next) => { if (active) setUsage(next); }, () => { if (active) { setUsage(null); setFailed(true); } });
    return () => { active = false; };
  }, [client, range, version, attempt]);
  const models = usage?.models ?? [];
  const most = Math.max(1, ...models.map((row) => row.input_tokens + row.output_tokens));
  const cost = (value: number, calls: number, missing: number) => missing === calls ? '—' : formatDollars(value, locale);
  const count = (value: number) => <span title={value.toLocaleString(locale)}>{formatTokenCount(value, locale)}</span>;
  const formatDates = ({ from, to }: DayRange) =>
    new Intl.DateTimeFormat(locale, { year: 'numeric', month: locale === 'zh' ? 'numeric' : 'short', day: 'numeric' }).formatRange(from, to);
  const chosen = picking ?? (dates ? formatDates(dates) : DATES[locale].custom);
  // The table may be shorter for the days that are chosen. At the end of the page that would scroll it, and the calendar along.
  useLayoutEffect(() => {
    if (!picking) return;
    const { style, offsetHeight } = period.current!.closest<HTMLElement>('.settings-card')!;
    Object.assign(style, { minHeight: `${offsetHeight}px`, alignContent: 'start' });
    return () => { Object.assign(style, { minHeight: '', alignContent: '' }); };
  }, [picking]);
  function closeCalendar() {
    setPicking(undefined);
    trigger.current?.focus({ preventScroll: true });
  }
  return <SettingsGroup title={copy.title} scope="device" note={copy.note}>
    <div className="settings-item usage-head">
      <dl className="usage-totals">
        {([['calls', usage?.calls.toLocaleString(locale)], ['tokens', usage && formatTokenCount(usage.tokens, locale), usage?.tokens.toLocaleString(locale)],
          ['cost', usage && cost(usage.reported_cost_usd, usage.calls, usage.unreported_calls)]] as const)
          .map(([key, value, title]) => <div key={key}><dt>{copy[key]}</dt><dd data-assistant-usage={key}><span title={title}><RollingNumber>{value ?? '—'}</RollingNumber></span></dd></div>)}
      </dl>
      <div ref={period} className="usage-period">
        <Segmented<Range | ''> aria-label={copy.range} value={typeof range === 'object' ? '' : range} options={RANGES.map((value) => ({ value, label: copy.ranges[value] }))}
          onChange={(next) => { if (next) setRange(next); setPicking(undefined); }} />
        <button ref={trigger} type="button" className="picker-field usage-period__dates" data-chosen={!!dates} aria-label={`${DATES[locale].title} ${chosen}`}
          aria-haspopup="dialog" aria-expanded={!!picking} onClick={() => setPicking(picking ? undefined : chosen)}><Calendar size={14} aria-hidden="true" /><span>{chosen}</span></button>
        {/* Anchored to the whole control: below the button alone, the calendar would stick out of Settings. */}
        <Popover open={!!picking} anchorRef={period} onClose={closeCalendar} aria-label={DATES[locale].title} onKeyDown={(event) => containTabFocus(event.currentTarget, event)}>
          <Suspense fallback={<p className="settings-placeholder usage-calendar-wait" role="status">{messages.settings.layout.loading}</p>}>
            <UsageCalendar value={dates} format={formatDates} onPick={(next, stay) => { setRange(next); if (!stay) closeCalendar(); }} />
          </Suspense>
        </Popover>
      </div>
    </div>
    {!usage ? <SettingsLoadState failed={failed} onRetry={() => setAttempt((value) => value + 1)} />
      : !models.length ? <p className="settings-placeholder">{copy.empty}</p>
        : <table className="usage-table">
          <thead><tr>{(['model', 'calls', 'input', 'output', 'cost'] as const).map((key) => <th key={key} scope="col">{copy[key]}</th>)}</tr></thead>
          <tbody>{(all ? models : models.slice(0, SHOWN)).map((row) => {
            const tokens = row.input_tokens + row.output_tokens;
            return <tr key={`${row.provider}/${row.model}`} data-usage-model={row.model} title={copy.rowTitle.replace('{tokens}', tokens.toLocaleString(locale)).replace('{missing}', String(row.unreported_calls))}>
              <th scope="row"><span>{row.model || copy.unknown}</span><small>{row.provider === 'custom' ? SETTINGS_COPY[locale].providers.custom : formatProviderDisplay(row.provider)}</small>
                <i aria-hidden="true" className="usage-table__bar"><i style={{ width: `${Math.max(1, tokens / most * 100)}%` }} /></i></th>
              <td>{row.calls.toLocaleString(locale)}</td><td>{count(row.input_tokens)}</td><td>{count(row.output_tokens)}</td>
              <td>{cost(row.reported_cost_usd, row.calls, row.unreported_calls)}</td>
            </tr>;
          })}</tbody>
        </table>}
    {models.length > SHOWN && <button type="button" className="usage-more" aria-expanded={all} onClick={() => setAll(!all)}>
      {all ? copy.less : copy.more.replace('{count}', String(models.length - SHOWN))}</button>}
  </SettingsGroup>;
}
