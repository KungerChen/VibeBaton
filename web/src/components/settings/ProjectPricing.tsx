import './ProjectPricing.css';
import { ScopeBadge } from './ScopeBadge';
import { readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';
import { RefreshCw, Search } from 'lucide-react';
import { useEffect, useId, useMemo, useRef, useState, type RefObject } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useLiveClock } from '../../engine/liveClock';
import { useI18n } from '../../i18n';
import { isConfirmedSubscriptionProvider } from '../../lib/launchPolicy';
import {
  buildProviderQuotaView, formatCooldownText, formatRemainingPercent, formatResetClock,
} from '../../lib/providerQuota';
import type { CustomPricingUpdate, PricingModelEntry, PricingStatusResponse } from '../../types/graph';
import { Badge, type BadgeProps } from '../ui/badge';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { Modal } from '../ui/Modal';
import { Sheet } from '../ui/Sheet';
import { formatUnitPrice } from '../inspector/billingFormat';

const MODELS_PER_PAGE = 32;

const rateColumns = [
  ['input_per_1m', 'input'],
  ['cached_input_per_1m', 'cached'],
  ['output_per_1m', 'output'],
] as const;

type RateField = (typeof rateColumns)[number][0];

interface EditDraft {
  model: string;
  rates: Record<RateField, string>;
  submitted: boolean;
}

