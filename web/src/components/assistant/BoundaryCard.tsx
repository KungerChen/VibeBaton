import './BoundaryCard.css';
import type { Locale } from '../../i18n/messages';
import type { WorkspaceIdentity } from '../../lib/workspaceEvents';
import { NavigationEntry } from './NavigateLink';
import { ASSISTANT_STRINGS } from './strings';
import type { BoundaryView } from './types';

export interface BoundaryCardProps {
  boundary: BoundaryView;
  locale: Locale;
  sourceWorkspace?: WorkspaceIdentity | null;
  verifiedWorkspace?: WorkspaceIdentity | null;
}

export function BoundaryCard({ boundary, locale, sourceWorkspace, verifiedWorkspace }: BoundaryCardProps) {
  const copy = ASSISTANT_STRINGS[locale];
  return (
    <article className="assistant-boundary-card" aria-label={copy.boundaryCannotDo} data-boundary-code={boundary.code}>
      <h3 className="assistant-boundary-card__title">{boundary.title}</h3>
      <dl className="assistant-boundary-card__details">
        <div>
          <dt>{copy.boundaryReason}</dt>
          <dd>{boundary.reason}</dd>
        </div>
        <div>
          <dt>{copy.boundaryAlternative}</dt>
          <dd>{boundary.alternative}</dd>
        </div>
      </dl>
      <NavigationEntry route={boundary.entryRoute} locale={locale} className="assistant-boundary-card__entry"
        sourceWorkspace={sourceWorkspace} verifiedWorkspace={verifiedWorkspace}>
        {copy.boundaryOpenEntry}
      </NavigationEntry>
    </article>
  );
}
