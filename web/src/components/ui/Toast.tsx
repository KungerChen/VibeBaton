import './ui.css';
import { createPortal } from 'react-dom';
import { mountTopLayerHost } from '../../lib/topLayerHost';
import { CircleAlert, CircleCheck, X } from 'lucide-react';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import type { ToastHostProps, ToastItem } from '../types';
import { Button } from './button';

const TOAST_DURATION_MS = 3000;
/** 错误要手动关闭，只留最近几条，免得盖住页面。 */
const MAX_ERRORS = 3;

type TimedToast = ToastItem & { expiresAt: number };

export function useToasts(): {
  toasts: readonly ToastItem[];
  push(message: string, kind?: ToastItem['kind']): void;
  dismiss(id: number): void;
} {
  const [toasts, setToasts] = useState<TimedToast[]>([]);
  const nextId = useRef(0);

  const push = useCallback((message: string, kind: ToastItem['kind'] = 'ok') => {
    const toast: TimedToast = {
      id: nextId.current++,
      message,
      kind,
      expiresAt: kind === 'err' ? Infinity : Date.now() + TOAST_DURATION_MS,
    };
    setToasts((current) => {
      // 内容相同的换成新的一条（新 id），读屏会再念一次，界面上不重复堆叠。
      const next = [...current.filter((item) => item.message !== message || item.kind !== kind), toast];
      const errors = next.filter((item) => item.kind === 'err');
      const dropped = new Set(errors.slice(0, Math.max(0, errors.length - MAX_ERRORS)));
      return next.filter((item) => !dropped.has(item));
    });
  }, []);

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((item) => item.id !== id));
  }, []);

  useEffect(() => {
    const nextExpiry = Math.min(...toasts.map(({ expiresAt }) => expiresAt));
    if (!Number.isFinite(nextExpiry)) return;

    const timer = setTimeout(() => {
      const now = Date.now();
      setToasts((current) => current.filter(({ expiresAt }) => expiresAt > now));
    }, Math.max(0, nextExpiry - Date.now()));

    return () => clearTimeout(timer);
  }, [toasts]);

  return { toasts, push, dismiss };
}

export function ToastHost({ toasts, onDismiss }: ToastHostProps) {
  const { messages } = useI18n();
  const [host] = useState(() => typeof document === 'undefined' ? null : document.createElement('div'));
  const home = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!host || !home.current?.parentNode) return;
    if (host.style) host.style.display = 'contents';
    return mountTopLayerHost(host, home.current.parentNode);
  }, [host]);
  const content = (
    <div className="toast-host" aria-live="polite" aria-relevant="additions">
      {toasts.map(({ id, message, kind }) => {
        const Icon = kind === 'err' ? CircleAlert : CircleCheck;

        return (
          <div className={`toast-host__item toast-host__item--${kind}`} key={id} role={kind === 'err' ? 'alert' : undefined}>
            <Icon className="toast-host__icon" size={16} aria-hidden="true" />
            <span className="toast-host__message">{message}</span>
            {kind === 'err' && onDismiss && (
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
  return host ? <><div ref={home} hidden />{createPortal(content, host)}</> : content;
}
