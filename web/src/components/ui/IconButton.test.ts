// 可访问名称强制校验；仅允许两种图标尺寸，保留原生按钮的键盘与禁用语义。
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, test, vi } from 'vitest';
import { collectElements, propsOf, resolveControlLabelText, stubTestDom } from '../../testSupport/reactDom';
import { IconButton, type IconButtonProps } from './IconButton';

describe('IconButton accessible name', () => {
  test('throws when neither aria-label nor aria-labelledby provides non-blank text', () => {
    const invalid = [
      {},
      { 'aria-label': '' },
      { 'aria-label': '   ' },
      { 'aria-labelledby': ' ' },
    ] as IconButtonProps[];
    for (const props of invalid) {
      expect(() => IconButton(props)).toThrow('IconButton requires aria-label or aria-labelledby');
    }
  });
});

test('renders a named native button with both icon sizes, click, keyboard passthrough, and disabled state', async () => {
  const { container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const onClick = vi.fn();
  const onKeyDown = vi.fn();
  try {
    await act(async () => root.render(createElement('div', null,
      createElement(IconButton, { 'aria-label': 'Close', onClick, onKeyDown }, 'x'),
      createElement(IconButton, { 'aria-labelledby': 'settings-label', size: 'icon-sm' }, 'y'),
      createElement('span', { id: 'settings-label' }, 'Settings'),
    )));

    const [close, settings] = collectElements(container, el => el.tagName === 'BUTTON');
    expect(close.tagName).toBe('BUTTON');
    expect(close.getAttribute('type')).toBe('button');
    expect(close.getAttribute('aria-label')).toBe('Close');
    expect(close.className).toContain('h-8 w-8');
    expect(resolveControlLabelText(close, container)).toBe('Close');

    expect(settings.getAttribute('type')).toBe('button');
    expect(settings.getAttribute('aria-labelledby')).toBe('settings-label');
    expect(settings.className).toContain('h-7 w-7');
    expect(resolveControlLabelText(settings, container)).toBe('Settings');

    act(() => { close.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
    expect(onClick).toHaveBeenCalledOnce();

    for (const key of ['Enter', ' ']) {
      const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key });
      act(() => { close.dispatchEvent(event); });
      expect(event.defaultPrevented).toBe(false);
    }
    expect(onKeyDown).toHaveBeenCalledTimes(2);
    expect((onKeyDown.mock.calls[0]?.[0] as KeyboardEvent).key).toBe('Enter');

    await act(async () => root.render(createElement(IconButton, {
      'aria-label': 'Disabled action',
      disabled: true,
    }, 'z')));
    const disabled = collectElements(container, el => el.tagName === 'BUTTON')[0];
    expect(disabled.hasAttribute('disabled')).toBe(true);
    expect(propsOf(disabled).disabled).toBe(true);
    expect(disabled.getAttribute('aria-label')).toBe('Disabled action');
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
