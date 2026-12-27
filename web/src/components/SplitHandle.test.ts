import { act, createElement } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { mount, propsOf, unmountAll } from '../testSupport/reactDom';
import { SplitHandle } from './SplitHandle';

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

describe('SplitHandle', () => {
  test('clears dragging state and ignores further moves when pointer capture is lost externally', async () => {
    const onChange = vi.fn();
    const { container } = await mount(createElement(SplitHandle, {
      ariaLabel: 'Resize pane',
      hint: 'Drag to resize',
      value: 300,
      min: 220,
      max: 440,
      defaultValue: 288,
      side: 'left',
      onChange,
    }));

    const handle = container.find('div', (el) => el.getAttribute('role') === 'separator')!;
    expect(handle.getAttribute('data-dragging')).toBe('false');

    let captured = false;
    const currentTarget = {
      setPointerCapture: vi.fn(() => { captured = true; }),
      hasPointerCapture: vi.fn(() => captured),
      releasePointerCapture: vi.fn(() => { captured = false; }),
    };
    const fire = (name: string, event: object) => act(async () => {
      (propsOf(handle)[name] as (e: object) => void)(event);
    });

    await fire('onPointerDown', { button: 0, pointerId: 7, clientX: 300, currentTarget });
    expect(handle.getAttribute('data-dragging')).toBe('true');
    expect(currentTarget.setPointerCapture).toHaveBeenCalledWith(7);

    await fire('onPointerMove', { pointerId: 7, clientX: 340, currentTarget });
    expect(onChange).toHaveBeenLastCalledWith(340);

    // Ignoring a lostpointercapture for an unrelated pointer keeps the active drag intact.
    await fire('onLostPointerCapture', { pointerId: 99, currentTarget });
    expect(handle.getAttribute('data-dragging')).toBe('true');

    // External capture loss (e.g. Alt-Tab / window blur) releases capture before firing lostpointercapture.
    captured = false;
    await fire('onLostPointerCapture', { pointerId: 7, currentTarget });
    expect(handle.getAttribute('data-dragging')).toBe('false');
    expect(currentTarget.releasePointerCapture).not.toHaveBeenCalled();

    // Subsequent pointer moves do not resize once capture was lost.
    onChange.mockClear();
    await fire('onPointerMove', { pointerId: 7, clientX: 400, currentTarget });
    expect(onChange).not.toHaveBeenCalled();
  });

  test('normal pointerup followed by lostpointercapture releases capture once', async () => {
    const onChange = vi.fn();
    const { container } = await mount(createElement(SplitHandle, {
      ariaLabel: 'Resize pane',
      hint: 'Drag to resize',
      value: 300,
      min: 220,
      max: 440,
      defaultValue: 288,
      side: 'right',
      onChange,
    }));

    const handle = container.find('div', (el) => el.getAttribute('role') === 'separator')!;
    let captured = false;
    const currentTarget = {
      setPointerCapture: vi.fn(() => { captured = true; }),
      hasPointerCapture: vi.fn(() => captured),
      releasePointerCapture: vi.fn(() => { captured = false; }),
    };
    const fire = (name: string, event: object) => act(async () => {
      (propsOf(handle)[name] as (e: object) => void)(event);
    });

    await fire('onPointerDown', { button: 0, pointerId: 3, clientX: 300, currentTarget });
    await fire('onPointerUp', { pointerId: 3, clientX: 280, currentTarget });
    await fire('onLostPointerCapture', { pointerId: 3, currentTarget });

    expect(handle.getAttribute('data-dragging')).toBe('false');
    expect(currentTarget.releasePointerCapture).toHaveBeenCalledOnce();
    expect(currentTarget.releasePointerCapture).toHaveBeenCalledWith(3);
  });
});
