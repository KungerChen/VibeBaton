import { useEffect, useState } from 'react';
import { cachedGlossary, loadGlossary, loadGlossaryCategory, type GlossaryCategory } from './glossary';

export function useGlossary(enabled = true, category?: GlossaryCategory) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ category?: GlossaryCategory; rows: ReturnType<typeof cachedGlossary> }>();
  const current = result?.category === category ? result : undefined;
  const entries = cachedGlossary(category) ?? current?.rows ?? null;
  useEffect(() => {
    if (!enabled || entries) return;
    let active = true;
    setResult(undefined);
    const request = category ? loadGlossaryCategory(category) : loadGlossary();
    request.then(rows => {
      if (active) setResult({ category, rows });
    }, () => {
      if (active) setResult({ category, rows: null });
    });
    return () => { active = false; };
  }, [enabled, category, attempt, entries]);
  return { entries, failed: enabled && !entries && current?.rows === null, retry: () => setAttempt(n => n + 1) };
}
