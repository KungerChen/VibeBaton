// 菜单打开聚焦选中项或首个可用项；方向键循环、Home/End 跳转并跳过禁用行；Escape 关闭回焦。
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, test, vi } from 'vitest';
import { hasActiveOverlay } from '../../lib/overlay';
import { collectElements, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { Menu } from './Menu';

function rowsOf(menu: TestElement) {
  return collectElements(menu, el =>
    ['menuitem', 'menuitemradio', 'menuitemcheckbox'].includes(el.getAttribute('role') ?? ''));
}

test('opens with menu semantics, focuses the checked row, and filters disabled rows', async () => {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const anchor = doc.createElement('button');
  doc.body.appendChild(anchor);
  const anchorRef = { current: anchor as unknown as HTMLElement };
  const onClose = vi.fn(() => true);
  try {
    await act(async () => root.render(createElement(Menu, {
      open: true,
      anchorRef,
      onClose,
      className: 'extra',
      'aria-label': 'View options',
      children: [
        createElement('button', { key: 'a', role: 'menuitem', disabled: true }, 'Disabled'),
        createElement('button', { key: 'b', role: 'menuitem' }, 'First enabled'),
        createElement('button', { key: 'c', role: 'menuitemradio', 'aria-checked': 'true' }, 'Checked'),
        createElement('button', { key: 'd', role: 'menuitem', 'aria-disabled': 'true' }, 'Aria disabled'),
      ],
    })));

    const menu = collectElements(doc.body, el => el.getAttribute('role') === 'menu')[0];
    expect(menu).toBeTruthy();
    expect(menu.parentNode).toBe(doc.body);
    expect(menu.className).toContain('ui-menu');
    expect(menu.className).toContain('ui-popover');
    expect(menu.className).toContain('extra');
    expect(menu.getAttribute('aria-label')).toBe('View options');
    expect(menu.getAttribute('tabindex')).toBe('-1');
    const rows = rowsOf(menu);
    expect(rows.map(row => row.textContent)).toEqual(['Disabled', 'First enabled', 'Checked', 'Aria disabled']);
    expect(rows[0].hasAttribute('disabled')).toBe(true);
    expect(rows[3].getAttribute('aria-disabled')).toBe('true');
    expect(doc.activeElement).toBe(rows[2]);
    expect(hasActiveOverlay()).toBe(true);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('arrow keys, Home, and End cycle through enabled rows and skip disabled rows', async () => {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const anchor = doc.createElement('button');
  doc.body.appendChild(anchor);
  const anchorRef = { current: anchor as unknown as HTMLElement };
  const onKeyDown = vi.fn();
  try {
    await act(async () => root.render(createElement(Menu, {
      open: true,
      anchorRef,
      onClose: vi.fn(() => true),
      onKeyDown,
      'aria-label': 'Actions',
      children: [
        createElement('button', { key: 'one', role: 'menuitem' }, 'One'),
        createElement('button', { key: 'two', role: 'menuitem', disabled: true }, 'Two'),
        createElement('button', { key: 'three', role: 'menuitem', 'aria-disabled': 'true' }, 'Three'),
        createElement('button', { key: 'four', role: 'menuitemcheckbox', 'aria-checked': 'false' }, 'Four'),
        createElement('button', { key: 'five', role: 'menuitem' }, 'Five'),
      ],
    })));

    const menu = collectElements(doc.body, el => el.getAttribute('role') === 'menu')[0];
    const rows = rowsOf(menu);
    const active = () => doc.activeElement as TestElement;
    expect(active()).toBe(rows[0]);

    const steps = [
      ['ArrowDown', rows[3]],
      ['ArrowDown', rows[4]],
      ['ArrowDown', rows[0]],
      ['ArrowUp', rows[4]],
      ['Home', rows[0]],
      ['End', rows[4]],
      ['ArrowUp', rows[3]],
    ] as const;
    for (const [key, next] of steps) {
      const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key });
      act(() => { active().dispatchEvent(event); });
      expect(event.defaultPrevented).toBe(true);
      expect(active()).toBe(next);
    }

    const ignored = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Tab' });
    act(() => { active().dispatchEvent(ignored); });
    expect(ignored.defaultPrevented).toBe(false);
    expect(active()).toBe(rows[3]);
    expect(onKeyDown).toHaveBeenCalledTimes(8);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('Escape closes the menu once and returns focus to the trigger', async () => {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const anchor = doc.createElement('button');
  doc.body.appendChild(anchor);
  const anchorRef = { current: anchor as unknown as HTMLElement };
  const onClose = vi.fn(() => true);
  try {
    anchor.focus();
    await act(async () => root.render(createElement(Menu, {
      open: true,
      anchorRef,
      onClose,
      'aria-label': 'Actions',
      children: [
        createElement('button', { key: 'one', role: 'menuitem' }, 'One'),
        createElement('button', { key: 'two', role: 'menuitem' }, 'Two'),
      ],
    })));

    const menu = collectElements(doc.body, el => el.getAttribute('role') === 'menu')[0];
    const rows = rowsOf(menu);
    expect(doc.activeElement).toBe(rows[0]);
    const escape = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    await act(async () => {
      rows[0].dispatchEvent(escape);
      await Promise.resolve();
    });
    expect(onClose).toHaveBeenCalledOnce();
    expect(hasActiveOverlay()).toBe(false);
    expect(doc.activeElement).toBe(anchor);

    await act(async () => root.render(createElement(Menu, {
      open: false,
      anchorRef,
      onClose,
      'aria-label': 'Actions',
      children: null,
    })));
    expect(collectElements(doc.body, el => el.getAttribute('role') === 'menu')).toHaveLength(0);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('respects a consumer onKeyDown that prevents default', async () => {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const anchor = doc.createElement('button');
  doc.body.appendChild(anchor);
  const anchorRef = { current: anchor as unknown as HTMLElement };
  try {
    await act(async () => root.render(createElement(Menu, {
      open: true,
      anchorRef,
      onClose: vi.fn(() => true),
      onKeyDown: event => event.preventDefault(),
      'aria-label': 'Actions',
      children: [
        createElement('button', { key: 'one', role: 'menuitem' }, 'One'),
        createElement('button', { key: 'two', role: 'menuitem' }, 'Two'),
      ],
    })));

    const menu = collectElements(doc.body, el => el.getAttribute('role') === 'menu')[0];
    const rows = rowsOf(menu);
    const first = rows[0];
    expect(doc.activeElement).toBe(first);
    const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'ArrowDown' });
    act(() => { first.dispatchEvent(event); });
    expect(event.defaultPrevented).toBe(true);
    expect(doc.activeElement).toBe(first);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
