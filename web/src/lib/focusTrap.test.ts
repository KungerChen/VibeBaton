import { describe, expect, test, vi } from 'vitest';
import { TestDocument, TestElement } from '../testSupport/reactDom';
import { containTabFocus } from './focusTrap';

function createTabEvent(shiftKey = false) {
  const event = {
    key: 'Tab',
    shiftKey,
    defaultPrevented: false,
    preventDefault: vi.fn(() => { event.defaultPrevented = true; }),
  };
  return event;
}

function append(parent: TestElement, tag: string, attrs: Record<string, string> = {}) {
  const el = parent.ownerDocument.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, v);
  }
  parent.appendChild(el);
  return el;
}

describe('containTabFocus', () => {
  test('skips controls disabled via fieldset, hidden inputs, [hidden]/[inert] subtrees, and negative tabindex', () => {
    const doc = new TestDocument();
    const container = append(doc.body, 'div', { tabindex: '-1' });

    // Unfocusable elements placed BEFORE the first real control
    append(container, 'input', { type: 'hidden' });
    const disabledFieldset = append(container, 'fieldset', { disabled: '' });
    append(disabledFieldset, 'button');
    append(disabledFieldset, 'input', { type: 'text' });

    const first = append(container, 'button');

    // Unfocusable elements placed BETWEEN first and last
    const hiddenBox = append(container, 'div', { hidden: '' });
    append(hiddenBox, 'button');
    const inertBox = append(container, 'div', { inert: '' });
    append(inertBox, 'a', { href: '#ignored' });
    append(container, 'button', { disabled: '' });
    append(container, 'button', { tabindex: '-1' });
    append(container, 'button', { tabindex: '-2' });

    const last = append(container, 'a', { href: '#last' });

    // Unfocusable elements placed AFTER the last real control
    append(container, 'input', { type: 'hidden' });
    const trailingDisabledFieldset = append(container, 'fieldset', { disabled: '' });
    append(trailingDisabledFieldset, 'select');
    append(container, 'div', { tabindex: '-2' });
    append(container, 'button', { hidden: '' });
    append(container, 'button', { inert: '' });

    // Tab from last wraps to first (skipping trailing unfocusables and leading unfocusables)
    last.focus();
    const tabForward = createTabEvent(false);
    containTabFocus(container as unknown as HTMLElement, tabForward);
    expect(tabForward.preventDefault).toHaveBeenCalledOnce();
    expect(doc.activeElement).toBe(first);

    // Shift+Tab from first wraps to last (skipping leading unfocusables and trailing unfocusables)
    first.focus();
    const tabBack = createTabEvent(true);
    containTabFocus(container as unknown as HTMLElement, tabBack);
    expect(tabBack.preventDefault).toHaveBeenCalledOnce();
    expect(doc.activeElement).toBe(last);
  });

  test('focuses container when only unfocusable controls exist inside it', () => {
    const doc = new TestDocument();
    const container = append(doc.body, 'div', { tabindex: '-1' });

    const disabledFieldset = append(container, 'fieldset', { disabled: '' });
    append(disabledFieldset, 'button');
    append(container, 'input', { type: 'hidden' });
    append(append(container, 'div', { hidden: '' }), 'button');
    append(append(container, 'div', { inert: '' }), 'input');
    append(container, 'button', { tabindex: '-2' });

    const tabEvent = createTabEvent(false);
    containTabFocus(container as unknown as HTMLElement, tabEvent);
    expect(tabEvent.preventDefault).toHaveBeenCalledOnce();
    expect(doc.activeElement).toBe(container);
  });
});
