import { useEffect, useEffectEvent, type RefObject } from 'react';
import type { CrossReviewSnapshot } from '../../api/client';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Modal } from '../ui/Modal';
import { plannedCalls } from './crossReview';
import './CrossReviewConfirmModal.css';

export interface CrossReviewConfirmModalProps {
  open: boolean;
  snapshot: CrossReviewSnapshot;
  /** The already-formatted project limits this launch will use. */
  limits: string;
  /** The switch that opened this confirmation. */
  returnFocusTo: RefObject<HTMLElement | null>;
  onConfirm(snapshot: CrossReviewSnapshot): void;
  onCancel(): void;
}

function modelSpec(provider: string, model: string, effort = ''): string {
  const prefix = `${provider}:`;
  const qualified = model.startsWith(prefix) ? model : prefix + model;
  return effort ? `${qualified}@${effort}` : qualified;
}

export function CrossReviewConfirmModal({
  open,
  snapshot,
  limits,
  returnFocusTo,
  onConfirm,
  onCancel,
}: CrossReviewConfirmModalProps) {
  const { messages } = useI18n();
  const copy = messages.guided.crossReview;
  const restoreFocus = useEffectEvent(() => {
    returnFocusTo.current?.focus({ preventScroll: true });
  });

  useEffect(() => {
    if (!open) return;
    return () => {
      // Let the native dialog finish closing before focusing outside it.
      queueMicrotask(restoreFocus);
    };
  }, [open]);

  if (!open) return null;

  return (
    <Modal open title={copy.title} onClose={onCancel}>
      <div className="cross-review-confirm" data-cross-review-confirm="true">
        <section className="cross-review-confirm__section">
          <h3 className="cross-review-confirm__heading">{copy.seats}</h3>
          <ul className="cross-review-confirm__seats" role="list">
            {snapshot.seats.map((seat) => (
              <li className="cross-review-confirm__seat" key={seat.id} data-cross-review-seat={seat.id}>
                <span className="cross-review-confirm__seat-id">{seat.id}</span>{' '}
                <code className="cross-review-confirm__spec">
                  {modelSpec(seat.provider, seat.model, seat.effort)}
                </code>
              </li>
            ))}
          </ul>
        </section>

        <section className="cross-review-confirm__section">
          <h3 className="cross-review-confirm__heading">{copy.synthesizer}</h3>
          <p className="cross-review-confirm__synthesizer">
            <code className="cross-review-confirm__spec" data-cross-review-synthesizer="true">
              {modelSpec(snapshot.synthesizer.provider, snapshot.synthesizer.model)}
            </code>
          </p>
        </section>

        <p className="cross-review-confirm__calls" data-cross-review-calls="true">
          {copy.plannedCallsChange(plannedCalls(snapshot.seats.length, 0, false), snapshot.planned_calls)}
        </p>

        <p className="cross-review-confirm__limits">
          <span className="cross-review-confirm__limits-label">{copy.limitsInEffect}</span>{' '}
          <span className="cross-review-confirm__limits-value" data-cross-review-limits="true">{limits}</span>
        </p>

        <p className="cross-review-confirm__note">{copy.costNote}</p>

        <div className="cross-review-confirm__actions">
          <Button variant="ghost" onClick={onCancel}>{copy.cancel}</Button>
          <Button variant="default" primary onClick={() => onConfirm(snapshot)}>{copy.confirmEnable}</Button>
        </div>
      </div>
    </Modal>
  );
}
