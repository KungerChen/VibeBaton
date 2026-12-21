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

function asFocusableNode(target: EventTarget | null): FocusableNode | null {
  if (!target || typeof target !== 'object') return null;
  const node = target as FocusableNode;
  return typeof node.focus === 'function' ? node : null;
}

function initialReturnFocus(): FocusableNode | null {
  if (typeof document === 'undefined') return null;
  const active = document.activeElement;
  if (!active || active === document.body) return null;
  return asFocusableNode(active);
}

function externalFocusable(target: EventTarget | null): FocusableNode | null {
  if (!target || typeof document === 'undefined' || target === document.body) return null;
  const node = asFocusableNode(target);
  if (!node || node.isConnected === false) return null;
  return node;
}

function nodeInsideRoot(root: HTMLElement | null, node: FocusableNode | null): boolean {
  if (!root || !node || typeof root.contains !== 'function') return false;
  return root.contains(node as unknown as Node);
}

export function SceneModeOffer({ locale, sceneMode, onChoose, onHide }: SceneModeOfferProps) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.m3.lineup.sceneMode;
  const titleId = useId();
  const rootRef = useRef<HTMLElement>(null);
  const savingRef = useRef(false);
  const returnFocusRef = useRef<FocusableNode | null>(initialReturnFocus());
  const cardFocusedRef = useRef(false);
  const [saving, setSaving] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);

  function restoreFocus() {
    const target = returnFocusRef.current;
    if (target && typeof target.focus === 'function' && target.isConnected !== false) {
      target.focus({ preventScroll: true });
    }
  }

  useLayoutEffect(() => {
    const root = rootRef.current;
    return () => {
      if (typeof document === 'undefined') return;
      const active = document.activeElement;
      const focusInCard = nodeInsideRoot(root, active ? asFocusableNode(active) : null);
      const focusLost = !active || active === document.body || active.isConnected === false;
      if (focusInCard || (cardFocusedRef.current && focusLost)) {
        restoreFocus();
      }
    };
  }, []);

  function handleFocusCapture(event: ReactFocusEvent<HTMLElement>) {
    cardFocusedRef.current = true;
    const related = externalFocusable(event.relatedTarget);
    if (related && !nodeInsideRoot(rootRef.current, related)) {
      returnFocusRef.current = related;
    }
  }

  function handleBlurCapture(event: ReactFocusEvent<HTMLElement>) {
    const related = externalFocusable(event.relatedTarget);
    if (related && !nodeInsideRoot(rootRef.current, related)) {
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
    </section>
  );
}
