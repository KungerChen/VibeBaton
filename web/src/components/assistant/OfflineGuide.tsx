import './OfflineGuide.css';
import { useId, useMemo, useState } from 'react';
import { searchGlossary, type GlossaryEntry } from '../../data/glossary';
import { useGlossary } from '../../data/useGlossary';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { Input } from '../ui/input';
import { MarkdownInline } from '../ui/MarkdownView';
import { ASSISTANT_STRINGS } from './strings';
import type { AssistantProviderReadiness } from './types';

export interface OfflineGuideProps {
  locale: Locale;
  readiness?: readonly AssistantProviderReadiness[];
}

/**
 * Search the glossary in both languages. `searchGlossary` reads the localized explanations of
 * one locale, so a Chinese query still finds a term while the interface is in English (and the
 * other way around).
 */
export function searchGuideGlossary(
  entries: readonly GlossaryEntry[],
  query: string,
  locale: Locale,
): GlossaryEntry[] {
  const matches = searchGlossary(entries, query, locale);
  if (!query.trim()) return matches;
  const other = searchGlossary(entries, query, locale === 'zh' ? 'en' : 'zh');
  const seen = new Set(matches.map((entry) => entry.id));
  return [...matches, ...other.filter((entry) => !seen.has(entry.id))];
}

/** The checklist status for one provider, worded for a CLI tool or an HTTP endpoint. */
export function providerReadinessLabel(provider: AssistantProviderReadiness, locale: Locale): string {
  const copy = MESSAGES[locale].guided.m3.cliSummary;
  if (provider.kind === 'http') {
    const httpCopy = ASSISTANT_STRINGS[locale].offlineGuide;
    if (!provider.provider_ready) return httpCopy.checkEndpoint;
    if (!provider.credential_ready) return httpCopy.apiKeyNeeded;
    return copy.ready;
  }
  if (!provider.provider_ready) return copy.missing;
  if (!provider.credential_ready) return copy.needsSignIn;
  return copy.ready;
}

/**
 * What the assistant panel shows when no channel can answer: a searchable glossary, the
 * provider readiness checklist, and the entry to the assistant settings section.
 */
export function OfflineGuide({ locale, readiness = [] }: OfflineGuideProps) {
  const copy = ASSISTANT_STRINGS[locale];
  const labels = MESSAGES[locale].glossary;
  const { entries, failed, retry } = useGlossary();
  const [query, setQuery] = useState('');
  const [activeId, setActiveId] = useState<string | null>(null);
  const titleId = useId();
  const readinessId = useId();

  const results = useMemo(
    () => (entries ? searchGuideGlossary(entries, query, locale) : []),
    [entries, query, locale],
  );
  const active = (activeId ? results.find((entry) => entry.id === activeId) : undefined)
    ?? results[0]
    ?? null;

  return (
    <div className="offline-guide" aria-labelledby={titleId}>
      <h2 className="offline-guide__title" id={titleId}>{copy.tierLabels.offline}</h2>
      <p className="offline-guide__intro">{copy.offlineGuide.intro}</p>

      <section className="offline-guide__readiness" aria-labelledby={readinessId}>
        <h3 className="offline-guide__label" id={readinessId}>{copy.offlineGuide.readiness}</h3>
        {readiness.length === 0 ? (
          <p className="offline-guide__empty" role="status">
            {MESSAGES[locale].guided.m3.readiness.noTeam}
          </p>
        ) : (
          <ul className="offline-guide__checklist" aria-label={copy.offlineGuide.readiness}>
            {readiness.map((provider) => {
              const ready = provider.provider_ready && provider.credential_ready;
              return (
                <li
                  key={provider.provider_id}
                  className="offline-guide__check"
                  data-provider={provider.provider_id}
                  data-ready={ready ? 'true' : 'false'}
                >
                  <span className="offline-guide__check-mark" aria-hidden="true">
                    {ready ? '✓' : '✕'}
                  </span>
                  <span className="offline-guide__check-name">
                    {formatProviderDisplay(provider.provider_id)}
                  </span>
                  <span className="offline-guide__check-status">
                    {providerReadinessLabel(provider, locale)}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <a className="offline-guide__settings" href="#/settings/assistant">{copy.setUp}</a>

      <section className="offline-guide__glossary" aria-label={copy.offlineGuide.searchTerms}>
        <Input
          type="search"
          value={query}
          placeholder={copy.offlineGuide.searchTerms}
          aria-label={copy.offlineGuide.searchTerms}
          onChange={(event) => setQuery(event.currentTarget.value)}
        />

        {!entries ? (
          <p className="offline-guide__empty" role="status">
            {failed ? labels.loadFailed : labels.loading}
            {failed ? (
              <button type="button" className="offline-guide__retry" onClick={retry}>
                {labels.retry}
              </button>
            ) : null}
          </p>
        ) : results.length === 0 ? (
          <p className="offline-guide__empty" role="status">{copy.offlineGuide.noMatchingTerms}</p>
        ) : (
          <ul className="offline-guide__results" aria-label={copy.offlineGuide.searchTerms}>
            {results.map((entry) => (
              <li key={entry.id}>
                <button
                  type="button"
                  className="offline-guide__result"
                  aria-current={active?.id === entry.id ? 'true' : undefined}
                  onClick={() => setActiveId(entry.id)}
                >
                  <span className="offline-guide__result-term">{entry.term}</span>
                  <span className="offline-guide__result-one-liner">
                    <MarkdownInline
                      text={locale === 'zh' ? entry.oneLiner_zh : entry.oneLiner_en}
                      locale={locale}
                      disableLinks
                    />
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}

        {active ? (
          <article className="offline-guide__definition" aria-live="polite">
            <h3 className="offline-guide__term">{active.term}</h3>
            <p className="offline-guide__one-liner">
              <MarkdownInline
                text={locale === 'zh' ? active.oneLiner_zh : active.oneLiner_en}
                locale={locale}
              />
            </p>
            <p className="offline-guide__explain">
              <MarkdownInline
                text={locale === 'zh' ? active.plainExplain_zh : active.plainExplain_en}
                locale={locale}
              />
            </p>
          </article>
        ) : null}
      </section>
    </div>
  );
}
