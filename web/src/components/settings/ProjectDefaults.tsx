import { Term } from '../term/Term';
import { useEffect, useEffectEvent, useId, useRef, useState } from 'react';
import type { BatonApiClient, ModelCatalogEntry, ModelUpgrade, RolesConfigResponse, UpgradeSlot } from '../../api/client';
import { useI18n } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import {
  formatDshChannelLabel, formatProviderDisplay, groupProvidersForSelect, isDshProvider, translateRole,
} from '../../i18n/presets';
import type { BudgetProfile, RoleConfig, RunLimitKey, RunLimits } from '../../types/graph';
import { useLiveClock } from '../../engine/liveClock';
import { derivePreset, type ApprovalGate } from '../../policy/approvalPolicy';
import { sameWorkspace } from '../../lib/workspaceEvents';
import { notifyLandingData } from '../../lib/locationLanding';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
import { Button } from '../ui/button';
import { Input, Select } from '../ui/input';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { Segmented } from '../ui/Segmented';
import { Switch } from '../ui/switch';
import { ApprovalPolicyPicker } from './ApprovalPolicyPicker';
import { SettingsGroup, SettingsLoadState, SettingsRow, SettingsSwitchRow, useKeepFocus, useSettledChoice } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';
import { invalidateProjectModelCatalog, invalidateProjectRoles, readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';
import {
  BUILTIN_MODEL_CATALOG, coerceEffort, effortOptionsFor, effortSourceFor, FAST_SPEED, modelsForProvider,
  normalizeRoleEffort, offersFastSpeed, parseRoleSpec, withSpeed,
} from '../guided/GuidedSetupStep';

export interface ProjectDefaultsProps {
  locale?: Locale;
  client: Pick<BatonApiClient, 'getRolesConfig' | 'updateRole' | 'updateRolesConfig' | 'setBudgetProfile' | 'updateRunLimits'>
    & Partial<Pick<BatonApiClient, 'getModelCatalog' | 'syncModelCatalog' | 'queryModelUpgrades' | 'setUnattendedConfig'
      | 'cachedQuotas'>>;
  defaultsVersion?: number;
  onToast(message: string, kind?: 'ok' | 'err'): void;
  onSaved?: () => void;
  /** Settings splits these over two pages; leave it out to show both. */
  part?: 'policy' | 'roles';
}

const profiles: readonly BudgetProfile[] = ['eco', 'balanced', 'max_quality'];
const limitKeys: readonly RunLimitKey[] = [
  'max_invocations',
  'max_model_minutes',
  'max_reported_cost_usd',
];

function limitDraft(limits?: RunLimits): Record<RunLimitKey, string> {
  return {
    max_invocations: limits && limits.max_invocations > 0 ? String(limits.max_invocations) : '',
    max_model_minutes: limits && limits.max_model_minutes > 0 ? String(limits.max_model_minutes) : '',
    max_reported_cost_usd: limits && limits.max_reported_cost_usd > 0 ? String(limits.max_reported_cost_usd) : '',
  };
}

function modelWithEffort(model: string, effort: string, speed = ''): string {
  return model && effort ? model + '@' + withSpeed(effort, speed) : model;
}

type UpgradeLineup = { roles: Record<string, string>; model_overrides: Record<string, string> };

/** The read-only lineup built from saved project role primaries, never from an in-progress edit. */
function upgradeLineup(roles: Record<string, RoleConfig>): UpgradeLineup | null {
  const entries = Object.entries(roles);
  if (!entries.length) return null;
  const lineup: UpgradeLineup = { roles: {}, model_overrides: {} };
  for (const [role, entry] of entries) {
    if (!entry.provider.trim() || !entry.model.trim()) return null;
    lineup.roles[role] = entry.provider;
    lineup.model_overrides[role] = entry.model.startsWith(`${entry.provider}:`)
      ? entry.model
      : `${entry.provider}:${entry.model}`;
  }
  return lineup;
}

function roleUpgrade(
  upgrades: readonly ModelUpgrade[], role: string, provider: string, model: string,
): { upgrade: ModelUpgrade; slot: UpgradeSlot } | null {
  for (const upgrade of upgrades) {
    if (upgrade.provider !== provider) continue;
    const slot = upgrade.slots.find((entry) => entry.kind === 'role' && entry.id === role);
    if (!slot) continue;
    const source = parseRoleSpec(slot.from_spec, provider);
    if (source.provider !== provider) continue;
    if (upgrade.from_model !== model && source.model !== model) continue;
    return { upgrade, slot };
  }
  return null;
}

export function ProjectDefaults({ part, locale: requestedLocale, client, defaultsVersion, onToast, onSaved }: ProjectDefaultsProps) {
  const context = useI18n();
  const locale = requestedLocale ?? context.locale;
  const messages = MESSAGES[locale];
  const copy = messages.projectDefaults;
  const limitsCopy = messages.guided.limits;
  const policyCopy = messages.approvalPolicy;
  const budgetGroupId = useId();
  const project = readProjectCache(client);
  const [config, setConfig] = useState(() => project.rolesConfig);
  const workspace = config?.workspace;
  const [remoteCatalog, setRemoteCatalog] = useState(() => project.modelCatalog);
  const catalog = remoteCatalog
    ? { ...remoteCatalog, efforts: remoteCatalog.efforts ?? BUILTIN_MODEL_CATALOG.efforts }
    : BUILTIN_MODEL_CATALOG;
  const [editedRoles, setEditedRoles] = useState<Record<string, Partial<Pick<RoleConfig, 'provider' | 'model'>>>>({});
  const [openRoles, setOpenRoles] = useState<Record<string, boolean>>({});
  const [upgrades, setUpgrades] = useState<{ key: string; rows: ModelUpgrade[] } | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState<string | null>(null);
  const [editedLimits, setEditedLimits] = useState<Partial<Record<RunLimitKey, string>>>({});
  const limitsDraft = { ...limitDraft(config?.limits), ...editedLimits };
  const layout = messages.settings.layout;
  const hasEditedLimits = Object.keys(editedLimits).length > 0;
  const [limitsError, setLimitsError] = useState<string | null>(null);
  const savedPolicy = config?.policies?.approval_policy;
  // The choice being saved stays on screen until the server answers.
  const [writing, setWriting] = useState<{ budget?: BudgetProfile; policy?: ApprovalGate[] } | null>(null);
  const budgetChoice = useSettledChoice<BudgetProfile>(saveBudget);
  const policyChoice = useSettledChoice<ApprovalGate[]>(saveApprovalPolicy);
  const shownBudget = budgetChoice.pending ?? writing?.budget ?? config?.budget_profile;
  const policyGates = savedPolicy && (policyChoice.pending ?? writing?.policy ?? savedPolicy.gates);
  // Leaving a radio group saves it. Locking the page then would swallow the click that caused the leave.
  const locked = saving !== null && saving !== 'budget' && saving !== 'approval_policy';
  useKeepFocus(locked);
  const unattended = config?.unattended;
  const unattendedCopy = messages.unattended;
  const setUnattended = client.setUnattendedConfig?.bind(client);
  const customized = unattended && (!unattended.confirm_node_budget || unattended.use_recommended_limits
    || (policyGates && derivePreset(policyGates) !== 'smart_guard'));
  const queue = useRef(Promise.resolve());
  const last = useRef<Promise<boolean> | null>(null);
  const seenDefaultsVersion = useRef(defaultsVersion);

  const loadConfig = useEffectEvent((updated: RolesConfigResponse) => {
    if (!sameWorkspace(workspace ?? null, updated.workspace ?? null)) {
      budgetChoice.cancel();
      policyChoice.cancel();
      setWriting(null);
      setEditedRoles({});
      setOpenRoles({});
      setEditedLimits({});
      setLimitsError(null);
    }
    setConfig(updated);
    setFailed(false);
  });

  const savedUpgradeLineup = config ? upgradeLineup(config.roles) : null;
  const upgradeKey = config && savedUpgradeLineup
    ? `${workspace?.path ?? ''}|${workspace?.generation ?? ''}|${config.config_path ?? ''}|${JSON.stringify(savedUpgradeLineup)}`
    : '';

  useEffect(() => {
    let current = true;
    const getCatalog = client.getModelCatalog?.bind(client);
    if (getCatalog) {
      if (defaultsVersion !== seenDefaultsVersion.current) {
        seenDefaultsVersion.current = defaultsVersion;
        invalidateProjectModelCatalog(client);
      }
      void refreshProjectCache(client, 'modelCatalog', getCatalog).then(() => {
        if (current) setRemoteCatalog(readProjectCache(client).modelCatalog);
      }).catch(() => {});
    }
    return () => { current = false; };
  }, [client, defaultsVersion]);

  useEffect(() => {
    let current = true;
    setFailed(false);
    void refreshProjectCache(client, 'rolesConfig', () => client.getRolesConfig()).then(
      () => {
        if (!current) return;
        const updated = readProjectCache(client).rolesConfig;
        if (updated) loadConfig(updated);
      },
      () => { if (current && !readProjectCache(client).rolesConfig) setFailed(true); },
    );
    return () => { current = false; };
  }, [client, defaultsVersion, attempt]);

  useEffect(() => {
    const lineup = config ? upgradeLineup(config.roles) : null;
    const queryUpgrades = client.queryModelUpgrades?.bind(client);
    if (!lineup || !queryUpgrades) {
      setUpgrades(null);
      return;
    }
    let current = true;
    setUpgrades(null);
    void queryUpgrades({ lineup }).then(
      (reply) => {
        if (current) setUpgrades({ key: upgradeKey, rows: reply.upgrades ?? [] });
      },
      () => { if (current) setUpgrades(null); },
    );
    return () => { current = false; };
  }, [client, defaultsVersion, upgradeKey]);

  // The project groups only exist once the config arrives; retry after that commit.
  useEffect(() => { notifyLandingData(); }, [config, failed]);

  function applyConfig(change: (current: RolesConfigResponse) => RolesConfigResponse) {
    const saved = project.rolesConfig;
    if (!saved) {
      // The in-progress read may predate this save. The next defaults version will fetch again.
      if (readProjectCache(client) === project) invalidateProjectRoles(client);
      return;
    }
    if (!sameWorkspace(saved.workspace ?? null, workspace ?? null)) return;
    const next = change(saved);
    if (writeProjectCache(client, project, 'rolesConfig', next)) setConfig(next);
  }

  /** Runs one save after another, in the order they were made. */
  function save(key: string, write: () => Promise<void>): Promise<boolean> {
    setSaving(key);
    const turn = queue.current.then(async () => {
      setSaving(key);
      try {
        await write();
        onSaved?.();
        return true;
      } catch (error) {
        onToast(error instanceof Error ? error.message : String(error), 'err');
        return false;
      } finally {
        if (last.current === turn) setSaving(null);
      }
    });
    queue.current = turn.then(() => {});
    last.current = turn;
    return turn;
  }

  async function saveChoice(choice: { budget?: BudgetProfile; policy?: ApprovalGate[] }, key: string, write: () => Promise<void>) {
    // The budget and the approval policy can both be on their way; each keeps its own latest choice.
    setWriting((current) => ({ ...current, ...choice }));
    await save(key, write);
    setWriting((current) => current && {
      budget: current.budget === choice.budget ? undefined : current.budget,
      policy: current.policy === choice.policy ? undefined : current.policy,
    });
  }

  function saveBudget(profile: BudgetProfile) {
    if (profile === (writing?.budget ?? config?.budget_profile)) return;
    void saveChoice({ budget: profile }, 'budget', async () => {
      const result = await client.setBudgetProfile(profile, workspace);
      applyConfig((current) => ({ ...current, budget_profile: result.budget_profile, model_catalog: result.model_catalog }));
      onToast(layout.saved, 'ok');
    });
  }

  function saveApprovalPolicy(gates: ApprovalGate[]) {
    if (gates.join() === (writing?.policy ?? savedPolicy?.gates)?.join()) return;
    void saveChoice({ policy: gates }, 'approval_policy', async () => {
      const result = await client.updateRolesConfig({ policies: { approval_policy: gates } }, workspace);
      applyConfig((current) => ({
        ...current,
        policies: { ...(current.policies ?? {}), approval_policy: result.policies.approval_policy },
      }));
      onToast(policyCopy.saved, 'ok');
    });
  }

  function editRole(role: string, patch: { provider?: string; model?: string }) {
    setEditedRoles((current) => ({
      ...current, [role]: { ...current[role], ...patch },
    }));
  }

  /** Saves the limits that were edited; false when one of them is not a number. */
  async function saveLimits(): Promise<boolean> {
    if (!hasEditedLimits) return true;
    const parsed: Partial<RunLimits> = {};
    for (const key of limitKeys) {
      const edit = editedLimits[key];
      if (edit === undefined) continue;
      const value = edit.trim();
      if (!value) {
        parsed[key] = 0;
        continue;
      }
      if (key === 'max_invocations') {
        const numeric = Number(value);
        if (!/^\d+$/.test(value) || !Number.isSafeInteger(numeric)) {
          setLimitsError(limitsCopy.invalidWhole(limitsCopy.fields[key]));
          return false;
        }
        parsed[key] = numeric;
        continue;
      }
      const numeric = Number(value);
      if (!/^\d+(\.\d+)?$/.test(value) || !Number.isFinite(numeric)) {
        setLimitsError(limitsCopy.invalidNumber(limitsCopy.fields[key]));
        return false;
      }
      parsed[key] = numeric;
    }
    setLimitsError(null);
    return save('limits', async () => {
      // Bind the save to the project the form was read from (absent on older servers).
      const result = workspace
        ? await client.updateRunLimits(parsed, workspace)
        : await client.updateRunLimits(parsed);
      applyConfig((current) => ({ ...current, limits: result.limits }));
      setEditedLimits({});
      onToast(limitsCopy.saved, 'ok');
    });
  }

  async function saveRole(role: string): Promise<boolean> {
    const saved = config?.roles[role];
    const edits = editedRoles[role];
    if (!saved || !edits) return true;
    const draft = { ...saved, ...edits };
    const parsed = parseRoleSpec(draft.model, draft.provider);
    if (!parsed.model.trim()) return false;
    const effort = normalizeRoleEffort(draft.provider, parsed.model, parsed.effort, catalog.models);
    const model = modelWithEffort(parsed.model, effort, parsed.speed);
    return save(role, async () => {
      const result = await client.updateRole(
        role, { ...(edits.provider && { provider: edits.provider }), model }, workspace,
      );
      applyConfig((current) => ({ ...current, roles: { ...current.roles, [role]: result } }));
      setEditedRoles((current) => {
        const next = { ...current };
        delete next[role];
        return next;
      });
      onToast(messages.toasts.savedRole(role, result.model), 'ok');
    });
  }

  const changedRoles = Object.entries(editedRoles).filter(([role, edits]) => {
    const saved = config?.roles[role];
    return saved && ((edits.provider ?? saved.provider) !== saved.provider || (edits.model ?? saved.model) !== saved.model);
  });
  const sharedSave = useSettingsForm({
    dirty: hasEditedLimits || changedRoles.length > 0,
    blocked: changedRoles.some(([, { model }]) => model !== undefined && !parseRoleSpec(model, '').model.trim()),
    save: async () => {
      let ok = await saveLimits();
      for (const [role] of changedRoles) ok = await saveRole(role) && ok;
      return ok;
    },
    discard: () => { setEditedLimits({}); setLimitsError(null); setEditedRoles({}); },
  });

  function catalogSpec(entry: ModelCatalogEntry, provider: string, effort: string, speed = ''): string {
    const options = effortOptionsFor(entry, provider, catalog.efforts);
    const fallback = entry.provider_defaults?.[provider] || entry.default_effort;
    return modelWithEffort(entry.id, coerceEffort(effort, options, fallback), offersFastSpeed(entry, provider) ? speed : '');
  }

  const limitsSummary = config?.limits && limitKeys.some((key) => (config.limits?.[key] ?? 0) > 0)
    ? limitKeys.filter((key) => (config.limits?.[key] ?? 0) > 0)
      .map((key) => `${limitsCopy.fields[key]} ${config.limits?.[key]}`).join(' · ')
    : layout.limitsSummaryNone;
  const cooldowns = client.cachedQuotas?.() ?? [];
  const rawNowSec = Date.now() / 1000;
  const clockSec = useLiveClock(
    activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec: rawNowSec })).length > 0,
  );
  const nowSec = Math.max(clockSec, rawNowSec);
  const sortContext = {
    cooldownProviders: activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec }))
      .map((entry) => entry.provider),
    subscriptionOnly: config?.policies?.subscription_only,
    nowSec,
  };

  return (
    <>
      {!config && (
        <SettingsGroup id={part === 'roles' ? 'settings-roles' : 'settings-run-policy'} loading={!failed}
          title={part === 'roles' ? layout.rolesAndModels : layout.runPolicy} scope="project">
          <SettingsLoadState failed={failed} message={copy.loadFailed} onRetry={() => setAttempt((count) => count + 1)} />
        </SettingsGroup>
      )}
      {config && (
        <fieldset className="settings-fieldset" disabled={locked}>
          <legend className="sr-only">{copy.title}</legend>
          {part !== 'roles' && <SettingsGroup id="settings-run-policy" title={layout.runPolicy} scope="project">
            <SettingsRow label={<Term id="budget-profile">{copy.budget}</Term>} description={layout.budgetHelp}>
              <span {...budgetChoice.groupProps}>
              <Segmented
                aria-label={copy.budget}
                value={shownBudget ?? config.budget_profile}
                options={profiles.map((profile) => ({
                  value: profile,
                  label: (
                    <span title={messages.budgetProfile.options[profile].tooltip}>
                      <span className="sr-only">{copy.scope}: </span>
                      {messages.budgetProfile.options[profile].label}
                    </span>
                  ),
                }))}
                onChange={budgetChoice.choose}
              />
              </span>
            </SettingsRow>
            {unattended && workspace && setUnattended && (
              <div role="group" aria-label={unattendedCopy.title} className="border-t border-border">
                {([
                  ['enabled', unattendedCopy.title],
                  ['confirm_node_budget', unattendedCopy.confirmNodeBudget],
                  ['use_recommended_limits', unattendedCopy.useRecommended],
                ] as const).map(([key, label]) => (
                  <SettingsSwitchRow key={key} data-unattended-setting={key}
                    label={<>{label} {key === 'enabled' && customized && (
                      <span role="status" className="approval-policy-picker__badge">{policyCopy.presets.custom}</span>
                    )}</>}
                    description={key === 'enabled' ? unattendedCopy.description : !unattended.enabled && unattendedCopy.needsUnattended}
                    checked={unattended[key]}
                    disabled={locked || (key !== 'enabled' && !unattended.enabled)}
                    onCheckedChange={(checked) => void save('unattended', async () => {
                      const updated = await setUnattended({ ...unattended, [key]: checked }, workspace);
                      applyConfig((current) => ({ ...current, unattended: updated }));
                      onToast(layout.saved, 'ok');
                    })}
                  />
                ))}
              </div>
            )}
            <div className="settings-item" data-stacked>
            <fieldset className="grid min-w-0 gap-3" data-approval-policy {...policyChoice.groupProps}>
              {/* The picker's own legend carries the title. */}
              <legend className={policyGates ? 'sr-only' : 'settings-item__label'}>{policyCopy.projectTitle}</legend>
              {policyGates ? (
                <ApprovalPolicyPicker gates={policyGates} scope="project" description={copy.policyHelp}
                  disabled={locked} onChange={policyChoice.choose} />
              ) : <p>{policyCopy.unavailable}</p>}
            </fieldset>
            </div>
            {config.limits ? (
              <details className="settings-item settings-details" open={hasEditedLimits || limitsError !== null || undefined}>
              <summary>
                <span className="settings-item__text">
                  <span className="settings-item__label">{limitsCopy.title}</span>
                  <span className="settings-item__description">{limitsCopy.description}</span>
                </span>
                <span className="settings-details__value">{limitsSummary}</span>
              </summary>
              <form data-run-limits className="grid min-w-0 gap-3 pt-3" onSubmit={(event) => {
                event.preventDefault();
                void saveLimits();
              }}>
                <div className="grid min-w-0 gap-3 sm:grid-cols-3">
                {limitKeys.map((key) => (
                  <label key={key} className="grid gap-1 text-xs">
                    {limitsCopy.fields[key]}<span className="sr-only"> ({copy.scope})</span>
                    <Input
                      type="text"
                      inputMode={key === 'max_invocations' ? 'numeric' : 'decimal'}
                      name={key}
                      data-limit-field={key}
                      placeholder={limitsCopy.none}
                      value={limitsDraft[key]}
                      onChange={(event) => {
                        const value = event.currentTarget.value;
                        setLimitsError(null);
                        setEditedLimits((current) => ({ ...current, [key]: value }));
                      }}
                    />
                  </label>
                ))}
                </div>
                <p className="settings-item__description">{limitsCopy.costHint}</p>
                {limitsError ? <p role="alert">{limitsError}</p> : null}
                {!sharedSave && (hasEditedLimits || saving === 'limits') && (
                  <Button type="submit" variant="outline" size="sm" disabled={!hasEditedLimits}>
                    {saving === 'limits' ? copy.saving : limitsCopy.save}
                  </Button>
                )}
              </form>
              </details>
            ) : null}
          </SettingsGroup>}
          {part !== 'policy' && <SettingsGroup id="settings-roles" title={<Term id="role">{layout.rolesAndModels}</Term>} scope="project" note={copy.rolesNote}>
            {typeof client.syncModelCatalog === 'function' ? (
              <SettingsRow label={layout.modelList} description={layout.modelListHelp}>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={locked}
                  onClick={() => {
                    const syncCatalog = client.syncModelCatalog;
                    if (!syncCatalog) return;
                    void save('syncModels', async () => {
                      const res = await syncCatalog.call(client, true);
                      invalidateProjectModelCatalog(client);
                      if (res.catalog) {
                        await refreshProjectCache(client, 'modelCatalog', async () => res.catalog);
                        setRemoteCatalog(res.catalog);
                      } else if (client.getModelCatalog) {
                        await refreshProjectCache(client, 'modelCatalog', () => client.getModelCatalog!());
                        setRemoteCatalog(readProjectCache(client).modelCatalog);
                      }
                      if (res.ok) onSaved?.();
                      onToast(
                        res.ok
                          ? messages.guided.setup.modelsSyncedDone(res.added_count)
                          : messages.guided.setup.modelsSyncFailed,
                        res.ok ? 'ok' : 'err',
                      );
                    });
                  }}
                >
                  {saving === 'syncModels' ? messages.guided.setup.syncingModels : messages.guided.setup.syncModels}
                </Button>
              </SettingsRow>
            ) : null}
            {Object.entries(config.roles).map(([role, saved]) => {
              const edits = editedRoles[role];
              const draft = { ...saved, ...edits };
              const parsed = parseRoleSpec(draft.model, draft.provider);
              const providers = [...new Set([...Object.keys(config.providers), draft.provider].filter(Boolean))];
              const groupedProviders = groupProvidersForSelect(providers);
              const showDshChannel = isDshProvider(draft.provider) && groupedProviders.dshChannels.length > 0;
              const providerModels = modelsForProvider(catalog.models, draft.provider);
              const selectedModel = providerModels.find((model) => model.id === parsed.model);
              const efforts = effortOptionsFor(selectedModel, draft.provider, catalog.efforts);
              const modelOptions: ModelPickerOption[] = providerModels.map((entry) => ({
                id: entry.id,
                label: entry.label,
                provider: draft.provider,
                model: entry.id,
                effort: entry.id === parsed.model && parsed.effort ? parsed.effort : undefined,
                speed: entry.id === parsed.model && parsed.speed === FAST_SPEED ? FAST_SPEED : undefined,
                contextWindow: entry.provider_context_windows?.[draft.provider] ?? entry.context_window,
              }));
              if (parsed.model && !selectedModel) {
                modelOptions.push({
                  id: parsed.model,
                  label: `${parsed.model} (${copy.customModelTag})`,
                  provider: draft.provider,
                  model: parsed.model,
                  effort: parsed.effort || undefined,
                  speed: parsed.speed === FAST_SPEED ? FAST_SPEED : undefined,
                });
              }
              const roleLabel = translateRole(role, locale);
              // Collapsed to one summary line until the user opens it; fields can only be edited while open,
              // and the save button sits in the header, so folding never hides unsaved work.
              const expanded = openRoles[role] === true;
              // The summary mirrors the fields: no effort when the model has none, fast only where the switch shows.
              const effortUnsupported = Boolean(selectedModel) && !efforts.length;
              const effortName = effortUnsupported ? '' : parsed.effort
                ? messages.settings.effortNames[parsed.effort as keyof typeof messages.settings.effortNames] ?? parsed.effort
                : copy.effortDefault;
              const fastShown = !effortUnsupported && offersFastSpeed(selectedModel, draft.provider) && Boolean(parsed.effort)
                && parsed.speed === FAST_SPEED;
              const summary = [formatProviderDisplay(draft.provider), selectedModel?.label ?? parsed.model, effortName,
                fastShown ? messages.guided.setup.speedFast : ''].filter(Boolean).join(' · ');
              const fieldsId = `${budgetGroupId}-${role}-fields`;
              return (
                <form key={role} className="settings-item settings-role"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void saveRole(role);
                  }}>
                  <div className="flex min-h-8 items-center justify-between gap-2">
                    <button type="button" className="settings-role__toggle" aria-expanded={expanded} aria-controls={fieldsId}
                      onClick={() => setOpenRoles((current) => ({ ...current, [role]: !expanded }))}>
                      <span className="text-sm font-medium text-text-strong">{roleLabel}</span>
                      <span className="settings-role__summary" data-role-summary={role}>{summary}</span>
                    </button>
                    {!sharedSave && (edits || saving === role) && (
                      <Button type="submit" variant="outline" size="sm" disabled={!edits || !parsed.model.trim()}>
                        {saving === role ? copy.saving : copy.save}
                      </Button>
                    )}
                  </div>
                  {(() => {
                    const savedSpec = parseRoleSpec(saved.model, saved.provider);
                    if (draft.provider !== saved.provider || draft.model !== saved.model) return null;
                    const activeUpgrades = upgrades && upgrades.key === upgradeKey ? upgrades.rows : [];
                    const found = roleUpgrade(activeUpgrades, role, savedSpec.provider, savedSpec.model);
                    if (!found) return null;
                    const label = found.upgrade.to_label || found.upgrade.to_model;
                    const target = parseRoleSpec(found.slot.to_spec, savedSpec.provider);
                    if (!target.model) return null;
                    return (
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        className="justify-self-start"
                        data-role-upgrade={role}
                        onClick={() => {
                          const currentDraft = { ...saved, ...editedRoles[role] };
                          if (currentDraft.provider !== saved.provider || currentDraft.model !== saved.model) return;
                          editRole(role, {
                            ...(target.provider !== currentDraft.provider && { provider: target.provider }),
                            model: modelWithEffort(target.model, target.effort, target.speed),
                          });
                        }}
                      >
                        {`${messages.guided.m3.lineup.firstUse.newModel}${locale === 'zh' ? '：' : ': '}${label}`}
                      </Button>
                    );
                  })()}
                  <div id={fieldsId} className="grid min-w-0 gap-2" hidden={!expanded}>
                  {/* One row of equal-height fields; anything optional goes on its own full-width line below. */}
                  <div className={`grid min-w-0 items-end gap-3 ${
                    showDshChannel
                      ? 'sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1.25fr)_minmax(0,1fr)]'
                      : 'sm:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)_minmax(0,1fr)]'
                  }`}>
                    <label className="grid min-w-0 gap-1 text-xs">{copy.provider}<span className="sr-only"> ({copy.scope})</span>
                      <Select name="provider" value={groupedProviders.selectedToolValue(draft.provider)} onChange={(event) => {
                        const provider = groupedProviders.resolveToolSelection(event.currentTarget.value, draft.provider);
                        const models = modelsForProvider(catalog.models, provider);
                        const target = models.find((model) => model.id === parsed.model) ?? models[0];
                        editRole(role, { provider, model: target ? catalogSpec(target, provider, parsed.effort, parsed.speed) : '' });
                      }}>
                        {!draft.provider && <option value="">-</option>}
                        {groupedProviders.toolOptions.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
                      </Select>
                    </label>
                    {showDshChannel && (
                      <label className="grid min-w-0 gap-1 text-xs">{copy.channel}<span className="sr-only"> ({copy.scope})</span>
                        <Select name="channel" value={draft.provider} onChange={(event) => {
                          const provider = event.currentTarget.value;
                          const models = modelsForProvider(catalog.models, provider);
                          const target = models.find((model) => model.id === parsed.model) ?? models[0];
                          editRole(role, { provider, model: target ? catalogSpec(target, provider, parsed.effort, parsed.speed) : '' });
                        }}>
                          {groupedProviders.dshChannels.map((channel) => (
                            <option key={channel} value={channel}>{formatDshChannelLabel(channel, locale)}</option>
                          ))}
                        </Select>
                      </label>
                    )}
                    <div className="grid min-w-0 gap-1 text-xs">
                      <label htmlFor={`${budgetGroupId}-${role}-model`}>{copy.model}<span className="sr-only"> ({copy.scope})</span></label>
                      <ModelPicker
                        id={`${budgetGroupId}-${role}-model`}
                        className="w-full"
                        ariaLabel={`${copy.model} (${copy.scope})`}
                        value={parsed.model}
                        options={modelOptions}
                        sortContext={sortContext}
                        allowCustom
                        disabled={locked}
                        onChange={(value) => {
                          if (!value || value === parsed.model) return;
                          const entry = providerModels.find((model) => model.id === value);
                          if (!entry) {
                            editRole(role, { model: value });
                            return;
                          }
                          editRole(role, { model: catalogSpec(entry, draft.provider, parsed.effort, parsed.speed) });
                        }}
                      />
                    </div>
                    {selectedModel && !efforts.length ? (
                      <p className="self-center text-xs text-muted-foreground">{messages.guided.setup.effortUnsupported}</p>
                    ) : (
                      <div className="grid min-w-0 gap-1 text-xs">
                        <label htmlFor={`${budgetGroupId}-${role}-effort`}>{copy.effort}<span className="sr-only"> ({copy.scope})</span></label>
                        <div className="flex min-w-0 items-center gap-2">
                          <Select id={`${budgetGroupId}-${role}-effort`} name="effort" className="min-w-0 flex-1" value={parsed.effort}
                            disabled={!parsed.model} onChange={(event) => {
                              const effort = event.currentTarget.value;
                              editRole(role, { model: selectedModel
                                ? catalogSpec(selectedModel, draft.provider, effort, parsed.speed)
                                : modelWithEffort(parsed.model, effort, parsed.speed) });
                            }}>
                            {(!selectedModel || !parsed.effort) && <option value="">{copy.effortDefault}</option>}
                            {efforts.map(({ id, label }) => <option key={id} value={id}>
                              {messages.settings.effortNames[id as keyof typeof messages.settings.effortNames] ?? label}
                            </option>)}
                            {parsed.effort && !efforts.some(({ id }) => id === parsed.effort)
                              && <option value={parsed.effort}>{parsed.effort}</option>}
                          </Select>
                          {offersFastSpeed(selectedModel, draft.provider) && parsed.effort && (
                            <label className="flex shrink-0 items-center gap-1.5 whitespace-nowrap" title={messages.guided.setup.speedFastHint}>
                              <Switch checked={parsed.speed === FAST_SPEED} aria-label={messages.guided.setup.speedFast}
                                onCheckedChange={(on) => editRole(role, {
                                  model: modelWithEffort(parsed.model, parsed.effort, on ? FAST_SPEED : ''),
                                })} />
                              <span>{messages.guided.setup.speedFast}</span>
                            </label>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                  {effortSourceFor(selectedModel, draft.provider) === 'default' && (
                    <p className="text-xs text-muted-foreground">{messages.guided.setup.effortUnverified}</p>
                  )}
                  </div>
                </form>
              );
            })}
          </SettingsGroup>}
        </fieldset>
      )}
    </>
  );
}
