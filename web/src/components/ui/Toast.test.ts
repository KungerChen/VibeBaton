import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import type { ToastItem } from '../types';
import { ToastHost, useToasts } from './Toast';
import Toaster from './Toaster';

/** What was handed to sonner, in order. The library itself needs a real browser. */
interface Shown { kind: string; key: number; title: unknown; duration: number; closeButton: boolean;
  action?: { onClick(): void }; onDismiss(): void; onAutoClose(): void }
const sonner = vi.hoisted(() => {
  const shown: unknown[] = [];
  const add = (kind: string) => (title: unknown, options: { id?: number }) => {
    const key = options.id ?? shown.length + 100;
    shown.push({ ...options, kind, key, title });
    return key;
  };
  return { shown, dismissed: [] as number[], add, open: false };
});
vi.mock('sonner', () => ({
  Toaster: ({ expand }: { expand: boolean }) => { sonner.open = expand; return null; },
  toast: {
    success: sonner.add('success'), warning: sonner.add('warning'), error: sonner.add('error'), loading: sonner.add('loading'),
    dismiss: (key: number) => { sonner.dismissed.push(key); },
  },
}));

let root: Root;
let body: TestElement;
let toasts: ReturnType<typeof useToasts>;
let push: typeof toasts.push;

function Harness({ host = ToastHost }: { host?: typeof ToastHost | typeof Toaster }) {
  toasts = useToasts();
  push = toasts.push;
  return createElement(host, { toasts: toasts.toasts, onDismiss: toasts.dismiss });
}

beforeEach(async () => {
  const { doc, root: mounted } = stubTestDom(createRoot, { locale: 'en', stubGlobal: vi.stubGlobal });
  vi.useFakeTimers();
  root = mounted as unknown as Root;
  body = doc.body;
  await act(async () => root.render(createElement(Harness)));
});

