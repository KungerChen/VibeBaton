import { useState } from 'react';
import { useI18n } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownView } from '../ui/MarkdownView';
import { ASSISTANT_STRINGS } from './strings';
import type { ContextDivider as ContextDividerData } from './types';

export interface ContextDividerProps {
  divider: ContextDividerData;
  locale?: Locale;
}

/**
 * The "tidied automatically" line. It expands in place to the messages the server archived,
 * so opening the divider never changes the conversation or shows a toast.
 */
export function ContextDivider({ divider, locale: localeOverride }: ContextDividerProps) {
  const { locale } = useI18n();
  const resolvedLocale = localeOverride ?? locale;
  const copy = ASSISTANT_STRINGS[resolvedLocale];
  const [expanded, setExpanded] = useState(false);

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
          setExpanded((current) => !current);
        }}
      >
        {copy.divider}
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
