// 四向键循环且跳过禁用项；选中或首个可用项是唯一 tab stop；radiogroup / radio 语义。
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, test, vi } from 'vitest';
import { collectElements, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { Segmented } from './Segmented';

const OPTIONS = [
  { value: 'a', label: 'A' },
  { value: 'b', label: 'B', disabled: true },
  { value: 'c', label: 'C' },
  { value: 'd', label: 'D' },
] as const;

test('renders radiogroup semantics, roving tabindex, checked state, disabled option, and click selection', async () => {
  const { container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const onChange = vi.fn();
  try {
    await act(async () => root.render(createElement(Segmented, {
      'aria-label': 'Mode',
      options: OPTIONS,
      value: 'a',
      onChange,
      className: 'extra',
    })));

    const group = container.querySelectorAll('[role="radiogroup"]')[0];
    expect(group.getAttribute('aria-label')).toBe('Mode');
    expect(group.className).toBe('ui-segmented extra');

    const radios = collectElements(container, el => el.getAttribute('role') === 'radio');
    expect(radios.map(radio => radio.textContent)).toEqual(['A', 'B', 'C', 'D']);
    expect(radios.map(radio => radio.getAttribute('aria-checked'))).toEqual(['true', 'false', 'false', 'false']);
    expect(radios.map(radio => radio.getAttribute('tabindex'))).toEqual(['0', '-1', '-1', '-1']);
    expect(radios.every(radio => radio.getAttribute('type') === 'button')).toBe(true);
    expect(radios[1].hasAttribute('disabled')).toBe(true);
    expect(radios[0].hasAttribute('disabled')).toBe(false);

    act(() => { radios[2].dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
    expect(onChange).toHaveBeenCalledWith('c');
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('all four arrow keys move focus cyclically across enabled options and skip disabled ones', async () => {
  const { doc, container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const onChange = vi.fn();
  try {
    await act(async () => root.render(createElement(Segmented, {
      'aria-label': 'Mode',
      options: OPTIONS,
      value: 'a',
      onChange,
    })));
    const radios = collectElements(container, el => el.getAttribute('role') === 'radio');
    const active = () => doc.activeElement as TestElement;
    radios[0].focus();

    const steps = [
      ['ArrowRight', radios[2]],
      ['ArrowDown', radios[3]],
      ['ArrowRight', radios[0]],
      ['ArrowLeft', radios[3]],
      ['ArrowUp', radios[2]],
      ['ArrowLeft', radios[0]],
    ] as const;
    for (const [key, next] of steps) {
      const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key });
      act(() => { active().dispatchEvent(event); });
      expect(event.defaultPrevented).toBe(true);
      expect(active()).toBe(next);
    }
    expect(onChange.mock.calls.map(call => call[0])).toEqual(['c', 'd', 'a', 'd', 'c', 'a']);

    const ignored = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Enter' });
    act(() => { active().dispatchEvent(ignored); });
    expect(ignored.defaultPrevented).toBe(false);
    expect(active()).toBe(radios[0]);
    expect(onChange).toHaveBeenCalledTimes(6);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('falls back to the first enabled option for the tab stop when the controlled value is disabled', async () => {
  const { container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const onChange = vi.fn();
  try {
    await act(async () => root.render(createElement(Segmented, {
      'aria-label': 'Mode',
      options: OPTIONS,
      value: 'b',
      onChange,
    })));
    const radios = () => collectElements(container, el => el.getAttribute('role') === 'radio');
    expect(radios().map(radio => radio.getAttribute('aria-checked'))).toEqual(['false', 'true', 'false', 'false']);
    expect(radios().map(radio => radio.getAttribute('tabindex'))).toEqual(['0', '-1', '-1', '-1']);

    await act(async () => root.render(createElement(Segmented, {
      'aria-label': 'Mode',
      options: OPTIONS,
      value: 'c',
      onChange,
    })));
    expect(radios().map(radio => radio.getAttribute('aria-checked'))).toEqual(['false', 'false', 'true', 'false']);
    expect(radios().map(radio => radio.getAttribute('tabindex'))).toEqual(['-1', '-1', '0', '-1']);

    await act(async () => root.render(createElement(Segmented, {
      'aria-label': 'Mode',
      options: OPTIONS.map(option => ({ ...option, disabled: true })),
      value: 'a',
      onChange,
    })));
    expect(radios().map(radio => radio.getAttribute('tabindex'))).toEqual(['-1', '-1', '-1', '-1']);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
