import { CircleAlert, CircleCheck, LoaderCircle, TriangleAlert } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { toast, Toaster as Sonner } from 'sonner';
import { useI18n } from '../../i18n';
import { pressedAbove } from '../../lib/overlay';
import type { ToastHostProps, ToastItem } from '../types';
import { buttonVariants } from './button';
// 样式跟着这个分包走，不另出文件，首屏就不用记它的文件名。
import styles from './Toaster.css?inline';

const ICONS = { ok: CircleCheck, warn: TriangleAlert, err: CircleAlert, busy: LoaderCircle };
const SHOW = { ok: toast.success, warn: toast.warning, err: toast.error, busy: toast.loading };

const CLASS_NAMES = {
  toast: 'toast-host__item',
  warning: 'toast-host__item--warn',
  error: 'toast-host__item--err',
  icon: 'toast-host__icon',
  content: 'toast-host__message',
  actionButton: buttonVariants({ variant: 'default', size: 'sm' }),
  closeButton: `${buttonVariants({ variant: 'ghost', size: 'icon-sm' })} toast-host__dismiss`,
};

/** 成功 3 秒，告警和带操作的 8 秒，错误和进行中的一直留着。 */
function lifetime({ kind, action }: ToastItem) {
  if (kind === 'err' || kind === 'busy') return Infinity;
  return kind === 'warn' || action ? 8000 : 3000;
}

