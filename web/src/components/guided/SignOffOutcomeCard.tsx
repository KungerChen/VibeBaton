import { ListChecks, ListMinus } from 'lucide-react';
import { useId, useState } from 'react';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatRoute } from '../../lib/hashRoute';
import type { ExpressionStyle } from '../../lib/expressionStyle';
import { TermScope } from '../term/TermScope';
import { hasBlockMarkdown, MarkdownInline, MarkdownView, tokenizeInlineMarkdown } from '../ui/MarkdownView';
import type { OutcomeItem, SignOffOutcome } from './signOffOutcome';

type OutcomeCopy = (typeof MESSAGES)[Locale]['guided']['m3']['signOff']['outcome'];
const previewSize = 4;

/** Task summaries are written in Markdown; text without any keeps the glossary terms when given a locale. */
export function OutcomeSummary({ text, className, termLocale }: { text: string; className: string; termLocale?: Locale }) {
  if (hasBlockMarkdown(text)) {
    return <div className={className} data-markdown="block"><MarkdownView markdown={text} /></div>;
  }
  const plain = termLocale && tokenizeInlineMarkdown(text).every(token => token.kind === 'text');
  return <p className={className}>{plain ? <TermScope text={text} locale={termLocale} /> : <MarkdownInline text={text} />}</p>;
}

function OutcomeGroup({ label, items, empty, expanded, structure, copy }: {
  label: string; items: OutcomeItem[]; empty: string; expanded: boolean;
  structure: ExpressionStyle['structure']; copy: OutcomeCopy;
}) {
  const visible = expanded ? items : items.slice(0, previewSize);
  return <section className="guided-sign-off__outcome-group" data-empty={!items.length}>
    <h4>{label} <span className="guided-sign-off__count">{copy.itemCount(items.length)}</span></h4>
    {items.length === 0 ? <p className="guided-sign-off__outcome-empty">
      {label === copy.incomplete ? <ListChecks size={22} aria-hidden="true" /> : <ListMinus size={22} aria-hidden="true" />}
      {empty}
    </p> : (
      <ul className="guided-sign-off__outcome-items" aria-label={label} tabIndex={expanded && items.length > previewSize ? 0 : undefined}>
        {visible.map(item => (
          <li key={item.key}>
            <span className="guided-sign-off__item-title" title={item.title}>{item.title}</span>
            {item.reason && <p className="guided-sign-off__item-reason">{item.reason}</p>}
            {item.summary && item.summary !== item.title && structure !== 'compact' && (
              <OutcomeSummary text={item.summary} className="guided-sign-off__outcome-note" />
            )}
            {item.files.length > 0 && <p className="guided-sign-off__outcome-note">
              {copy.files}{' '}{item.files.map(file => <code key={file}>{file}</code>)}
            </p>}
            {item.commands.length > 0 && <p className="guided-sign-off__outcome-note">
              {copy.commands}{' '}{item.commands.map(command => <code key={command}>{command}</code>)}
            </p>}
          </li>
        ))}
      </ul>
    )}
  </section>;
}

export function SignOffOutcomeCard({ outcome, evidenceStatus, translationNote, structure, locale, onOpenPreferences }: {
  outcome: SignOffOutcome;
  evidenceStatus: 'ready' | 'loading' | 'unavailable';
  /** Says that some items are being translated, or are shown as written. */
  translationNote?: string | null;
  structure: ExpressionStyle['structure'];
  locale: Locale;
  onOpenPreferences?: () => void;
}) {
  const heading = useId();
  const groupsId = useId();
  const [expanded, setExpanded] = useState(false);
  const { guided, settings } = MESSAGES[locale];
  const copy = guided.m3.signOff.outcome;
  const { completed, incomplete } = outcome;
  const overflow = Math.max(completed.length, incomplete.length) > previewSize;
  const evidenceNote = evidenceStatus === 'loading' ? copy.evidencePending
    : evidenceStatus === 'unavailable' ? copy.evidenceUnavailable : null;

  return <section className="guided-sign-off__outcome" data-signoff-outcome-card="true"
    data-outcome-structure={structure} data-expanded={expanded} data-overflow={overflow} aria-labelledby={heading}>
    <header className="guided-sign-off__outcome-header">
      <h3 id={heading}>{copy.title}</h3>
      <a className="guided-sign-off__report" href={formatRoute({ view: 'settings', section: 'preferences' })}
        onClick={(event) => {
          if (!onOpenPreferences || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          onOpenPreferences();
        }}>{settings.expression.title}</a>
    </header>
    <p className="guided-sign-off__outcome-intro">{outcome.intro}</p>
    <p className="guided-sign-off__outcome-note">{outcome.checks}{' · '}{copy.fileCount(outcome.changedCount)}</p>
    {translationNote ? <p className="guided-sign-off__outcome-note" role="status">{translationNote}</p> : null}
    <div className="guided-sign-off__outcome-groups" id={groupsId}>
      <OutcomeGroup label={copy.completed} items={completed} empty={copy.noCompleted} {...{ expanded, structure, copy }} />
      <OutcomeGroup label={copy.incomplete} items={incomplete} empty={copy.noIncomplete} {...{ expanded, structure, copy }} />
    </div>
    {overflow && <button className="guided-sign-off__toggle" type="button" aria-expanded={expanded} aria-controls={groupsId}
      onClick={() => setExpanded(previous => !previous)}>{expanded ? copy.collapse : copy.expand(completed.length + incomplete.length)}</button>}
    {evidenceNote && <p className="guided-sign-off__outcome-note" role="status">{evidenceNote}</p>}
  </section>;
}