afterEach(async () => {
  await act(async () => root.unmount());
  sonner.shown.length = sonner.dismissed.length = 0;
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const items = () => collectElements(body, (el) => el.className.startsWith('toast-host__item'));
const texts = () => items().map((el) => el.textContent);
const show = (...args: Parameters<typeof push>) => act(async () => { push(...args); });
const buttons = (item: TestElement) => collectElements(item, (el) => el.tagName === 'BUTTON');
const press = (button: TestElement) => act(async () => (propsOf(button).onClick as () => void)());

test('without sonner nothing is timed, so every toast stays until it is closed', async () => {
  await show('Save failed', 'err');
  await show('Saved');
  expect(items().map((el) => el.attributes.role)).toEqual(['alert', undefined]);
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(texts()).toEqual(['Save failed', 'Saved']);
  for (const left of [['Saved'], []]) {
    const [close] = buttons(items()[0]);
    expect(close.attributes['aria-label']).toBeTruthy();
    await press(close);
    expect(texts()).toEqual(left);
  }
});

test('a repeated error is shown once and announced again', async () => {
  await show('Save failed', 'err');
  const first = items()[0];
  await show('Other', 'err');
  await show('Save failed', 'err');
  expect(texts()).toEqual(['Other', 'Save failed']);
  expect(items()[1]).not.toBe(first);
});

test('only the three latest errors are kept, and they do not push out a success', async () => {
  await show('Saved');
  for (const name of ['one', 'two', 'three', 'four']) await show(name, 'err');
  expect(texts()).toEqual(['Saved', 'two', 'three', 'four']);
});

test('a save that fails after three other errors came in still shows', async () => {
  await show('Saving', 'busy', { id: 'form' });
  for (const name of ['one', 'two', 'three']) await show(name, 'err');
  await show('Save failed', 'err', { id: 'form' });
  expect(texts()).toEqual(['Save failed', 'two', 'three']);
});

test('without sonner only the three latest successes are kept', async () => {
  for (const name of ['one', 'two', 'three', 'four']) await show(name);
  expect(texts()).toEqual(['two', 'three', 'four']);
});

test('toasts with an action stay side by side, each with its own', async () => {
  const undone: string[] = [];
  for (const run of ['a', 'b']) await show('Archived', 'ok', { detail: run, action: { label: 'Undo', run: () => undone.push(run) } });
  expect(texts()).toEqual(['ArchivedaUndo', 'ArchivedbUndo']);
  await press(buttons(items()[0])[0]);
  expect(undone).toEqual(['a']);
  expect(texts()).toEqual(['ArchivedbUndo']);
});

test('an id replaces its toast in place, joins the end once that one is gone, and empty text removes it', async () => {
  await show('Saving', 'busy', { id: 'form' });
  await show('Other');
  await show('Saved', 'ok', { id: 'form' });
  expect(texts()).toEqual(['Saved', 'Other']);
  await show('', 'err', { id: 'form' });
  expect(texts()).toEqual(['Other']);
  await show('Save failed', 'err', { id: 'form' });
  expect(texts()).toEqual(['Other', 'Save failed']);
  await show('', 'err', { id: 'missing' });
  expect(texts()).toEqual(['Other', 'Save failed']);
});

const handed = () => sonner.shown as Shown[];
const left = () => toasts.toasts.map(({ message }) => message);

async function withSonner() {
  await act(async () => root.render(createElement(Harness, { host: Toaster })));
}

test.each<[ToastItem['kind'], boolean, string, number, boolean]>([
  ['ok', false, 'success', 3000, false],
  ['ok', true, 'success', 8000, true],
  ['warn', false, 'warning', 8000, true],
  ['err', false, 'error', Infinity, true],
  ['busy', false, 'loading', Infinity, false],
])('sonner gets a %s toast (with an action: %s) as %s for %d ms', async (kind, action, as, duration, closeButton) => {
  await withSonner();
  await show('Text', kind, action ? { action: { label: 'Undo', run: () => {} } } : undefined);
  expect(handed()).toMatchObject([{ kind: as, duration, closeButton }]);
});

test('sonner updates a replaced toast, drops a removed one and starts over when its id comes back', async () => {
  await withSonner();
  await show('Saving', 'busy', { id: 'form' });
  await show('Other');
  await show('Saved', 'ok', { id: 'form' });
  const [saving, other, saved] = handed();
  expect(saved.key).toBe(saving.key);
  expect(handed()).toHaveLength(3); // The other toast was not sent again: that would restart its time.
  await act(async () => saved.onAutoClose());
  expect(left()).toEqual(['Other']);
  await show('Save failed', 'err', { id: 'form' });
  expect(handed()[3].key).not.toBe(saving.key);
  // The one that is already leaving reports once more; the new one with the same id stays.
  await act(async () => saved.onDismiss());
  expect(left()).toEqual(['Other', 'Save failed']);
  await act(async () => toasts.dismiss('form'));
  vi.runAllTimers();
  expect(sonner.dismissed).toEqual([handed()[3].key]);
  await act(async () => root.render(createElement(Harness)));
  expect(sonner.dismissed).toEqual([handed()[3].key, other.key]);
});

test('an action closes its toast and runs once however often it is pressed', async () => {
  await withSonner();
  const run = vi.fn();
  await show('Archived', 'ok', { action: { label: 'Undo', run } });
  const { action } = handed()[0];
  await act(async () => { action!.onClick(); action!.onClick(); });
  expect(run).toHaveBeenCalledOnce();
  expect(left()).toEqual([]);
});

test('time stands still while focus is on a toast', async () => {
  await withSonner();
  await show('Saved');
  const region = collectElements(body, (el) => el.className === 'toast-host')[0];
  const focus = (type: string) => act(async () => { region.dispatchEvent(new Event(type, { bubbles: true })); });
  await focus('focusin');
  await focus('focusout');
  expect(handed().map(({ key, duration }) => [key, duration])).toEqual([[100, 3000], [100, Infinity], [100, 3000]]);
});

test('what the mouse rests on opens and stands still, though a success takes no clicks before', async () => {
  await withSonner();
  const region = collectElements(body, (el) => el.className === 'toast-host')[0];
  const tops: number[] = [];
  Object.assign(region, { querySelector: () => null, querySelectorAll: () => tops.map((top) => ({ getBoundingClientRect: () => ({ left: 0, right: 300, top, bottom: top + 60 }) })) });
  const [page, button] = ['div', 'button'].map((tag) => region.parentNode!.appendChild(region.ownerDocument.createElement(tag)) as TestElement);
  const pointer = (type: string, at: object, target = page, rests = true) => act(async () => {
    target.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), at));
    if (rests) vi.advanceTimersByTime(80);
  });
  const times = () => handed().splice(0).map(({ duration }) => duration);
  await show('One');
  await show('Two');
  tops.push(100, 110);
  await pointer('pointermove', { pointerType: 'touch', clientX: 20, clientY: 130 });
  expect([times(), sonner.open]).toEqual([[3000, 3000], false]);
  // On its way across, and on a button that the pile covers.
  await pointer('pointermove', { pointerType: 'mouse', clientX: 20, clientY: 165 }, page, false);
  await pointer('pointermove', { pointerType: 'mouse', clientX: 20, clientY: 165 }, button);
  expect([times(), sonner.open, region.hasAttribute('data-hovered')]).toEqual([[], false, false]);
  await pointer('pointermove', { pointerType: 'mouse', clientX: 20, clientY: 165 });
  expect([times(), sonner.open, region.hasAttribute('data-hovered')]).toEqual([[Infinity, Infinity], true, true]);
  await pointer('pointermove', { pointerType: 'mouse', clientX: 20, clientY: 171 });
  expect([times(), sonner.open]).toEqual([[3000, 3000], false]);
  // Straight out of the window there is no further move.
  await pointer('pointermove', { pointerType: 'mouse', clientX: 299, clientY: 120 });
  await pointer('pointerout', { relatedTarget: null });
  expect([times(), sonner.open]).toEqual([[Infinity, Infinity, 3000, 3000], false]);
  // The last one left still has to be there for the mouse that dragged the others away. A toast that takes the mouse needs no rest.
  tops.pop();
  await pointer('pointermove', { pointerType: 'mouse', clientX: 20, clientY: 130 }, region, false);
  expect(region.hasAttribute('data-hovered')).toBe(true);
  // The wheel is for the page below.
  await pointer('wheel', {}, region);
  expect(region.hasAttribute('data-hovered')).toBe(false);
});

