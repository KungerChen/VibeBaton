import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { ToastHost, useToasts } from './Toast';

let root: Root;
let body: TestElement;
let push: ReturnType<typeof useToasts>['push'];

function Harness() {
  const toasts = useToasts();
  push = toasts.push;
  return createElement(ToastHost, { toasts: toasts.toasts, onDismiss: toasts.dismiss });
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
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const items = () => collectElements(body, (el) => el.className.startsWith('toast-host__item'));
const texts = () => items().map((el) => el.textContent);
const show = (...args: Parameters<typeof push>) => act(async () => push(...args));

test('a success leaves by itself while an earlier error stays until it is closed', async () => {
  await show('Save failed', 'err');
  await show('Saved');
  expect(items().map((el) => el.attributes.role)).toEqual(['alert', undefined]);
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(texts()).toEqual(['Save failed']);
  const close = collectElements(items()[0], (el) => el.tagName === 'BUTTON')[0];
  expect(close.attributes['aria-label']).toBeTruthy();
  await act(async () => (propsOf(close).onClick as () => void)());
  expect(texts()).toEqual([]);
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
