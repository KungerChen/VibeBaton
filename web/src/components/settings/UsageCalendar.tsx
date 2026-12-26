import 'react-day-picker/style.css';
import './UsageCalendar.css';
import { useState } from 'react';
import { DayPicker, type DateRange } from 'react-day-picker';
import { zhCN } from 'react-day-picker/locale';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import type { DayRangePickerProps } from './AssistantUsageGroup';

// Every text has to fit on one line beside the button, or the calendar would grow and turn to the other side of its field.
const COPY = {
  en: { today: 'Today', start: 'Select a start date', end: 'End date', since: '{date} –', days: (count: number) => `${count} ${count === 1 ? 'day' : 'days'}` },
  zh: { today: '今天', start: '选择开始日期', end: '选择结束日期', since: '{date} 起', days: (count: number) => `${count} 天` },
};

/** Two clicks make a range, in either order; the second one applies it. */
export default function UsageCalendar({ value, format, onPick }: DayRangePickerProps) {
  const { locale } = useI18n();
  const copy = COPY[locale];
  const [today] = useState(() => new Date(new Date().setHours(0, 0, 0, 0)));
  const [{ from, to }, setRange] = useState<DateRange>(value ?? { from: undefined });
  const [month, setMonth] = useState(to ?? today);
  /** Ends a range that has a start. Otherwise it picks this day alone, and the calendar stays open: getting back to this month may be all it is for. */
  function pickToday() {
    const next = { from: from && !to ? from : today, to: today };
    setMonth(today);
    setRange(next);
    onPick(next, !from || !!to);
  }
  // The assistant has no usage from before 2026, and none from the future.
  return <>
    <DayPicker className="usage-calendar" mode="range" required resetOnSelect autoFocus showOutsideDays fixedWeeks navLayout="around"
      locale={locale === 'zh' ? zhCN : undefined} today={today} startMonth={new Date(2026, 0)} endMonth={today} disabled={{ after: today }} month={month} onMonthChange={setMonth}
      selected={{ from, to }} onSelect={(next) => { setRange(next); if (next.from && next.to) onPick({ from: next.from, to: next.to }); }} />
    <div className="usage-calendar__foot">
      <p role="status">{!from ? <small>{copy.start}</small>
        : !to ? <><span>{copy.since.replace('{date}', format({ from, to: from }))}</span><small>{copy.end}</small></>
          : <><span>{format({ from, to })}</span><small>{copy.days(Math.round((to.getTime() - from.getTime()) / 86_400_000) + 1)}</small></>}</p>
      <Button size="xs" variant="outline" onClick={pickToday}>{copy.today}</Button>
    </div>
  </>;
}
