import './ProjectPricing.css';
import { ScopeBadge } from './ScopeBadge';
import { readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';
import {
  columnFilteringFeature, createFilteredRowModel, createSortedRowModel, rowSortingFeature, sortFn_alphanumeric,
  tableFeatures, useTable, type ColumnDef,
} from '@tanstack/react-table';
import { ArrowDown, ArrowUp, ArrowUpDown, RefreshCw, Search } from 'lucide-react';
import { useEffect, useId, useRef, useState, type CSSProperties, type RefObject } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useLiveClock } from '../../engine/liveClock';
import { useI18n } from '../../i18n';
import { isConfirmedSubscriptionProvider } from '../../lib/launchPolicy';
import { activeCooldowns, buildProviderQuotaView, formatChannelStatus } from '../../lib/providerQuota';
import type { CustomPricingUpdate, PricingModelEntry, PricingStatusResponse } from '../../types/graph';
import { Badge, type BadgeProps } from '../ui/badge';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { Modal } from '../ui/Modal';
import { Sheet } from '../ui/Sheet';
import { formatUnitPrice } from '../inspector/billingFormat';

/** Height of every row in px. The styles read it too, so a scroll position tells which rows are in view. */
const ROW = 41;
/** Rows on the page at a time: the 11 in view, six above them and a few below. With many more, the browser cannot
 *  paint them all in time during a fast scroll, and parts of the table flash blank. */
const DRAWN = 24;
const ABOVE = 6;

const rateColumns = [
  ['input_per_1m', 'input'],
  ['cached_input_per_1m', 'cached'],
  ['output_per_1m', 'output'],
] as const;

const features = tableFeatures({
  columnFilteringFeature, filteredRowModel: createFilteredRowModel(),
  rowSortingFeature, sortedRowModel: createSortedRowModel(),
});
/** Ids are the keys of the header copy. */
const columns: ColumnDef<typeof features, PricingModelEntry>[] = [
  {
    id: 'model', accessorKey: 'model', sortFn: sortFn_alphanumeric,
    filterFn: (row, _id, query: string) => row.original.model.toLowerCase().includes(query.trim().toLowerCase()),
  },
  // The order in which a price is looked up, so the first click brings the custom prices to the top.
  { id: 'source', accessorFn: ({ source }) => ['custom', 'official_cache', 'builtin'].indexOf(source) },
  ...rateColumns.map(([accessorKey, id]) => ({ id, accessorKey })),
  { id: 'actions' },
];
const noModels: PricingModelEntry[] = [];

/** Text only this dialog shows; it loads with the dialog. */
const COPY = {
  en: { asc: 'Sort ascending', desc: 'Sort descending', none: 'Clear sorting', invalid: 'Enter prices of 0 or more for {model}' },
  zh: { asc: '升序排序', desc: '降序排序', none: '取消排序', invalid: '{model} 的单价应为大于或等于 0 的数字' },
} as const;

type RateField = (typeof rateColumns)[number][0];

interface EditDraft {
  model: string;
  rates: Record<RateField, string>;
  /** How many times it could not be saved because a price was wrong. */
  refused: number;
}

function parseRate(value: string): number | null {
  if (!value.trim()) return null;
  const rate = Number(value);
  return Number.isFinite(rate) && rate >= 0 ? rate : null;
}

/** The buttons of a row change places, so the second half of a double-click would press another one. */
const once = (run: () => void) => ({ detail }: { detail: number }) => { if (!(detail > 1)) run(); };

