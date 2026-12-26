import { useEffect, useState } from 'react';
import type { ArtifactText, BatonApiClient, RunSnapshot, WorkflowLineup } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderModel, translateRole } from '../../i18n/presets';
import { MarkdownView } from '../ui/MarkdownView';

type TeamRow = { role: string; model: string };

/** The launched lineup when the session still holds it; otherwise the roles this run has called so far. */
export function blueprintTeam(lineup: WorkflowLineup | null, snapshot: RunSnapshot | null): { rows: TeamRow[]; soFar: boolean } {
  const launched = Object.entries(lineup?.roles ?? {}).map(([role, provider]) => {
    const [name, ...model] = (lineup?.model_overrides[role] ?? provider).split(':');
    return { role, model: formatProviderModel(name, model.join(':')) };
  });
  if (launched.length) return { rows: launched, soFar: false };
  return {
    rows: (snapshot?.telemetry?.models ?? []).map((item) => ({ role: item.role, model: formatProviderModel(item.provider, item.model) })),
    soFar: true,
  };
}

/** The blueprint a run was built from: its RFC snapshot and its team, with nothing to edit. */
export function BlueprintReview({ runId, client, lineup, snapshot, locale }: {
  runId: string;
  client: Partial<Pick<BatonApiClient, 'getRunRfc'>>;
  lineup: WorkflowLineup | null;
  snapshot: RunSnapshot | null;
  locale: Locale;
}) {
  const copy = MESSAGES[locale].guided.workbench.lookBack;
  const [attempt, setAttempt] = useState(0);
  const [loaded, setLoaded] = useState<{ runId: string; rfc: ArtifactText | null } | 'failed' | null>(null);
  useEffect(() => {
    if (!client.getRunRfc) { setLoaded({ runId, rfc: null }); return; }
    let active = true;
    setLoaded(null);
    client.getRunRfc(runId).then(
      ({ rfc }) => { if (active) setLoaded({ runId, rfc }); },
      () => { if (active) setLoaded('failed'); },
    );
    return () => { active = false; };
  }, [client, runId, attempt]);
  const { rows, soFar } = blueprintTeam(lineup, snapshot);
  const rfc = loaded && loaded !== 'failed' && loaded.runId === runId ? loaded.rfc : null;

  return (
    <div className="blueprint-review">
      <article className="blueprint-review__rfc">
        {loaded === null ? <p role="status">{copy.rfcLoading}</p>
          : loaded === 'failed' ? (
            <p role="alert">{copy.rfcFailed}{' '}
              <button type="button" className="guided-workbench__button" onClick={() => setAttempt((value) => value + 1)}>
                {MESSAGES[locale].guided.relay.retry}
              </button>
            </p>
          ) : rfc?.text.trim() ? (
            <>
              {rfc.truncated ? <p role="note">{copy.rfcTruncated}</p> : null}
              <MarkdownView markdown={rfc.text} locale={locale} termLocale={locale} />
            </>
          ) : <p>{copy.rfcMissing}</p>}
      </article>
      <section className="blueprint-review__team" aria-label={copy.team}>
        <h2>{copy.team}</h2>
        {rows.length ? (
          <dl>
            {rows.map(({ role, model }) => (
              <div key={`${role}|${model}`}>
                <dt>{translateRole(role, locale)}</dt>
                <dd>{model}</dd>
              </div>
            ))}
          </dl>
        ) : <p>{copy.teamNone}</p>}
        {soFar && rows.length ? <p>{copy.teamSoFar}</p> : null}
      </section>
    </div>
  );
}
