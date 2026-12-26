// 受控 Popover 挂到触发器锚点，Escape 由浮层栈关闭并回焦；组合态不关闭，拒绝关闭留栈。
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, test, vi } from 'vitest';
import { hasActiveOverlay } from '../../lib/overlay';
import { collectElements, stubTestDom } from '../../testSupport/reactDom';
import { Popover } from './Popover';

test('opens an anchored dialog, closes once on Escape, and refocuses the trigger', async () => {
  const { doc, container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const anchor = doc.createElement('button');
  const other = doc.createElement('button');
  doc.body.appendChild(anchor);
  doc.body.appendChild(other);
  const anchorRef = { current: anchor as unknown as HTMLElement };
  const onClose = vi.fn(() => true);
  try {
    anchor.focus();
    await act(async () => root.render(createElement(Popover, {
      open: true,
      anchorRef,
      onClose,
      className: 'extra',
      'aria-label': 'Details',
      children: createElement('span', null, 'Body'),
    })));

    const dialog = collectElements(doc.body, el => el.getAttribute('role') === 'dialog')[0];
    expect(dialog).toBeTruthy();
    expect(container.contains(dialog)).toBe(false);
    expect(dialog.parentNode).toBe(doc.body);
    expect(dialog.className).toBe('ui-popover extra');
    expect(dialog.getAttribute('aria-label')).toBe('Details');
    expect(dialog.getAttribute('tabindex')).toBe('-1');
    expect(dialog.textContent).toBe('Body');
    expect(dialog.style.left).toBe('100px');
    expect(dialog.style.top).toBe('124px');
    expect(hasActiveOverlay()).toBe(true);
    expect(doc.activeElement).toBe(anchor);

    other.focus();
    const escape = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    await act(async () => {
      anchor.dispatchEvent(escape);
      await Promise.resolve();
    });
    expect(escape.defaultPrevented).toBe(true);
    expect(onClose).toHaveBeenCalledOnce();
    expect(hasActiveOverlay()).toBe(false);
    expect(doc.activeElement).toBe(anchor);

    await act(async () => root.render(createElement(Popover, { open: false, anchorRef, onClose })));
    expect(collectElements(doc.body, el => el.getAttribute('role') === 'dialog')).toHaveLength(0);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('ignores composing Escape, keeps the layer when onClose rejects, and portals into an enclosing dialog', async () => {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const hostDialog = doc.createElement('dialog');
  hostDialog.setAttribute('open', '');
  const anchor = doc.createElement('button');
  const other = doc.createElement('button');
  hostDialog.appendChild(anchor);
  hostDialog.appendChild(other);
  doc.body.appendChild(hostDialog);
  const anchorRef = { current: anchor as unknown as HTMLElement };
  const onClose = vi.fn(() => false);
  try {
    await act(async () => root.render(createElement(Popover, {
      open: true,
      anchorRef,
      onClose,
      children: null,
    })));

    const dialog = collectElements(doc.body, el => el.getAttribute('role') === 'dialog')[0];
    expect(dialog.parentNode).toBe(hostDialog);
    expect(hasActiveOverlay()).toBe(true);

    const escape = (init: Record<string, unknown> = {}) =>
      Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape', ...init });
    for (const init of [{ isComposing: true }, { keyCode: 229 }]) {
      const event = escape(init);
      act(() => { anchor.dispatchEvent(event); });
      expect(event.defaultPrevented).toBe(true);
      expect(onClose).not.toHaveBeenCalled();
      expect(hasActiveOverlay()).toBe(true);
    }

    other.focus();
    const rejected = escape();
    await act(async () => {
      anchor.dispatchEvent(rejected);
      await Promise.resolve();
    });
    expect(rejected.defaultPrevented).toBe(true);
    expect(onClose).toHaveBeenCalledOnce();
    expect(hasActiveOverlay()).toBe(true);
    expect(doc.activeElement).toBe(other);

    onClose.mockReturnValue(true);
    const allowed = escape();
    await act(async () => {
      anchor.dispatchEvent(allowed);
      await Promise.resolve();
    });
    expect(onClose).toHaveBeenCalledTimes(2);
    expect(hasActiveOverlay()).toBe(false);
    expect(doc.activeElement).toBe(anchor);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('does not register or render while open is false', async () => {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const anchor = doc.createElement('button');
  const anchorRef = { current: anchor as unknown as HTMLElement };
  const onClose = vi.fn();
  try {
    await act(async () => root.render(createElement(Popover, { open: false, anchorRef, onClose, children: null })));
    expect(collectElements(doc.body, el => el.getAttribute('role') === 'dialog')).toHaveLength(0);
    expect(hasActiveOverlay()).toBe(false);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('a click outside asks to close and says where it was, a click on the trigger or inside does not', async () => {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const anchor = doc.createElement('button');
  const outside = doc.createElement('button');
  doc.body.appendChild(anchor);
  doc.body.appendChild(outside);
  const onClose = vi.fn((_event?: Event) => false);
  try {
    await act(async () => root.render(createElement(Popover, {
      open: true, anchorRef: { current: anchor as unknown as HTMLElement }, onClose, children: createElement('span', null, 'Body'),
    })));
    const inside = collectElements(doc.body, el => el.tagName === 'SPAN')[0];
    const press = (target: typeof outside) => act(async () => { target.dispatchEvent(new Event('pointerdown', { bubbles: true })); });
    await press(inside);
    await press(anchor);
    expect(onClose).not.toHaveBeenCalled();
    await press(outside);
    expect(onClose).toHaveBeenCalledOnce();
    expect(onClose.mock.calls[0][0]?.target).toBe(outside);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
