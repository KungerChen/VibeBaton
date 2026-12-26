import { useLayoutEffect, useRef, useState } from 'react';

function copyWithSelection(text: string, container: HTMLElement): boolean {
  const previousFocus = document.activeElement;
  const field = document.createElement('textarea');
  field.className = 'transfer-export-recipe-clipboard';
  field.value = text;
  field.readOnly = true;
  container.append(field);

  try {
    field.focus({ preventScroll: true });
    field.select();
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    field.remove();
    if (previousFocus instanceof HTMLElement) previousFocus.focus({ preventScroll: true });
  }
}

type CopyKind = 'json' | 'link';

/** A changed export or a newer click cancels stale feedback and selection fallback. */
export function useExportCopy(source: unknown) {
  const contentRef = useRef<HTMLDivElement>(null);
  const [copiedKind, setCopiedKind] = useState<CopyKind | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const request = useRef(0);
  useLayoutEffect(() => {
    setCopiedKind(null);
    return () => {
      request.current++;
      globalThis.clearTimeout(timer.current);
    };
  }, [source]);

  async function write(kind: CopyKind, getText: () => string) {
    const id = ++request.current;
    globalThis.clearTimeout(timer.current);
    setCopiedKind(null);
    const text = getText();
    let copied = false;
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch {
      if (id === request.current && contentRef.current) copied = copyWithSelection(text, contentRef.current);
    }
    if (id !== request.current) return;
    if (copied) {
      setCopiedKind(kind);
      timer.current = globalThis.setTimeout(() => setCopiedKind(null), 2000);
    }
    return { copied, text };
  }
  return { contentRef, copiedKind, write };
}
