/**
 * 顶层用 useExclusiveOverlay，子层用 useChildOverlay(id, open, onClose, trigger)。
 * 回调同步返回 false 拒绝关闭，卸载只注销自身。内层控件先消费按键，
 * 对话框在 React 冒泡阶段转交 handleOverlayEscape，其他层由 document 冒泡兜底。
 */
import { useLayoutEffect, useRef } from 'react';
import { openDialog } from './topLayerHost';

type Close = () => void | boolean;
type Kind = 'exclusive' | 'route' | 'child' | 'assistant' | 'background';
interface Layer {
  id: string;
  kind: Kind;
  close: Close;
  trigger?: HTMLElement | null;
  region?: HTMLElement | null;
  closing?: boolean;
}
const layers: Layer[] = [];
let registerSeq = 0;
let disconnect: (() => void) | undefined;
let pressed: EventTarget | null = null;
const press = (event: Event) => { pressed = event.target; };

/** 从里面按下、拖到外面松手，浏览器也会发一次落在遮罩上的点击，那不是要关。 */
export function clickedBackdrop({ target, currentTarget }: { target: EventTarget; currentTarget: EventTarget }) {
  return target === currentTarget && (!pressed || pressed === currentTarget);
}

/** 按在浮在窗口上面的提示上。提示不接鼠标时，浏览器报的是后面的遮罩。 */
export function pressedAbove() {
  pressed = document.body;
}

export function hasActiveOverlay() {
  return layers.length > 0;
}

function remove(layer: Layer) {
  const index = layers.indexOf(layer);
  if (index < 0) return;
  layers.splice(index, 1);
  if (!layers.length) disconnect?.();
  if (index !== layers.length || !layer.trigger) return;
  const { trigger, region } = layer;
  const seq = registerSeq;
  queueMicrotask(() => {
    if (registerSeq !== seq || layers.length > index) return;
    if (trigger.isConnected && !trigger.closest?.('[hidden],dialog:not([open]),[inert]')) {
      trigger.focus?.({ preventScroll: true });
    } else if (region?.isConnected) {
      if (!region.hasAttribute('tabindex')) region.tabIndex = -1;
      region.focus({ preventScroll: true });
    }
  });
}

function dismiss(layer: Layer) {
  if (layer.closing) return false;
  layer.closing = true;
  try {
    if (layer.close() === false) return false;
    remove(layer);
    return true;
  } finally {
    layer.closing = false;
  }
}

export function closeActiveOverlay(exceptId?: string) {
  const top = layers.at(-1);
  if (top && top.id !== exceptId) dismiss(top);
}

function drain(kinds: Kind[]) {
  for (const layer of [...layers].reverse()) {
    if (kinds.includes(layer.kind) && layers.includes(layer) && !dismiss(layer)) return false;
  }
  return true;
}

export function closeAllOverlays() {
  drain(['child', 'exclusive', 'route']);
}

function routePath() {
  const location = globalThis.window?.location;
  return (location?.pathname ?? '') + (location?.hash ?? '').split('?')[0];
}

function listen(doc: Document) {
  const win = globalThis.window;
  // pushState / replaceState 不触发 hashchange。
  const navigation = (win as (Window & { navigation?: EventTarget }) | undefined)?.navigation;
  let path = routePath();
  function navigate() {
    const next = routePath();
    if (next === path) return;
    path = next;
    // 路由宿主由 React 卸载，调用它的关闭回调会多执行一次 history.back()。
    drain(['child', 'exclusive']);
  }
  function guard(event: KeyboardEvent) {
    if (event.key !== 'Escape' || event.defaultPrevented || !topForEscape()) return;
    if (event.repeat || event.isComposing || event.keyCode === 229) consume(event);
  }
  doc.addEventListener('keydown', guard, true);
  doc.addEventListener('keydown', handleOverlayEscape);
  doc.addEventListener('cancel', cancel, true);
  doc.addEventListener('pointerdown', press, true);
  navigation?.addEventListener('currententrychange', navigate);
  win?.addEventListener?.('popstate', navigate);
  win?.addEventListener?.('hashchange', navigate);
  disconnect = () => {
    doc.removeEventListener('keydown', guard, true);
    doc.removeEventListener('keydown', handleOverlayEscape);
    doc.removeEventListener('cancel', cancel, true);
    doc.removeEventListener('pointerdown', press, true);
    pressed = null;
    navigation?.removeEventListener('currententrychange', navigate);
    win?.removeEventListener?.('popstate', navigate);
    win?.removeEventListener?.('hashchange', navigate);
    disconnect = undefined;
  };
}

