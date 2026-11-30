import { Term } from '../term/Term';
import { useEffect, useId, useRef, useState } from 'react';
import type { BatonApiClient, ModelCatalogEntry } from '../../api/client';
import { useI18n } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import type { BudgetProfile, RolesConfigResponse, RunLimitKey, RunLimits } from '../../types/graph';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { ScopeBadge } from './ScopeBadge';
import { coerceEffort, normalizeRoleEffort, parseRoleSpec, modelsForProvider } from '../guided/GuidedSetupStep';

export interface ProjectDefaultsProps {
  locale?: Locale;
  client: Pick<BatonApiClient, 'getRolesConfig' | 'updateRole' | 'setBudgetProfile' | 'setRunLimits'> & Partial<Pick<BatonApiClient, 'getModelCatalog'>>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
  onSaved?: () => void;
}

const profiles: readonly BudgetProfile[] = ['eco', 'balanced', 'max_quality'];
const limitKeys: readonly RunLimitKey[] = [
  'max_invocations',
  'max_model_minutes',
  'max_reported_cost_usd',
];

function limitDraft(limits: RunLimits): Record<RunLimitKey, string> {
  return {
    max_invocations: limits.max_invocations > 0 ? String(limits.max_invocations) : '',
    max_model_minutes: limits.max_model_minutes > 0 ? String(limits.max_model_minutes) : '',
    max_reported_cost_usd: limits.max_reported_cost_usd > 0 ? String(limits.max_reported_cost_usd) : '',
  };
}

