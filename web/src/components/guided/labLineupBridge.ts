import type { ModelCatalogResponse, RecommendedLineup } from '../../api/client';
import type { LabLineupHandoff } from '../lab/labLineup';
import { BUILTIN_MODEL_CATALOG, applySavedLineup, formatRoleSpec, modelsForProvider, normalizeRoleEffort, parseRoleSpec } from './GuidedSetupStep';

export function applyLabLineup(
  baseline: RecommendedLineup,
  handoff: LabLineupHandoff,
  selectableProviders: readonly string[],
  catalog: Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers'>,
) {
  const kept: string[] = [];
  const base = applySavedLineup(baseline, handoff, selectableProviders, catalog);
  for (const [role, defaultProvider] of Object.entries(baseline.roles)) {
    const provider = handoff.roles[role];
    if (provider) {
      const entries = modelsForProvider(catalog.models, provider);
      const spec = handoff.model_overrides[role];
      const parsed = spec ? parseRoleSpec(spec, provider) : null;
      const available = !parsed || (parsed.provider === provider && (!entries.length || entries.some((m) => m.id === parsed.model)));
      if (selectableProviders.includes(provider) && available) continue;
      kept.push(role);
    }
    // Saved profiles fill gaps from catalog recommendations. A partial Lab handoff keeps the user's choices.
    base.roles[role] = defaultProvider;
    if (base.model_overrides) {
      const original = baseline.model_overrides?.[role];
      if (original) base.model_overrides[role] = original;
      else delete base.model_overrides[role];
    }
  }
  const model_overrides: Record<string, string> = {};
  for (const [role, spec] of Object.entries(base.model_overrides ?? {})) {
    const { provider, model, effort } = parseRoleSpec(spec, base.roles[role]);
    const entry = modelsForProvider(catalog.models, provider).find((m) => m.id === model);
    const requested = effort || entry?.default_effort || '';
    const normalized = normalizeRoleEffort(provider, model, requested, catalog.models);
    // The offline catalog's tier recommendations declare provider-specific defaults beyond its generic effort list.
    const tier = catalog.role_tiers[role];
    const recommended = catalog === BUILTIN_MODEL_CATALOG && !entry?.provider_efforts?.[provider]
      && catalog.tier_recommendations[tier]?.some(
        (choice) => choice.model === model && choice.providers.includes(provider) && choice.effort === requested,
      );
    model_overrides[role] = formatRoleSpec(provider, model, recommended ? requested : normalized);
  }
  return { lineup: { ...base, model_overrides, ready: baseline.ready, remembered: false }, kept };
}