function register(id: string, kind: Kind, close: Close, trigger?: HTMLElement | null) {
  const current = layers.find(layer => layer.id === id);
  if (current) {
    current.close = close;
    return current;
  }
  const doc = globalThis.document;
  const opener = trigger === undefined ? doc?.activeElement as HTMLElement | null : trigger;
  const region = opener?.closest?.<HTMLElement>('dialog, [role="region"], section, main, nav, aside');
  const exclusive = kind === 'exclusive' || kind === 'route';
  if (exclusive && !drain(['child', 'exclusive', 'route'])) return;
  const layer = { id, kind, close, trigger: opener, region };
  // 非模态抽屉和导览让位于原生对话框，助手随宿主迁移。
  const above = layers.findIndex(item => kind === 'background' ? item.kind !== 'background'
    : exclusive && item.kind === 'assistant');
  layers.splice(above < 0 ? layers.length : above, 0, layer);
  registerSeq += 1;
  if (!disconnect && typeof doc?.addEventListener === 'function') listen(doc);
  return layer;
}

export function openExclusiveOverlay(id: string, close: Close) {
  return !!register(id, 'exclusive', close);
}

export function openChildOverlay(id: string, close: Close, trigger?: HTMLElement | null) {
  const layer = register(id, 'child', close, trigger);
  return () => { if (layer?.close === close) remove(layer); };
}

export function reconcileDialogClose(id: string) {
  const layer = layers.find(item => item.id === id);
  return !layer || dismiss(layer);
}

function topForEscape() {
  const top = layers.at(-1);
  if (top?.kind === 'background' && document.querySelector?.('dialog[open]')) return;
  return top;
}

let handled = false;
function consume(event: Pick<Event, 'preventDefault' | 'stopPropagation'>) {
  event.preventDefault();
  event.stopPropagation?.();
  handled = true;
  queueMicrotask(() => { handled = false; });
}

function cancel(event: Event) {
  const top = topForEscape();
  if (!top || event.defaultPrevented) return;
  const duplicate = handled;
  consume(event);
  if (!duplicate) dismiss(top);
}

export function handleOverlayEscape(event: KeyboardEvent | React.KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented) return;
  const top = topForEscape();
  const key = 'nativeEvent' in event ? event.nativeEvent : event;
  if (!top || key.repeat || key.isComposing || key.keyCode === 229) return;
  const dialog = top.kind === 'assistant' && openDialog(document);
  if (dialog) {
    event.preventDefault();
    event.stopPropagation?.();
    dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
    return;
  }
  consume(event);
  dismiss(top);
}

export function useOverlay(id: string, open: boolean, onClose: Close, kind: Kind, trigger?: HTMLElement | null) {
  const latest = useRef(onClose);
  latest.current = onClose;
  const accepted = useRef(false);
  useLayoutEffect(() => {
    if (!open) return;
    const close = () => latest.current();
    const layer = register(id, kind, close, trigger);
    accepted.current = !!layer;
    if (!layer) { close(); return; }
    return () => {
      accepted.current = false;
      if (layer.close === close) remove(layer);
    };
  }, [id, open, kind, trigger]);
  return accepted;
}

export function useExclusiveOverlay(id: string, open: boolean, onClose: Close) {
  return useOverlay(id, open, onClose, 'exclusive');
}

export function useChildOverlay(id: string, open: boolean, onClose: Close, trigger?: HTMLElement | null) {
  return useOverlay(id, open, onClose, 'child', trigger);
}
