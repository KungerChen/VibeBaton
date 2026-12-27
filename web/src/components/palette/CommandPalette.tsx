import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { useGlossary } from '../../data/useGlossary';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { clickedBackdrop } from '../../lib/overlay';
import { optionId, paletteMatches, PaletteResults, selectionIndex, usePaletteDialog } from './PaletteLauncher';
import type { PaletteCommand, PaletteTasks } from './registry';

export interface CommandPaletteProps {
  open: boolean;
  initialQuery?: string;
  initialSelection?: { offset: number; confirmedId?: string };
  exclusive?: boolean;
  locale: Locale;
  commands: readonly PaletteCommand[];
  tasks?: PaletteTasks | null;
  onOpenTerm?(termId: string): void;
  onClose(): void;
}

export function CommandPalette({ open, initialQuery = '', initialSelection, exclusive = true, locale, commands, tasks, onClose, onOpenTerm }: CommandPaletteProps) {
  const copy = MESSAGES[locale].palette;
  const id = useId();
  const titleId = `${id}-title`;
  const listId = `${id}-results`;
  const [query, setQuery] = useState(initialQuery);
  const [selection, setSelection] = useState<{ index: number; id?: string }>({ index: 0 });
  const glossary = useGlossary(open && Boolean(onOpenTerm));
  const matches = useMemo(
    () => (open ? paletteMatches({ commands, tasks, onOpenTerm, locale, glossaryEntries: glossary.entries }, query) : []),
    [open, commands, tasks, onOpenTerm, locale, glossary.entries, query],
  );
  // Live updates can move or drop rows. Keep the row the user picked, not its position.
  const heldIndex = matches.findIndex((command) => command.id === selection.id);
  const activeIndex = heldIndex >= 0 ? heldIndex : Math.min(selection.index, matches.length - 1);
  const select = (index: number) => setSelection({ index, id: matches[index]?.id });
  const active = matches[activeIndex];

  const { dialogRef, inputRef, composingRef, choose } = usePaletteDialog(open, exclusive, onClose);
  const consumed = useRef(false);
  useEffect(() => {
    if (!open) return;
    setQuery(initialQuery);
    const offset = initialSelection?.offset ?? 0;
    const index = selectionIndex(offset, matches.length);
    select(index);
    if (initialSelection?.confirmedId !== undefined && !consumed.current) {
      consumed.current = true;
      const confirmed = matches.find(({ id }) => id === initialSelection.confirmedId);
      if (confirmed) choose(confirmed);
    }
  }, [open]);

  function handleKeyDown(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.defaultPrevented) return;
    if (event.key === 'Tab') {
      event.preventDefault();
      inputRef.current?.focus();
      return;
    }
    if (composingRef.current || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;

    switch (event.key) {
      case 'ArrowDown':
      case 'ArrowUp': {
        event.preventDefault();
        const direction = event.key === 'ArrowDown' ? 1 : -1;
        if (matches.length) select((activeIndex + direction + matches.length) % matches.length);
        break;
      }
      case 'PageDown':
      case 'PageUp': {
        event.preventDefault();
        const list = event.currentTarget.querySelector<HTMLElement>('[role="listbox"]');
        const row = list?.querySelector<HTMLElement>('[role="option"]');
        const page = list && row && row.offsetHeight > 0 ? Math.max(1, Math.floor(list.clientHeight / row.offsetHeight) - 1) : 1;
        select(Math.max(0, Math.min(matches.length - 1, activeIndex + (event.key === 'PageDown' ? page : -page))));
        break;
      }
      case 'Enter':
        event.preventDefault();
        if (active) choose(active);
        break;
      case 'Escape':
        event.preventDefault();
        event.stopPropagation();
        onClose();
        break;
    }
  }

  if (!open) return null;

  return (
    <dialog
      ref={dialogRef}
      className="command-palette"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      data-command-palette="true"
      data-term-skip="true"
      onKeyDown={handleKeyDown}
      onCancel={(event) => {
        event.preventDefault();
        event.stopPropagation();
        if (!composingRef.current) onClose();
      }}
      onClick={(event) => { if (clickedBackdrop(event)) onClose(); }}
    >
      <div
        className="command-palette__panel"
        onMouseDown={(event) => {
          if (event.target !== inputRef.current) event.preventDefault();
        }}
      >
        <div className="command-palette__header">
          <h2 className="command-palette__title" id={titleId}>{copy.open}</h2>
          <input
            ref={inputRef}
            className="command-palette__input"
            data-palette-input="true"
            role="combobox"
            autoComplete="off"
            spellCheck={false}
            aria-label={copy.placeholder}
            aria-autocomplete="list"
            aria-expanded={matches.length > 0 ? 'true' : 'false'}
            aria-controls={listId}
            aria-activedescendant={active ? optionId(id, active) : undefined}
            placeholder={copy.placeholder}
            value={query}
            onCompositionStart={() => { composingRef.current = true; }}
            onCompositionEnd={() => { composingRef.current = false; }}
            onBlur={() => {
              if (dialogRef.current?.open) inputRef.current?.focus();
            }}
            onChange={(event) => {
              setQuery(event.currentTarget.value);
              setSelection({ index: 0 });
            }}
          />
        </div>
        <PaletteResults id={id} locale={locale} matches={matches} active={active} query={query} choose={choose} point={(command) => select(matches.indexOf(command))} />
      </div>
    </dialog>
  );
}
