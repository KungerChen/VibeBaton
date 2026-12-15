import type { CrossReviewSnapshot, PanelSpecialist, WorkflowRecommendation } from '../../api/client';

// Mirrors the bundled IDs and Claude aliases used by panel_cross_review._model_and_effort.
const BUNDLED_MODEL_IDS = new Set([
  'gemini-4-carbon', 'gemini-4-neon', 'gemini-4-hydrogen', 'gemini-2.5-pro', 'gemini-2.5-flash', 'gemini-2.0-flash',
  'claude-fable-5-2', 'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5',
  'claude-opus-4-6', 'claude-sonnet-4-6', 'claude-opus-4-5', 'claude-haiku-4-5',
  'gpt-6.2-astra', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-luna',
  'gpt-5-codex', 'gpt-5', 'gpt-5-mini', 'gpt-4.1', 'gpt-4o', 'o3', 'o4-mini',
  'deepseek-v4.1-flash', 'deepseek-v4-pro', 'deepseek-flash',
]);
const CLAUDE_ALIASES = new Map([
  ['opus', 'claude-opus-5-5'],
  ['sonnet', 'claude-sonnet-5-5'],
  ['haiku', 'claude-haiku-5-5'],
  ['fable', 'claude-fable-5-2'],
]);
const EFFORTS = new Set(['minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra']);

/** The catalog shape needed to recognize full model IDs, matching panel_cross_review.find_catalog_model. */
export interface CrossReviewCatalogEntry {
  readonly id: string;
  readonly providers: readonly string[];
}

export function modelAndEffort(
  provider: string, spec: string, models: readonly CrossReviewCatalogEntry[] = [],
): { model: string; effort: string } {
  const text = spec.trim();
  const colon = text.indexOf(':');
  const channel = colon < 0 ? provider : text.slice(0, colon);
  const body = text.slice(colon + 1);
  const at = body.lastIndexOf('@');
  const id = at < 0 ? body : body.slice(0, at);
  const effort = at < 0 ? '' : body.slice(at + 1);
  const model = channel === 'claude_sub' ? CLAUDE_ALIASES.get(id) ?? id : id;

  // A full model ID in the active catalog takes priority over the legacy effort suffix below.
  const entry = models.find((candidate) => candidate.id === model && candidate.providers.includes(channel));
  if (entry) return { model: entry.id, effort };

  // Older settings can use a bundled model ID followed by a hyphen and effort.
  const hyphen = model.lastIndexOf('-');
  const base = model.slice(0, hyphen);
  const suffix = model.slice(hyphen + 1);
  if (hyphen > 0 && !BUNDLED_MODEL_IDS.has(model) && BUNDLED_MODEL_IDS.has(base) && EFFORTS.has(suffix)) {
    return { model: base, effort: effort || suffix };
  }
  return { model, effort };
}

/** Specialists on the same model share a key across providers and effort settings. */
export function canonicalModelKey(
  provider: string, model: string, models: readonly CrossReviewCatalogEntry[] = [],
): string {
  return modelAndEffort(provider, model, models).model;
}

export type CrossReviewIneligibleReason = 'single_model' | 'too_many_models' | 'ineligible';
export type CrossReviewEligibility =
  | { eligible: true; reason: null }
  | { eligible: false; reason: 'single_model' | 'too_many_models' };

function modelEligibility(count: number): CrossReviewEligibility {
  if (count < 2) return { eligible: false, reason: 'single_model' };
  if (count > 3) return { eligible: false, reason: 'too_many_models' };
  return { eligible: true, reason: null };
}

export function eligibility(
  panelists: readonly Pick<PanelSpecialist, 'provider' | 'model'>[],
  models: readonly CrossReviewCatalogEntry[] = [],
): CrossReviewEligibility {
  const distinct = new Set(
    panelists.map(({ provider, model }) => canonicalModelKey(provider, model, models)).filter(Boolean),
  );
  return modelEligibility(distinct.size);
}

export function plannedCalls(seatCount: number, distinctModels: number, enabled: boolean): number {
  return seatCount + 1 + (enabled ? distinctModels : 0);
}

/** Pass the active panelists, including any manual choices, and the recommended synthesizer. */
export function buildSnapshot(
  { panelists = [], panel_synthesizer: synthesizer }: Pick<WorkflowRecommendation, 'panelists' | 'panel_synthesizer'>,
  models: readonly CrossReviewCatalogEntry[] = [],
): CrossReviewSnapshot | null {
  if (!synthesizer?.provider || !synthesizer.model) return null;

  const seats = panelists.map(({ id, provider, model }) => ({ id, provider, ...modelAndEffort(provider, model, models) }));
  const distinctModels = new Set(seats.map(({ model }) => model)).size;
  if (seats.some(({ model }) => !model) || !modelEligibility(distinctModels).eligible) return null;

  return {
    seats,
    synthesizer: { provider: synthesizer.provider, model: synthesizer.model },
    planned_calls: plannedCalls(seats.length, distinctModels, true),
  };
}

export function snapshotEquals(a: CrossReviewSnapshot | null, b: CrossReviewSnapshot | null): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return a.planned_calls === b.planned_calls
    && a.synthesizer.provider === b.synthesizer.provider
    && a.synthesizer.model === b.synthesizer.model
    && a.seats.length === b.seats.length
    && a.seats.every(({ id, provider, model, effort }, index) => {
      const seat = b.seats[index];
      return id === seat.id && provider === seat.provider && model === seat.model && effort === seat.effort;
    });
}

export type CrossReviewConfirmationState =
  | { status: 'off'; enabled: false; snapshot: null }
  | { status: 'confirming'; enabled: false; snapshot: CrossReviewSnapshot; planChanged: boolean }
  | { status: 'confirmed'; enabled: true; snapshot: CrossReviewSnapshot }
  | { status: 'ineligible'; enabled: false; snapshot: null; reason: CrossReviewIneligibleReason };

export type CrossReviewConfirmationAction =
  | { type: 'open'; snapshot: CrossReviewSnapshot }
  | { type: 'cancel' }
  | { type: 'confirm'; snapshot: CrossReviewSnapshot }
  | { type: 'lineupChanged' }
  | { type: 'modeChanged' }
  | { type: 'serverPlanChanged'; snapshot: CrossReviewSnapshot }
  | { type: 'ineligible'; reason: CrossReviewIneligibleReason };

export const initialCrossReviewConfirmation: CrossReviewConfirmationState = {
  status: 'off', enabled: false, snapshot: null,
};

export function crossReviewConfirmationReducer(
  state: CrossReviewConfirmationState, action: CrossReviewConfirmationAction,
): CrossReviewConfirmationState {
  switch (action.type) {
    case 'open':
    case 'serverPlanChanged':
      return { status: 'confirming', enabled: false, snapshot: action.snapshot, planChanged: action.type === 'serverPlanChanged' };
    case 'confirm':
      return state.status === 'confirming' && snapshotEquals(state.snapshot, action.snapshot)
        ? { status: 'confirmed', enabled: true, snapshot: state.snapshot }
        : state;
    case 'cancel':
    case 'lineupChanged':
    case 'modeChanged':
      return initialCrossReviewConfirmation;
    case 'ineligible':
      return { status: 'ineligible', enabled: false, snapshot: null, reason: action.reason };
  }
}
