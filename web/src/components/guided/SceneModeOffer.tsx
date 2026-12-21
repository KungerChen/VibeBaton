import { useEffect, useRef, useState } from 'react';
import { SCENE_IDS, type SceneId, type SceneModeResponse, type SceneTargetOption } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import { Modal } from '../ui/Modal';
import './SceneModeOffer.css';

export interface SceneModeOfferProps {
  locale: Locale;
  sceneMode: SceneModeResponse;
  onChoose: (state: 'on' | 'off') => Promise<void>;
  onHide: () => void;
}

interface FocusableNode {
  focus?: (options?: FocusOptions) => void;
  isConnected?: boolean;
}

function describePreferredTarget(
  specs: readonly string[],
  options: readonly SceneTargetOption[],
): { modelAndEffort: string; provider: string } | null {
  const first = specs[0]?.trim();
  if (!first) return null;
  const colonIdx = first.indexOf(':');
  if (colonIdx <= 0) return null;
  const provider = first.slice(0, colonIdx);
  const rest = first.slice(colonIdx + 1);
  const atIdx = rest.indexOf('@');
  const model = atIdx >= 0 ? rest.slice(0, atIdx) : rest;
  const effortVerbatim = atIdx >= 0 ? rest.slice(atIdx + 1) : '';
  const matched = options.find((opt) => opt.provider === provider && opt.model === model);
  const label = matched?.label ?? model;
  return {
    modelAndEffort: effortVerbatim ? `${label} @ ${effortVerbatim}` : label,
    provider,
  };
}

export function SceneModeOffer({ locale, sceneMode, onChoose, onHide }: SceneModeOfferProps) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.m3.lineup.sceneMode;
  const [returnFocusTo] = useState<FocusableNode | null>(() => {
    if (typeof document === 'undefined') return null;
    return (document.activeElement as FocusableNode | null) ?? null;
  });
  const introRef = useRef<HTMLParagraphElement>(null);
  const [saving, setSaving] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);

  useEffect(() => {
    queueMicrotask(() => {
      introRef.current?.focus({ preventScroll: true });
    });
    return () => {
      queueMicrotask(() => {
        if (returnFocusTo && typeof returnFocusTo.focus === 'function' && returnFocusTo.isConnected !== false) {
          returnFocusTo.focus({ preventScroll: true });
        }
      });
    };
  }, [returnFocusTo]);

  async function handleChoose(nextState: 'on' | 'off') {
    if (saving) return;
    setSaving(true);
    setSaveFailed(false);
    try {
      await onChoose(nextState);
    } catch {
      setSaveFailed(true);
      setSaving(false);
    }
  }

  function handleClose() {
    if (saving) return false;
    onHide();
  }

  const recTable = sceneMode.recommended.table;
  const rankingDate = sceneMode.recommended.ranking_as_of;

  return (
    <Modal open wide title={copy.offer.title} onClose={handleClose}>
      <div className="scene-mode-offer" data-scene-offer="true" data-confirm-open="true">
        <p ref={introRef} className="scene-mode-offer__intro" tabIndex={-1}>
          {copy.offer.intro(sceneMode.usable_models, sceneMode.families)}
        </p>

        <div className="scene-mode-offer__table-wrap">
          <table className="scene-mode-offer__table">
            <thead>
              <tr>
                <th scope="col" className="scene-mode-offer__th">{copy.sceneColumn}</th>
                <th scope="col" className="scene-mode-offer__th">{copy.slots.execute}</th>
                <th scope="col" className="scene-mode-offer__th">{copy.slots.review}</th>
              </tr>
            </thead>
            <tbody>
              {SCENE_IDS.map((sceneId: SceneId) => {
                const slots = recTable[sceneId] ?? { review: [], execute: [] };
                const executeTarget = describePreferredTarget(slots.execute, sceneMode.options);
                const reviewTarget = describePreferredTarget(slots.review, sceneMode.options);
                return (
                  <tr key={sceneId} data-scene={sceneId}>
                    <td className="scene-mode-offer__td scene-mode-offer__scene-name">{copy.scenes[sceneId]}</td>
                    <td className="scene-mode-offer__td" data-slot="execute">
                      {executeTarget ? (
                        <div className="scene-mode-offer__target">
                          <span className="scene-mode-offer__model">{executeTarget.modelAndEffort}</span>
                          <span className="scene-mode-offer__provider">{executeTarget.provider}</span>
                        </div>
                      ) : (
                        <span className="scene-mode-offer__lineup">{copy.useLineup}</span>
                      )}
                    </td>
                    <td className="scene-mode-offer__td" data-slot="review">
                      {reviewTarget ? (
                        <div className="scene-mode-offer__target">
                          <span className="scene-mode-offer__model">{reviewTarget.modelAndEffort}</span>
                          <span className="scene-mode-offer__provider">{reviewTarget.provider}</span>
                        </div>
                      ) : (
                        <span className="scene-mode-offer__lineup">{copy.useLineup}</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <p className="scene-mode-offer__note">{copy.offer.fallback}</p>
        {rankingDate && <p className="scene-mode-offer__note">{copy.offer.ranking(rankingDate)}</p>}
        <p className="scene-mode-offer__note">
          {copy.offer.where(messages.settings.title, messages.settings.data, messages.guided.setup.savedProfilesTitle)}
        </p>

        {saveFailed && (
          <p className="scene-mode-offer__error" role="alert" data-scene-offer-error="true">
            {copy.offer.saveFailed}
          </p>
        )}

        <div className="scene-mode-offer__actions">
          <Button
            type="button"
            variant="outline"
            data-action="scene-off"
            disabled={saving}
            onClick={() => void handleChoose('off')}
          >
            {copy.offer.keepOff}
          </Button>
          <Button
            type="button"
            variant="outline"
            data-action="scene-on"
            disabled={saving}
            onClick={() => void handleChoose('on')}
          >
            {copy.offer.turnOn}
          </Button>
        </div>
      </div>
    </Modal>
  );
}
