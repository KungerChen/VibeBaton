import { act } from 'react';
import { afterEach, expect, test, vi } from 'vitest';
import type { DateRange } from 'react-day-picker';
import { I18nProvider } from '../../i18n';
import { mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import type { DayRangePickerProps } from './AssistantUsageGroup';
import UsageCalendar from './UsageCalendar';

interface Shown { month: Date; selected: DateRange; onMonthChange(month: Date): void; onSelect(range: DateRange): void }
const calendar = vi.hoisted(() => ({ shown: undefined as unknown }));
// The library needs a real page. The calendar is played by its props here.
vi.mock('react-day-picker', () => ({ DayPicker: (props: Shown) => { calendar.shown = props; return null; } }));

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
});

const day = (month: number, date: number) => new Date(2026, month - 1, date);

test('Today comes back to this month and picks it alone, or ends a range that has a start', async () => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(2026, 11, 25, 19, 30));
  const onPick = vi.fn<DayRangePickerProps['onPick']>();
  const { container } = await mount(<I18nProvider><UsageCalendar format={String} onPick={onPick} /></I18nProvider>);
  const shown = () => calendar.shown as Shown;
  const today = () => act(async () => { (propsOf(container.find('button', (button) => button.textContent === 'Today')!).onClick as () => void)(); });
  await act(async () => shown().onMonthChange(day(3, 1)));
  expect(shown().month).toEqual(day(3, 1));

  await today();
  expect(shown().month).toEqual(day(12, 25));
  // The calendar stays open, since getting back to this month may be all it was pressed for.
  expect(onPick).toHaveBeenLastCalledWith({ from: day(12, 25), to: day(12, 25) }, true);
  expect(container.textContent).toContain('1 day');

  await act(async () => shown().onSelect({ from: day(12, 3), to: undefined }));
  await today();
  expect(onPick).toHaveBeenLastCalledWith({ from: day(12, 3), to: day(12, 25) }, false);
  expect(container.textContent).toContain('23 days');
});
