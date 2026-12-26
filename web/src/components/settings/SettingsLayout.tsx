import { useEffect, useId, useLayoutEffect, useRef, useState, type FocusEvent, type KeyboardEvent, type ReactNode } from 'react';
import { useI18n } from '../../i18n';
import { STUDIO_LOCATIONS } from '../../lib/locations.gen';
import { Button } from '../ui/button';
import { Switch, type SwitchProps } from '../ui/switch';
import { ScopeBadge } from './ScopeBadge';

/** Every routable settings sub-location, in registry order. */
export const LANDING_IDS = STUDIO_LOCATIONS
  .filter(({ id, route, kind }) => id.startsWith('settings.') && route !== null && kind !== 'page')
  .map(({ id }) => id);

/** The element a group landing scrolls to, e.g. settings.preferences.sound -> settings-sound. */
export function landingElementId(locationId: string): string {
  return 'settings-' + locationId.slice(locationId.lastIndexOf('.') + 1);
}

export interface SettingsGroupProps {
  title: ReactNode;
  /** Where these settings are stored; shown once for the whole group. */
  scope?: 'device' | 'project';
  /** One quiet line under the title, e.g. which file the group writes to. */
  note?: ReactNode;
  id?: string;
  /** True while the group's data is loading; a landing retries instead of settling. */
  loading?: boolean;
  children: ReactNode;
}

/** A titled card of setting rows: the one layout every settings section uses. */
export function SettingsGroup({ title, scope, note, id, loading, children }: SettingsGroupProps) {
  const titleId = useId();
  return (
    <section className="settings-group" id={id} data-settings-loading={loading ? 'true' : undefined} aria-labelledby={titleId}>
      <div className="settings-group__head">
        <h3 id={titleId}>{title}{scope && <ScopeBadge scope={scope} />}</h3>
        {note && <p className="settings-group__note">{note}</p>}
      </div>
      <div className="settings-card">{children}</div>
    </section>
  );
}

export interface SettingsRowProps {
  label: ReactNode;
  description?: ReactNode;
  /** Id of the control the label names; omit when the control labels itself. */
  htmlFor?: string;
  /** Puts the control under the text at full width, for wide controls such as tables or pickers. */
  stacked?: boolean;
  children?: ReactNode;
}

/** Name and one line of help on the left, the control on the right. */
export function SettingsRow({ label, description, htmlFor, stacked = false, children }: SettingsRowProps) {
  const descriptionId = useId();
  return (
    <div className="settings-item" data-stacked={stacked || undefined}>
      <div className="settings-item__text">
        {htmlFor
          ? <label className="settings-item__label" htmlFor={htmlFor}>{label}</label>
          : <span className="settings-item__label">{label}</span>}
        {description && <p id={descriptionId} className="settings-item__description">{description}</p>}
      </div>
      {children !== undefined && <div className="settings-item__control">{children}</div>}
    </div>
  );
}

export function SettingsSwitchRow({ label, description, ...props }: Pick<SettingsRowProps, 'label' | 'description'> & SwitchProps) {
  const id = useId();
  return (
    <SettingsRow label={<span id={id}>{label}</span>}
      description={description && <span id={`${id}-help`}>{description}</span>}>
      <Switch {...props} aria-labelledby={id} aria-describedby={description ? `${id}-help` : undefined} />
    </SettingsRow>
  );
}

export interface SettingsLoadStateProps {
  failed: boolean;
  /** What went wrong; a general line when the group has nothing more specific to say. */
  message?: ReactNode;
  onRetry(): void;
}

/** Stands in for a group's rows until its data arrives, and offers a retry when it does not. */
export function SettingsLoadState({ failed, message, onRetry }: SettingsLoadStateProps) {
  const { layout } = useI18n().messages.settings;
  if (!failed) return <p className="settings-placeholder" role="status">{layout.loading}</p>;
  return (
    <SettingsRow label={<span role="alert">{message ?? layout.loadFailed}</span>}>
      <Button size="sm" variant="outline" data-settings-retry="true" onClick={onRetry}>{layout.retry}</Button>
    </SettingsRow>
  );
}

