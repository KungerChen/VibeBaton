export const PALETTE_OVERLAY_ID = 'palette';
export const CONFIRM_OPEN_ATTR = 'data-confirm-open';

export type PaletteShortcutEvent = Partial<Pick<KeyboardEvent,
  'key' | 'code' | 'ctrlKey' | 'metaKey' | 'altKey' | 'shiftKey' | 'isComposing' | 'keyCode' | 'repeat'
>>;
export type PaletteShortcutAction = 'none' | 'swallow' | 'close' | 'open';

export function isPaletteShortcut(event: PaletteShortcutEvent): boolean {
  return Boolean(event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey
    && (event.code === 'KeyK' || event.key?.toLowerCase() === 'k');
}

export function paletteShortcutAction(
  event: PaletteShortcutEvent,
  open: boolean,
  isBlocked: boolean | (() => boolean),
): PaletteShortcutAction {
  if (!isPaletteShortcut(event)) return 'none';
  if (event.isComposing === true || event.keyCode === 229) return 'none';
  if (event.repeat) return 'swallow';
  if (open) return 'close';
  if (typeof isBlocked === 'function' ? isBlocked() : isBlocked) return 'swallow';
  return 'open';
}

export function paletteShortcutLabel(platform = typeof navigator === 'undefined' ? '' : navigator.platform): string {
  return /^mac/i.test(platform) ? 'Cmd+K' : 'Ctrl+K';
}

export function isPaletteBlocked(root: Node | null = typeof document === 'undefined' ? null : document): boolean {
  if (!root) return false;
  if (root.nodeType === 1) {
    const element = root as Element;
    if (element.hasAttribute('hidden')) return false;
    const confirmOpen = element.getAttribute(CONFIRM_OPEN_ATTR)?.trim();
    if (confirmOpen && confirmOpen !== 'false') return true;
  }
  for (const child of root.childNodes) {
    if (child.nodeType === 1 && isPaletteBlocked(child)) return true;
  }
  return false;
}
