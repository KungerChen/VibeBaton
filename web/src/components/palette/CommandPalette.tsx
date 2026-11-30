import './CommandPalette.css';
import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { useExclusiveOverlay } from '../../lib/overlay';
import { matchPaletteCommands } from './matcher';
import { buildTermCommands, type PaletteCommand, type PaletteGroup } from './registry';
import { PALETTE_OVERLAY_ID } from './shortcut';

export interface CommandPaletteProps {
  open: boolean;
  exclusive?: boolean;
  locale: Locale;
  commands: readonly PaletteCommand[];
  onOpenTerm?(termId: string): void;
  onClose(): void;
}

function isInsideClosedDialog(node: Node | null | undefined): boolean {
  let cur: Node | null | undefined = node;
  while (cur) {
    if (cur.nodeType === 1 && (cur as Element).tagName === 'DIALOG' && !(cur as HTMLDialogElement).open) return true;
    cur = cur.parentNode;
  }
  return false;
}

function findOpenDialog(node: Node | null | undefined, except: HTMLDialogElement): HTMLDialogElement | null {
  if (!node) return null;
  if (node.nodeType === 1) {
    const el = node as HTMLElement;
    if (el === except || el.hasAttribute('hidden')) return null;
    if (el.tagName === 'DIALOG' && (el as HTMLDialogElement).open) return el as HTMLDialogElement;
  }
  for (const child of node.childNodes) {
    if (child.nodeType === 1) {
      const found = findOpenDialog(child, except);
      if (found) return found;
    }
  }
  return null;
}

