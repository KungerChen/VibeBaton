import { useEffect, useRef } from 'react';

let active: { id: string; close(): void } | null = null;

export function hasActiveOverlay(): boolean {
  return active !== null;
}

export function closeActiveOverlay(exceptId?: string) {
  if (!active || active.id === exceptId) return;
  const previous = active;
  active = null;
  previous.close();
}

export function closeAllOverlays() {
  closeActiveOverlay();
}

export function openExclusiveOverlay(id: string, close: () => void) {
  closeActiveOverlay(id);
  active = { id, close };
}

export function useExclusiveOverlay(id: string, open: boolean, onClose: () => void) {
  const latest = useRef(onClose);
  latest.current = onClose;
  useEffect(() => {
    if (!open) return;
    const close = () => latest.current();
    openExclusiveOverlay(id, close);
    return () => {
      if (active?.close === close) active = null;
    };
  }, [id, open]);
}
