import './Term.css';
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { GLOSSARY_INDEX_BY_ID } from '../../data/glossary';
import { useGlossary } from '../../data/useGlossary';
import { useI18n } from '../../i18n';
import { handleOverlayEscape, useOverlay } from '../../lib/overlay';
import { MarkdownInline } from '../ui/MarkdownView';
import { placePopover } from './placement';
import { termCardContent } from './termContent';
import { getKnownTermIds, isTermLensOn, markTermKnown, useTermLensStore } from './termStore';

type Popover = { anchor: HTMLElement; termId: string; activeId: string; level: 'hint' | 'card' };

const closeListeners = new Set<() => void>();

export function closeTermLensPopover() {
  for (const listener of closeListeners) listener();
}

function markAt(target: EventTarget | null) {
  return (target as Element | null)?.closest?.<HTMLElement>('.term-mark[data-term-id]') ?? null;
}

export function TermLensRoot() {
  const { locale, messages } = useI18n();
  const labels = messages.glossary;
  const id = useId();
  const { on, knownTermIds } = useTermLensStore();
  const [open, setOpen] = useState<Popover | null>(null);
  const term = open && GLOSSARY_INDEX_BY_ID[open.activeId];
  const { entries, failed, retry } = useGlossary(on && !!term?.category, term?.category);
  const current = useRef<Popover | null>(null);
  const popover = useRef<HTMLDivElement>(null);
  const focusAfterClose = useRef<HTMLElement | null>(null);
  const show = useCallback((next: Popover | null) => {
    current.current = next;
    setOpen(next);
  }, []);
  const anchor = open?.anchor;
  const level = open?.level;
  useOverlay(id, level === 'card', () => show(null), anchor?.closest('dialog') ? 'child' : 'exclusive', anchor);

  useLayoutEffect(() => {
    if (level !== 'card') return;
    return () => {
      const target = focusAfterClose.current;
      focusAfterClose.current = null;
      if (!target) return;
      queueMicrotask(() => {
        if (!current.current && target.isConnected) target.focus?.({ preventScroll: true });
      });
    };
  }, [level]);

  useLayoutEffect(() => {
    if (open && (!on || knownTermIds.includes(open.termId))) show(null);
  }, [open, on, knownTermIds, show]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    function cancelTimer() { clearTimeout(timer); }
    const closeNow = () => {
      cancelTimer();
      if (current.current) show(null);
    };
    closeListeners.add(closeNow);
    function activate(mark: HTMLElement | null, next: Popover['level']) {
      cancelTimer();
      const termId = mark?.getAttribute('data-term-id');
      if (!mark || !termId || !mark.isConnected || !isTermLensOn() || getKnownTermIds().includes(termId)) return;
      if (current.current?.level === 'card' && current.current.anchor === mark) return;
      show({ anchor: mark, termId, activeId: termId, level: next });
    }
    function over(event: PointerEvent) {
      if (event.pointerType === 'touch' || current.current?.level === 'card') return;
      const mark = markAt(event.target);
      if (!mark || mark.contains(event.relatedTarget as Node | null)) return;
      cancelTimer();
      timer = setTimeout(() => activate(mark, 'hint'), 350);
    }
    function leave(event: PointerEvent | FocusEvent) {
      const mark = markAt(event.target);
      if (!mark || mark.contains(event.relatedTarget as Node | null)) return;
      cancelTimer();
      if (current.current?.level === 'hint' && current.current.anchor === mark) show(null);
    }
    function focus(event: FocusEvent) {
      const mark = markAt(event.target);
      if (mark) activate(mark, 'hint');
    }
    function click(event: MouseEvent) { activate(markAt(event.target), 'card'); }
    function tap(event: PointerEvent) { if (event.pointerType === 'touch') click(event); }
    function outside(event: PointerEvent) {
      cancelTimer();
      const target = event.target as Node;
      if (current.current && !current.current.anchor.contains(target) && !popover.current?.contains(target)) show(null);
    }
    function key(event: KeyboardEvent) {
      const mark = markAt(event.target);
      if (event.key === 'Escape' && current.current?.level === 'hint') {
        cancelTimer();
        show(null);
      } else if (mark && (event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault();
        activate(mark, 'card');
      }
    }

    document.addEventListener('pointerover', over);
    document.addEventListener('pointerout', leave);
    document.addEventListener('pointerleave', leave, true);
    document.addEventListener('focusin', focus);
    document.addEventListener('focusout', leave);
    document.addEventListener('click', click);
    document.addEventListener('pointerup', tap);
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('keydown', key, true);
    return () => {
      closeListeners.delete(closeNow);
      cancelTimer();
      document.removeEventListener('pointerover', over);
      document.removeEventListener('pointerout', leave);
      document.removeEventListener('pointerleave', leave, true);
      document.removeEventListener('focusin', focus);
      document.removeEventListener('focusout', leave);
      document.removeEventListener('click', click);
      document.removeEventListener('pointerup', tap);
      document.removeEventListener('pointerdown', outside, true);
      document.removeEventListener('keydown', key, true);
    };
  }, [show]);

  useLayoutEffect(() => {
    if (!anchor || !level) return;
    const attribute = level === 'hint' ? 'aria-describedby' : 'aria-controls';
    anchor.setAttribute(attribute, id);
    if (level === 'card') popover.current?.focus({ preventScroll: true });
    return () => anchor.removeAttribute(attribute);
  }, [anchor, level, open?.activeId, id]);

  useLayoutEffect(() => {
    const panel = popover.current;
    if (!open || !panel) return;
    const { anchor, termId } = open;
    function position() {
      if (!panel) return;
      if (!anchor.isConnected || anchor.getAttribute('data-term-id') !== termId ||
          anchor.closest('[hidden], dialog:not([open])')) {
        show(null);
        return;
      }
      const box = placePopover(anchor.getBoundingClientRect(), panel.getBoundingClientRect(),
        { width: window.innerWidth, height: window.innerHeight });
      panel.style.top = box.top + 'px';
      panel.style.left = box.left + 'px';
    }
    position();
    if (open.level === 'card') panel.addEventListener('keydown', handleOverlayEscape);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
    const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(position);
    resize?.observe(panel);
    // Follow the anchor only: route changes, closed dialogs and removed marks invalidate the card.
    const observer = typeof MutationObserver === 'undefined' ? null : new MutationObserver(position);
    for (let el: Element | null = anchor; el; el = el.parentElement) {
      observer?.observe(el, { childList: true, attributeFilter: ['hidden', 'open', 'data-term-id'] });
    }
    return () => {
      panel.removeEventListener('keydown', handleOverlayEscape);
      resize?.disconnect();
      observer?.disconnect();
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
    };
  }, [open, locale, show, entries, failed]);

  if (!open || !term || term.id !== open.activeId || !on) return null;
  const content = termCardContent(entries?.find(entry => entry.id === term.id), locale);
  const card = open.level === 'card';
  return createPortal(
    <div ref={popover} id={id} className="term-lens-popover" data-term-popover={open.level}
      role={card ? 'dialog' : 'tooltip'} aria-label={card ? term.term : undefined} tabIndex={card ? -1 : undefined}>
      {card && <strong>{term.term}</strong>}
      {!content && <p role="status">{failed ? labels.loadFailed : labels.loading}
        {failed && card && <button type="button" onClick={retry}>{labels.retry}</button>}</p>}
      {content && <p><MarkdownInline text={content.oneLiner} locale={locale} disableLinks /></p>}
      {card && content && <>
        <dl><dt>{labels.plain}</dt><dd><MarkdownInline text={content.plain} locale={locale} disableLinks /></dd>
          <dt>{labels.pro}</dt><dd><MarkdownInline text={content.pro} locale={locale} disableLinks /></dd></dl>
        <div className="term-lens-related" role="group" aria-label={labels.related}>
          <span>{labels.related}</span>
          {content.related.map((related) => <button type="button" key={related.id}
            onClick={() => show({ ...open, activeId: related.id })}>{related.term}</button>)}
        </div>
        <button type="button" data-term-got-it="true" disabled={knownTermIds.includes(open.activeId)} onClick={() => {
          const { anchor: origin, termId: originId, activeId } = open;
          let target: HTMLElement | null;
          if (activeId !== originId) {
            target = origin;
          } else {
            const dialog = origin.closest?.('dialog, [aria-modal="true"]');
            target = (dialog?.querySelector?.('button:not([disabled])')
              ?? document.querySelector?.('[data-term-lens-toggle]')) as HTMLElement | null;
          }
          focusAfterClose.current = target;
          target?.focus?.({ preventScroll: true });
          markTermKnown(activeId);
          show(null);
        }}>{labels.gotIt}</button>
      </>}
    </div>, open.anchor.closest('[data-term-host]') ?? document.body,
  );
}
