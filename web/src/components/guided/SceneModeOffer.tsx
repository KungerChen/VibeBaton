import { useId, useLayoutEffect, useRef, useState, type FocusEvent as ReactFocusEvent, type KeyboardEvent } from 'react';
import { X } from 'lucide-react';
import { SCENE_IDS, type SceneId, type SceneModeResponse, type SceneTargetOption } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import './SceneModeOffer.css';

export interface SceneModeOfferProps {
  locale: Locale;
  sceneMode: SceneModeResponse;
  onChoose: (state: 'on' | 'off') => Promise<void>;
  onHide: () => void;
}

function describePreferredTarget(
  specs: readonly string[],
  options: readonly SceneTargetOption[],
): { modelAndEffort: string; provider: string } | null {
  const first = specs[0]?.trim();
  if (!first) return null;
  const separator = first.indexOf(':');
  if (separator <= 0) return null;
  const provider = first.slice(0, separator);
  const spec = first.slice(separator + 1);
  const at = spec.indexOf('@');
  const model = at < 0 ? spec : spec.slice(0, at);
  const effort = at < 0 ? '' : spec.slice(at + 1);
  const label = options.find(opt => opt.provider === provider && opt.model === model)?.label ?? model;
  return { modelAndEffort: effort ? `${label} @ ${effort}` : label, provider };
}

function focusTarget(target: EventTarget | null): HTMLElement | null {
  const node = target as HTMLElement | null;
  return node && typeof node.focus === 'function' && node.isConnected !== false && node !== document.body ? node : null;
}

export function SceneModeOffer({ locale, sceneMode, onChoose, onHide }: SceneModeOfferProps) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.m3.lineup.sceneMode;
  const titleId = useId();
  const rootRef = useRef<HTMLElement>(null);
  const savingRef = useRef(false);
  const returnFocusRef = useRef(focusTarget(typeof document === 'undefined' ? null : document.activeElement));
  const cardFocusedRef = useRef(false);
  const [saving, setSaving] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);

  function restoreFocus() {
    const target = returnFocusRef.current;
    if (target && target.isConnected !== false) {
      target.focus({ preventScroll: true });
    }
  }

  useLayoutEffect(() => {
    const root = rootRef.current;
    return () => {
      if (typeof document === 'undefined') return;
      const active = document.activeElement;
      const focusInCard = root?.contains(active);
      const focusLost = !active || active === document.body || active.isConnected === false;
      if (focusInCard || (cardFocusedRef.current && focusLost)) {
        restoreFocus();
      }
    };
  }, []);

  function handleFocusCapture(event: ReactFocusEvent<HTMLElement>) {
    cardFocusedRef.current = true;
    const related = focusTarget(event.relatedTarget);
    if (related && !rootRef.current?.contains(related)) {
      returnFocusRef.current = related;
    }
  }

  function handleBlurCapture(event: ReactFocusEvent<HTMLElement>) {
    const related = focusTarget(event.relatedTarget);
    if (related && !rootRef.current?.contains(related)) {
      cardFocusedRef.current = false;
    }
  }

  function handleClickCapture() {
    cardFocusedRef.current = true;
  }

  async function handleChoose(nextState: 'on' | 'off') {
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    setSaveFailed(false);
    try {
      await onChoose(nextState);
    } catch {
      savingRef.current = false;
      setSaveFailed(true);
      setSaving(false);
    }
  }

  function handleClose() {
    if (savingRef.current) return;
    const active = typeof document !== 'undefined' ? document.activeElement : null;
    if (active && rootRef.current && (active === rootRef.current || rootRef.current.contains(active))) {
      restoreFocus();
    }
    onHide();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    const native = event.nativeEvent;
    if (native?.repeat || native?.isComposing || native?.keyCode === 229) return;
    event.preventDefault();
    event.stopPropagation();
    handleClose();
  }

  const recTable = sceneMode.recommended.table;
  const rankingDate = sceneMode.recommended.ranking_as_of;

  return (
    <section
      ref={rootRef}
      className="scene-mode-offer"
      data-scene-offer="true"
      aria-labelledby={titleId}
      onKeyDown={handleKeyDown}
      onFocusCapture={handleFocusCapture}
      onBlurCapture={handleBlurCapture}
      onClickCapture={handleClickCapture}
    >
      <header className="scene-mode-offer__header">
        <h2 id={titleId} className="scene-mode-offer__title">{copy.offer.title}</h2>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="scene-mode-offer__hide"
          data-action="scene-hide"
          aria-label={`${messages.guided.m3.readiness.hide}: ${copy.offer.title}`}
          disabled={saving}
          onClick={handleClose}
        >
          <X size={14} aria-hidden="true" />
          {messages.guided.m3.readiness.hide}
        </Button>
      </header>
      <p className="scene-mode-offer__intro">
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
              return (
                <tr key={sceneId} data-scene={sceneId}>
                  <td className="scene-mode-offer__td scene-mode-offer__scene-name">{copy.scenes[sceneId]}</td>
                  {(['execute', 'review'] as const).map(slot => {
                    const target = describePreferredTarget(slots[slot], sceneMode.options);
                    return (
                      <td key={slot} className="scene-mode-offer__td" data-slot={slot}>
                        {target ? (
                          <div className="scene-mode-offer__target">
                            <span className="scene-mode-offer__model">{target.modelAndEffort}</span>
                            <span className="scene-mode-offer__provider">{target.provider}</span>
                          </div>
                        ) : <span className="scene-mode-offer__lineup">{copy.useLineup}</span>}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <p className="scene-mode-offer__note">{copy.offer.fallback}</p>
      {rankingDate && <p className="scene-mode-offer__note">{copy.offer.ranking(rankingDate)}</p>}
      <p className="scene-mode-offer__note">
        {copy.offer.where(messages.settings.title, messages.settings.workflow, messages.guided.setup.savedProfilesTitle)}
      </p>

      {saveFailed && (
        <p className="scene-mode-offer__error" role="alert" data-scene-offer-error="true">
          {copy.offer.saveFailed}
        </p>
      )}

      <div className="scene-mode-offer__actions">
        {(['off', 'on'] as const).map(state => (
          <Button key={state} type="button" variant="outline" data-action={`scene-${state}`}
            disabled={saving} onClick={() => void handleChoose(state)}>
            {state === 'off' ? copy.offer.keepOff : copy.offer.turnOn}
          </Button>
        ))}
      </div>
    </section>
  );
}
