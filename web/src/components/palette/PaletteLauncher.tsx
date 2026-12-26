import './CommandPalette.css';
import { lazy, Suspense, useEffect, useId, useLayoutEffect, useRef, useState, type ComponentType } from 'react';
import { cachedGlossary, type GlossaryEntry } from '../../data/glossary';
import { MESSAGES } from '../../i18n/messages';
import { clickedBackdrop, useOverlay } from '../../lib/overlay';
import type { CommandPaletteProps } from './CommandPalette';
import { matchPaletteCommands } from './matcher';
import { buildTermCommands, type PaletteCommand, type PaletteGroup } from './registry';
import { PALETTE_OVERLAY_ID } from './shortcut';

const CommandPalette = lazy(() => import('./CommandPalette').then(({ CommandPalette }) => ({ default: CommandPalette })));
type Props = Omit<CommandPaletteProps, 'open' | 'initialQuery' | 'initialSelection'>;
const start = { offset: 0, confirmedId: undefined as string | undefined };

export function paletteMatches(
  { commands, onOpenTerm, locale, glossaryEntries }: Pick<Props, 'commands' | 'onOpenTerm' | 'locale'> & { glossaryEntries?: readonly GlossaryEntry[] | null },
  query: string,
) {
  const all = onOpenTerm && query.trim()
    ? [...commands, ...buildTermCommands(query, onOpenTerm, locale, glossaryEntries)]
    : commands;
  return matchPaletteCommands(all, query);
}

export function selectionIndex(offset: number, count: number) {
  return count ? ((offset % count) + count) % count : 0;
}

export function PaletteLauncher({ content: Panel = CommandPalette, ...props }: Props & { content?: ComponentType<CommandPaletteProps> }) {
  const [draft, setDraft] = useState({ query: '', ...start });
  function queueKey(key: string) {
    setDraft((prev) => {
      if (prev.confirmedId !== undefined) return prev;
      const matches = paletteMatches({ ...props, glossaryEntries: cachedGlossary() }, prev.query);
      if (!matches.length) return prev;
      if (key === 'Enter') {
        const selected = matches[selectionIndex(prev.offset, matches.length)];
        return { ...prev, confirmedId: selected.id };
      }
      return { ...prev, offset: prev.offset + (key === 'ArrowDown' ? 1 : -1) };
    });
  }
  return (
    <Suspense fallback={
      <QuickNavigation {...props} {...draft} onQuery={(query) => setDraft({ query, ...start })} onKey={queueKey} />
    }>
      <Panel {...props} open initialQuery={draft.query} initialSelection={draft} />
    </Suspense>
  );
}

type Results = {
  locale: Props['locale'];
  matches: PaletteCommand[];
  active: PaletteCommand | undefined;
  query: string;
};

// Take focus immediately so typing during a cold import never edits the underlying draft.
function QuickNavigation({ query, offset, confirmedId, onQuery, onKey, ...props }: Props & typeof start & {
  query: string;
  onQuery(text: string): void;
  onKey(key: string): void;
}) {
  const { locale, exclusive, onClose } = props;
  const matches = paletteMatches({ ...props, glossaryEntries: cachedGlossary() }, query);
  const active = confirmedId === undefined
    ? matches[selectionIndex(offset, matches.length)]
    : matches.find(({ id }) => id === confirmedId);
  const id = useId();
  const { dialogRef, inputRef, composingRef, choose } = usePaletteDialog(true, exclusive !== false, onClose);
  const copy = MESSAGES[locale].palette;
  const clicked = useRef(false);
  function clickOnce(command: PaletteCommand) {
    if (confirmedId !== undefined || clicked.current) return;
    clicked.current = true;
    choose(command);
  }
  return (
    <dialog ref={dialogRef} className="command-palette" role="dialog" aria-modal="true" data-command-palette="true" data-term-skip="true"
      aria-label={copy.open} aria-busy="true" onCancel={(event) => {
        event.preventDefault();
        event.stopPropagation();
        if (!composingRef.current) onClose();
      }}
      onClick={(event) => { if (clickedBackdrop(event)) onClose(); }}>
      <div className="command-palette__panel"
        onMouseDown={(event) => { if (event.target !== inputRef.current) event.preventDefault(); }}>
        <div className="command-palette__header">
          <h2 className="command-palette__title">{copy.open}</h2>
          <input ref={inputRef} className="command-palette__input" aria-label={copy.placeholder}
            data-palette-input="true" role="combobox" autoComplete="off" spellCheck={false}
            aria-autocomplete="list" aria-expanded={matches.length > 0} aria-controls={`${id}-results`}
            aria-activedescendant={active ? optionId(id, active) : undefined}
            placeholder={copy.placeholder} value={query} onChange={(event) => onQuery(event.currentTarget.value)}
            onCompositionStart={() => { composingRef.current = true; }}
            onCompositionEnd={() => { composingRef.current = false; }}
            onBlur={() => {
              if (dialogRef.current?.open) inputRef.current?.focus();
            }}
            onKeyDown={(event) => {
              if (event.defaultPrevented || composingRef.current || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
              if (event.key === 'Tab') { event.preventDefault(); return; }
              if (!['Enter', 'ArrowDown', 'ArrowUp', 'Escape'].includes(event.key)) return;
              event.preventDefault();
              if (event.key === 'Escape') { event.stopPropagation(); onClose(); }
              else onKey(event.key);
            }} />
        </div>
        <PaletteResults id={id} locale={locale} matches={matches} active={active} query={query} choose={clickOnce} />
      </div>
    </dialog>
  );
}

export function optionId(id: string, command: PaletteCommand) {
  return `${id}-option-${encodeURIComponent(command.id)}`;
}

export function PaletteResults({ id, locale, matches, active, query, choose, point }: Results & {
  point?(command: PaletteCommand): void;
  id: string;
  choose(command: PaletteCommand): void;
}) {
  const copy = MESSAGES[locale].palette;
  const listId = `${id}-results`;
  const activeOptionRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    activeOptionRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [active?.id, query]);

  const groups: { group: PaletteGroup; items: PaletteCommand[] }[] = [];
  for (const command of matches) {
    const last = groups.at(-1);
    if (last?.group === command.group) last.items.push(command);
    else groups.push({ group: command.group, items: [command] });
  }

  return (
    <>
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
                    id={optionId(id, command)}
                    className="command-palette__option"
                    role="option"
                    aria-selected={selected}
                    data-palette-option={command.id}
                    onMouseMove={(event) => { if (event.movementX || event.movementY) point?.(command); }}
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
    </>
  );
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

// Both the loading and loaded panels hand focus to the destination after React commits navigation.
export function usePaletteDialog(open: boolean, exclusive: boolean, onClose: () => void) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const composingRef = useRef(false);
  const choseCommandRef = useRef<PaletteCommand | null>(null);
  const accepted = useOverlay(PALETTE_OVERLAY_ID, open, () => {
    if (composingRef.current) return false;
    onClose();
  }, exclusive ? 'exclusive' : 'child', null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!accepted.current || !open || !dialog) return;
    const doc = dialog.ownerDocument;
    const prevActive = doc.activeElement as HTMLElement | null;
    composingRef.current = false;
    choseCommandRef.current = null;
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

  function choose(command: PaletteCommand) {
    choseCommandRef.current = command;
    onClose();
    command.run();
  }

  return { dialogRef, inputRef, composingRef, choose };
}
