import { useId, type ChangeEvent } from 'react';
import type { L0ModelOption, ModelCatalogResponse } from '../../api/client';
import { useI18n } from '../../i18n';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
import type { ProviderQuotaEntry } from '../../types/graph';
import { Button } from '../ui/button';
import { Select } from '../ui/input';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { effortDisplayName, effortOptionsFor, effortSourceFor, modelsForProvider } from './GuidedSetupStep';
import type { QuotaRowInput } from './QuotaStatus';
import './L0ModelSwitcher.css';

export interface L0ModelSwitcherOption extends L0ModelOption {
  /** The API lists ready models; a caller may pass a known-unready entry with `ready: false`. */
  ready?: boolean;
  /** Plain text explaining why the model is not selectable. */
  reason?: string | null;
}

export interface L0ModelSwitcherProps {
  /** Accepts every `L0ModelOption[]`; the optional readiness fields only refine a known-unready entry. */
  models: L0ModelSwitcherOption[];
  /** `null` selects automatic mode. */
  selected: string | null;
  autoSelected: string | null;
  loading: boolean;
  error?: string | null;
  catalog?: Pick<ModelCatalogResponse, 'models' | 'efforts'>;
  /** Names the choice where it is not the architect model. */
  label?: string;
  onChange(spec: string | null): void;
  onRetry(): void;
  /** Provider quota rows used only to label cooling channels in the model picker. */
  quotas?: readonly QuotaRowInput[] | null;
  nowSec?: number;
}

function cooldownProviderSet(quotas: readonly QuotaRowInput[] | null | undefined, nowSec: number): Set<string> {
  const numeric = (value: unknown) => typeof value === 'number' ? value : null;
  const cooldowns = (quotas ?? []).map((row): ProviderQuotaEntry => ({
    provider: typeof row.provider === 'string' ? row.provider : '',
    cooldown_until: numeric(row.cooldown_until) ?? 0,
    consecutive_429s: numeric(row.consecutive_429s) ?? 0,
    reset_at: numeric(row.reset_at),
    updated_at: numeric(row.updated_at),
    last_rate_limit_at: numeric(row.last_rate_limit_at),
    quota_kind: typeof row.quota_kind === 'string' ? row.quota_kind : '',
    rate_limit_summary: typeof row.rate_limit_summary === 'string' ? row.rate_limit_summary : '',
  }));
  return new Set(activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec })).map((entry) => entry.provider));
}

function splitL0Spec(spec: string): { provider: string; model: string; effort: string; base: string } {
  const colon = spec.indexOf(':');
  const provider = colon >= 0 ? spec.slice(0, colon) : '';
  const rest = colon >= 0 ? spec.slice(colon + 1) : spec;
  const at = rest.indexOf('@');
  const model = at >= 0 ? rest.slice(0, at) : rest;
  const effort = at >= 0 ? rest.slice(at + 1) : '';
  return { provider, model, effort, base: provider ? `${provider}:${model}` : model };
}