/** 列表由 useToasts 保存，这里同步给 sonner，由它计时、堆叠和拖动。 */
export default function Toaster({ toasts, onDismiss }: ToastHostProps) {
  const { locale, messages } = useI18n();
  const [focused, setFocused] = useState(false);
  const [hovered, setHovered] = useState(false);
  const held = focused || hovered;
  const region = useRef<HTMLDivElement>(null);
  const cameFrom = useRef<HTMLElement | null>(null);
  const [shown] = useState(() => new Map<ToastItem['id'], { key: string | number; item: ToastItem; held: boolean }>());

  /** 这条开始退场，之后同一个 id 另起一条。焦点还在上面就先交还，否则会掉回页面开头。 */
  function forget(id: ToastItem['id']) {
    shown.delete(id);
    const active = document.activeElement as HTMLElement | null;
    if (active?.closest<HTMLElement>('[data-sonner-toast]')?.dataset.testid !== String(id)) return;
    active.blur();
    cameFrom.current?.focus({ preventScroll: true });
  }

  useEffect(() => {
    for (const [id, { key }] of shown) {
      if (toasts.some((item) => item.id === id)) continue;
      forget(id);
      // sonner 新增用定时器、撤掉用动画帧。页面正忙时后者会先到，刚发出的那条就一直留着，所以也排到定时器后面。
      setTimeout(() => toast.dismiss(key));
    }
    for (const item of toasts) {
      const { id, message, kind, detail, action } = item;
      const last = shown.get(id);
      if (last?.item === item && last.held === held) continue;
      const Icon = ICONS[kind];
      // 由程序撤掉的、已经在退场的，sonner 也会回调，都不算。
      const close = () => {
        if (shown.get(id)?.key !== key) return false;
        forget(id);
        onDismiss?.(id);
        return true;
      };
      const title = kind !== 'err' ? message
        // 鼠标按在错误文字上是要选中它，不是拖走这条提示。
        : <span role="alert" onPointerDown={(event) => { if (event.pointerType === 'mouse') event.stopPropagation(); }}>{message}</span>;
      const key = SHOW[kind](title, {
        id: last?.key,
        testId: String(id),
        description: detail,
        icon: <Icon size={16} className={kind === 'busy' ? 'animate-spin' : undefined} aria-hidden="true" />,
        // sonner 只在它自己收到悬停和标签页隐藏时暂停，焦点在提示上、鼠标指着时由这里停住。
        duration: held ? Infinity : lifetime(item),
        closeButton: kind === 'warn' || kind === 'err' || !!action,
        action: action && { label: action.label, onClick: () => { if (close()) action.run(); } },
        onDismiss: close,
        onAutoClose: close,
      });
      shown.set(id, { key, item, held });
    }
  }, [toasts, held]);

  // 用原生监听：设置在 React 提交途中关闭，那时离开提示的焦点 React 不通知，计时会一直停着。
  useEffect(() => {
    const node = region.current!;
    const outside = ({ relatedTarget }: FocusEvent) => !node.contains(relatedTarget as Node | null);
    let away = false;
    const enter = (event: FocusEvent) => {
      // sonner 会在焦点离开时把它拉回原处，按 Tab 就走不出提示，所以不让它看到。
      event.stopPropagation();
      // 切到别的窗口再回来，浏览器会重发一次，没有来处，不能把记住的那个冲掉。
      if (outside(event) && (event.relatedTarget || !away)) cameFrom.current = event.relatedTarget as HTMLElement | null;
      away = false;
      // 鼠标点一下也会得到焦点，那不算停留，否则没有关闭按钮的提示会一直留着。
      setFocused((event.target as Element).matches?.(':focus-visible') ?? true);
    };
    const leave = (event: FocusEvent) => {
      if (!outside(event)) return;
      away = document.hasFocus?.() === false;
      setFocused(false);
    };
    let rest: ReturnType<typeof setTimeout> | undefined;
    let wasInside = false;
    let wasOnNode = false;
    const point = (event: PointerEvent) => {
      const items = node.querySelectorAll('li');
      if (!items.length) {
        if (!wasInside) return;
        wasInside = false;
        wasOnNode = false;
        clearTimeout(rest);
        setHovered(false);
        if (!node.contains(event.target as Node)) {
          node.querySelector('ol')?.dispatchEvent(new MouseEvent('mouseout', { bubbles: true, relatedTarget: document.body }));
        }
        return;
      }
      // 成功提示不接鼠标，免得挡住下面的控件，所以按位置判断是不是指着它们。
      const boxes = [...items].map((item) => item.getBoundingClientRect());
      const within = (at: number, from: 'left' | 'top', to: 'right' | 'bottom') =>
        at >= Math.min(...boxes.map((box) => box[from])) && at <= Math.max(...boxes.map((box) => box[to]));
      const inside = within(event.clientX, 'left', 'right') && within(event.clientY, 'top', 'bottom');
      const onNode = node.contains(event.target as Node);
      const prevInside = wasInside;
      const prevOnNode = wasOnNode;
      wasInside = inside || onNode;
      wasOnNode = onNode;
      if (inside && event.type === 'pointerdown') pressedAbove();
      clearTimeout(rest);
      if (!inside || event.pointerType !== 'mouse') setHovered(false);
      // 后面有接鼠标的提示时，sonner 一碰就展开，要马上跟上，不然来回闪。
      else if (onNode) setHovered(true);
      // 停稳才展开。路过，或者停在被盖住的控件上正要点它，都不算。
      else if (!(event.target as Element).closest('a, button, input, select, textarea, label, summary, [role=option]')) rest = setTimeout(setHovered, 80, true);
      // 指着的那条被移走时没有 mouseleave，sonner 会一直当作悬停。指针落到别处时补一次。
      if (!onNode && ((prevInside && !inside) || prevOnNode)) {
        node.querySelector('ol')?.dispatchEvent(new MouseEvent('mouseout', { bubbles: true, relatedTarget: document.body }));
      }
    };
    // 从提示上直接移出窗口时，后面没有别的移动。
    const exit = (event: PointerEvent) => {
      if (event.relatedTarget) return;
      clearTimeout(rest);
      wasInside = false;
      wasOnNode = false;
      setHovered(false);
    };
    node.addEventListener('focusin', enter);
    node.addEventListener('focusout', leave);
    document.addEventListener('pointermove', point);
    document.addEventListener('pointerdown', point);
    document.addEventListener('pointerout', exit);
    return () => {
      clearTimeout(rest);
      node.removeEventListener('focusin', enter);
      node.removeEventListener('focusout', leave);
      document.removeEventListener('pointermove', point);
      document.removeEventListener('pointerdown', point);
      document.removeEventListener('pointerout', exit);
    };
  }, []);

  // sonner 的记录在组件之外，换到另一处渲染时不能留下旧的。
  useEffect(() => () => {
    for (const { key } of shown.values()) toast.dismiss(key);
    shown.clear();
  }, [shown]);

  return (
    <div className="toast-host" ref={region} data-hovered={hovered || undefined}
      // 页面上选中着文字时 sonner 不让拖，按在不可选的提示上又不会取消选中。
      onPointerDown={({ button }) => { if (!button) getSelection()?.removeAllRanges(); }}
      // 滚轮是要滚下面的页面，让它过去。
      onWheel={() => setHovered(false)}
      // 手指上下滑是滚动文字，浏览器随即取消这次按住。sonner 不认取消，不补一次抬起就一直不恢复计时。
      onPointerCancel={(event) => event.target.dispatchEvent(new PointerEvent('pointerup', { bubbles: true }))}>
      <style>{styles}</style>
      <Sonner customAriaLabel={locale === 'zh' ? '消息提示' : 'Notifications'} gap={8} hotkey={[]} swipeDirections={['left', 'right']}
        // 错误不能被后来的提示叠住。
        expand={held || toasts.some(({ kind }) => kind === 'err')}
        toastOptions={{ unstyled: true, classNames: CLASS_NAMES, closeButtonAriaLabel: messages.toasts.dismiss }} />
    </div>
  );
}
