import { useEffect, useRef, useState } from 'react';

/** Feedback belongs to the latest attempt for the visible text in this run or report. */
export function useTextCopy(text: string | null | undefined, scope: unknown, clearAfterMs = 0) {
  const [status, setStatus] = useState<'copied' | 'failed'>();
  const request = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => {
    setStatus(undefined);
    return () => {
      request.current++;
      clearTimeout(timer.current);
    };
  }, [text, scope]);

  async function write(): Promise<'copied' | 'failed' | undefined> {
    if (text == null) return;
    const id = ++request.current;
    clearTimeout(timer.current);
    setStatus(undefined);
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      if (request.current !== id) return;
      setStatus('failed');
      return 'failed';
    }
    if (request.current !== id) return;
    setStatus('copied');
    if (clearAfterMs) timer.current = setTimeout(() => setStatus(undefined), clearAfterMs);
    return 'copied';
  }
  return { status, write };
}
