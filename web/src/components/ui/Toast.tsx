import './ui.css';
import { createPortal } from 'react-dom';
import { mountTopLayerHost } from '../../lib/topLayerHost';
import { CircleAlert, CircleCheck, X } from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import type { ToastHostProps, ToastItem, ToastOptions } from '../types';
import { Button } from './button';

/** 错误要手动关闭，只留最近几条，免得盖住页面。 */
const MAX_ERRORS = 3;

export function useToasts(): {
  toasts: readonly ToastItem[];
  push(message: string, kind?: ToastItem['kind'], options?: ToastOptions): ToastItem['id'];
  dismiss(id: ToastItem['id']): void;
} {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextId = useRef(0);

  const push = useCallback((message: string, kind: ToastItem['kind'] = 'ok', options?: ToastOptions) => {
    const toast: ToastItem = { id: nextId.current++, message, kind, ...options };
    setToasts((current) => {
      // 带操作的各管各的。其余内容相同的换成新的一条（新 id），读屏会再念一次，界面上不重复堆叠。
      const next = current.filter((item) => item.id === toast.id ? message
        : item.action || toast.action || item.message !== message || item.detail !== toast.detail || item.kind !== kind);
      const at = next.findIndex((item) => item.id === toast.id);
      if (message) next[at < 0 ? next.length : at] = toast;
      let errors = next.filter((item) => item.kind === 'err').length;
      return next.filter((item) => item === toast || item.kind !== 'err' || errors-- <= MAX_ERRORS);
    });
    return toast.id;
  }, []);

  const dismiss = useCallback((id: ToastItem['id']) => {
    setToasts((current) => current.filter((item) => item.id !== id));
  }, []);

  return { toasts, push, dismiss };
}

export function ToastHost(props: ToastHostProps) {
  const [host] = useState(() => typeof document === 'undefined' ? null : document.createElement('div'));
  const home = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!host || !home.current?.parentNode) return;
    if (host.style) host.style.display = 'contents';
    return mountTopLayerHost(host, home.current.parentNode);
  }, [host]);
  const [List, setList] = useState(() => ToastList);
  useEffect(() => {
    // 页面打开就取，不等第一条提示：Studio 停了就取不到，而那时要显示的正是「连接失败」。
    // 取不到，或者没有 sonner 要用的指针事件，就一直用朴素列表。
    if (typeof PointerEvent !== 'undefined') import('./Toaster').then((loaded) => setList(() => loaded.default), () => {});
  }, []);
  const content = <List {...props} />;
  return host ? <><div ref={home} hidden />{createPortal(content, host)}</> : content;
}

/** sonner 没到时的样子。没有计时，所以每条都能关。 */
function ToastList({ toasts, onDismiss }: ToastHostProps) {
  const { messages } = useI18n();
  useEffect(() => {
    for (const { id } of toasts.filter(({ kind }) => kind !== 'err').slice(0, -3)) onDismiss?.(id);
  }, [toasts, onDismiss]);
  return (
    <div className="toast-host" aria-live="polite" aria-relevant="additions">
      {toasts.map(({ id, message, kind, detail, action }) => {
        const Icon = kind === 'ok' ? CircleCheck : CircleAlert;

        return (
          <div className={`toast-host__item toast-host__item--${kind}`} key={id + kind} role={kind === 'err' ? 'alert' : undefined}>
            <Icon className="toast-host__icon" size={16} aria-hidden="true" />
            <span className="toast-host__message">{message}{detail && <small>{detail}</small>}</span>
            {action && <Button size="sm" onClick={() => { onDismiss?.(id); action.run(); }}>{action.label}</Button>}
            {onDismiss && (
              <Button variant="ghost" size="icon-sm" className="toast-host__close"
                aria-label={messages.toasts.dismiss} onClick={() => onDismiss(id)}>
                <X size={14} aria-hidden="true" />
              </Button>
            )}
          </div>
        );
      })}
    </div>
  );
}
