import { createContext, useContext, useEffect, useId, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import { setLeaveGuard, type SettingsSection } from '../../lib/hashRoute';
import { Button } from '../ui/button';

export interface SettingsForm {
  /** Something typed here is not saved yet. */
  dirty: boolean;
  /** What is typed cannot be saved as it is; the field itself says why. */
  blocked?: boolean;
  /** Has its own Save next to the field, so the shared bar only appears when the user is about to lose it. */
  inline?: boolean;
  /** Resolves to false when the save failed; the form reports the reason. */
  save(): Promise<boolean>;
  discard(): void;
}

interface Drafts {
  forms: Map<string, SettingsForm>;
  changed(): void;
}

const DraftsContext = createContext<Drafts | null>(null);
export const SettingsDraftsProvider = DraftsContext.Provider;

/**
 * Hands a form's unsaved edits to the one save bar of the settings window. Returns false outside that window,
 * where the form has to show its own Save.
 */
export function useSettingsForm(form: SettingsForm): boolean {
  const drafts = useContext(DraftsContext);
  const id = useId();
  const latest = useRef(form);
  latest.current = form;
  const { dirty, blocked = false, inline = false } = form;
  useEffect(() => {
    if (!drafts || !dirty) return;
    drafts.forms.set(id, {
      dirty, blocked, inline, save: () => latest.current.save(), discard: () => latest.current.discard(),
    });
    drafts.changed();
    return () => {
      drafts.forms.delete(id);
      drafts.changed();
    };
  }, [drafts, id, dirty, blocked, inline]);
  return drafts !== null;
}

/** Collects the unsaved edits of the open settings page and holds navigation until the user decides about them. */
export function useSettingsDrafts(section: SettingsSection) {
  const [, redraw] = useState(0);
  const [drafts] = useState<Drafts>(() => ({ forms: new Map(), changed: () => redraw((count) => count + 1) }));
  const [leaving, setLeaving] = useState<{ proceed(): void } | null>(null);
  const [saving, setSaving] = useState(false);
  const forms = [...drafts.forms.values()];
  const dirty = forms.length > 0;

  useEffect(() => {
    if (!dirty) {
      setLeaving(null);
      return;
    }
    setLeaveGuard((next, proceed) => {
      if (next.view === 'settings' && next.section === section) return false;
      setLeaving({ proceed });
      return true;
    });
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); };
    window.addEventListener?.('beforeunload', warn);
    return () => {
      setLeaveGuard(null);
      window.removeEventListener?.('beforeunload', warn);
    };
  }, [dirty, section]);

  function leave() {
    setLeaveGuard(null);
    leaving?.proceed();
  }
  async function save() {
    setSaving(true);
    let saved = true;
    // One after another: two forms may write the same file.
    for (const form of [...drafts.forms.values()]) saved = await form.save() && saved;
    setSaving(false);
    if (saved && leaving) leave();
  }
  function discard() {
    for (const form of [...drafts.forms.values()]) form.discard();
    if (leaving) leave();
  }
  return {
    drafts, save, discard, saving,
    shown: leaving !== null || forms.some((form) => !form.inline),
    leaving: leaving !== null,
    blocked: forms.some((form) => form.blocked),
    stay: () => setLeaving(null),
    /** Asks first when something is unsaved, and says whether it did. */
    hold(proceed: () => void): boolean {
      if (dirty) setLeaving({ proceed });
      return dirty;
    },
  };
}

/** The one place where typed settings are saved or dropped. */
export function SettingsSaveBar({ state }: { state: ReturnType<typeof useSettingsDrafts> }) {
  const copy = useI18n().messages.settings.saveBar;
  const first = useRef<HTMLButtonElement>(null);
  const stayRef = useRef<HTMLButtonElement>(null);
  const { shown, leaving, blocked, saving } = state;
  const before = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (!leaving) return;
    before.current = document.activeElement as HTMLElement | null;
    (blocked || saving ? stayRef.current : first.current)?.focus?.();
    // Staying puts the user back in the field they were typing in.
    return () => { before.current?.focus?.({ preventScroll: true }); };
  }, [leaving]);
  if (!shown) return null;
  return (
    <div className="settings-savebar" role="group" aria-label={copy.label} data-settings-savebar={leaving ? 'leaving' : 'dirty'}
      onKeyDown={(event) => {
        // Escape answers this question with "stay", not by closing Settings.
        if (!leaving || event.key !== 'Escape' || event.nativeEvent.isComposing) return;
        event.preventDefault();
        event.stopPropagation();
        state.stay();
      }}>
      <p role="status">{leaving ? copy.leaving : copy.dirty}{blocked && ` ${copy.blocked}`}</p>
      {leaving && <Button ref={stayRef} size="sm" variant="ghost" disabled={saving} onClick={state.stay}>{copy.stay}</Button>}
      <Button size="sm" variant="outline" disabled={saving} data-settings-discard="true" onClick={state.discard}>
        {leaving ? copy.discardAndLeave : copy.discard}
      </Button>
      <Button ref={first} size="sm" variant="default" data-primary="true" data-settings-save="true" disabled={saving || blocked}
        onClick={() => void state.save()}>
        {saving ? copy.saving : leaving ? copy.saveAndLeave : copy.save}
      </Button>
    </div>
  );
}