test('pointermove with 0 toasts bails out without synthetic mouseout, and only dispatches mouseout on inside-to-outside transitions', async () => {
  vi.stubGlobal('MouseEvent', Event);
  await withSonner();
  const region = collectElements(body, (el) => el.className === 'toast-host')[0];
  const mouseout = vi.fn();
  const ol = { dispatchEvent: mouseout };
  const tops: number[] = [];
  const getRect = vi.fn((top: number) => ({ left: 0, right: 300, top, bottom: top + 60 }));
  Object.assign(region, {
    querySelector: (sel: string) => (sel === 'ol' ? ol : null),
    querySelectorAll: () => tops.map((top) => ({ getBoundingClientRect: () => getRect(top) })),
  });
  const page = region.parentNode!.appendChild(region.ownerDocument.createElement('div')) as TestElement;
  const move = (clientX: number, clientY: number, target = page) => act(async () => {
    target.dispatchEvent(Object.assign(new Event('pointermove', { bubbles: true }), { pointerType: 'mouse', clientX, clientY }));
  });

  // With 0 toasts, pointermove across the page should not dispatch mouseout or read rects
  await move(50, 50);
  await move(120, 120);
  expect(getRect).not.toHaveBeenCalled();
  expect(mouseout).not.toHaveBeenCalled();

  // With a toast present, moving outside never dispatches synthetic mouseout
  tops.push(100);
  await move(50, 50);
  await move(60, 60);
  expect(mouseout).not.toHaveBeenCalled();

  // Entering the toast region and then leaving dispatches mouseout exactly once
  await move(20, 120);
  expect(mouseout).not.toHaveBeenCalled();
  await move(20, 200);
  expect(mouseout).toHaveBeenCalledTimes(1);

  // Subsequent moves outside do not re-dispatch mouseout
  await move(20, 250);
  await move(30, 300);
  expect(mouseout).toHaveBeenCalledTimes(1);
});

test('unmounting Toaster cancels any pending hover rest timer cleanly', async () => {
  await withSonner();
  const region = collectElements(body, (el) => el.className === 'toast-host')[0];
  Object.assign(region, {
    querySelector: () => null,
    querySelectorAll: () => [{ getBoundingClientRect: () => ({ left: 0, right: 300, top: 100, bottom: 160 }) }],
  });
  const page = region.parentNode!.appendChild(region.ownerDocument.createElement('div')) as TestElement;

  await show('Saved');
  await act(async () => {
    page.dispatchEvent(Object.assign(new Event('pointermove', { bubbles: true }), { pointerType: 'mouse', clientX: 20, clientY: 120 }));
  });
  // 80ms hover rest timer is now pending
  expect(vi.getTimerCount()).toBe(1);

  // Unmounting before 80ms must clear the pending timer
  await act(async () => root.unmount());
  expect(vi.getTimerCount()).toBe(0);
});
