import { TermHostProvider } from '../term/TermHost';
import { notifyLandingData } from '../../lib/locationLanding';
import { useExclusiveOverlay } from '../../lib/overlay';
import { subscribeGlossaryTermRequests } from '../../lib/overlayLanding';
import './GlossaryDrawer.css';
import '../ui/ui.css';
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { syncAssistantHost } from '../assistant/AssistantRoot';
import {
  CATEGORY_LABELS,
  GLOSSARY_CATEGORIES,
  GLOSSARY_INDEX_BY_ID,
  searchGlossary,
  type GlossaryCategory,
  type GlossaryEntry,
} from '../../data/glossary';
import { useGlossary } from '../../data/useGlossary';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Badge } from '../ui/badge';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';

export type GlossaryCategoryFilter = GlossaryCategory | 'all';
export type GlossaryDetailTab = 'plain' | 'pro';

const DETAIL_TABS: readonly GlossaryDetailTab[] = ['plain', 'pro'];

/** Glossary entries matching `query` in `locale`, narrowed to `category` when one is chosen. */
export function filterGlossary(
  entries: readonly GlossaryEntry[],
  query: string,
  category: GlossaryCategoryFilter,
  locale: Locale,
): GlossaryEntry[] {
  const matches = searchGlossary(entries, query, locale);
  return category === 'all' ? matches : matches.filter((entry) => entry.category === category);
}

/**
 * The term a reader reaches by following the first related link of `id` that exists in the
 * glossary. Unknown ids and entries whose related targets are not written yet return null.
 */
export function nextRelated(entries: readonly GlossaryEntry[], id: string): string | null {
  const byId = new Map(entries.map((entry) => [entry.id, entry]));
  const entry = byId.get(id);
  if (!entry) return null;
  for (const relatedId of entry.related) {
    if (byId.has(relatedId)) return relatedId;
  }
  return null;
}

export interface GlossaryDrawerProps {
  open: boolean;
  onClose: () => void;
  initialTermId?: string;
  locale: Locale;
}

/**
 * Searchable glossary drawer: category chips and a result list on the left, the selected
 * term's plain/technical explanations and related chips on the right.
 */
