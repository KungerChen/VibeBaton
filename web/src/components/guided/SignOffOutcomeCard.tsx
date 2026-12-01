import { Fragment, useId } from 'react';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatRoute } from '../../lib/hashRoute';
import type { ExpressionStyle } from '../../lib/expressionStyle';
import type { OutcomeItem, SignOffOutcome } from './signOffOutcome';

type OutcomeCopy = (typeof MESSAGES)[Locale]['guided']['m3']['signOff']['outcome'];

function ItemText({ item, locale }: { item: OutcomeItem; locale: Locale }) {
  if (!item.reason) return <>{item.title}</>;
  const title = item.title.replace(/[.。]$/, '');
  const reason = item.reason.replace(/[.。]$/, '');
  return <>{title}{locale === 'zh' ? '（' + reason + '）' : ' (' + reason + ')'}</>;
}

function OutcomeGroup({ label, items, empty, detailed, copy, locale }: {
  label: string; items: OutcomeItem[]; empty: string; detailed: boolean; copy: OutcomeCopy; locale: Locale;
}) {
  return <section className="guided-sign-off__outcome-group">
    <h4>{label}</h4>
    {items.length === 0 ? <p>{empty}</p> : (
      <ul className="guided-sign-off__outcome-items">
        {items.map((item) => <li key={item.key}>
          {detailed ? <h5><ItemText item={item} locale={locale} /></h5> : <ItemText item={item} locale={locale} />}
          {item.summary && (detailed || !item.reason) && item.summary !== item.title && (
            <p className="guided-sign-off__outcome-note">{item.summary}</p>
          )}
          {item.files.length > 0 && <p className="guided-sign-off__outcome-note">
            {copy.files}{' '}{item.files.join(locale === 'zh' ? '、' : ', ')}
          </p>}
          {item.commands.length > 0 && <div className="guided-sign-off__outcome-note">
            {copy.commands}
            {item.commands.map((command) => <code key={command}>{command}</code>)}
          </div>}
        </li>)}
      </ul>
    )}
  </section>;
}

function CompactItems({ items, empty, locale }: { items: OutcomeItem[]; empty: string; locale: Locale }) {
  return items.length === 0 ? empty : items.map((item, index) => (
    <Fragment key={item.key}>
      {index > 0 && (locale === 'zh' ? '、' : ', ')}
      <ItemText item={item} locale={locale} />
      {item.files.length > 0 && <small> ({item.files.join(', ')})</small>}
      {item.commands.map((command) => <Fragment key={command}>{' '}<code>{command}</code></Fragment>)}
    </Fragment>
  ));
}

export function SignOffOutcomeCard({ outcome, evidenceStatus, structure, locale, onOpenPreferences }: {
  outcome: SignOffOutcome;
  evidenceStatus: 'ready' | 'loading' | 'unavailable';
  structure: ExpressionStyle['structure'];
  locale: Locale;
  onOpenPreferences?: () => void;
}) {
  const heading = useId();
  const { guided, settings } = MESSAGES[locale];
  const copy = guided.m3.signOff.outcome;
  const { completed, incomplete } = outcome;
  const evidenceNote = evidenceStatus === 'loading' ? copy.evidencePending
    : evidenceStatus === 'unavailable' ? copy.evidenceUnavailable : null;
  const separator = locale === 'zh' ? '。' : '. ';

  return <section className="guided-sign-off__outcome" data-signoff-outcome-card="true"
    data-outcome-structure={structure} aria-labelledby={heading}>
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
    {structure === 'compact' ? (
      <p className="guided-sign-off__outcome-compact">
        <strong>{copy.completed}</strong>{' '}
        <CompactItems items={completed} empty={copy.noCompleted} locale={locale} />
        {completed.length > 0 ? separator : ' '}
        <strong>{copy.incomplete}</strong>{' '}
        <CompactItems items={incomplete} empty={copy.noIncomplete} locale={locale} />
      </p>
    ) : (
      <div className="guided-sign-off__outcome-groups">
        <OutcomeGroup label={copy.completed} items={completed} empty={copy.noCompleted} copy={copy} locale={locale} detailed={structure === 'detailed'} />
        <OutcomeGroup label={copy.incomplete} items={incomplete} empty={copy.noIncomplete} copy={copy} locale={locale} detailed={structure === 'detailed'} />
      </div>
    )}
    {evidenceNote && <p className="guided-sign-off__outcome-note" role="status">{evidenceNote}</p>}
  </section>;
}