export interface ConfirmButtonProps {
  label: ReactNode;
  /** What happens if the user goes ahead, and whether it can be taken back. */
  consequence: string;
  confirmLabel: ReactNode;
  cancelLabel: ReactNode;
  variant?: 'outline' | 'ghost';
  /** Set for an action that destroys nothing, such as one that only costs money. */
  confirmVariant?: 'destructive' | 'outline';
  disabled?: boolean;
  onConfirm(): void;
  /** Data attributes for the first button. */
  [data: `data-${string}`]: string;
}

/** A button that asks once, in place, before it acts. Focus starts on Cancel and returns to the button. */
export function ConfirmButton({
  label, consequence, confirmLabel, cancelLabel, variant = 'outline', confirmVariant = 'destructive', disabled, onConfirm, ...data
}: ConfirmButtonProps) {
  const [open, setOpen] = useState(false);
  const textId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(false);
  useEffect(() => {
    if (open) cancel.current?.focus?.();
    else if (wasOpen.current) trigger.current?.focus?.();
    wasOpen.current = open;
  }, [open]);
  if (!open) {
    return <Button {...data} ref={trigger} size="sm" variant={variant} disabled={disabled} onClick={() => setOpen(true)}>{label}</Button>;
  }
  return (
    <div className="settings-confirm" role="group" aria-labelledby={textId} data-confirm-open="true"
      onKeyDown={(event) => {
        // Escape backs out of the question first, not out of Settings.
        if (event.key !== 'Escape' || event.nativeEvent.isComposing) return;
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
      }}>
      <p id={textId}>{consequence}</p>
      <Button size="sm" variant={confirmVariant} disabled={disabled} data-confirm-action="true"
        onClick={() => { setOpen(false); onConfirm(); }}>{confirmLabel}</Button>
      <Button ref={cancel} size="sm" variant="ghost" aria-describedby={textId} onClick={() => setOpen(false)}>{cancelLabel}</Button>
    </div>
  );
}

/** Reads false once the page is gone: a failure that arrives then has to be told outside it. */
export function useMounted() {
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  return mounted;
}

/** Saving disables the control being used, which drops keyboard focus. Put it back once the save ends. */
export function useKeepFocus(saving: boolean) {
  const held = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    if (typeof document === 'undefined') return;
    if (saving) {
      held.current = document.activeElement as HTMLElement | null;
      return;
    }
    const target = held.current;
    held.current = null;
    if (target?.isConnected && document.activeElement !== target
      && (!document.activeElement || document.activeElement === document.body)) target.focus?.({ preventScroll: true });
  }, [saving]);
}

/** Long enough to tell a finished choice from arrowing past it. */
export const CHOICE_SETTLE_MS = 700;

/**
 * Saves a radio choice at once when it is clicked. Arrow keys change a radio group on every press, so those wait
 * until the keys rest, focus leaves the group or Enter is pressed. Spread `groupProps` on an element around it.
 */
export function useSettledChoice<T>(commit: (value: T) => void) {
  const [pending, setPending] = useState<T | null>(null);
  const waiting = useRef<{ value: T; timer: ReturnType<typeof setTimeout> } | null>(null);
  const byArrow = useRef(false);
  const latest = useRef(commit);
  latest.current = commit;
  const flush = useRef(() => {
    if (!waiting.current) return;
    const { value, timer } = waiting.current;
    clearTimeout(timer);
    waiting.current = null;
    setPending(null);
    latest.current(value);
  }).current;
  // Closing Settings right after an arrow key must still save the choice.
  useEffect(() => flush, [flush]);
  return {
    pending,
    /** Drops a choice that has not been saved, e.g. when another project loads. */
    cancel() {
      if (waiting.current) clearTimeout(waiting.current.timer);
      waiting.current = null;
      setPending(null);
    },
    choose(value: T) {
      if (waiting.current) clearTimeout(waiting.current.timer);
      setPending(value);
      waiting.current = { value, timer: setTimeout(flush, CHOICE_SETTLE_MS) };
      if (!byArrow.current) flush();
    },
    groupProps: {
      onKeyDownCapture(event: KeyboardEvent) {
        byArrow.current = event.key.startsWith('Arrow');
        if (event.key === 'Enter') flush();
      },
      onPointerDownCapture() { byArrow.current = false; },
      onBlurCapture(event: FocusEvent) {
        if (!event.currentTarget.contains(event.relatedTarget)) flush();
      },
    },
  };
}
