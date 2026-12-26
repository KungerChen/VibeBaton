const FOCUSABLE = 'a[href], button, input, select, textarea, [tabindex]';

/**
 * Keeps Tab and Shift+Tab inside a non-<dialog> modal surface (aria-modal="true"),
 * wrapping from the last control to the first and back.
 */
export function containTabFocus(
  container: HTMLElement,
  event: { key: string; shiftKey: boolean; defaultPrevented: boolean; preventDefault(): void },
) {
  if (event.key !== 'Tab' || event.defaultPrevented) return;
  const items = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE))
    .filter((item) => !item.hasAttribute('disabled') && item.getAttribute('tabindex') !== '-1');
  const active = container.ownerDocument.activeElement;
  if (!items.length) {
    event.preventDefault();
    container.focus();
    return;
  }
  const first = items[0];
  const last = items[items.length - 1];
  const inside = container.contains(active);
  const wrap = event.shiftKey ? !inside || active === first || active === container : !inside || active === last;
  if (!wrap) return;
  event.preventDefault();
  (event.shiftKey ? last : first).focus();
}
