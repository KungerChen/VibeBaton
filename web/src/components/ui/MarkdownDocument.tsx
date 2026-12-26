import { useState } from 'react';
import { useI18n } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { MarkdownView } from './MarkdownView';

export interface MarkdownDocumentProps {
  text: string;
  locale?: Locale;
  className?: string;
  rawClassName?: string;
  defaultView?: 'markdown' | 'raw';
  ariaLabel?: string;
  tabIndex?: number;
  role?: string;
  breaks?: boolean;
  compact?: boolean;
  showCopyButton?: boolean;
}

/**
 * Full-document Markdown container with a Formatted / Raw toggle
 * reusing `MESSAGES[locale].guided.dock` labels.
 */
export function MarkdownDocument({
  text,
  locale: localeOverride,
  className,
  rawClassName,
  defaultView = 'markdown',
  ariaLabel,
  tabIndex,
  role,
  breaks = false,
  compact = false,
  showCopyButton = true,
}: MarkdownDocumentProps) {
  const { locale: contextLocale } = useI18n();
  const locale = localeOverride ?? contextLocale;
  const dockCopy = MESSAGES[locale].guided.dock;
  const [mode, setMode] = useState<'markdown' | 'raw'>(defaultView);

  return (
    <div className="markdown-document">
      <div className="markdown-document__head">
        <div
          className="markdown-document__modes"
          role="group"
          aria-label={dockCopy.viewModeAria}
        >
          <button
            type="button"
            className="markdown-document__mode"
            aria-pressed={mode === 'markdown'}
            onClick={() => setMode('markdown')}
          >
            {dockCopy.viewMarkdown}
          </button>
          <button
            type="button"
            className="markdown-document__mode"
            aria-pressed={mode === 'raw'}
            onClick={() => setMode('raw')}
          >
            {dockCopy.viewRaw}
          </button>
        </div>
      </div>
      {mode === 'markdown' ? (
        <div
          className={className}
          data-markdown="block"
          aria-label={ariaLabel}
          tabIndex={tabIndex}
          role={role}
        >
          <MarkdownView
            markdown={text}
            locale={locale}
            breaks={breaks}
            compact={compact}
            showCopyButton={showCopyButton}
          />
        </div>
      ) : (
        <pre
          className={rawClassName ? `${rawClassName} markdown-document__raw` : 'markdown-document__raw'}
          aria-label={ariaLabel}
          tabIndex={tabIndex}
          role={role}
        >
          {text}
        </pre>
      )}
    </div>
  );
}
