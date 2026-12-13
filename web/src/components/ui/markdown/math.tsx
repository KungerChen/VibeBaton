import katex from 'katex';
import { memo } from 'react';

const MAX_MATH_CACHE = 1000;
const MAX_TEX_LENGTH = 10_000;
const mathCache = new Map<string, { ok: true; html: string } | { ok: false }>();

function renderMathCached(tex: string, displayMode: boolean): { ok: true; html: string } | { ok: false } {
  const cleaned = tex.trim();
  if (!cleaned || cleaned.length > MAX_TEX_LENGTH) return { ok: false };
  const cacheKey = `${displayMode ? 'D' : 'I'}:${cleaned}`;
  const cached = mathCache.get(cacheKey);
  if (cached) return cached;

  let outcome: { ok: true; html: string } | { ok: false };
  try {
    const html = katex.renderToString(cleaned, {
      displayMode,
      output: 'htmlAndMathml',
      trust: false,
      throwOnError: true,
      strict: 'ignore',
      maxExpand: 500,
      maxSize: 20,
      macros: {},
    });
    outcome = { ok: true, html };
  } catch {
    outcome = { ok: false };
  }

  if (mathCache.size >= MAX_MATH_CACHE) {
    const oldest = mathCache.keys().next().value;
    if (oldest !== undefined) mathCache.delete(oldest);
  }
  mathCache.set(cacheKey, outcome);
  return outcome;
}

export const MathFormula = memo(function MathFormula({
  tex,
  displayMode,
  pending = false,
}: {
  tex: string;
  displayMode: boolean;
  pending?: boolean;
}) {
  if (pending) {
    return displayMode ? (
      <pre className="markdown-view__math-pending">
        <code>{tex}</code>
      </pre>
    ) : (
      <code className="markdown-view__math-pending">{tex}</code>
    );
  }

  const result = renderMathCached(tex, displayMode);
  if (!result.ok) {
    return displayMode ? (
      <pre className="markdown-view__math-error">
        <code>{tex}</code>
      </pre>
    ) : (
      <code className="markdown-view__math-error">{tex}</code>
    );
  }

  if (displayMode) {
    return (
      <div
        className="markdown-view__math-block"
        dangerouslySetInnerHTML={{ __html: result.html }}
      />
    );
  }
  return (
    <span
      className="markdown-view__math-inline"
      dangerouslySetInnerHTML={{ __html: result.html }}
    />
  );
});
