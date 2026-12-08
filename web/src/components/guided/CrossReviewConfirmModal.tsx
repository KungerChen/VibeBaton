import { useEffect, useEffectEvent, type RefObject } from 'react';
import type { CrossReviewSnapshot } from '../../api/client';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Modal } from '../ui/Modal';
import { plannedCalls } from './crossReview';
import type { TeamRow } from './GuidedLaunchBar';
import './CrossReviewConfirmModal.css';

export interface CrossReviewConfirmModalProps {
  open: boolean;
  snapshot: CrossReviewSnapshot;
  /** Display names for each snapshot seat, in the same order (`panelistRows`). */
  seatRows: readonly TeamRow[];
  /** The synthesizer as display names (`synthesizerLabel`). */
  synthesizerLabel: string;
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
  seatRows,
  synthesizerLabel,
  limits,
  returnFocusTo,
  onConfirm,
  onCancel,
}: CrossReviewConfirmModalProps) {
  const { locale, messages } = useI18n();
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
            {snapshot.seats.map((seat, index) => (
              <li className="cross-review-confirm__seat" key={seat.id} data-cross-review-seat={seat.id}
                title={modelSpec(seat.provider, seat.model, seat.effort)}>
                <span className="cross-review-confirm__seat-id">{seatRows[index].roleLabel}{locale === 'zh' ? '：' : ': '}</span>
                <span className="cross-review-confirm__spec">
                  {[seatRows[index].tool, seatRows[index].model, seatRows[index].effort].filter(Boolean).join(' · ')}
                </span>
              </li>
            ))}
          </ul>
        </section>

        <section className="cross-review-confirm__section">
          <h3 className="cross-review-confirm__heading">{copy.synthesizer}</h3>
          <p className="cross-review-confirm__synthesizer">
            <span className="cross-review-confirm__spec" data-cross-review-synthesizer="true"
              title={modelSpec(snapshot.synthesizer.provider, snapshot.synthesizer.model)}>
              {synthesizerLabel}
            </span>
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
