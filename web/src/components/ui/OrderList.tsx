import { Accessibility, AutoScroller, Feedback } from '@dnd-kit/dom';
import { DragDropProvider, KeyboardSensor, PointerSensor, type DragDropManager } from '@dnd-kit/react';
import { isSortable, useSortable } from '@dnd-kit/react/sortable';
import { GripVertical } from 'lucide-react';
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { flushSync } from 'react-dom';
import { useI18n } from '../../i18n';
import { useReducedMotion } from '../../lib/motion';
import { useChildOverlay } from '../../lib/overlay';
import type { ToastOptions } from '../types';
import { Button } from './button';

export interface OrderListProps {
  /** Names the list for screen readers. */
  label: string;
  /** The rows in their order; two of them may read the same. */
  items: readonly string[];
  /** What the first row is, and what every other row is. */
  ranks?: readonly [first: string, other: string];
  /**
   * Takes the new order. While a returned promise is pending the rows stay where they were dropped; then `items` decide
   * again, so a failed save puts them back.
   */
  onChange(order: string[], from: number, to: number): Promise<unknown> | void;
  /** Hears how that promise ended. The messages are here because the launch page would load them with the first screen. */
  onToast?(message: string, kind?: 'ok' | 'err', options?: ToastOptions): void;
  /** The targets on file are not the ones in `items` any more, so the owner has to read them again. */
  onStale?(): void;
  /** Stands in for the list when this file cannot be loaded. */
  children?: ReactNode;
}

const COPY = {
  en: {
    help: 'Press Space or Enter to pick up, use the arrow keys to move, press Space or Enter again to drop, or Escape to cancel.',
    handle: 'sortable item',
    drag: (name: string) => `Drag ${name}`,
    lifted: (name: string, place: number, total: number) => `Picked up ${name}, position ${place} of ${total}`,
    moved: (place: number, total: number) => `Position ${place} of ${total}`,
    dropped: (name: string, place: number) => `Dropped ${name} at position ${place}`,
    canceled: (name: string, place: number) => `Canceled, ${name} stays at position ${place}`,
    saved: 'Fallback order saved to the project settings',
    failed: (reason: string) => `Fallback order not saved: ${reason}`,
    stale: 'Fallback order not saved. The fallback models in baton.toml have changed and were read again.',
  },
  zh: {
    help: '按空格或回车抓起，用方向键移动，再按一次放下，按 Esc 取消',
    handle: '可排序项',
    drag: (name: string) => `拖动 ${name}`,
    lifted: (name: string, place: number, total: number) => `已抓起 ${name}，第 ${place} 位，共 ${total} 位`,
    moved: (place: number, total: number) => `第 ${place} 位，共 ${total} 位`,
    dropped: (name: string, place: number) => `已放下 ${name}，第 ${place} 位`,
    canceled: (name: string, place: number) => `已取消，${name} 仍在第 ${place} 位`,
    saved: '备用顺序已保存到项目设置',
    failed: (reason: string) => `备用顺序未保存：${reason}`,
    stale: '备用顺序未保存，baton.toml 中的备用模型已变更，已重新读取',
  },
};

// The handle does nothing but drag, so a finger needs no long press on it either.
const SENSORS = [PointerSensor.configure({ activationConstraints: () => undefined }), KeyboardSensor];
// Not null: the library gives the focus back to the handle once this animation is over.
const STILL = Feedback.configure({ dropAnimation: { duration: 0 }, keyboardTransition: null });
// Its announcements sit at the end of the page, where an open dialog silences them. Scrolling along the edges of a pane
// is for long lists: it would carry a list of a few rows out of sight.
const UNFIT: readonly unknown[] = [Accessibility, AutoScroller];

function Row({ id, index, text, ranks, help, still, disabled }: {
  id: string; index: number; text: string; ranks: OrderListProps['ranks']; help: string; still: boolean; disabled: boolean;
}) {
  const copy = COPY[useI18n().locale];
  const { ref, handleRef, isDragSource } = useSortable({ id, index, disabled, transition: still ? { duration: 0 } : undefined });
  return (
    <li ref={ref} className={`group flex min-h-7 min-w-0 items-center gap-1.5 rounded-sm ${
      isDragSource ? 'bg-card shadow-(--shadow-sm) outline outline-border-strong' : ''}`}>
      <Button ref={handleRef} variant="ghost" size="icon-sm" className="cursor-grab touch-none" aria-label={copy.drag(text)}
        aria-roledescription={copy.handle} aria-describedby={help} aria-pressed={isDragSource}>
        <GripVertical size={14} aria-hidden="true" />
      </Button>
      {/* Rows change places in the page while they are dragged, so CSS picks the rank by position at once. */}
      {ranks?.map((rank, other) => (
        <span key={rank} className={`shrink-0 text-muted-foreground ${other ? 'group-first:hidden' : 'group-not-first:hidden'}`}>{rank}</span>
      ))}
      <span className="order-list__text min-w-0 flex-1 wrap-anywhere">{text}</span>
    </li>
  );
}

