import './DiagnosisDefaults.css';
import { useEffect, useEffectEvent, useId, useRef, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import type { DiagnosisSettings } from '../../api/diagnosis';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Modal } from '../ui/Modal';
import { ScopeBadge } from './ScopeBadge';
import { readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';

export interface DiagnosisDefaultsProps {
  client: Pick<BatonApiClient, 'getDiagnosisConfig' | 'setDiagnosisConfig'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

type SettingKey = keyof DiagnosisSettings;

/** The project's [diagnosis] switches. The engine reads them, so they live in baton.toml, not this browser. */
export function DiagnosisDefaults({ client, onToast }: DiagnosisDefaultsProps) {
  const { messages } = useI18n();
  const copy = messages.settings.diagnosis;
  const id = useId();
  const project = readProjectCache(client);
  const [config, setConfig] = useState(() => project.diagnosisConfig);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const inFlight = useRef(false);
  const autoApplySwitch = useRef<HTMLButtonElement>(null);
  const restoreFocus = useEffectEvent(() => {
    autoApplySwitch.current?.focus({ preventScroll: true });
  });

  useEffect(() => {
    let current = true;
    void refreshProjectCache(client, 'diagnosisConfig', () => client.getDiagnosisConfig()).then(
      () => { if (current) setConfig(readProjectCache(client).diagnosisConfig); },
      () => { if (current && !readProjectCache(client).diagnosisConfig) setFailed(true); },
    );
    return () => { current = false; };
  }, [client]);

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
      const result = await client.setDiagnosisConfig(next);
      if (writeProjectCache(client, project, 'diagnosisConfig', result)) setConfig(result);
      onToast(copy.saved, 'ok');
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  }

  function toggle(key: SettingKey) {
    if (!config) return;
    const next = { auto_on_failure: config.auto_on_failure, auto_apply: config.auto_apply, [key]: !config[key] };
    // Turning on the engine's own actions waits for the warning; nothing is written before "Enable anyway".
    if (key === 'auto_apply' && next.auto_apply) {
      setConfirming(true);
      return;
    }
    void save(next);
  }

  const rows: readonly { key: SettingKey; label: string; help: string }[] = [
    { key: 'auto_on_failure', label: copy.autoDiagnose, help: copy.autoDiagnoseHelp },
    { key: 'auto_apply', label: copy.autoApply, help: copy.autoApplyHelp },
  ];

  return (
    <section className="diagnosis-defaults" data-diagnosis-defaults="true" aria-labelledby={id + '-title'}>
      <h3 id={id + '-title'}>{copy.title}</h3>
      {failed && !config && <p role="alert">{copy.loadFailed}</p>}
      {config && rows.map(({ key, label, help }) => (
        <div key={key} className="diagnosis-defaults__row">
          <div className="diagnosis-defaults__text">
            <span className="diagnosis-defaults__label">
              <span id={`${id}-${key}`}>{label}</span> <ScopeBadge scope="project" />
            </span>
            <p id={`${id}-${key}-help`}>{help}</p>
          </div>
          <button
            ref={key === 'auto_apply' ? autoApplySwitch : undefined}
            type="button"
            role="switch"
            aria-checked={config[key]}
            aria-labelledby={`${id}-${key}`}
            aria-describedby={`${id}-${key}-help`}
            data-diagnosis-setting={key}
            disabled={saving}
            onClick={() => toggle(key)}
          >
            {config[key] ? messages.settings.on : messages.settings.off}
          </button>
        </div>
      ))}
      {confirming && (
        <Modal open nested title={copy.confirm.title} onClose={() => setConfirming(false)}>
          <div className="diagnosis-defaults__confirm" data-diagnosis-auto-apply-confirm="true">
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
                if (config) void save({ auto_on_failure: config.auto_on_failure, auto_apply: true });
              }}>{copy.confirm.enable}</Button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
