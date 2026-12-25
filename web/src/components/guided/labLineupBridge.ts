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
  // Only what the handoff names is replaced. A partial one keeps the user's other choices as they are.
  const roles = { ...baseline.roles };
  const model_overrides = { ...baseline.model_overrides };
  for (const role of Object.keys(roles)) {
    const provider = handoff.roles[role];
    if (!provider) continue;
    const entries = modelsForProvider(catalog.models, provider);
    const spec = handoff.model_overrides[role];
    const parsed = spec ? parseRoleSpec(spec, provider) : null;
    const available = !parsed || (parsed.provider === provider && (!entries.length || entries.some((m) => m.id === parsed.model)));
    if (!selectableProviders.includes(provider) || !available) {
      kept.push(role);
      continue;
    }
    roles[role] = provider;
    delete model_overrides[role];
    const chosen = base.model_overrides?.[role];
    if (!chosen) continue;
    const { model, effort, speed } = parseRoleSpec(chosen, provider);
    const entry = entries.find((m) => m.id === model);
    const requested = effort || entry?.default_effort || '';
    const normalized = normalizeRoleEffort(provider, model, requested, catalog.models);
    // The offline catalog's tier recommendations declare provider-specific defaults beyond its generic effort list.
    const tier = catalog.role_tiers[role];
    const recommended = catalog === BUILTIN_MODEL_CATALOG && !entry?.provider_efforts?.[provider]
      && catalog.tier_recommendations[tier]?.some(
        (choice) => choice.model === model && choice.providers.includes(provider) && choice.effort === requested,
      );
    model_overrides[role] = formatRoleSpec(provider, model, recommended ? requested : normalized, speed);
  }
  return { lineup: { ...baseline, roles, model_overrides, remembered: false }, kept };
}
