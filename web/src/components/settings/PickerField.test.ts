import { act, createElement } from 'react';
import { afterEach, assert, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { TimePicker, TimeZonePicker, zoneSearch } from './PickerField';

// The time zone picker's chunk fails to load when a test says so.
const chunk = vi.hoisted(() => {
  let fail!: () => void;
  const arrived = new Promise<void>((_, reject) => { fail = () => reject(new Error('offline')); });
  arrived.catch(() => {});
  return { arrived, fail };
});
vi.mock('./ZonePicker', async () => { await chunk.arrived; return {}; });

afterEach(() => { unmountAll(); vi.unstubAllGlobals(); });

async function open(picker: typeof TimePicker | typeof TimeZonePicker, value: string) {
  const onChange = vi.fn();
  const { container } = await mount(createElement(I18nProvider, null, createElement(picker, { label: 'Start', value, onChange })));
  const all = (test: (el: TestElement) => boolean) => collectElements(container.ownerDocument.body, test);
  const press = (el: TestElement | undefined) => { assert(el, 'Missing control'); return act(async () => { el.dispatchEvent(new Event('click', { bubbles: true })); }); };
  await press(all((el) => el.getAttribute('aria-haspopup') === 'dialog')[0]);
  const options = () => all((el) => el.getAttribute('role') === 'option');
  return { onChange, all, press, options };
}

test('a time is picked by hour and minute, and an unusual saved minute stays available', async () => {
  const { onChange, options, press } = await open(TimePicker, '22:47');
  expect(options().filter((el) => el.getAttribute('aria-selected') === 'true').map((el) => el.textContent)).toEqual(['22', '47']);
  await press(options().find((el) => el.textContent === '07'));
  expect(onChange).toHaveBeenLastCalledWith('07:47');
  await press(options().filter((el) => el.textContent === '30').at(-1));
  expect(onChange).toHaveBeenLastCalledWith('22:30');
});

test('a time zone is found by city, name or short offset, and the first choice follows this computer', async () => {
  const { onChange, all, options, press } = await open(TimeZonePicker, 'Asia/Shanghai');
  expect(options()[0].getAttribute('data-zone')).toBe('');
  const search = (value: string) => act(async () => {
    (propsOf(all((el) => el.tagName === 'INPUT')[0]).onChange as (event: object) => void)({ currentTarget: { value } });
  });
  for (const query of ['shanghai', 'china', 'UTC+8']) {
    await search(query);
    expect(options().map((el) => el.getAttribute('data-zone')), query).toContain('Asia/Shanghai');
  }
  await search('no such place');
  expect(options()).toHaveLength(0);
  await search('');
  await press(options()[0]);
  expect(onChange).toHaveBeenCalledExactlyOnceWith('');
});

test('zones are listed by offset, and whole or half hours are found without the leading zero', () => {
  const search = zoneSearch('en');
  const ids = (query: string) => search(query).map(({ id }) => id);
  const [local, ...zones] = search('');
  expect(local.id).toBe('');
  expect(zones.length).toBeGreaterThan(300);
  expect(zones.map(({ minutes }) => minutes)).toEqual(zones.map(({ minutes }) => minutes).sort((a, b) => a - b));
  for (const query of ['utc+8', 'UTC+08:00', ' Asia/Shang ', 'china standard']) expect(ids(query), query).toContain('Asia/Shanghai');
  expect(ids('UTC-9:30')).toEqual(['Pacific/Marquesas']);
  // A search names a fixed zone, so the choice that follows this computer stays out of it.
  expect(ids(local.name)).not.toContain('');
});

test('a press made while the time zone picker loads opens the plain list if it fails to', async () => {
  vi.stubGlobal('IntersectionObserver', class {});
  const { onChange, options, press } = await open(TimeZonePicker, '');
  expect(options()).toHaveLength(0);
  chunk.fail();
  await vi.waitFor(async () => { await act(async () => {}); expect(options().length).toBeGreaterThan(300); }, 4_000);
  await press(options().find((el) => el.getAttribute('data-zone') === 'Asia/Tokyo'));
  expect(onChange).toHaveBeenCalledExactlyOnceWith('Asia/Tokyo');
  expect(options()).toHaveLength(0);
});