/** Rows that change places by their handle, with a mouse, a finger or the keyboard. Loads apart from the first screen. */
export default function OrderList({ label, items, ranks, onChange, onToast, onStale }: OrderListProps) {
  const copy = COPY[useI18n().locale];
  const still = useReducedMotion();
  const help = useId();
  const [spoken, setSpoken] = useState('');
  const [drag, setDrag] = useState<DragDropManager | null>(null);
  const held = useRef<{ index: number; focus: HTMLElement | null; byKey?: boolean }>({ index: 0, focus: null });
  // Escape puts the row back. The dialog around the list would otherwise take the key and close.
  useChildOverlay(help, drag !== null, () => { drag?.actions.stop({ canceled: true }); }, null);
  // A row picked up with the keyboard is put down before a click elsewhere, which may be on Save. It lands without its
  // animation: after that the library would take the focus back from where the click put it.
  useEffect(() => {
    if (!drag || !held.current.byKey) return;
    const drop = () => {
      const feedback = drag.registry?.plugins.get(Feedback);
      if (feedback) feedback.dropAnimation = null;
      drag.actions.stop({ canceled: false });
    };
    document.addEventListener('pointerdown', drop, true);
    return () => document.removeEventListener('pointerdown', drop, true);
  }, [drag]);
  const [saving, setSaving] = useState<string[] | null>(null);
  const shown = saving ?? items;
  // Rows that read the same take their ids along. Told apart by position alone, they would swap them in a drag, and React
  // would then move another row than the library did.
  const [dropped, setDropped] = useState<{ order: readonly string[]; ids: readonly string[] } | null>(null);
  const ids = dropped?.order.join('\n') === shown.join('\n') ? dropped!.ids
    : shown.map((text, index) => `${shown.slice(0, index).filter((other) => other === text).length} ${text}`);
  const rows = shown.map((text, index) => ({ text, id: ids[index] }));
  const nameOf = (id: unknown) => rows.find((row) => row.id === id)?.text ?? '';
  return (
    // Positioned, so the visually hidden message below stays in the list and cannot stretch the dialog around it. With the
    // first row at the edge of the pane the browser would scroll after it whenever it makes way.
    <div className="order-list relative min-w-0 [overflow-anchor:none]">
      <DragDropProvider
        sensors={SENSORS}
        plugins={(defaults) => [...defaults.filter((plugin) => !UNFIT.includes(plugin)), ...(still ? [STILL] : [])]}
        onDragStart={({ operation: { source, activatorEvent } }, manager) => {
          setDrag(manager);
          const feedback = manager.registry?.plugins.get(Feedback);
          if (feedback) feedback.dropAnimation = undefined;
          if (!isSortable(source)) return;
          held.current = { index: source.index, focus: document.activeElement as HTMLElement | null, byKey: activatorEvent?.type === 'keydown' };
          setSpoken(copy.lifted(nameOf(source.id), source.index + 1, rows.length));
        }}
        onDragOver={({ operation: { source, target } }) => {
          // The row is moved first, then becomes its own target. Only then is its index the new one.
          if (!isSortable(source) || target?.id !== source.id || source.index === held.current.index) return;
          held.current.index = source.index;
          setSpoken(copy.moved(source.index + 1, rows.length));
          // Moving a row in the page takes the focus off its handle, and a screen reader then keeps the arrow keys to itself.
          requestAnimationFrame(() => held.current.focus?.focus({ preventScroll: true }));
        }}
        onDragEnd={({ canceled, operation: { source } }) => {
          setDrag(null);
          if (!isSortable(source)) return;
          const { initialIndex: from, index: to } = source;
          setSpoken(canceled ? copy.canceled(nameOf(source.id), from + 1) : copy.dropped(nameOf(source.id), to + 1));
          if (canceled || from === to) return;
          const [order, moved] = [shown, ids].map((list) => {
            const next = [...list];
            next.splice(to, 0, ...next.splice(from, 1));
            return next;
          });
          setDropped({ order, ids: moved });
          const saved = onChange(order, from, to);
          if (!saved) return;
          // The rows have already moved. React has to know before the answer, or it could not move them back.
          flushSync(() => setSaving(order));
          // One toast per list: a later success takes the place of a failure.
          const id = `order-${label}`;
          void saved.then(
            () => onToast?.(copy.saved, 'ok', { id }),
            (error: { code?: string; message: string }) => {
              const stale = error.code === 'ROLE_CHANGED';
              if (stale) onStale?.();
              onToast?.(stale ? copy.stale : copy.failed(error.message), 'err', { id });
            },
          ).finally(() => setSaving((current) => (current === order ? null : current)));
        }}
      >
        <ol aria-label={label} className="grid">
          {/* If the save fails the rows go back, so a row taken before the answer would land in the wrong place. */}
          {rows.map(({ id, text }, index) => <Row key={id} {...{ id, index, text, ranks, help, still }} disabled={saving !== null} />)}
        </ol>
      </DragDropProvider>
      <p id={help} hidden>{copy.help}</p>
      <p className="sr-only" role="status">{spoken}</p>
    </div>
  );
}