export function ProjectPricing({ client, onClose, pendingChange, id, nested }: {
  client: Pick<BatonApiClient, 'getPricing' | 'syncPricing' | 'saveCustomPricing'>
    & Partial<Pick<BatonApiClient, 'cachedQuotas'>>;
  pendingChange: RefObject<Promise<void> | null>;
  onClose?: () => void;
  /** Set when the dialog is the settings landing target. */
  id?: string;
  nested?: boolean;
}) {
  const { locale, messages } = useI18n();
  const copy = messages.pricing;
  const own = COPY[locale];
  const quotaCopy = messages.guided.quota;
  const project = readProjectCache(client);
  const [catalog, setCatalog] = useState(() => project.pricing);
  const [operation, setOperation] = useState<'sync' | 'write' | null>(null);
  const [feedback, setFeedback] = useState<'syncFailed' | 'saved' | 'saveFailed' | null>(null);
  const [draft, setDraft] = useState<EditDraft | null>(null);
  const [first, setFirst] = useState(-ABOVE);
  const tableRef = useRef<HTMLDivElement>(null);
  const validationId = useId();
  const scopeId = useId();
  const loading = !catalog && feedback === null;
  const syncing = operation === 'sync';
  const busy = loading || operation !== null;
  // Pricing rows are model-level; channel billing domains and quota summaries come from cached provider quotas.
  const cooldowns = client.cachedQuotas?.() ?? [];
  const rawNowSec = Date.now() / 1000;
  const clockSec = useLiveClock(
    activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec: rawNowSec })).length > 0,
  );
  const nowSec = Math.max(clockSec, rawNowSec);
  const providerQuotas = activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec })).map(entry => ({
    provider: entry.provider,
    subscription: isConfirmedSubscriptionProvider(entry.provider),
    summary: [formatChannelStatus(entry, locale, nowSec), entry.summary].filter(Boolean).join(' · '),
  }));

  useEffect(() => {
    let active = true;

    async function load() {
      // A reopened panel shows the cached table and picks up any save still completing.
      if (pendingChange.current) await pendingChange.current;
      if (!active) return;
      setCatalog(readProjectCache(client).pricing);
      try {
        await refreshProjectCache(client, 'pricing', () => client.getPricing());
        if (active) setCatalog(readProjectCache(client).pricing);
      } catch {
        if (active && !readProjectCache(client).pricing) setFeedback('syncFailed');
      }
    }

    void load();
    return () => { active = false; };
  }, [client, pendingChange]);

  // Pressing Edit goes to the first field and a refused save to the first wrong one, which also brings it into view.
  // A row that is scrolled back in later does not take the focus again.
  useEffect(() => {
    if (draft) tableRef.current?.querySelector?.<HTMLInputElement>(draft.refused ? '[aria-invalid]' : 'input')?.focus();
  }, [draft?.model, draft?.refused]);

  function applyPricing(result: PricingStatusResponse) {
    if (writeProjectCache(client, project, 'pricing', result)) setCatalog(result);
  }

  function changePricing(kind: 'sync' | 'write', change: () => Promise<void>) {
    if (loading || pendingChange.current) return;
    setOperation(kind);
    setFeedback(null);
    pendingChange.current = change().finally(() => {
      pendingChange.current = null;
      setOperation(null);
    });
  }

  function syncPrices() {
    changePricing('sync', async () => {
      try {
        const result = await client.syncPricing(true);
        applyPricing(result.catalog);
        if (!result.ok) setFeedback('syncFailed');
      } catch {
        setFeedback('syncFailed');
      }
    });
  }

  function beginEdit(entry: PricingModelEntry) {
    setFeedback(null);
    setDraft({
      model: entry.model,
      rates: {
        input_per_1m: String(entry.input_per_1m),
        cached_input_per_1m: String(entry.cached_input_per_1m),
        output_per_1m: String(entry.output_per_1m),
      },
      refused: 0,
    });
  }

  function writeRates(model: string, rates: CustomPricingUpdate[string]) {
    changePricing('write', async () => {
      try {
        const next = await client.saveCustomPricing({ [model]: rates });
        applyPricing(next);
        setDraft((current) => current?.model === model ? null : current);
        setFeedback('saved');
      } catch {
        setFeedback('saveFailed');
      }
    });
  }

  function saveDraft() {
    if (!draft) return;
    const input = parseRate(draft.rates.input_per_1m);
    const cached = parseRate(draft.rates.cached_input_per_1m);
    const output = parseRate(draft.rates.output_per_1m);
    if (input === null || cached === null || output === null) {
      setDraft({ ...draft, refused: draft.refused + 1 });
      return;
    }
    writeRates(draft.model, { input_per_1m: input, cached_input_per_1m: cached, output_per_1m: output });
  }

  const cache = loading ? undefined : catalog?.cache;
  const date = cache?.fetched_at ? new Date(cache.fetched_at) : null;
  const lastSynced = date && Number.isFinite(date.getTime())
    ? date.toLocaleString(locale, { dateStyle: 'medium', timeStyle: 'short' })
    : null;
  const sourceBadges = {
    custom: { variant: 'secondary', children: copy.sourceCustom },
    official_cache: { variant: 'outline', children: copy.sourceOfficialCache },
    builtin: { variant: 'outline', children: copy.sourceBuiltin },
  } as const satisfies Record<PricingModelEntry['source'], BadgeProps>;
  const table = useTable({
    features, columns, data: catalog?.models ?? noModels, sortDescFirst: false, enableMultiSort: false,
  });
  const search = table.getColumn('model')!;
  const query = (search.getFilterValue() ?? '') as string;
  const { rows } = table.getRowModel();
  // After a sync with fewer rows the scroll position is past the end for a moment.
  const start = Math.max(0, Math.min(first, rows.length - DRAWN));
  const drawn = rows.slice(start, first + DRAWN);

  function backToTop() {
    setFirst(-ABOVE);
    if (tableRef.current) tableRef.current.scrollTop = 0;
  }

  function searchModels(next: string) {
    search.setFilterValue(next);
    backToTop();
  }

  /** Stands in for rows that are not drawn, so the scrollbar covers the whole list. */
  function gap(count: number) {
    return count > 0 && (
      <tbody aria-hidden="true"><tr><td colSpan={columns.length} className="pricing-modal__gap" style={{ height: count * ROW }} /></tr></tbody>
    );
  }

  const invalid = !!draft?.refused && rateColumns.some(([field]) => parseRate(draft.rates[field]) === null);

  const content = (
      <div id={id} className="pricing-modal">
        <h3>{copy.title} <ScopeBadge id={scopeId} scope="device" /></h3>
        <div className="pricing-modal__sync" aria-busy={loading}>
          {cache && (
            <div className="pricing-modal__sync-status">
              <Badge variant="outline" role="status">
                {lastSynced ? (
                  <>
                    {copy.lastSynced}{' '}
                    <time dateTime={cache.fetched_at ?? undefined}>{lastSynced}</time>
                  </>
                ) : copy.neverSynced}
              </Badge>
              {cache.auto_sync && cache.refresh_interval_hours === 24 && (
                <span className="pricing-modal__interval">{copy.autoSyncEvery24h}</span>
              )}
              {cache.stale && <Badge variant="outline">{copy.stale}</Badge>}
            </div>
          )}
          <Button variant="outline" size="sm" onClick={syncPrices} disabled={busy} aria-busy={syncing}>
            <RefreshCw size={14} className={syncing ? 'pricing-modal__spin' : undefined} aria-hidden="true" />
            {syncing ? copy.syncing : copy.syncButton}
          </Button>
          {/* On this line, since a line of its own would push the table down and let it back up. */}
          {feedback === 'saved' && <Badge variant="secondary" role="status" className="pricing-modal__saved">{copy.saved}</Badge>}
        </div>
        {feedback === 'syncFailed' && <p className="pricing-modal__error" role="alert">{copy.syncFailed}</p>}

        {providerQuotas.length > 0 && (
          <section className="pricing-modal__quotas" aria-label={quotaCopy.sectionTitle}>
            <h4 className="pricing-modal__quotas-title">{quotaCopy.sectionTitle}</h4>
            <ul className="pricing-modal__quota-list">
              {providerQuotas.map((row) => (
                <li key={row.provider} className="pricing-modal__quota-row" data-provider={row.provider}
                  data-billing-domain={row.subscription ? 'subscription' : 'metered'}>
                  <code>{row.provider}</code>
                  <Badge variant={row.subscription ? 'secondary' : 'outline'}>
                    {row.subscription ? (locale === 'zh' ? '套餐' : 'Plan') : (locale === 'zh' ? '按量' : 'Metered')}
                  </Badge>
                  <span className="pricing-modal__quota-summary">{row.summary}</span>
                </li>
              ))}
            </ul>
          </section>
        )}

        {!loading && catalog && (
          <>
            <div className="pricing-modal__search">
              <div className="pricing-modal__search-field">
                <Search size={14} className="pricing-modal__search-icon" aria-hidden="true" />
                <Input
                  type="search"
                  className="pricing-modal__search-input"
                  aria-label={copy.searchLabel}
                  placeholder={copy.searchPlaceholder}
                  value={query}
                  onChange={(event) => searchModels(event.currentTarget.value)}
                />
              </div>
              {query.trim() && (
                <Button size="xs" variant="ghost" onClick={() => searchModels('')}>
                  {copy.clearSearch}
                </Button>
              )}
              <Badge variant="outline" className="pricing-modal__search-count">
                {copy.searchCount(rows.length, catalog.models.length)}
              </Badge>
            </div>

            <div ref={tableRef} className="pricing-modal__table-wrap" tabIndex={0} role="region" aria-label={copy.unit}
              onScroll={({ currentTarget: view }) => {
                view.style.setProperty('--view', `${view.clientHeight}px`);
                view.style.setProperty('--x', `${view.scrollLeft}px`);
                const next = Math.floor(view.scrollTop / ROW) - ABOVE;
                // When the row with the focus leaves the page, the table takes the focus, so the keys go on scrolling it.
                const held = Number(document.activeElement?.closest?.('tr')?.getAttribute('aria-rowindex')) - 2;
                if (held >= 0 && (held < Math.min(next, rows.length - DRAWN) || held >= next + DRAWN)) view.focus({ preventScroll: true });
                setFirst(next);
              }}>
              <table className="pricing-modal__table" aria-rowcount={rows.length + 1}
                style={{ '--row': `${ROW}px`, '--drawn': `${drawn.length * ROW}px` } as CSSProperties}>
                <caption>{copy.unit}</caption>
                <thead>
                  <tr aria-rowindex={1}>
                    {table.getAllLeafColumns().map((column) => {
                      const label = copy.columns[column.id as keyof typeof copy.columns];
                      if (!column.getCanSort()) return <th key={column.id} scope="col" className="pricing-modal__actions">{label}</th>;
                      const sorted = column.getIsSorted();
                      const Icon = sorted === 'asc' ? ArrowUp : sorted === 'desc' ? ArrowDown : ArrowUpDown;
                      return (
                        <th key={column.id} scope="col" className={rateColumns.some(([, id]) => id === column.id) ? 'pricing-modal__num' : undefined}
                          aria-sort={sorted === 'asc' ? 'ascending' : sorted === 'desc' ? 'descending' : 'none'}>
                          <button type="button" className="pricing-modal__sort" title={own[column.getNextSortingOrder() || 'none']}
                            onClick={() => { column.toggleSorting(); backToTop(); }}>
                            {label}<Icon size={12} aria-hidden="true" />
                          </button>
                        </th>
                      );
                    })}
                  </tr>
                </thead>
                {gap(start)}
                <tbody className="pricing-modal__rows">
                  {rows.length === 0 && (
                    <tr>
                      <td colSpan={columns.length} className="pricing-modal__empty">
                        {copy.noMatches}
                      </td>
                    </tr>
                  )}
                  {drawn.map(({ original: entry }, index) => {
                  const editing = draft?.model === entry.model ? draft : null;
                  return (
                    <tr key={entry.model} aria-rowindex={start + index + 2}>
                      <th scope="row" className="pricing-modal__model"><code title={entry.model}>{entry.model}</code></th>
                      <td><Badge {...sourceBadges[entry.source]} /></td>
                      {rateColumns.map(([field, column]) => {
                        const invalidField = !!editing?.refused && parseRate(editing.rates[field]) === null;
                        return (
                          <td key={field} className="pricing-modal__num">
                            {editing ? (
                              <Input
                                type="number"
                                min={0}
                                step="any"
                                inputMode="decimal"
                                aria-label={`${copy.columns[column]} ${entry.model}`}
                                aria-invalid={invalidField || undefined}
                                aria-describedby={invalidField ? scopeId + ' ' + validationId : scopeId}
                                value={editing.rates[field]}
                                disabled={busy}
                                // Turning the wheel over a focused number field would change the price instead of scrolling.
                                onWheel={(event) => event.currentTarget.blur()}
                                onChange={(event) => {
                                  const value = event.currentTarget.value;
                                  setDraft((current) => current?.model === entry.model
                                    ? { ...current, rates: { ...current.rates, [field]: value } }
                                    : current);
                                }}
                              />
                            ) : formatUnitPrice(entry[field], locale)}
                          </td>
                        );
                      })}
                      <td className="pricing-modal__actions">
                        {/* Edit comes last, so that it stands in one line in every row. */}
                        <div className="pricing-modal__row-actions">
                          {entry.source === 'custom' && !editing && (
                            <Button size="xs" variant="ghost" aria-describedby={scopeId} disabled={busy} onClick={once(() => writeRates(entry.model, null))}>
                              {copy.resetToOfficial}
                            </Button>
                          )}
                          {editing ? (
                            <>
                              <Button size="xs" variant="default" primary={false} aria-describedby={scopeId} disabled={busy} onClick={once(saveDraft)}>{copy.save}</Button>
                              <Button size="xs" variant="ghost" disabled={busy} onClick={once(() => setDraft(null))}>{copy.cancel}</Button>
                            </>
                          ) : (
                            <Button size="xs" variant="ghost" disabled={busy} onClick={once(() => beginEdit(entry))}>{copy.edit}</Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                  })}
                </tbody>
                {gap(rows.length - start - drawn.length)}
              </table>
            </div>
            {/* Above the table it would push the rows down, and a second press of Save would hit another one. */}
            {feedback === 'saveFailed' && <p className="pricing-modal__error" role="alert">{copy.saveFailed}</p>}
            {invalid && (
              <p id={validationId} className="pricing-modal__error" role="alert">{own.invalid.replace('{model}', draft.model)}</p>
            )}
          </>
        )}

        {onClose && <div className="pricing-modal__footer">
          <Button variant="ghost" onClick={onClose}>{copy.close}</Button>
        </div>}
      </div>
  );
  if (!onClose) return content;
  if (typeof document === 'undefined') {
    return <Modal open nested={nested} title={copy.title} onClose={onClose}>{content}</Modal>;
  }
  return <Sheet open nested={nested} onClose={onClose} title={copy.title}>{content}</Sheet>;
}
