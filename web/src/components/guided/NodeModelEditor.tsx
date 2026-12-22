import './NodeModelEditor.css';
import { Fragment, useEffect, useId, useRef, useState } from 'react';
import type {
  NodeModelsMilestone, NodeModelsResponse, NodeModelsTask, PutNodeModelRequest, ReviewSeparationConflict,
  ReviewSeparationPreview, SceneTargetOption,
} from '../../api/client';
import { MESSAGES, type Locale, type NodeModelErrorCode } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
import type { ProviderQuotaEntry } from '../../types/graph';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import type { QuotaRowInput } from './QuotaStatus';
import { effortDisplayName } from './GuidedSetupStep';
import { describeConflict, disabledReasonFor } from './reviewSeparation';

type Slot = 'execute_model' | 'review_model' | 'fix_model';
type Values = Partial<Record<Slot, string | null>>;
type Copy = (typeof MESSAGES)[Locale]['guided']['relay']['nodeModels'];

/** Each slot of a node and the option list it picks from. */
const SLOTS = {
  task: [['execute_model', 'execute'], ['review_model', 'review']],
  milestone: [['review_model', 'review'], ['fix_model', 'execute']],
} as const satisfies Record<PutNodeModelRequest['node_kind'], readonly (readonly [Slot, keyof NodeModelsResponse['options']])[]>;

/** The model select's value for a saved choice the lists cannot show as written. */
const SAVED = 'saved';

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

export interface NodeModelEditorProps {
  locale: Locale;
  /** The node's choice as saved; a slot left alone is sent back exactly as it is here. */
  current: PutNodeModelRequest;
  options: NodeModelsResponse['options'];
  /** False shows the saved choice without controls, and nothing at all when there is none. */
  editable: boolean;
  /** Resolves once the server saved the whole choice; a rejection's `code` picks the message shown. */
  onSave(body: PutNodeModelRequest): Promise<unknown>;
  /** Provider quota rows used only to label cooling channels in the model pickers. */
  quotas?: readonly QuotaRowInput[] | null;
  nowSec?: number;
  /** Read-only review separation preview for this node; null or absent shows no separation hints. */
  reviewSeparationPreview?: ReviewSeparationPreview | null;
  /** Asks the host to preview a changed choice; called after the edit settles. */
  onRequestPreview?: (changes: PutNodeModelRequest) => void | Promise<unknown>;
}

/** The body that keeps a task's or milestone's choice as the server reported it. */
export function nodeModelChoice(row: NodeModelsTask | NodeModelsMilestone): PutNodeModelRequest {
  return 'execute_model' in row
    ? { node_kind: 'task', target_id: row.id, execute_model: row.execute_model, review_model: row.review_model }
    : { node_kind: 'milestone', target_id: row.id, review_model: row.review_model, fix_model: row.fix_model };
}

function optionId(option: SceneTargetOption): string {
  return `${option.provider}:${option.model}`;
}

function specFor(option: SceneTargetOption, effort: string): string {
  return effort ? `${optionId(option)}@${effort}` : optionId(option);
}

function pickerOption(option: SceneTargetOption): ModelPickerOption {
  const extra = option as SceneTargetOption & {
    context_window?: number;
    provider_context_windows?: Record<string, number>;
  };
  return {
    id: optionId(option),
    label: option.label,
    provider: option.provider,
    model: option.model,
    contextWindow: extra.provider_context_windows?.[option.provider] ?? extra.context_window,
    provider_context_windows: extra.provider_context_windows,
  };
}

function valuesOf(choice: PutNodeModelRequest): Values {
  return choice.node_kind === 'task'
    ? { execute_model: choice.execute_model, review_model: choice.review_model }
    : { review_model: choice.review_model, fix_model: choice.fix_model };
}

function withValues(choice: PutNodeModelRequest, values: Values): PutNodeModelRequest {
  return choice.node_kind === 'task'
    ? { node_kind: 'task', target_id: choice.target_id,
      execute_model: values.execute_model ?? null, review_model: values.review_model ?? null }
    : { node_kind: 'milestone', target_id: choice.target_id,
      review_model: values.review_model ?? null, fix_model: values.fix_model ?? null };
}

/** The listed option a saved choice names, with its effort; null when the dropdowns cannot show it as written. */
function matchOption(spec: string, options: readonly SceneTargetOption[]): { option: SceneTargetOption; effort: string } | null {
  for (const option of options) {
    const id = optionId(option);
    if (spec === id && !option.efforts.length) return { option, effort: '' };
    // A `+speed` suffix never matches an effort, so such a choice is shown as written.
    if (spec.startsWith(`${id}@`) && option.efforts.includes(spec.slice(id.length + 1))) {
      return { option, effort: spec.slice(id.length + 1) };
    }
  }
  return null;
}

