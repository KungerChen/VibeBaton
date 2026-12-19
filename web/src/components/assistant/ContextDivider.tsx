import { useState } from 'react';
import { ChevronRight } from 'lucide-react';
import { useI18n } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownView } from '../ui/MarkdownView';
import { PANEL_COPY } from './panelCopy';
import { ASSISTANT_STRINGS } from './strings';
import type { ContextDivider as ContextDividerData } from './types';

export interface ContextDividerProps {
  divider: ContextDividerData;
  locale?: Locale;
  onToggle?(): void;
}

/**
 * The "tidied automatically" line. It expands in place to the messages the server archived,
 * so opening the divider never changes the conversation or shows a toast.
 */
export function ContextDivider({ divider, locale: localeOverride, onToggle }: ContextDividerProps) {
  const { locale } = useI18n();
  const resolvedLocale = localeOverride ?? locale;
  const copy = ASSISTANT_STRINGS[resolvedLocale];
  const [expanded, setExpanded] = useState(false);
  const release = divider.released_tokens;
  const design = PANEL_COPY[resolvedLocale];
  const label = divider.kind === 'compacted' ? design.compacted : copy.divider;
  const released = typeof release === 'number' && release > 0 ? design.released(
    release >= 1000 ? `${(release / 1000).toFixed(1)}K` : String(release),
  ) : '';

  return (
    <details
      className="context-divider"
      data-context-divider={divider.kind}
      data-expanded={expanded ? 'true' : 'false'}
      open={expanded}
      onToggle={(event) => setExpanded(event.currentTarget.hasAttribute('open'))}
    >
      <summary
        className="context-divider__summary"
        onClick={(event) => {
          // Keep the expansion controlled so the summary remains the single source of truth.
          event.preventDefault();
          onToggle?.();
          setExpanded((current) => !current);
        }}
      >
        <span className="context-divider__label">
          <ChevronRight className="context-divider__chevron" size={14} strokeWidth={1.5} aria-hidden="true" />
          {label}{released && ` · ${released}`}
        </span>
      </summary>
      <div className="context-divider__archive">
        {divider.note ? (
          <MarkdownAuto
            className="context-divider__note"
            text={divider.note}
            locale={resolvedLocale}
            showCopyButton={false}
          />
        ) : null}
        <ol className="context-divider__messages">
          {divider.archived_messages.map((message, index) => (
            <li className="context-divider__message" key={index} data-role={message.role}>
              {message.content ? (
                message.role === 'assistant' ? (
                  <div className="context-divider__content" data-markdown="block">
                    <MarkdownView
                      markdown={message.content}
                      locale={resolvedLocale}
                      breaks
                      showCopyButton={false}
                    />
                  </div>
                ) : (
                  <p className="context-divider__content">{message.content}</p>
                )
              ) : null}
              {message.tool_calls.map((call) => (
                <p className="context-divider__content" key={call.id}>
                  {call.name}{call.arguments ? ` ${call.arguments}` : ''}
                </p>
              ))}
            </li>
          ))}
        </ol>
      </div>
    </details>
  );
}