export function GlossaryDrawer({ open, onClose, initialTermId, locale }: GlossaryDrawerProps) {
  const labels = MESSAGES[locale].glossary;
  const { entries, failed, retry } = useGlossary(open);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<GlossaryCategoryFilter>('all');
  const [activeId, setActiveId] = useState<string | null>(initialTermId ?? null);
  const [tab, setTab] = useState<GlossaryDetailTab>('plain');
  const dialogRef = useRef<HTMLDialogElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const titleId = useId();
  const detailId = useId();
  useExclusiveOverlay(titleId, open, onClose);

  const byId = useMemo(
    () => new Map((entries ?? []).map((entry) => [entry.id, entry])),
    [entries],
  );
  const results = useMemo(
    () => (entries ? filterGlossary(entries, query, category, locale) : []),
    [entries, query, category, locale],
  );
  const active = (activeId ? byId.get(activeId) : undefined) ?? entries?.[0] ?? null;
  const related = active
    ? active.related.flatMap((relatedId) => {
        const target = byId.get(relatedId);
        return target ? [{ id: relatedId, term: target.term }] : [];
      })
    : [];

  const resetSelection = useCallback((termId?: string) => {
    setActiveId(termId ?? null);
    setQuery('');
    setCategory('all');
    setTab('plain');
  }, []);

  useEffect(() => {
    if (open) resetSelection(initialTermId);
  }, [open, initialTermId, resetSelection]);

  // A repeated deep link can select its term even if initialTermId stayed the same.
  useEffect(() => subscribeGlossaryTermRequests(resetSelection), [resetSelection]);

  function showRelated(id: string) {
    setActiveId(id);
    setQuery('');
    setCategory('all');
  }

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!open || !dialog) return;
    if (!dialog.open) dialog.showModal();
    syncAssistantHost();
    searchRef.current?.focus();
    return () => {
      if (dialog.open) dialog.close();
      syncAssistantHost();
    };
  }, [open]);

  useLayoutEffect(() => {
    if (open) syncAssistantHost();
  }, [open, active?.id, tab]);

  useEffect(() => {
    if (open) notifyLandingData();
  }, [active?.id, open]);

  return (
    <TermHostProvider><dialog data-term-host="true"
      ref={dialogRef}
      className="glossary-drawer"
      data-glossary-term={active?.id ?? (activeId && GLOSSARY_INDEX_BY_ID[activeId] ? activeId : undefined)}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || event.defaultPrevented) return;
        const target = event.target as HTMLInputElement | null;
        if (target?.tagName === 'INPUT' && target.type === 'search' && target.value) return;
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="glossary-drawer__panel">
        <header className="glossary-drawer__header">
          <h2 className="glossary-drawer__title" id={titleId}>{labels.title}</h2>
          <Button variant="ghost" size="icon-sm" aria-label={labels.close} onClick={onClose}>
            <svg
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              aria-hidden="true"
            >
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </Button>
        </header>

        <div className="glossary-drawer__body">
          <div className="glossary-drawer__sidebar">
            <Input
              ref={searchRef}
              type="search"
              value={query}
              placeholder={labels.search}
              aria-label={labels.search}
              onChange={(event) => setQuery(event.currentTarget.value)}
            />

            <div className="glossary-drawer__filters" role="group" aria-label={labels.title}>
              <Button
                type="button"
                variant={category === 'all' ? 'selected' : 'ghost'}
                size="xs"
                aria-pressed={category === 'all'}
                onClick={() => setCategory('all')}
              >
                {labels.all}
              </Button>
              {GLOSSARY_CATEGORIES.map((item) => (
                <Button
                  key={item}
                  type="button"
                  variant={category === item ? 'selected' : 'ghost'}
                  size="xs"
                  aria-pressed={category === item}
                  onClick={() => setCategory(item)}
                >
                  {CATEGORY_LABELS[item][locale]}
                </Button>
              ))}
            </div>

            {/* The closed drawer stays mounted, so only list every term while it is open. */}
            {!open || !entries ? null : results.length === 0 ? (
              <p className="glossary-drawer__empty" role="status">{labels.empty}</p>
            ) : (
              <ul className="glossary-drawer__results" aria-label={labels.title}>
                {results.map((entry) => (
                  <li key={entry.id}>
                    <button
                      type="button"
                      className="glossary-drawer__result"
                      aria-current={active?.id === entry.id ? 'true' : undefined}
                      onClick={() => setActiveId(entry.id)}
                    >
                      <span className="glossary-drawer__result-term">{entry.term}</span>
                      <span className="glossary-drawer__result-one-liner">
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
          </div>

          {!entries ? (
            open ? (
              <div className="glossary-drawer__detail">
                <p className="glossary-drawer__one-liner" role="status">
                  {failed ? labels.loadFailed : labels.loading}
                </p>
                {failed ? (
                  <div className="glossary-drawer__chips">
                    <Button type="button" variant="secondary" size="xs" onClick={retry}>
                      {labels.retry}
                    </Button>
                  </div>
                ) : null}
              </div>
            ) : null
          ) : active ? (
            <article className="glossary-drawer__detail" aria-live="polite">
              <div className="glossary-drawer__detail-head">
                <h3 className="glossary-drawer__term">{active.term}</h3>
                <Badge variant="outline">{CATEGORY_LABELS[active.category][locale]}</Badge>
              </div>
              <p className="glossary-drawer__one-liner">
                <MarkdownInline
                  text={locale === 'zh' ? active.oneLiner_zh : active.oneLiner_en}
                  locale={locale}
                />
              </p>

              <div className="glossary-drawer__tabs" role="tablist" aria-label={labels.title}>
                {DETAIL_TABS.map((key) => (
                  <button
                    key={key}
                    type="button"
                    role="tab"
                    id={`${detailId}-${key}-tab`}
                    aria-selected={tab === key}
                    aria-controls={`${detailId}-${key}-panel`}
                    tabIndex={tab === key ? 0 : -1}
                    className="glossary-drawer__tab"
                    onClick={() => setTab(key)}
                    onKeyDown={(event) => {
                      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
                      event.preventDefault();
                      const nextTab: GlossaryDetailTab = key === 'plain' ? 'pro' : 'plain';
                      setTab(nextTab);
                      event.currentTarget.ownerDocument
                        .getElementById(`${detailId}-${nextTab}-tab`)
                        ?.focus();
                    }}
                  >
                    {key === 'plain' ? labels.plain : labels.pro}
                  </button>
                ))}
              </div>

              {DETAIL_TABS.map((key) => (
                <div
                  key={key}
                  className="glossary-drawer__explain"
                  role="tabpanel"
                  id={`${detailId}-${key}-panel`}
                  aria-labelledby={`${detailId}-${key}-tab`}
                  hidden={tab !== key}
                >
                  <MarkdownAuto
                    text={key === 'plain'
                      ? (locale === 'zh' ? active.plainExplain_zh : active.plainExplain_en)
                      : (locale === 'zh' ? active.proExplain_zh : active.proExplain_en)}
                    locale={locale}
                  />
                </div>
              ))}

              {related.length > 0 ? (
                <section className="glossary-drawer__related" aria-label={labels.related}>
                  <h4 className="glossary-drawer__label">{labels.related}</h4>
                  <div className="glossary-drawer__chips">
                    {related.map(({ id, term }) => (
                      <Button
                        key={id}
                        type="button"
                        variant="secondary"
                        size="xs"
                        className="rounded-full"
                        onClick={() => showRelated(id)}
                      >
                        {term}
                      </Button>
                    ))}
                  </div>
                </section>
              ) : null}
            </article>
          ) : null}
        </div>
      </div>
    </dialog></TermHostProvider>
  );
}