function findDialogFocusable(root: Node, currentPageOnly: boolean): HTMLElement | null {
  if (root.nodeType === 1) {
    const el = root as HTMLElement;
    if (el.hasAttribute('hidden')) return null;
    const disabled = (el as HTMLButtonElement).disabled === true || el.hasAttribute('disabled');
    if (!disabled) {
      if (currentPageOnly && el.tagName === 'BUTTON' && el.getAttribute('aria-current') === 'page') return el;
      if (!currentPageOnly && (el.tagName === 'BUTTON' || el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA')) return el;
    }
  }
  for (const child of root.childNodes) {
    if (child.nodeType === 1) {
      const found = findDialogFocusable(child, currentPageOnly);
      if (found) return found;
    }
  }
  return null;
}

function findVisibleTrigger(node: Node | null | undefined): HTMLElement | null {
  if (!node) return null;
  if (node.nodeType === 1) {
    const el = node as HTMLElement;
    if (el.hasAttribute('hidden')) return null;
    if (el.getAttribute('data-palette-trigger') === 'true') return el;
  }
  for (const child of node.childNodes) {
    if (child.nodeType === 1) {
      const found = findVisibleTrigger(child);
      if (found) return found;
    }
  }
  return null;
}

function findDockTab(node: Node | null | undefined, tab: string): HTMLElement | null {
  if (!node) return null;
  if (node.nodeType === 1) {
    const el = node as HTMLElement;
    if (el.hasAttribute('hidden')) return null;
    if (el.tagName === 'BUTTON' && el.getAttribute('role') === 'tab' && el.getAttribute('data-tab') === tab) return el;
  }
  for (const child of node.childNodes) {
    if (child.nodeType === 1) {
      const found = findDockTab(child, tab);
      if (found) return found;
    }
  }
  return null;
}

export function CommandPalette({ open, exclusive = true, locale, commands, onClose, onOpenTerm }: CommandPaletteProps) {
  const copy = MESSAGES[locale].palette;
  const id = useId();
  const titleId = `${id}-title`;
  const listId = `${id}-results`;
  const dialogRef = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const activeOptionRef = useRef<HTMLDivElement>(null);
  const composingRef = useRef(false);
  const choseCommandRef = useRef<PaletteCommand | null>(null);
  const [query, setQuery] = useState('');
  const [selectedIndex, setSelectedIndex] = useState(0);
  const allCommands = open && onOpenTerm && query.trim() ? [...commands, ...buildTermCommands(query, onOpenTerm, locale)] : commands;
  const matches = open ? matchPaletteCommands(allCommands, query) : [];
  const activeIndex = Math.min(selectedIndex, matches.length - 1);
  const active = matches[activeIndex];
  const optionId = (command: PaletteCommand) => `${id}-option-${encodeURIComponent(command.id)}`;

  useExclusiveOverlay(PALETTE_OVERLAY_ID, open && exclusive, onClose);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!open || !dialog) return;
    const doc = dialog.ownerDocument;
    const prevActive = doc.activeElement as HTMLElement | null;
    composingRef.current = false;
    choseCommandRef.current = null;
    setQuery('');
    setSelectedIndex(0);
    if (!dialog.open) dialog.showModal();
    inputRef.current?.focus();
    return () => {
      const chose = choseCommandRef.current;
      choseCommandRef.current = null;
      if (dialog.open) dialog.close();
      const openDialog = findOpenDialog(doc.body, dialog);
      const canRestore = Boolean(
        prevActive
        && prevActive.isConnected
        && prevActive.closest?.('[hidden]') === null
        && !isInsideClosedDialog(prevActive)
        && (!openDialog || openDialog.contains(prevActive))
        && typeof prevActive.focus === 'function',
      );
      if (chose?.id.startsWith('dock.')) {
        findDockTab(doc.body, chose.id.slice('dock.'.length))?.focus?.();
      } else if (chose && (chose.id === 'nav.glossary' || chose.group === 'terms' || chose.id.startsWith('settings.'))) {
        // Leave focus to the newly opened or switched modal dialog (GlossaryDrawer / SettingsCentre).
      } else if (chose && chose.group !== 'switches') {
        // Stage/run navigation unmounts outgoing stage controls asynchronously; anchor focus on the persistent header trigger.
        const trigger = findVisibleTrigger(doc.body);
        if (trigger && (!openDialog || openDialog.contains(trigger))) trigger.focus();
        else if (canRestore && prevActive) prevActive.focus();
      } else if (canRestore && prevActive) {
        prevActive.focus();
      }
      const afterActive = doc.activeElement as HTMLElement | null;
      const validAfter = Boolean(
        afterActive
        && afterActive !== doc.body
        && afterActive.isConnected
        && afterActive.closest?.('[hidden]') === null
        && !isInsideClosedDialog(afterActive)
        && (!openDialog || openDialog.contains(afterActive)),
      );
      if (!validAfter) {
        if (openDialog) {
          (findDialogFocusable(openDialog, true) ?? findDialogFocusable(openDialog, false))?.focus?.();
        } else {
          findVisibleTrigger(doc.body)?.focus?.();
        }
      }
    };
  }, [open]);

  useEffect(() => {
    activeOptionRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [open, active?.id, query]);

  function choose(command: PaletteCommand) {
    choseCommandRef.current = command;
    onClose();
    command.run();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.defaultPrevented) return;
    if (event.key === 'Tab') {
      event.preventDefault();
      inputRef.current?.focus();
      return;
    }
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;

    switch (event.key) {
      case 'ArrowDown':
      case 'ArrowUp': {
        event.preventDefault();
        const direction = event.key === 'ArrowDown' ? 1 : -1;
        if (matches.length) setSelectedIndex((activeIndex + direction + matches.length) % matches.length);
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

  const groups: { group: PaletteGroup; items: PaletteCommand[] }[] = [];
  for (const command of matches) {
    const last = groups.at(-1);
    if (last?.group === command.group) last.items.push(command);
    else groups.push({ group: command.group, items: [command] });
  }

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
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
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
            aria-activedescendant={active ? optionId(active) : undefined}
            placeholder={copy.placeholder}
            value={query}
            onCompositionStart={() => { composingRef.current = true; }}
            onCompositionEnd={() => { composingRef.current = false; }}
            onBlur={() => {
              if (dialogRef.current?.open) inputRef.current?.focus();
            }}
            onChange={(event) => {
              setQuery(event.currentTarget.value);
              setSelectedIndex(0);
            }}
          />
        </div>
        <div className="command-palette__list" role="listbox" id={listId} aria-label={copy.results}>
          {groups.map(({ group, items }, index) => {
            const headingId = `${id}-group-${index}`;
            return (
              <div key={headingId} className="command-palette__group" role="group" aria-labelledby={headingId} data-palette-group={group}>
                <div className="command-palette__heading" id={headingId}>{copy.groups[group]}</div>
                {items.map((command) => {
                  const selected = command === active;
                  return (
                    <div
                      key={command.id}
                      ref={selected ? activeOptionRef : undefined}
                      id={optionId(command)}
                      className="command-palette__option"
                      role="option"
                      aria-selected={selected}
                      data-palette-option={command.id}
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => choose(command)}
                    >
                      {command.mono
                        ? <code className="command-palette__label command-palette__code" data-palette-code="true">{command.label[locale]}</code>
                        : <span className="command-palette__label">{command.label[locale]}</span>}
                      {command.value && <span className="command-palette__value" data-palette-value="true">{command.value[locale]}</span>}
                      {command.shortcut && <kbd className="command-palette__shortcut" data-palette-shortcut="true">{command.shortcut}</kbd>}
                      {command.description && <span className="command-palette__meta" data-palette-meta="true">{command.description[locale]}</span>}
                    </div>
                  );
                })}
              </div>
            );
          })}
        </div>
        {!matches.length && <p className="command-palette__empty" role="status" data-palette-empty="true">{copy.empty}</p>}
      </div>
    </dialog>
  );
}
