import { useEffect, useRef, useState } from 'react';
import {
  SCENE_IDS,
  type BatonApiClient,
  type SceneId,
  type SceneModeResponse,
  type SceneTable,
} from '../../api/client';
import { useLiveClock } from '../../engine/liveClock';
import { useI18n } from '../../i18n';
import { formatProviderDisplay, translateRole } from '../../i18n/presets';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
import { formatRoleSpec, parseRoleSpec } from '../guided/GuidedSetupStep';
import { Button } from '../ui/button';
import { Select } from '../ui/input';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { Switch } from '../ui/switch';
import { SettingsLoadState, SettingsRow, useMounted } from './SettingsLayout';

export interface SceneModeSettingsProps {
  client: Pick<BatonApiClient, 'getSceneMode' | 'updateSceneMode'>
    & Partial<Pick<BatonApiClient, 'cachedQuotas'>>;
  onSaved?: () => void;
  onToast?: (message: string, kind?: 'ok' | 'err') => void;
  describedBy?: string;
}

const SLOTS = ['execute', 'review'] as const;
type SlotName = (typeof SLOTS)[number];

function cloneTableWithCell(base: SceneTable, scene: SceneId, slot: SlotName, specs: string[]): SceneTable {
  return {
    ...base,
    [scene]: {
      review: [...(base[scene]?.review ?? [])],
      execute: [...(base[scene]?.execute ?? [])],
      [slot]: specs,
    },
  };
}