function slotLabel(kind: PutNodeModelRequest['node_kind'], slot: Slot, copy: Copy): string {
  if (slot === 'execute_model') return copy.executeModel;
  if (slot === 'fix_model') return copy.fixModel;
  return kind === 'task' ? copy.taskReviewModel : copy.reviewModel;
}

/** Preserve the provider ID for concurrency and use the same display name on the card and its Manual mark. */
function modelParts(spec: string, options: readonly SceneTargetOption[], locale: Locale) {
  const match = matchOption(spec, options);
  if (match) {
    const effort = match.effort ? ` · ${effortDisplayName(match.effort, match.effort, locale)}` : '';
    return { provider: match.option.provider, model: match.option.label + effort };
  }
  const colon = spec.indexOf(':');
  return colon > 0 ? { provider: spec.slice(0, colon), model: spec.slice(colon + 1) } : { model: spec };
}

function displayModel({ provider, model }: ReturnType<typeof modelParts>) {
  return provider ? `${formatProviderDisplay(provider)} / ${model}` : model;
}

export function nodeModelText(spec: string, options: readonly SceneTargetOption[], locale: Locale): string {
  return displayModel(modelParts(spec, options, locale));
}

export function manualModelDisplay(choice: PutNodeModelRequest, options: NodeModelsResponse['options'], locale: Locale) {
  const copy = MESSAGES[locale].guided.relay.nodeModels;
  const values = valuesOf(choice);
  const separator = locale === 'zh' ? '：' : ': ';
  const models: Partial<Record<Slot, ReturnType<typeof modelParts>>> = {};
  const parts = SLOTS[choice.node_kind].flatMap(([slot, list]) => {
    const value = values[slot];
    if (!value) return [];
    const model = modelParts(value, options[list], locale);
    models[slot] = model;
    return [`${slotLabel(choice.node_kind, slot, copy)}${separator}${displayModel(model)}`];
  });
  return parts.length ? { title: parts.join(locale === 'zh' ? '；' : '; '), models } : null;
}

/** What a node's "Manual" mark says on hover; null when nothing was chosen by hand. */
export function manualModelsTitle(choice: PutNodeModelRequest, options: NodeModelsResponse['options'],
  locale: Locale): string | null {
  return manualModelDisplay(choice, options, locale)?.title ?? null;
}

function errorText(failure: unknown, copy: Copy, locale: Locale): string {
  const conflict = conflictText(failure, locale);
  if (conflict) return conflict;
  const code = typeof failure === 'object' && failure !== null && 'code' in failure ? failure.code : undefined;
  if (typeof code === 'string' && Object.hasOwn(copy.errors, code)) return copy.errors[code as NodeModelErrorCode];
  return failure instanceof Error && failure.message ? failure.message : copy.saveFailed;
}

function conflictText(failure: unknown, locale: Locale): string | null {
  if (typeof failure !== 'object' || failure === null) return null;
  const record = failure as { code?: unknown; data?: unknown; conflicts?: unknown };
  const data = typeof record.data === 'object' && record.data !== null
    ? record.data as Record<string, unknown> : null;
  const code = typeof record.code === 'string' ? record.code : data?.code;
  if (code !== 'REVIEW_SEPARATION_CONFLICT') return null;
  const raw = data?.conflicts ?? record.conflicts;
  if (!Array.isArray(raw)) return null;
  const texts = raw.flatMap((item): string[] => {
    if (typeof item === 'string') return item ? [item] : [];
    if (typeof item !== 'object' || item === null) return [];
    const conflict = item as Partial<ReviewSeparationConflict>;
    if (typeof conflict.node_id !== 'string') return [];
    if (conflict.kind !== 'self_review' && conflict.kind !== 'cross_node' && conflict.kind !== 'unsatisfiable') {
      return [];
    }
    return [describeConflict(locale, conflict as ReviewSeparationConflict)];
  });
  return texts.length ? texts.join(locale === 'zh' ? '；' : '; ') : null;
}

const PREVIEW_DEBOUNCE_MS = 200;

function suggestedModel(suggestion: string, options: readonly SceneTargetOption[]) {
  const direct = options.find((option) => optionId(option) === suggestion || option.model === suggestion);
  if (direct) return { option: direct, spec: specFor(direct, direct.efforts.length ? direct.default_effort : '') };
  const prefixed = options.find((option) => suggestion.startsWith(`${optionId(option)}@`));
  return prefixed ? { option: prefixed, spec: suggestion } : null;
}