/** A presentational leaf: its parent loads the models and persists the selection. */
export function L0ModelSwitcher({
  models,
  selected,
  autoSelected,
  loading,
  error,
  catalog,
  label,
  onChange,
  onRetry,
  quotas,
  nowSec,
}: L0ModelSwitcherProps) {
  const { locale, messages } = useI18n();
  const copy = messages.guided.m3.l0Model;
  const labelId = useId();
  const selectId = useId();
  const effortId = useId();
  const currentId = useId();
  const detail = error?.trim() ?? '';
  const selectedSpec = selected;
  const parsedSelected = selectedSpec !== null ? splitL0Spec(selectedSpec) : null;
  const exactCurrent = models.find((model) => model.spec === selectedSpec) ?? null;
  const current = exactCurrent ?? (
    parsedSelected && parsedSelected.provider
      ? models.find((model) => model.provider === parsedSelected.provider && model.model === parsedSelected.model) ?? null
      : null
  );
  const automaticModel = models.find((model) => model.spec === autoSelected && model.ready !== false) ?? null;
  const activeModel = (current && current.ready !== false ? current : null) ?? automaticModel;
  const catalogModel = activeModel && catalog
    ? modelsForProvider(catalog.models, activeModel.provider).find((model) => model.id === activeModel.model)
    : undefined;
  const efforts = activeModel && catalog
    ? effortOptionsFor(catalogModel, activeModel.provider, catalog.efforts)
    : [];
  const selectedEffort = parsedSelected?.effort || activeModel?.effort || '';
  // A known model whose tool takes no effort gets a note instead of a picker; unconfirmed levels are marked.
  const noEffort = !!catalog && !!activeModel && !!catalogModel && efforts.length === 0;
  const unverified = !!activeModel && effortSourceFor(catalogModel, activeModel.provider) === 'default';
  const effortLabel = effortDisplayName(selectedEffort,
    efforts.find((effort) => effort.id === selectedEffort)?.label ?? selectedEffort, locale);
  const currentLabel = selectedSpec === null
    ? automaticModel ? `${copy.auto} — ${automaticModel.label}` : copy.auto
    : current
      ? (parsedSelected?.effort && parsedSelected.effort !== (current.effort ?? '') && effortLabel
        ? `${current.label} · ${effortLabel}`
        : current.label)
      : selectedSpec;
  const missingSelection = selectedSpec !== null && current === null ? selectedSpec : null;
  const modelSelectValue = current ? current.spec : (selectedSpec ?? '');
  const hasReady = models.some((model) => model.ready !== false);
  const selectable = !loading && !(detail && models.length === 0);
  const unavailableReason = copy.toolNotReady;
  const modelOptions: ModelPickerOption[] = models.map((model) => {
    const ready = model.ready !== false;
    const recommended = ready && model.spec === autoSelected;
    const entry = catalog?.models.find((item) => item.id === model.model && item.providers.includes(model.provider));
    const [baseEffort, speed] = model.effort.split('+', 2);
    return {
      id: model.spec,
      label: model.label,
      provider: model.provider,
      model: model.model,
      effort: baseEffort || undefined,
      speed: speed || undefined,
      contextWindow: entry?.provider_context_windows?.[model.provider] ?? entry?.context_window,
      provider_context_windows: entry?.provider_context_windows,
      badge: recommended ? copy.recommended : undefined,
      disabledReason: ready ? null : model.reason?.trim() || unavailableReason,
    };
  });
  if (missingSelection !== null && !loading && !detail) {
    const missing = splitL0Spec(missingSelection);
    modelOptions.push({
      id: missingSelection,
      label: missingSelection,
      provider: missing.provider,
      model: missing.model || missingSelection,
      disabledReason: unavailableReason,
    });
  }
  const quotaNowSec = nowSec ?? Math.floor(Date.now() / 1000);
  const sortContext = {
    readyProviders: models.filter((model) => model.ready !== false).map((model) => model.provider),
    cooldownProviders: cooldownProviderSet(quotas, quotaNowSec),
  };

  function handleModelChange(spec: string) {
    if (spec === modelSelectValue) return;
    const model = models.find((entry) => entry.spec === spec);
    if (spec === '') onChange(null);
    else if (model && model.ready !== false) onChange(spec);
  }

  function handleEffortChange(event: ChangeEvent<HTMLSelectElement>) {
    if (!activeModel) return;
    const nextEffort = event.currentTarget.value;
    onChange(nextEffort ? `${activeModel.provider}:${activeModel.model}@${nextEffort}` : `${activeModel.provider}:${activeModel.model}`);
  }

  return (
    <section className="l0-model-switcher" aria-labelledby={labelId}>
      <label id={labelId} className="l0-model-switcher__label" htmlFor={selectId}>
        {label ?? copy.label}
      </label>
      <ModelPicker
        id={selectId}
        className="l0-model-switcher__select w-auto"
        options={modelOptions}
        sortContext={sortContext}
        value={modelSelectValue}
        allowAuto
        autoLabel={copy.auto}
        ariaLabel={label ?? copy.label}
        disabled={!selectable}
        locale={locale}
        onChange={handleModelChange}
      />
      {catalog && activeModel && efforts.length > 0 ? (
        <Select
          id={effortId}
          className="l0-model-switcher__effort w-auto"
          aria-label={messages.guided.m3.lineup.effort}
          value={selectedEffort}
          disabled={!selectable}
          onChange={handleEffortChange}
        >
          {selectedEffort && !efforts.some((effort) => effort.id === selectedEffort) ? (
            <option value={selectedEffort}>{selectedEffort}</option>
          ) : null}
          {efforts.map((effort) => (
            <option key={effort.id} value={effort.id}>{effortDisplayName(effort.id, effort.label, locale)}</option>
          ))}
        </Select>
      ) : null}
      {catalog && activeModel && efforts.length > 0 && unverified ? (
        <span className="l0-model-switcher__status" title={messages.guided.setup.effortUnverifiedTitle}>
          {messages.guided.setup.effortUnverified}
        </span>
      ) : null}
      {noEffort ? (
        <span className="l0-model-switcher__status">{messages.guided.setup.effortUnsupported}</span>
      ) : null}
      <span id={currentId} className="l0-model-switcher__current">
        {copy.selected}: <strong>{currentLabel}</strong>
      </span>
      {loading ? (
        <span className="l0-model-switcher__status" role="status">{copy.loading}</span>
      ) : null}
      {!loading && detail ? (
        <span className="l0-model-switcher__error">
          <span role="alert">{copy.failed} {detail}</span>
          <Button size="xs" variant="ghost" onClick={onRetry}>{copy.retry}</Button>
        </span>
      ) : null}
      {!loading && !detail && !hasReady ? (
        <span className="l0-model-switcher__status">{copy.unavailable}</span>
      ) : null}
    </section>
  );
}
