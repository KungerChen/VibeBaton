import { act, type ReactNode } from 'react';
import { afterEach, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { mount, unmountAll } from '../../testSupport/reactDom';
import OrderList, { type OrderListProps } from './OrderList';

type Source = { id: string; index: number; initialIndex: number };
type Handlers = Record<'onDragStart' | 'onDragOver' | 'onDragEnd', (event: object, manager: object) => void>;
const drag = vi.hoisted(() => ({ handlers: {} as unknown, disabled: false as unknown }));

// The library needs a real page. What it reports is played back here; the dragging itself is checked in a browser.
vi.mock('@dnd-kit/react', () => ({
  DragDropProvider: ({ children, ...handlers }: { children: ReactNode }) => { drag.handlers = handlers; return children; },
  PointerSensor: { configure: () => ({}) }, KeyboardSensor: {},
}));
vi.mock('@dnd-kit/react/sortable', () => ({
  isSortable: () => true,
  useSortable: ({ disabled }: { disabled: boolean }) => { drag.disabled = disabled; return { ref() {}, handleRef() {}, isDragSource: false }; },
}));
vi.mock('@dnd-kit/dom', () => ({ Accessibility: {}, AutoScroller: {}, Feedback: { configure: () => ({}) } }));

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function mountList(props: Partial<OrderListProps> = {}, locale: Locale = 'zh') {
  vi.stubGlobal('requestAnimationFrame', (run: () => void) => run());
  const onToast = vi.fn();
  const element = (next: Partial<OrderListProps> = {}) => (
    <I18nProvider><OrderList label="L1 使用顺序" items={['甲', '乙', '丙']} onChange={() => {}} onToast={onToast} {...props} {...next} /></I18nProvider>
  );
  const { container, doc, render } = await mount(element(), {
    locale, setup: ({ win }) => { Object.assign(win, { matchMedia: () => ({ matches: false }) }); vi.stubGlobal('localStorage', win.localStorage); },
  });
  const stop = vi.fn();
  const event = (name: keyof Handlers, detail: object) => act(async () => { (drag.handlers as Handlers)[name](detail, { actions: { stop } }); });
  return {
    container, doc, onToast, stop,
    render: (next: Partial<OrderListProps>) => render(element(next)),
    rows: () => container.findAll('li').map((row) => row.textContent),
    names: () => container.findAll('button').map((button) => button.getAttribute('aria-label')),
    spoken: () => container.find('p', (line) => line.getAttribute('role') === 'status')?.textContent,
    start: (source: Source, by = 'pointerdown') => event('onDragStart', { operation: { source, activatorEvent: { type: by } } }),
    over: (source: Source, target: { id: string }) => event('onDragOver', { operation: { source, target } }),
    end: (source: Source, canceled = false) => event('onDragEnd', { canceled, operation: { source } }),
  };
}

test('names every handle, explains the keys and marks the first row apart from the rest', async () => {
  const list = await mountList({ ranks: ['主用', '备用'] });
  expect(list.container.find('ol')?.getAttribute('aria-label')).toBe('L1 使用顺序');
  expect(list.names()).toEqual(['拖动 甲', '拖动 乙', '拖动 丙']);
  const [handle] = list.container.findAll('button');
  const help = list.container.find('p', (line) => line.getAttribute('id') === handle.getAttribute('aria-describedby'));
  expect(help?.textContent).toContain('按 Esc 取消');
  // Both ranks are in every row; the stylesheet shows the one that fits the position.
  expect(list.rows()).toEqual(['主用备用甲', '主用备用乙', '主用备用丙']);
});

test('speaks each new position once, and where the row ended up', async () => {
  const list = await mountList();
  const source = { id: '0 丙', index: 2, initialIndex: 2 };
  await list.start(source);
  expect(list.spoken()).toBe('已抓起 丙，第 3 位，共 3 位');
  await list.over(source, source);  // the row starts out as its own target
  await list.over(source, { id: '0 乙' });
  expect(list.spoken()).toBe('已抓起 丙，第 3 位，共 3 位');
  await list.over({ ...source, index: 1 }, source);
  expect(list.spoken()).toBe('第 2 位，共 3 位');
  await list.end({ ...source, index: 1 }, true);
  expect(list.spoken()).toBe('已取消，丙 仍在第 3 位');
  await list.end({ ...source, index: 0 });
  expect(list.spoken()).toBe('已放下 丙，第 1 位');
});

test('reports a drop as the new order and its two positions, and nothing for a canceled or empty move', async () => {
  const onChange = vi.fn();
  const list = await mountList({ onChange });
  const source = { id: '0 丙', index: 0, initialIndex: 2 };
  await list.end(source, true);
  await list.end({ ...source, index: 2 });
  expect(onChange).not.toHaveBeenCalled();
  await list.end(source);
  expect(onChange).toHaveBeenCalledExactlyOnceWith(['丙', '甲', '乙'], 2, 0);
  // Without a promise the owner has already taken the order, so the rows follow `items`.
  expect(list.rows()).toEqual(['甲', '乙', '丙']);
  expect(list.onToast).not.toHaveBeenCalled();
});

test('a row held with the keyboard is put down by a press elsewhere; one held with the pointer waits for its release', async () => {
  const list = await mountList();
  const source = { id: '0 丙', index: 2, initialIndex: 2 };
  const press = () => act(async () => { list.doc.dispatchEvent(new Event('pointerdown')); });
  await list.start(source);
  await press();
  expect(list.stop).not.toHaveBeenCalled();
  await list.end(source);
  await list.start(source, 'keydown');
  await press();
  expect(list.stop).toHaveBeenCalledExactlyOnceWith({ canceled: false });
  await list.end(source);
  await press();
  expect(list.stop).toHaveBeenCalledOnce();
});

test('rows that read the same stay apart', async () => {
  const onChange = vi.fn();
  const list = await mountList({ items: ['甲', '甲', '乙'], onChange });
  const before = list.container.findAll('li');
  await list.end({ id: '0 甲', index: 2, initialIndex: 0 });
  expect(onChange).toHaveBeenCalledExactlyOnceWith(['甲', '乙', '甲'], 0, 2);
  // React moves the row that was dragged, not the other one.
  await list.render({ items: ['甲', '乙', '甲'] });
  expect(list.container.findAll('li').map((row) => before.indexOf(row))).toEqual([1, 2, 0]);
});

test('keeps the dropped order while it is being saved and then follows the owner', async () => {
  let answer!: () => void;
  const list = await mountList({ onChange: () => new Promise<void>((resolve) => { answer = resolve; }) });
  await list.end({ id: '0 丙', index: 0, initialIndex: 2 });
  expect(list.rows()).toEqual(['丙', '甲', '乙']);
  expect(drag.disabled).toBe(true);
  expect(list.onToast).not.toHaveBeenCalled();
  await list.render({ items: ['丙', '甲', '乙'] });
  await act(async () => { answer(); });
  expect(list.rows()).toEqual(['丙', '甲', '乙']);
  expect(drag.disabled).toBe(false);
  expect(list.onToast).toHaveBeenCalledExactlyOnceWith('备用顺序已保存到项目设置', 'ok', { id: 'order-L1 使用顺序' });
});

test.each([
  ['zh', new Error('断网'), '备用顺序未保存：断网', 0],
  ['zh', new ApiError(409, 'changed', { code: 'ROLE_CHANGED' }), '备用顺序未保存，baton.toml 中的备用模型已变更，已重新读取', 1],
  ['en', new Error('offline'), 'Fallback order not saved: offline', 0],
  ['en', new ApiError(409, 'changed', { code: 'ROLE_CHANGED' }),
    'Fallback order not saved. The fallback models in baton.toml have changed and were read again.', 1],
] as const)('puts the row back and says why when saving fails (%s, %s)', async (locale, failure, message, reads) => {
  const onStale = vi.fn();
  const list = await mountList({ onChange: () => Promise.reject(failure), onStale }, locale);
  await list.end({ id: '0 丙', index: 0, initialIndex: 2 });
  expect(list.rows()).toEqual(['甲', '乙', '丙']);
  expect(list.onToast).toHaveBeenCalledExactlyOnceWith(message, 'err', { id: 'order-L1 使用顺序' });
  expect(onStale).toHaveBeenCalledTimes(reads);
});
