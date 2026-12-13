import type { Locale } from '../../i18n/messages';
import { hasBlockMarkdown, MarkdownInline, MarkdownView, tokenizeInlineMarkdown } from './MarkdownView';

export interface MarkdownAutoProps {
  text: string;
  className?: string;
  id?: string;
  'data-field'?: string;
  locale?: Locale;
  termLocale?: Locale;
  breaks?: boolean;
  compact?: boolean;
  disableLinks?: boolean;
  showCopyButton?: boolean;
}

/**
 * Pure JSX helper for `MarkdownAuto`, returning a plain `<p>{text}</p>` fast path
 * when no block/inline Markdown or `termLocale` applies.
 */
export function renderMarkdownAuto({
  text,
  className,
  id,
  'data-field': dataField,
  locale,
  termLocale,
  breaks = true,
  compact = true,
  disableLinks = false,
  showCopyButton = true,
}: MarkdownAutoProps) {
  if (hasBlockMarkdown(text)) {
    return (
      <div id={id} className={className} data-field={dataField} data-markdown="block">
        <MarkdownView
          markdown={text}
          locale={locale}
          breaks={breaks}
          compact={compact}
          disableLinks={disableLinks}
          showCopyButton={showCopyButton}
          termLocale={termLocale}
        />
      </div>
    );
  }
  if (!termLocale) {
    const tokens = tokenizeInlineMarkdown(text, { allowBr: true });
    if (tokens.length === 0) {
      return <p id={id} className={className} data-field={dataField} />;
    }
    const first = tokens[0];
    if (tokens.length === 1 && first.kind === 'text' && !first.value.includes('\n')) {
      return (
        <p id={id} className={className} data-field={dataField}>
          {first.value}
        </p>
      );
    }
  }
  return (
    <p id={id} className={className} data-field={dataField}>
      <MarkdownInline
        text={text}
        locale={locale}
        disableLinks={disableLinks}
        termLocale={termLocale}
      />
    </p>
  );
}

/**
 * Renders block Markdown when multi-line or block syntax is present,
 * otherwise renders inline Markdown inside `<p>` (preserving TermScope on plain text).
 */
export function MarkdownAuto(props: MarkdownAutoProps) {
  return renderMarkdownAuto(props);
}
