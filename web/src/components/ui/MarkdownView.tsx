import 'katex/dist/katex.min.css';
import './MarkdownView.css';
import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { hasBlockMarkdown, parseMarkdownBlocks } from './markdown/blocks';
import { stripInlineMarkdown, tokenizeInlineMarkdown } from './markdown/inline';
import { renderBlocks, renderInlineContent } from './markdown/render';
import { parseMarkdownForDisplay, type StreamingParseCache } from './markdown/streaming';

export type { AlertKind, InlineToken, MarkdownBlock, TableAlign } from './markdown/types';
export { hasBlockMarkdown, parseMarkdownBlocks, stripInlineMarkdown, tokenizeInlineMarkdown };

export interface MarkdownViewProps {
  markdown: string;
  locale?: Locale;
  breaks?: boolean;
  streaming?: boolean;
  compact?: boolean;
  disableLinks?: boolean;
  showCopyButton?: boolean;
  termLocale?: Locale;
}

export interface MarkdownInlineProps {
  text: string;
  locale?: Locale;
  disableLinks?: boolean;
  termLocale?: Locale;
}

export function MarkdownInline({
  text,
  disableLinks = false,
  termLocale,
}: MarkdownInlineProps) {
  const tokens = useMemo(
    () => tokenizeInlineMarkdown(text, { allowBr: true }),
    [text],
  );
  if (tokens.length === 0) {
    return null;
  }
  const first = tokens[0];
  const plainOnly = tokens.length === 1 && first.kind === 'text' && !first.value.includes('\n');
  if (plainOnly && !termLocale) {
    return <>{first.value}</>;
  }
  const content = renderInlineContent(text, {
    breaks: false,
    disableLinks,
    termLocale,
    allowBr: true,
  });
  if (plainOnly) {
    return <>{content}</>;
  }
  return <span className="markdown-inline">{content}</span>;
}

// Prompts and outputs reach 200 KB, so parse only when the text or streaming flag changes.
export const MarkdownView = memo(function MarkdownView({
  markdown,
  locale: localeOverride,
  breaks = false,
  streaming = false,
  compact = false,
  disableLinks = false,
  showCopyButton = true,
  termLocale,
}: MarkdownViewProps) {
  const { locale: contextLocale } = useI18n();
  const locale = localeOverride ?? contextLocale;
  const [copied, setCopied] = useState<{ path: string; code: string } | null>(null);
  const resetTimer = useRef<number | null>(null);
  const streamCacheRef = useRef<StreamingParseCache | null>(null);

  const parsed = useMemo(() => {
    const res = parseMarkdownForDisplay(markdown, {
      streaming,
      cache: streaming ? streamCacheRef.current : null,
    });
    streamCacheRef.current = res.cache;
    return res;
  }, [markdown, streaming]);

  useEffect(() => () => {
    if (resetTimer.current !== null) globalThis.clearTimeout(resetTimer.current);
  }, []);

  const copyCode = useCallback(async (path: string, code: string) => {
    if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText) return;
    try {
      await navigator.clipboard.writeText(code);
    } catch {
      return;
    }
    setCopied({ path, code });
    if (resetTimer.current !== null) globalThis.clearTimeout(resetTimer.current);
    resetTimer.current = globalThis.setTimeout(() => setCopied(null), 2000);
  }, []);

  const ctx = useMemo(
    () => ({
      locale,
      breaks,
      disableLinks,
      showCopyButton,
      termLocale,
      definitions: parsed.definitions,
      copied,
      onCopy: copyCode,
    }),
    [locale, breaks, disableLinks, showCopyButton, termLocale, parsed.definitions, copied, copyCode],
  );

  return (
    <div
      className="markdown-view"
      data-compact={compact ? 'true' : undefined}
    >
      {renderBlocks(parsed.blocks, ctx)}
    </div>
  );
});
