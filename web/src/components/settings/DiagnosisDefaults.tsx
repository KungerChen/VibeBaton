import './DiagnosisDefaults.css';
import { useEffect, useEffectEvent, useId, useRef, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import type { DiagnosisModelOption, DiagnosisSettings } from '../../api/diagnosis';
import { useLiveClock } from '../../engine/liveClock';
import { useI18n } from '../../i18n';
import { formatProviderDisplay } from '../../i18n/presets';
import { notifyLandingData } from '../../lib/locationLanding';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
import { Button } from '../ui/button';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { Modal } from '../ui/Modal';
import { SettingsGroup, SettingsLoadState, SettingsRow, SettingsSwitchRow } from './SettingsLayout';
import { readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';

export interface DiagnosisDefaultsProps {
  client: Pick<BatonApiClient, 'getDiagnosisConfig' | 'setDiagnosisConfig'>
    & Partial<Pick<BatonApiClient, 'cachedQuotas'>>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

type SwitchKey = 'auto_on_failure' | 'auto_apply';

function groupModelsByProvider(models: readonly DiagnosisModelOption[]): [string, DiagnosisModelOption[]][] {
  const byProvider = new Map<string, DiagnosisModelOption[]>();
  for (const model of models) {
    const bucket = byProvider.get(model.provider);
    if (bucket) bucket.push(model);
    else byProvider.set(model.provider, [model]);
  }
  const primary: [string, DiagnosisModelOption[]][] = [];
  const dsh: [string, DiagnosisModelOption[]][] = [];
  for (const entry of byProvider.entries()) {
    if (entry[0].startsWith('dsh_')) dsh.push(entry);
    else primary.push(entry);
  }
  return [...primary, ...dsh];
}

/** The project's [diagnosis] switches and model preference. The engine reads them, so they live in baton.toml, not this browser. */
export function DiagnosisDefaults({ client, onToast }: DiagnosisDefaultsProps) {
  const { messages } = useI18n();
  const copy = messages.settings.diagnosis;
  const id = useId();
  const project = readProjectCache(client);
  const [config, setConfig] = useState(() => project.diagnosisConfig);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const inFlight = useRef(false);
  const autoApplySwitch = useRef<HTMLButtonElement>(null);
  const restoreFocus = useEffectEvent(() => {
    autoApplySwitch.current?.focus({ preventScroll: true });
  });

  useEffect(() => {
    let current = true;
    setFailed(false);
    void refreshProjectCache(client, 'diagnosisConfig', () => client.getDiagnosisConfig()).then(
      () => { if (current) setConfig(readProjectCache(client).diagnosisConfig); },
      () => { if (current && !readProjectCache(client).diagnosisConfig) setFailed(true); },
    );
    return () => { current = false; };
  }, [client, attempt]);

  // The group reports loading until the config commits, so a landing retries then.
  useEffect(() => { notifyLandingData(); }, [config]);

  useEffect(() => {
    if (!confirming) return;
    // Let the native dialog finish closing before focusing the switch behind it.
    return () => { queueMicrotask(restoreFocus); };
  }, [confirming]);

  async function save(next: DiagnosisSettings) {
    if (inFlight.current) return;
    inFlight.current = true;
    setSaving(true);
    try {
      const result = await client.setDiagnosisConfig(next, config?.workspace);
      if (writeProjectCache(client, project, 'diagnosisConfig', result)) setConfig(result);
      onToast(copy.saved, 'ok');
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  }

  function withPreservedModel(base: { auto_on_failure: boolean; auto_apply: boolean }): DiagnosisSettings {
    return config?.model !== undefined ? { ...base, model: config.model } : base;
  }

  function toggle(key: SwitchKey) {
    if (!config) return;
    const next = withPreservedModel({ auto_on_failure: config.auto_on_failure, auto_apply: config.auto_apply, [key]: !config[key] });
    // Turning on the engine's own actions waits for the warning; nothing is written before "Enable anyway".
    if (key === 'auto_apply' && next.auto_apply) {
      setConfirming(true);
      return;
    }
    void save(next);
  }

  function renderSwitchRow(key: SwitchKey, label: string, help: string) {
    if (!config) return null;
    // Applying a suggestion only follows an automatic diagnosis. The switch stays usable (and focusable);
    // the description says it has no effect until automatic diagnosis is on.
    const needsAuto = key === 'auto_apply' && !config.auto_on_failure;
    return <SettingsSwitchRow key={key} label={label} description={needsAuto ? copy.autoApplyNeedsAuto : help}
      ref={key === 'auto_apply' ? autoApplySwitch : undefined}
      checked={config[key]}
      data-diagnosis-setting={key}
      disabled={saving}
      onCheckedChange={() => toggle(key)}
    />;
  }

  const availableModels = config?.available_models ?? [];
  const modelGroups = groupModelsByProvider(availableModels);
  const configuredModel = config?.model ?? null;
  const hasCustomConfigured = configuredModel !== null && !availableModels.some((opt) => opt.spec === configuredModel);
  const cooldowns = client.cachedQuotas?.() ?? [];
  const rawNowSec = Date.now() / 1000;
  const clockSec = useLiveClock(
    activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec: rawNowSec })).length > 0,
  );
  const nowSec = Math.max(clockSec, rawNowSec);
  const sortContext = {
    cooldownProviders: activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec }))
      .map((entry) => entry.provider),
    nowSec,
  };
  const modelOptions: ModelPickerOption[] = modelGroups.flatMap(([provider, options]) =>
    options.map((opt) => ({
      id: opt.spec,
      label: opt.label,
      provider: opt.provider,
      model: opt.model,
      effort: opt.effort || undefined,
      group: formatProviderDisplay(provider),
    })));
  if (configuredModel && hasCustomConfigured) {
    const colon = configuredModel.indexOf(':');
    const provider = colon > 0 ? configuredModel.slice(0, colon) : 'custom';
    modelOptions.push({
      id: configuredModel,
      label: configuredModel,
      provider,
      model: colon > 0 ? configuredModel.slice(colon + 1) : configuredModel,
      group: formatProviderDisplay(provider),
    });
  }

  return (
    <div className="diagnosis-defaults" data-diagnosis-defaults="true">
    <SettingsGroup id="settings-diagnosis" loading={!config} title={copy.title} scope="project">
      {!config && <SettingsLoadState failed={failed} message={copy.loadFailed} onRetry={() => setAttempt((count) => count + 1)} />}
      {config && (
        <>
          {renderSwitchRow('auto_on_failure', copy.autoDiagnose, copy.autoDiagnoseHelp)}
          <SettingsRow
            label={copy.model}
            htmlFor={`${id}-model`}
            description={<span id={`${id}-model-help`}>{!config.auto_on_failure ? copy.modelNeedsAuto : copy.modelHelp}</span>}
          >
            <ModelPicker
              id={`${id}-model`}
              value={configuredModel ?? ''}
              options={modelOptions}
              sortContext={sortContext}
              allowAuto
              autoLabel={copy.modelAuto}
              ariaLabel={copy.model}
              disabled={saving}
              onChange={(nextValue) => {
                if (nextValue === (configuredModel ?? '')) return;
                void save({
                  auto_on_failure: config.auto_on_failure,
                  auto_apply: config.auto_apply,
                  model: nextValue || null,
                });
              }}
            />
          </SettingsRow>
          {renderSwitchRow('auto_apply', copy.autoApply, copy.autoApplyHelp)}
        </>
      )}
    </SettingsGroup>
      {confirming && (
        <Modal open nested title={copy.confirm.title} onClose={() => setConfirming(false)}>
          <div className="diagnosis-defaults__confirm" data-diagnosis-auto-apply-confirm="true" data-confirm-open="true">
            <p>{copy.confirm.consequence}</p>
            <ul role="list">
              <li>{copy.confirm.oncePerFailure}</li>
              <li>{copy.confirm.replanNeedsYou}</li>
              <li>{copy.confirm.mergeNeedsYou}</li>
            </ul>
            <div className="diagnosis-defaults__actions">
              <Button variant="ghost" onClick={() => setConfirming(false)}>{copy.confirm.cancel}</Button>
              <Button variant="default" primary onClick={() => {
                setConfirming(false);
                if (config) void save(withPreservedModel({ auto_on_failure: config.auto_on_failure, auto_apply: true }));
              }}>{copy.confirm.enable}</Button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}
