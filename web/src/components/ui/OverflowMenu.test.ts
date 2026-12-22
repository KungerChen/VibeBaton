// 点击打开、方向键移动、Escape 与外部点击关闭；选中后先关闭再回调；空 items 不渲染。
import { act, createElement, useState, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { hasActiveOverlay, useExclusiveOverlay } from '../../lib/overlay';
import { collectElements, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { OverflowMenu, type OverflowMenuItem } from './OverflowMenu';

afterEach(() => vi.unstubAllGlobals());

async function mount(items: OverflowMenuItem[], sibling?: ReactNode) {
  const { doc, container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const render = (next: OverflowMenuItem[]) =>
    act(async () => root.render([createElement(OverflowMenu, { key: 'menu', label: 'More', items: next, className: 'extra' }), sibling]));
  await render(items);
  return {
    doc, container, root, render,
    trigger: container.querySelectorAll('[data-overflow-trigger="true"]')[0],
    rows: () => collectElements(doc.body, el => el.getAttribute('role') === 'menuitem'),
    fire: (target: TestElement, type: string, key?: string) => act(async () => {
      target.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), { key }));
    }),
  };
}

test('opens from the trigger, moves with arrows, and closes on Escape or an outside press', async () => {
  const { doc, root, trigger, rows, fire } = await mount([
    { id: 'a', label: 'Alpha', icon: createElement('svg'), onSelect: vi.fn() },
    { id: 'b', label: 'Beta', onSelect: vi.fn() },
  ]);
  try {
    expect(trigger.className).toMatch(/\bh-7 w-7\b.*\bextra\b/);
    expect(['aria-label', 'aria-haspopup', 'aria-expanded'].map(name => trigger.getAttribute(name)))
      .toEqual(['More', 'menu', 'false']);

    await fire(trigger, 'click');
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    expect(rows().map(row => row.textContent)).toEqual(['Alpha', 'Beta']);
    expect(doc.activeElement).toBe(rows()[0]);
    await fire(rows()[0], 'keydown', 'ArrowDown');
    expect(doc.activeElement).toBe(rows()[1]);

    await fire(rows()[1], 'keydown', 'Escape');
    expect(rows()).toHaveLength(0);
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    expect(doc.activeElement).toBe(trigger);

    await fire(trigger, 'click');
    await fire(rows()[0], 'pointerdown');
    expect(rows()).toHaveLength(2);
    await fire(doc.body, 'pointerdown');
    expect(rows()).toHaveLength(0);
  } finally {
    await act(async () => root.unmount());
  }
});

test('unmounts the menu and releases the overlay before calling onSelect', async () => {
  const onSelect = vi.fn(() => {
    expect(rows()).toHaveLength(0);
    expect(hasActiveOverlay()).toBe(false);
  });
  const { doc, root, trigger, rows, fire } = await mount([{ id: 'a', label: 'Alpha', onSelect }]);
  try {
    await fire(trigger, 'click');
    await fire(rows()[0], 'click');
    expect(onSelect).toHaveBeenCalledOnce();
    expect(onSelect.mock.results[0].type).toBe('return');
    expect(doc.activeElement).toBe(trigger);
  } finally {
    await act(async () => root.unmount());
  }
});

test('an always-mounted overlay opened from the menu returns focus to the trigger', async () => {
  let setShown!: (shown: boolean) => void;
  function Drawer() {
    const [shown, set] = useState(false);
    setShown = set;
    useExclusiveOverlay('drawer', shown, () => set(false));
    return null;
  }
  const { doc, root, trigger, rows, fire } = await mount(
    [{ id: 'a', label: 'Alpha', onSelect: () => setShown(true) }], createElement(Drawer, { key: 'drawer' }));
  // 浏览器移除含焦点的节点时，焦点回到 body。
  const removeChild = doc.body.removeChild.bind(doc.body);
  doc.body.removeChild = node => {
    if ((node as TestElement).contains(doc.activeElement)) doc.body.focus();
    return removeChild(node);
  };
  try {
    await fire(trigger, 'click');
    // act 会推迟更新，掩盖 React 与回焦微任务的真实先后。
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', false);
    rows()[0].dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    await new Promise(resolve => setTimeout(resolve));
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    expect(hasActiveOverlay()).toBe(true);

    doc.body.focus();
    await fire(doc.body, 'keydown', 'Escape');
    expect(hasActiveOverlay()).toBe(false);
    expect(doc.activeElement).toBe(trigger);
  } finally {
    await act(async () => root.unmount());
  }
});

test('renders nothing without items and stays closed when items return', async () => {
  const items = [{ id: 'a', label: 'Alpha', onSelect: vi.fn() }];
  const { container, root, trigger, rows, render, fire } = await mount(items);
  try {
    await fire(trigger, 'click');
    await render([]);
    expect(container.childNodes).toHaveLength(0);
    await render(items);
    expect(container.childNodes).toHaveLength(1);
    expect(rows()).toHaveLength(0);
  } finally {
    await act(async () => root.unmount());
  }
});

test('single Escape closes menu after trigger hover and resize-hide closes menu', async () => {
  const { doc, root, trigger, rows, fire } = await mount([{ id: 'a', label: 'Alpha', onSelect: vi.fn() }]);
  try {
    // X-B1: hover trigger, open menu, single Escape closes menu & restores focus (Tooltip disabled while open).
    await fire(trigger.parentNode as TestElement, 'mouseenter');
    await fire(trigger, 'click');
    expect(rows()).toHaveLength(1);
    await fire(doc.body, 'keydown', 'Escape');
    expect(rows()).toHaveLength(0);
    expect(doc.activeElement).toBe(trigger);

    // X-B2: widening viewport hides trigger (zero rect) and closes open menu.
    await fire(trigger, 'click');
    expect(rows()).toHaveLength(1);
    trigger.rect = { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 };
    await act(async () => { window.dispatchEvent(new Event('resize')); });
    expect(rows()).toHaveLength(0);
  } finally {
    await act(async () => root.unmount());
  }
});
