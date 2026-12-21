// Toast 只迁移宿主，不注册 Escape，不移动焦点，也不要求 Popover API。
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, test, vi } from 'vitest';
import { ToastHost } from '../components/ui/Toast';
import { collectElements, stubTestDom, TestDocument, type TestElement } from '../testSupport/reactDom';
import { hasActiveOverlay } from './overlay';
import { mountTopLayerHost, openDialog } from './topLayerHost';

function stubDialogObserver() {
  let notify: (records: { attributeName: string; target: TestElement }[]) => void;
  vi.stubGlobal('MutationObserver', class {
    constructor(callback: typeof notify) { notify = callback; }
    observe() {}
    disconnect() {}
  });
  return (target: TestElement) => notify([{ attributeName: 'open', target }]);
}

test('先显示 Toast，再逆 DOM 顺序打开两层 dialog，关闭时逐层返回', async () => {
  const { doc, root, container } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const notifyOpenChange = stubDialogObserver();
  Object.assign(doc, { querySelectorAll: (selector: string) => doc.body.querySelectorAll(selector) });
  try {
    await act(async () => root.render(createElement(ToastHost, { toasts: [{ id: 1, kind: 'ok', message: 'Done' }] })));
    const toast = container.querySelectorAll('.toast-host')[0];
    const outer = doc.createElement('dialog'), inner = doc.createElement('dialog');
    doc.body.appendChild(inner);
    doc.body.appendChild(outer);
    expect(toast.textContent).toContain('Done');
    expect(toast.getAttribute('aria-live')).toBe('polite');
    expect('showPopover' in toast).toBe(false);
    for (const [dialog, parent] of [[outer, outer], [inner, inner], [inner, outer], [outer, container]]) {
      if (dialog === parent) dialog.setAttribute('open', '');
      else dialog.removeAttribute('open');
      parent.focus();
      notifyOpenChange(dialog);
      expect(parent.contains(toast)).toBe(true);
      expect(doc.activeElement).toBe(parent);
      expect(hasActiveOverlay()).toBe(false);
    }
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('openDialog prefers the dialog containing focus, otherwise the last open dialog', () => {
  const doc = new TestDocument();
  Object.assign(doc, { querySelectorAll: (selector: string) => doc.body.querySelectorAll(selector) });
  const dialogOf = () => openDialog(doc as unknown as Document);
  const outer = doc.createElement('dialog');
  const inner = doc.createElement('dialog');
  const button = doc.createElement('button');
  doc.body.appendChild(outer);
  doc.body.appendChild(inner);
  expect(dialogOf()).toBeNull();
  outer.setAttribute('open', '');
  expect(dialogOf()).toBe(outer);
  inner.setAttribute('open', '');
  expect(dialogOf()).toBe(inner);
  inner.appendChild(button);
  button.focus();
  expect(dialogOf()).toBe(inner);
  outer.appendChild(button);
  button.focus();
  expect(dialogOf()).toBe(outer);
  outer.removeAttribute('open');
  expect(dialogOf()).toBe(inner);
  inner.removeAttribute('open');
  expect(dialogOf()).toBeNull();
});

test('mountTopLayerHost follows a nested focused dialog back through outer to home', () => {
  const doc = new TestDocument();
  Object.assign(doc, { querySelectorAll: (selector: string) => doc.body.querySelectorAll(selector) });
  const notifyOpenChange = stubDialogObserver();
  try {
    const home = doc.createElement('section');
    const host = doc.createElement('div');
    const outer = doc.createElement('dialog');
    const inner = doc.createElement('dialog');
    const outerControl = doc.createElement('button');
    const innerControl = doc.createElement('button');
    doc.body.appendChild(home);
    doc.body.appendChild(outer);
    outer.appendChild(outerControl);
    outer.appendChild(inner);
    inner.appendChild(innerControl);
    outer.setAttribute('open', '');
    inner.setAttribute('open', '');
    innerControl.focus();
    const stop = mountTopLayerHost(host as unknown as HTMLElement, home as unknown as Node);
    try {
      expect(host.parentNode).toBe(inner);
      expect(doc.activeElement).toBe(innerControl);

      inner.removeAttribute('open');
      notifyOpenChange(inner);
      expect(host.parentNode).toBe(outer);
      expect(doc.activeElement).toBe(innerControl);

      outer.removeAttribute('open');
      notifyOpenChange(outer);
      expect(host.parentNode).toBe(home);
      expect(doc.activeElement).toBe(innerControl);
    } finally {
      stop();
    }
  } finally {
    vi.unstubAllGlobals();
  }
});

test('mountTopLayerHost falls back to home without MutationObserver and cleans up its host', () => {
  const doc = new TestDocument();
  Object.assign(doc, { querySelectorAll: (selector: string) => doc.body.querySelectorAll(selector) });
  vi.stubGlobal('MutationObserver', undefined);
  try {
    const home = doc.createElement('section');
    const host = doc.createElement('div');
    doc.body.appendChild(home);
    const mount = () => mountTopLayerHost(host as unknown as HTMLElement, home as unknown as Node);
    const stopHome = mount();
    expect(host.parentNode).toBe(home);
    expect('showPopover' in host).toBe(false);
    stopHome();
    expect(host.parentNode).toBeNull();

    const dialog = doc.createElement('dialog');
    dialog.setAttribute('open', '');
    doc.body.appendChild(dialog);
    const stopDialog = mount();
    expect(host.parentNode).toBe(dialog);
    stopDialog();
    expect(host.parentNode).toBeNull();
  } finally {
    vi.unstubAllGlobals();
  }
});

test('ToastHost keeps aria-live polite and focus stable while toasts update without Popover API', async () => {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  vi.stubGlobal('MutationObserver', undefined);
  try {
    await act(async () => root.render(createElement(ToastHost, {
      toasts: [{ id: 1, kind: 'ok', message: 'Saved' }],
    })));
    const outside = doc.createElement('input');
    doc.body.appendChild(outside);
    outside.focus();
    const live = collectElements(doc.body, el => el.className === 'toast-host')[0];
    expect(live.textContent).toContain('Saved');
    expect(live.getAttribute('aria-live')).toBe('polite');
    expect(live.getAttribute('aria-relevant')).toBe('additions');
    expect('showPopover' in live).toBe(false);
    expect(hasActiveOverlay()).toBe(false);
    expect(doc.activeElement).toBe(outside);

    await act(async () => root.render(createElement(ToastHost, {
      toasts: [
        { id: 1, kind: 'ok', message: 'Saved' },
        { id: 2, kind: 'err', message: 'Failed' },
      ],
    })));
    const updated = collectElements(doc.body, el => el.className === 'toast-host')[0];
    expect(updated.textContent).toContain('Saved');
    expect(updated.textContent).toContain('Failed');
    expect(updated.getAttribute('aria-live')).toBe('polite');
    expect('showPopover' in updated).toBe(false);
    expect(doc.activeElement).toBe(outside);
    expect(hasActiveOverlay()).toBe(false);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