export function SceneModeSettings({ client, onSaved, onToast, describedBy }: SceneModeSettingsProps) {
  const { locale, messages } = useI18n();
  const copy = messages.guided.m3.lineup.sceneMode;
  const [sceneMode, setSceneMode] = useState<SceneModeResponse | null>(null);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const mounted = useMounted();
  const [attempt, setAttempt] = useState(0);
  const seqRef = useRef(0);
  const prevClient = useRef(client);

  useEffect(() => {
    const seq = ++seqRef.current;
    if (prevClient.current !== client) {
      prevClient.current = client;
      setSceneMode(null);
      setSaving(false);
    }
    setFailed(false);
    void client.getSceneMode().then(
      (res) => {
        if (seq === seqRef.current) setSceneMode(res);
      },
      () => {
        if (seq === seqRef.current) setFailed(true);
      },
    );
    return () => {
      seqRef.current += 1;
    };
  }, [client, attempt]);

  async function saveUpdate(body: { state: 'on' | 'off'; table?: SceneTable | null }) {
    const seq = seqRef.current;
    setSaving(true);
    setFailed(false);
    try {
      const updated = await client.updateSceneMode(body);
      if (seq !== seqRef.current || !mounted.current) return;
      setSceneMode(updated);
      onSaved?.();
      onToast?.(messages.settings.layout.saved, 'ok');
    } catch {
      if (seq === seqRef.current && mounted.current) setFailed(true);
      if (!mounted.current) onToast?.(messages.settings.failed, 'err');
    } finally {
      if (seq === seqRef.current && mounted.current) setSaving(false);
    }
  }

  function handleModelChange(scene: SceneId, slot: SlotName, nextValue: string) {
    if (!sceneMode) return;
    if (!nextValue) {
      void saveUpdate({ state: 'on', table: cloneTableWithCell(sceneMode.table, scene, slot, []) });
      return;
    }
    const matched = sceneMode.options.find((opt) => `${opt.provider}:${opt.model}` === nextValue);
    const colonIdx = nextValue.indexOf(':');
    const provider = matched?.provider ?? (colonIdx > 0 ? nextValue.slice(0, colonIdx) : '');
    const model = matched?.model ?? (colonIdx > 0 ? nextValue.slice(colonIdx + 1) : nextValue);
    const effort = matched ? matched.default_effort : '';
    const spec = formatRoleSpec(provider, model, effort);
    void saveUpdate({ state: 'on', table: cloneTableWithCell(sceneMode.table, scene, slot, [spec]) });
  }

  function handleEffortChange(scene: SceneId, slot: SlotName, modelValue: string, nextEffort: string) {
    if (!sceneMode || !modelValue) return;
    const colonIdx = modelValue.indexOf(':');
    if (colonIdx <= 0) return;
    const provider = modelValue.slice(0, colonIdx);
    const model = modelValue.slice(colonIdx + 1);
    const spec = formatRoleSpec(provider, model, nextEffort);
    void saveUpdate({ state: 'on', table: cloneTableWithCell(sceneMode.table, scene, slot, [spec]) });
  }

  const isOn = sceneMode?.state === 'on';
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
  const fallbackText = copy.settings.fallbackNote(
    translateRole('critical_executor', locale),
    translateRole('bulk_worker', locale),
    translateRole('micro_orchestrator', locale),
  );

  if (!sceneMode && failed) {
    return <SettingsLoadState failed message={<>{copy.settings.switchLabel}: {messages.settings.layout.loadFailed}</>}
      onRetry={() => setAttempt((count) => count + 1)} />;
  }

  return (
    <>
      <SettingsRow label={copy.settings.switchLabel} description={copy.settings.switchDescription}>
        <Switch
          data-scene-mode-switch="true"
          aria-describedby={describedBy}
          aria-label={copy.settings.switchLabel}
          checked={isOn}
          disabled={saving || !sceneMode}
          onCheckedChange={(next) => void saveUpdate({ state: next ? 'on' : 'off' })}
        />
      </SettingsRow>

      {isOn && sceneMode && (
        <SettingsRow label={copy.sceneColumn} stacked>
          <div className="grid gap-3">
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr>
                    <th scope="col" className="py-1 pr-2 text-left font-medium">{copy.sceneColumn}</th>
                    <th scope="col" className="py-1 px-2 text-left font-medium">{copy.slots.execute}</th>
                    <th scope="col" className="py-1 pl-2 text-left font-medium">{copy.slots.review}</th>
                  </tr>
                </thead>
                <tbody>
                  {SCENE_IDS.map((scene) => (
                    <tr key={scene} data-scene-row={scene}>
                      <td className="py-1 pr-2 align-top font-medium">{copy.scenes[scene]}</td>
                      {SLOTS.map((slot) => {
                        const firstSpec = sceneMode.table[scene]?.[slot]?.[0] ?? '';
                        const parsed = firstSpec ? parseRoleSpec(firstSpec, '') : null;
                        const modelValue = parsed && parsed.provider && parsed.model
                          ? `${parsed.provider}:${parsed.model}`
                          : '';
                        const matchedOpt = modelValue
                          ? sceneMode.options.find((opt) => `${opt.provider}:${opt.model}` === modelValue)
                          : undefined;
                        const currentEffort = parsed?.effort ?? '';
                        const baseEfforts = matchedOpt ? matchedOpt.efforts : (currentEffort ? [currentEffort] : []);
                        const displayEfforts = currentEffort && baseEfforts.length > 0 && !baseEfforts.includes(currentEffort)
                          ? [currentEffort, ...baseEfforts]
                          : baseEfforts;
                        const effortDisabled = saving || !modelValue || (matchedOpt ? matchedOpt.efforts.length === 0 : !currentEffort);
                        const sceneName = copy.scenes[scene];
                        const slotName = copy.slots[slot];
                        const modelOptions: ModelPickerOption[] = sceneMode.options.map((opt) => {
                          const id = `${opt.provider}:${opt.model}`;
                          return {
                            id,
                            label: opt.label,
                            provider: opt.provider,
                            model: opt.model,
                            effort: (id === modelValue ? parsed?.effort : opt.default_effort) || undefined,
                            speed: id === modelValue ? parsed?.speed || undefined : undefined,
                            group: formatProviderDisplay(opt.provider),
                          };
                        });

                        return (
                          <td key={slot} className="py-1 px-2 align-top" data-scene-cell={`${scene}.${slot}`}>
                            <div className="flex flex-wrap gap-2">
                              <ModelPicker
                                ariaLabel={copy.settings.cellLabel(sceneName, slotName, copy.settings.model)}
                                value={modelValue}
                                options={modelOptions}
                                sortContext={sortContext}
                                allowAuto
                                autoLabel={copy.useLineup}
                                disabled={saving}
                                onChange={(value) => {
                                  if (value !== modelValue) handleModelChange(scene, slot, value);
                                }}
                              />

                              <Select
                                aria-label={copy.settings.cellLabel(sceneName, slotName, copy.settings.effort)}
                                aria-describedby={describedBy}
                                value={displayEfforts.includes(currentEffort) ? currentEffort : (displayEfforts[0] ?? '')}
                                disabled={effortDisabled}
                                onChange={(e) => handleEffortChange(scene, slot, modelValue, e.target.value)}
                              >
                                {displayEfforts.length === 0 ? (
                                  <option value="">-</option>
                                ) : (
                                  displayEfforts.map((eff) => (
                                    <option key={eff} value={eff}>{eff}</option>
                                  ))
                                )}
                              </Select>
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <p className="settings-item__description">{fallbackText}</p>
            <p className="settings-item__description">{copy.settings.coreReviewNote}</p>

            {sceneMode.adjustments.length > 0 && (
              <ul className="grid gap-1 text-xs" data-scene-adjustments="true">
                {sceneMode.adjustments.map((adj, idx) => {
                  const sceneLabel = copy.scenes[adj.scene] ?? adj.scene;
                  const slotLabel = copy.slots[adj.slot] ?? adj.slot;
                  const text = adj.after === ''
                    ? copy.settings.dropped(sceneLabel, slotLabel, adj.before)
                    : copy.settings.adjusted(sceneLabel, slotLabel, adj.before, adj.after);
                  return <li key={`${adj.scene}|${adj.slot}|${idx}`}>{text}</li>;
                })}
              </ul>
            )}

            <div>
              <Button
                type="button"
                size="sm"
                variant="outline"
                data-action="scene-restore"
                aria-describedby={describedBy}
                disabled={saving || !sceneMode.customized}
                onClick={() => void saveUpdate({ state: 'on', table: null })}
              >
                {copy.settings.restore}
              </Button>
            </div>
          </div>
        </SettingsRow>
      )}

      {failed && <p className="settings-placeholder" role="alert">{messages.settings.failed}</p>}
    </>
  );
}