function parseRate(value: string): number | null {
  if (!value.trim()) return null;
  const rate = Number(value);
  return Number.isFinite(rate) && rate >= 0 ? rate : null;
}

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
  const quotaCopy = messages.guided.quota;
  const project = readProjectCache(client);
  const [catalog, setCatalog] = useState(() => project.pricing);
  const [operation, setOperation] = useState<'sync' | 'write' | null>(null);
  const [feedback, setFeedback] = useState<'syncFailed' | 'saved' | 'saveFailed' | null>(null);
  const [draft, setDraft] = useState<EditDraft | null>(null);
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(0);
  const tableRef = useRef<HTMLDivElement>(null);
  const validationId = useId();
  const scopeId = useId();
  const loading = !catalog && feedback === null;
  const syncing = operation === 'sync';
  const busy = loading || operation !== null;
  // Pricing rows are model-level; channel billing domains and quota summaries come from cached provider quotas.
  const quotaEntries = typeof client.cachedQuotas === 'function' ? client.cachedQuotas() : [];
  const liveNowSec = useLiveClock(quotaEntries.length > 0);
  const quotaNowSec = Math.floor(liveNowSec);
  const quotaView = buildProviderQuotaView({ cooldowns: quotaEntries, nowSec: quotaNowSec });
  const providerQuotas = Array.from(quotaView.byProvider.entries())
    .sort(([left], [right]) => left.localeCompare(right))
    .flatMap(([provider, domains]) => {
      const parts: string[] = [];
      if (domains.cooldown) {
        const text = formatCooldownText(domains.cooldown, locale, quotaNowSec);
        if (text) parts.push(text);
        if (domains.cooldown.summary) parts.push(domains.cooldown.summary);
      }
      if (domains.account) {
        const windows = domains.account.windows.map(({ window, remainingPercent, resetAt }) =>
          resetAt === null
            ? `${window} ${formatRemainingPercent(remainingPercent)}`
            : `${window} ${formatRemainingPercent(remainingPercent)} · ${formatResetClock(resetAt, quotaNowSec)}`);
        if (windows.length) parts.push(windows.join(' / '));
      }
      if (!parts.length) return [];
      return [{
        provider,
        subscription: isConfirmedSubscriptionProvider(provider),
        summary: parts.join(' · '),
      }];
    });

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
      submitted: false,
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
      setDraft({ ...draft, submitted: true });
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
  const normalizedQuery = query.trim().toLowerCase();
  const filteredModels = useMemo(() => {
    if (!catalog) return [];
    if (!normalizedQuery) return catalog.models;
    return catalog.models.filter((entry) => entry.model.toLowerCase().includes(normalizedQuery));
  }, [catalog, normalizedQuery]);
  const pageCount = Math.ceil(filteredModels.length / MODELS_PER_PAGE);
  const currentPage = Math.min(page, Math.max(0, pageCount - 1));
  const pageStart = currentPage * MODELS_PER_PAGE;
  const visibleModels = filteredModels.slice(pageStart, pageStart + MODELS_PER_PAGE);

  function goToPage(next: number) {
    setPage(next);
    if (tableRef.current) tableRef.current.scrollTop = 0;
  }

  function searchModels(next: string) {
    setQuery(next);
    goToPage(0);
  }

  const invalid = draft?.submitted && rateColumns.some(([field]) => parseRate(draft.rates[field]) === null);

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
        </div>
        {feedback === 'syncFailed' && <p className="pricing-modal__error" role="alert">{copy.syncFailed}</p>}
        {feedback === 'saveFailed' && <p className="pricing-modal__error" role="alert">{copy.saveFailed}</p>}
        {feedback === 'saved' && <Badge variant="secondary" role="status" className="pricing-modal__saved">{copy.saved}</Badge>}

        {providerQuotas.length > 0 && (
          <section className="pricing-modal__quotas" aria-label={quotaCopy.sectionTitle}>
            <h4 className="pricing-modal__quotas-title">{quotaCopy.sectionTitle}</h4>
            <ul className="pricing-modal__quota-list">
              {providerQuotas.map((row) => (
                <li key={row.provider} className="pricing-modal__quota-row" data-provider={row.provider}
                  data-billing-domain={row.subscription ? 'subscription' : 'metered'}>
                  <code>{row.provider}</code>
                  <Badge variant={row.subscription ? 'secondary' : 'outline'}>
                    {row.subscription ? '套餐' : '按量'}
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
                {copy.searchCount(filteredModels.length, catalog.models.length)}
              </Badge>
            </div>

            {pageCount > 1 && (
              <div className="pricing-modal__pagination">
                <Button size="xs" variant="secondary" data-pricing-page-step="previous"
                  disabled={currentPage === 0} onClick={() => goToPage(currentPage - 1)}>{copy.previousPage}</Button>
                <span role="status">{copy.pricePage(currentPage + 1, pageCount)}</span>
                <Button size="xs" variant="secondary" data-pricing-page-step="next"
                  disabled={currentPage === pageCount - 1} onClick={() => goToPage(currentPage + 1)}>{copy.nextPage}</Button>
              </div>
            )}

            <div ref={tableRef} className="pricing-modal__table-wrap" tabIndex={0} role="region" aria-label={copy.unit}>
              <table className="pricing-modal__table">
                <caption>{copy.unit}</caption>
                <thead>
                  <tr>
                    <th scope="col">{copy.columns.model}</th>
                    <th scope="col">{copy.columns.source}</th>
                    {rateColumns.map(([field, column]) => (
                      <th key={field} scope="col" className="pricing-modal__num">{copy.columns[column]}</th>
                    ))}
                    <th scope="col" className="pricing-modal__actions">{copy.columns.actions}</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredModels.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="pricing-modal__empty">
                        {copy.noMatches}
                      </td>
                    </tr>
                  ) : visibleModels.map((entry) => {
                  const editing = draft?.model === entry.model ? draft : null;
                  return (
                    <tr key={entry.model}>
                      <th scope="row" className="pricing-modal__model"><code>{entry.model}</code></th>
                      <td><Badge {...sourceBadges[entry.source]} /></td>
                      {rateColumns.map(([field, column]) => {
                        const invalidField = editing?.submitted && parseRate(editing.rates[field]) === null;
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
                        <div className="pricing-modal__row-actions">
                          {editing ? (
                            <>
                              <Button size="xs" variant="default" primary={false} aria-describedby={scopeId} disabled={busy} onClick={saveDraft}>{copy.save}</Button>
                              <Button size="xs" variant="ghost" disabled={busy} onClick={() => setDraft(null)}>{copy.cancel}</Button>
                            </>
                          ) : (
                            <Button size="xs" variant="ghost" disabled={busy} onClick={() => beginEdit(entry)}>{copy.edit}</Button>
                          )}
                          {entry.source === 'custom' && (
                            <Button size="xs" variant="ghost" aria-describedby={scopeId} disabled={busy} onClick={() => writeRates(entry.model, null)}>
                              {copy.resetToOfficial}
                            </Button>
                          )}
                        </div>
                        {editing && invalid && (
                          <p id={validationId} className="pricing-modal__error" role="alert">{copy.invalidNumber}</p>
                        )}
                      </td>
                    </tr>
                  );
                })}
                </tbody>
              </table>
            </div>
          </>
        )}

        {onClose && <div className="pricing-modal__footer">
          <Button variant="ghost" onClick={onClose}>{copy.close}</Button>
        </div>}
      </div>
  );
  if (!onClose) return content;
  // Sheet registers an exclusive overlay, which would dismiss the Settings route overlay, so nested keeps Modal's child layer.
  if (nested || typeof document === 'undefined') {
    return <Modal open nested={nested} title={copy.title} onClose={onClose}>{content}</Modal>;
  }
  return <Sheet open onClose={onClose} title={copy.title}>{content}</Sheet>;
}