export function ProjectDefaults({ locale: requestedLocale, client, onToast, onSaved }: ProjectDefaultsProps) {
  const context = useI18n();
  const locale = requestedLocale ?? context.locale;
  const messages = MESSAGES[locale];
  const copy = messages.projectDefaults;
  const limitsCopy = messages.guided.limits;
  const providerListId = useId();
  const [config, setConfig] = useState<RolesConfigResponse | null>(null);
  const [models, setModels] = useState<ModelCatalogEntry[]>([]);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState<string | null>(null);
  const [limitsDraft, setLimitsDraft] = useState<Record<RunLimitKey, string>>({
    max_invocations: '',
    max_model_minutes: '',
    max_reported_cost_usd: '',
  });
  const [limitsError, setLimitsError] = useState<string | null>(null);
  const inFlight = useRef(false);

  useEffect(() => {
    let current = true;
    setFailed(false);
    setConfig(null);
    void client.getModelCatalog?.().then((catalog) => { if (current) setModels(catalog.models); }).catch(() => {});
    void client.getRolesConfig().then(
      (result) => {
        if (!current) return;
        setConfig(result);
        if (result.limits) setLimitsDraft(limitDraft(result.limits));
      },
      () => { if (current) setFailed(true); },
    );
    return () => { current = false; };
  }, [client]);

  async function save(key: string, write: () => Promise<void>) {
    if (inFlight.current) return;
    inFlight.current = true;
    setSaving(key);
    try {
      await write();
      onSaved?.();
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      inFlight.current = false;
      setSaving(null);
    }
  }

  function editRole(role: string, patch: { provider?: string; model?: string }) {
    setConfig((current) => current && ({
      ...current, roles: { ...current.roles, [role]: { ...current.roles[role], ...patch } },
    }));
  }

  return (
    <section>
      <div className="grid min-w-0 gap-4">
        <h3>{copy.title} <ScopeBadge scope="project" /></h3>
        <p>{copy.description}</p>
        {failed && <p role="alert">{copy.loadFailed}</p>}
        {config && (
          <fieldset className="grid min-w-0 gap-4" disabled={saving !== null}>
            <fieldset className="flex min-w-0 flex-wrap gap-3">
              <legend className="mb-2 text-lg font-semibold text-text-strong"><Term id="budget-profile">{copy.budget}</Term></legend>
              {profiles.map((profile) => (
                <label key={profile} className="flex items-center gap-1.5">
                  <input type="radio" data-budget-option={profile === 'max_quality' ? 'performance' : profile} name={providerListId + '-budget'} value={profile}
                    checked={config.budget_profile === profile}
                    onChange={() => void save('budget', async () => {
                      const result = await client.setBudgetProfile(profile);
                      setConfig((current) => current && { ...current, budget_profile: result.budget_profile });
                    })} />
                  {copy.scope}: {messages.budgetProfile.options[profile].label}
                </label>
              ))}
            </fieldset>
            {config.limits ? (
              <form data-run-limits className="grid min-w-0 gap-3" onSubmit={(event) => {
                event.preventDefault();
                const parsed = {} as RunLimits;
                for (const key of limitKeys) {
                  const value = limitsDraft[key].trim();
                  if (!value) {
                    parsed[key] = 0;
                    continue;
                  }
                  if (key === 'max_invocations') {
                    const numeric = Number(value);
                    if (!/^\d+$/.test(value) || !Number.isSafeInteger(numeric)) {
                      setLimitsError(limitsCopy.invalidWhole(limitsCopy.fields[key]));
                      return;
                    }
                    parsed[key] = numeric;
                    continue;
                  }
                  const numeric = Number(value);
                  if (!/^\d+(\.\d+)?$/.test(value) || !Number.isFinite(numeric)) {
                    setLimitsError(limitsCopy.invalidNumber(limitsCopy.fields[key]));
                    return;
                  }
                  parsed[key] = numeric;
                }
                setLimitsError(null);
                void save('limits', async () => {
                  const result = await client.setRunLimits(parsed);
                  setConfig((current) => current && { ...current, limits: result.limits });
                  setLimitsDraft(limitDraft(result.limits));
                  onToast(limitsCopy.saved, 'ok');
                });
              }}>
                <h3 className="text-lg font-semibold text-text-strong">
                  {limitsCopy.title} <ScopeBadge scope="project" />
                </h3>
                <p>{limitsCopy.description}</p>
                {limitKeys.map((key) => (
                  <label key={key} className="grid gap-1 text-xs">
                    {limitsCopy.fields[key]} ({copy.scope})
                    <Input
                      type="text"
                      inputMode={key === 'max_invocations' ? 'numeric' : 'decimal'}
                      name={key}
                      data-limit-field={key}
                      placeholder={limitsCopy.none}
                      value={limitsDraft[key]}
                      onChange={(event) => {
                        setLimitsError(null);
                        setLimitsDraft((current) => ({ ...current, [key]: event.currentTarget.value }));
                      }}
                    />
                  </label>
                ))}
                <p>{limitsCopy.costHint}</p>
                {limitsError ? <p role="alert">{limitsError}</p> : null}
                <Button type="submit" variant="outline" size="sm">
                  {saving === 'limits' ? copy.saving : limitsCopy.save}
                </Button>
              </form>
            ) : null}
            <h3 className="text-lg font-semibold text-text-strong"><Term id="role">{copy.rolesTitle}</Term></h3>
            <datalist id={providerListId}>
              {Object.keys(config.providers).map((provider) => <option key={provider} value={provider} />)}
            </datalist>
            {Object.entries(config.roles).map(([role, draft]) => (
              <form key={role} className="grid items-end gap-2 rounded-lg border border-border p-3 sm:grid-cols-[1fr_1fr_auto]"
                onSubmit={(event) => {
                  event.preventDefault();
                  const provider = draft.provider.trim();
                  const parsed = parseRoleSpec(draft.model, provider);
                  const capability = config.model_catalog.find((entry) =>
                    entry.provider === provider && parseRoleSpec(entry.model, provider).model === parsed.model);
                  const effort = !models.length && capability
                    ? coerceEffort(parsed.effort, capability.efforts.map((id) => ({ id })), capability.efforts[0] ?? '')
                    : normalizeRoleEffort(provider, parsed.model, parsed.effort, models);
                  const model = parsed.model + (effort ? '@' + effort : '');
                  void save(role, async () => {
                    const result = await client.updateRole(role, { provider: provider || undefined, model });
                    editRole(role, { provider: result.provider, model: result.model });
                    onToast(messages.toasts.savedRole(role, result.model), 'ok');
                  });
                }}>
                <label className="grid gap-1 text-xs">{translateRole(role, locale)} · {copy.provider} ({copy.scope})
                  <Input list={providerListId} name="provider" value={draft.provider}
                    onChange={(event) => editRole(role, { provider: event.currentTarget.value })} />
                </label>
                <label className="grid gap-1 text-xs">{translateRole(role, locale)} · {copy.model} ({copy.scope})
                  <datalist id={providerListId + role}>{modelsForProvider(models, draft.provider).map((entry) => <option key={entry.id} value={entry.id} />)}</datalist>
                  <Input list={providerListId + role} name="model" value={draft.model}
                    onChange={(event) => editRole(role, { model: event.currentTarget.value })} />
                </label>
                <Button type="submit" variant="outline" size="sm">{saving === role ? copy.saving : copy.save}</Button>
              </form>
            ))}
          </fieldset>
        )}
      </div>
    </section>
  );
}
