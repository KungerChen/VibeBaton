// 悬停或聚焦延迟显示，Escape 立即隐藏；不注册浮层、不抢焦点，组合态 Escape 不误隐藏。
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { hasActiveOverlay } from '../../lib/overlay';
import { collectElements, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { Tooltip } from './Tooltip';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function tooltips(doc: Parameters<typeof collectElements>[0]) {
  return collectElements(doc, el => el.getAttribute('role') === 'tooltip');
}

test('shows on hover after showDelay, links aria-describedby, hides on Escape, and keeps focus off the tooltip', async () => {
  vi.useFakeTimers();
  const { doc, container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  try {
    await act(async () => root.render(createElement(Tooltip, {
      content: 'Helpful tip',
      children: createElement('button', { 'aria-describedby': 'existing' }, '?'),
    })));
    const button = collectElements(container, el => el.tagName === 'BUTTON')[0];
    const trigger = container.querySelectorAll('.ui-tooltip-trigger')[0];
    button.focus();
    expect(doc.activeElement).toBe(button);
    expect(button.getAttribute('aria-describedby')).toBe('existing');

    act(() => (propsOf(trigger).onMouseEnter as () => void)());
    act(() => { vi.advanceTimersByTime(399); });
    expect(tooltips(doc.body)).toHaveLength(0);
    expect(hasActiveOverlay()).toBe(false);
    act(() => { vi.advanceTimersByTime(1); });

    const [tooltip] = tooltips(doc.body);
    expect(tooltip).toBeTruthy();
    expect(tooltip.textContent).toBe('Helpful tip');
    expect(tooltip.className).toBe('ui-tooltip');
    expect(tooltip.parentNode).toBe(doc.body);
    expect((button.getAttribute('aria-describedby') ?? '').split(/\s+/))
      .toEqual(['existing', tooltip.getAttribute('id')]);
    expect(hasActiveOverlay()).toBe(false);
    expect(doc.activeElement).toBe(button);

    const escape = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    act(() => { button.dispatchEvent(escape); });
    expect(escape.defaultPrevented).toBe(true);
    expect(tooltips(doc.body)).toHaveLength(0);
    expect(button.getAttribute('aria-describedby')).toBe('existing');
    expect(doc.activeElement).toBe(button);
    expect(hasActiveOverlay()).toBe(false);
  } finally {
    await act(async () => root.unmount());
  }
});

test('shows on focus without stealing it, ignores composing Escape, and hides on Escape with focus intact', async () => {
  vi.useFakeTimers();
  const { doc, container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  try {
    await act(async () => root.render(createElement(Tooltip, {
      content: 'Focus tip',
      showDelay: 10,
      children: createElement('button', null, 'i'),
    })));
    const button = collectElements(container, el => el.tagName === 'BUTTON')[0];
    const trigger = container.querySelectorAll('.ui-tooltip-trigger')[0];
    button.focus();
    expect(doc.activeElement).toBe(button);

    act(() => (propsOf(trigger).onFocus as () => void)());
    act(() => { vi.advanceTimersByTime(10); });
    const [tooltip] = tooltips(doc.body);
    expect(tooltip).toBeTruthy();
    expect(tooltip.textContent).toBe('Focus tip');
    expect(button.getAttribute('aria-describedby')).toBe(tooltip.getAttribute('id'));
    expect(doc.activeElement).toBe(button);
    expect(hasActiveOverlay()).toBe(false);

    const composing = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), {
      key: 'Escape',
      isComposing: true,
    });
    act(() => { button.dispatchEvent(composing); });
    expect(composing.defaultPrevented).toBe(false);
    expect(tooltips(doc.body)).toHaveLength(1);
    expect(doc.activeElement).toBe(button);

    const escape = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    act(() => { button.dispatchEvent(escape); });
    expect(escape.defaultPrevented).toBe(true);
    expect(tooltips(doc.body)).toHaveLength(0);
    expect(button.getAttribute('aria-describedby')).toBeNull();
    expect(doc.activeElement).toBe(button);
  } finally {
    await act(async () => root.unmount());
  }
});

test('honors showDelay and hideDelay, cancels a pending show on leave, and keeps visibility while focused', async () => {
  vi.useFakeTimers();
  const { doc, container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  try {
    await act(async () => root.render(createElement(Tooltip, {
      content: 'Delayed tip',
      showDelay: 20,
      hideDelay: 30,
      children: createElement('button', null, 'i'),
    })));
    const button = collectElements(container, el => el.tagName === 'BUTTON')[0];
    const trigger = container.querySelectorAll('.ui-tooltip-trigger')[0];
    button.focus();

    act(() => (propsOf(trigger).onMouseEnter as () => void)());
    act(() => (propsOf(trigger).onMouseLeave as () => void)());
    act(() => { vi.advanceTimersByTime(100); });
    expect(tooltips(doc.body)).toHaveLength(0);

    act(() => (propsOf(trigger).onMouseEnter as () => void)());
    act(() => { vi.advanceTimersByTime(19); });
    expect(tooltips(doc.body)).toHaveLength(0);
    act(() => { vi.advanceTimersByTime(1); });
    expect(tooltips(doc.body)).toHaveLength(1);

    act(() => (propsOf(trigger).onFocus as () => void)());
    act(() => (propsOf(trigger).onMouseLeave as () => void)());
    act(() => { vi.advanceTimersByTime(100); });
    expect(tooltips(doc.body)).toHaveLength(1);
    expect(doc.activeElement).toBe(button);

    act(() => (propsOf(trigger).onBlur as () => void)());
    act(() => { vi.advanceTimersByTime(29); });
    expect(tooltips(doc.body)).toHaveLength(1);
    act(() => { vi.advanceTimersByTime(1); });
    expect(tooltips(doc.body)).toHaveLength(0);
  } finally {
    await act(async () => root.unmount());
  }
});