/** One task's or milestone's models, picked from the run's lists; nothing is sent until Apply or Reset. */
export function NodeModelEditor({
  locale, current, options, editable, onSave, quotas, nowSec, reviewSeparationPreview, onRequestPreview,
}: NodeModelEditorProps) {
  const copy = MESSAGES[locale].guided.relay.nodeModels;
  const separationCopy = MESSAGES[locale].nodeModel.reviewSeparation;
  const titleId = useId();
  const quotaNowSec = nowSec ?? Math.floor(Date.now() / 1000);
  const cooldownProviders = cooldownProviderSet(quotas, quotaNowSec);
  const kind = current.node_kind;
  const saved = valuesOf(current);
  const savedKey = JSON.stringify(current);
  const [draft, setDraft] = useState<{ base: string; values: Values } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const savePending = useRef(false);
  const requestPreviewRef = useRef(onRequestPreview);
  const slots = SLOTS[kind];
  // A draft lives while the saved choice it started from stays and the lists still offer each pick in it.
  // Otherwise it is dropped for good, so an abandoned pick never comes back with a later refetch.
  const draftValid = draft !== null && draft.base === savedKey && slots.every(([slot, list]) => {
    const value = draft.values[slot] ?? null;
    return value === null || value === saved[slot] || matchOption(value, options[list]) !== null;
  });
  if (draft && !draftValid) setDraft(null);
  const values = draftValid ? draft.values : saved;
  const changed = slots.some(([slot]) => values[slot] !== saved[slot]);
  const hasChoice = slots.some(([slot]) => saved[slot]);
  const title = kind === 'task' ? copy.taskTitle : copy.milestoneTitle;
  const reviewNote = kind === 'task' ? <p className="context-drawer__hint">{copy.taskReviewNote}</p> : null;
  const preview = reviewSeparationPreview ?? null;
  const disabledReason = disabledReasonFor(preview, current.target_id, (option) => option.model);
  const conflicts = preview?.conflicts ?? [];
  const suggestions = conflicts.length
    ? Array.from(new Set([
      ...(preview?.alternatives[current.target_id] ?? []),
      ...conflicts
        .filter((conflict) => conflict.node_id === current.target_id)
        .flatMap((conflict) => conflict.suggestions ?? []),
    ])).flatMap((suggestion) => {
      const matched = suggestedModel(suggestion, options.review);
      if (!matched || disabledReason(pickerOption(matched.option))) return [];
      return [{ key: suggestion, spec: matched.spec }];
    })
    : [];
  const previewRequestKey = draftValid ? JSON.stringify(withValues(current, values)) : '';

  useEffect(() => {
    requestPreviewRef.current = onRequestPreview;
  }, [onRequestPreview]);

  useEffect(() => {
    if (!previewRequestKey) return;
    const timer = setTimeout(() => {
      const request = requestPreviewRef.current;
      if (!request) return;
      void Promise.resolve(request(JSON.parse(previewRequestKey) as PutNodeModelRequest)).catch(() => undefined);
    }, PREVIEW_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [previewRequestKey]);

  async function save(next: Values) {
    if (savePending.current) return;
    savePending.current = true;
    setSaving(true);
    setError(null);
    try {
      await onSave(withValues(current, next));
      setDraft(null);
    } catch (failure) {
      setError(errorText(failure, copy, locale));
    } finally {
      savePending.current = false;
      setSaving(false);
    }
  }

  function change(slot: Slot, value: string | null) {
    if (savePending.current) return;
    setDraft({ base: savedKey, values: { ...values, [slot]: value } });
  }

  if (!editable) {
    if (!hasChoice && !error) return null;
    return (
      <section className="node-model-editor context-drawer__section" aria-labelledby={titleId} data-node-kind={kind}
        data-editable="false">
        <h3 id={titleId}>{title}</h3>
        {hasChoice ? (
          <dl className="context-drawer__facts">
            {slots.map(([slot, list]) => {
              const value = saved[slot];
              return (
                <Fragment key={slot}>
                  <dt>{slotLabel(kind, slot, copy)}</dt>
                  <dd data-field={slot}>{value ? nodeModelText(value, options[list], locale) : copy.useDefault}</dd>
                </Fragment>
              );
            })}
          </dl>
        ) : null}
        {hasChoice ? reviewNote : null}
        {error ? <p className="node-model-editor__error" role="alert">{error}</p> : null}
      </section>
    );
  }

  return (
    <section className="node-model-editor context-drawer__section" aria-labelledby={titleId} data-node-kind={kind}
      data-editable="true" aria-busy={saving}>
      <h3 id={titleId}>{title}</h3>
      <p className="context-drawer__hint">{kind === 'task' ? copy.taskHint : copy.milestoneHint}</p>
      {slots.map(([slot, list]) => {
        const value = values[slot] ?? null;
        const savedValue = saved[slot] ?? null;
        const match = value === null ? null : matchOption(value, options[list]);
        const showsSaved = savedValue !== null && !matchOption(savedValue, options[list]);
        const efforts = match?.option.efforts ?? [];
        const modelOptions = options[list].map(pickerOption);
        if (showsSaved && savedValue !== null) {
          const colon = savedValue.indexOf(':');
          modelOptions.push({
            id: SAVED,
            label: savedValue,
            provider: colon > 0 ? savedValue.slice(0, colon) : '',
            model: colon > 0 ? savedValue.slice(colon + 1) : savedValue,
          });
        }
        const pickerValue = match ? optionId(match.option) : value === null ? '' : SAVED;
        const sortContext = {
          readyProviders: options[list].map((option) => option.provider),
          cooldownProviders,
        };
        return (
          <fieldset key={slot} className="node-model-editor__slot" data-slot={slot} disabled={saving}>
            <legend>{slotLabel(kind, slot, copy)}</legend>
            <div className="node-model-editor__pickers">
              <label className="context-drawer__field">
                {copy.model}
                <ModelPicker
                  className="context-drawer__select"
                  options={modelOptions}
                  sortContext={sortContext}
                  value={pickerValue}
                  allowAuto
                  autoLabel={copy.useDefault}
                  placeholder={copy.useDefault}
                  ariaLabel={copy.model}
                  disabled={saving}
                  locale={locale}
                  getOptionDisabledReason={slot === 'review_model' ? disabledReason : undefined}
                  onChange={(picked) => {
                    if (picked === pickerValue) return;
                    if (picked === '') {
                      change(slot, null);
                      return;
                    }
                    if (picked === SAVED) {
                      change(slot, savedValue);
                      return;
                    }
                    const option = options[list].find((item) => optionId(item) === picked);
                    if (option) change(slot, specFor(option, option.efforts.length ? option.default_effort : ''));
                  }}
                />
              </label>
              <label className="context-drawer__field">
                {copy.effort}
                <select className="context-drawer__select" data-field="effort" disabled={!match || !efforts.length}
                  value={match && efforts.length ? match.effort : ''}
                  onChange={(event) => { if (match) change(slot, specFor(match.option, event.currentTarget.value)); }}>
                  {match && efforts.length
                    ? efforts.map((effort) => (
                      <option key={effort} value={effort}>{effortDisplayName(effort, effort, locale)}</option>
                    ))
                    : <option value="">-</option>}
                </select>
              </label>
            </div>
            {slot === 'review_model' ? reviewNote : null}
          </fieldset>
        );
      })}
      {conflicts.length ? (
        <section className="node-model-editor__conflicts" aria-label={separationCopy.title}
          data-review-separation="conflicts">
          <h4 className="node-model-editor__conflicts-title">{separationCopy.title}</h4>
          <ul className="node-model-editor__conflicts-list">
            {conflicts.map((conflict, index) => (
              <li key={`${conflict.node_id}:${conflict.kind}:${index}`}>{describeConflict(locale, conflict)}</li>
            ))}
          </ul>
          {suggestions.length ? (
            <div className="node-model-editor__alternatives">
              <span className="node-model-editor__alternatives-label">{separationCopy.alternatives}</span>
              {suggestions.map(({ key, spec }) => (
                <button key={key} type="button" className="node-model-editor__suggestion"
                  data-action="suggest-review-model" data-suggestion={key}
                  disabled={saving}
                  onClick={() => change('review_model', spec)}>
                  {nodeModelText(spec, options.review, locale)}
                </button>
              ))}
            </div>
          ) : null}
        </section>
      ) : null}
      {error ? <p className="node-model-editor__error" role="alert">{error}</p> : null}
      <div className="context-drawer__actions">
        <button type="button" className="context-drawer__button" data-action="apply" disabled={saving || !changed}
          onClick={() => void save(values)}>{copy.apply}</button>
        <button type="button" className="context-drawer__button" data-action="reset" disabled={saving || !hasChoice}
          onClick={() => void save({})}>{copy.reset}</button>
      </div>
    </section>
  );
}
