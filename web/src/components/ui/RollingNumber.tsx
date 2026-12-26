/** 一句话里的第一个数字变化时逐位滚到新值，其余文字不动。NumberFlow 按需加载，加载到之前和加载失败时都是原样的文字。 */
import { lazy, Suspense } from 'react';

type Props = { children: string };

const Flow = lazy(() => import('./NumberFlow').catch(() => ({ default: ({ children }: Props) => children })));

export function RollingNumber({ children }: Props) {
  return typeof customElements === 'undefined' ? children : <Suspense fallback={children}><Flow>{children}</Flow></Suspense>;
}
