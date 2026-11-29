type Size = { width: number; height: number };

export function placePopover(
  anchor: { left: number; top: number; right: number; bottom: number },
  size: Size, viewport: Size, margin = 8, gap = 6,
) {
  const maxWidth = Math.min(320, Math.max(0, viewport.width - 2 * margin));
  const width = Math.min(size.width, maxWidth);
  const height = Math.min(size.height, Math.max(0, viewport.height - 2 * margin));
  const side = anchor.bottom + gap + height <= viewport.height - margin ? 'bottom' : 'top';
  const align = anchor.left + width <= viewport.width - margin ? 'start' : 'end';
  const left = align === 'start' ? anchor.left : anchor.right - width;
  const top = side === 'bottom' ? anchor.bottom + gap : anchor.top - gap - height;
  return {
    top: Math.max(margin, Math.min(top, viewport.height - margin - height)),
    left: Math.max(margin, Math.min(left, viewport.width - margin - width)),
    maxWidth, side, align,
  };
}
