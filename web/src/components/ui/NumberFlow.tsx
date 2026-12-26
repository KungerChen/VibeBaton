/** RollingNumber 按需加载的部分。解析放在这里，不占首屏主包。 */
import NumberFlow from '@number-flow/react';
import { useReducedMotion } from '../../lib/motion';

/** 找出已格式化文字里的第一个数字，紧挨着它的符号和单位算在一起。小数位和分组照原文，换上来时一个字都不变。 */
export function splitNumber(text: string) {
  const [, before, prefix, digits, suffix, after] = /^(.*?)([^\s\d]*)(\d(?:[\d,.]*\d)?)(\S*)(.*)$/.exec(text) ?? [];
  if (!digits) return null;
  const places = digits.split('.')[1]?.length ?? 0;
  return { before, shown: prefix + digits + suffix, after, flow: {
    prefix, suffix, value: Number(digits.replaceAll(',', '')), locales: 'en',
    format: { minimumFractionDigits: places, maximumFractionDigits: places, useGrouping: digits.includes(',') },
  } };
}

export default function RollingText({ children }: { children: string }) {
  // NumberFlow 自己只看系统的减少动效，这里换成 Studio 的设置。
  const animated = !useReducedMotion();
  const parts = splitNumber(children);
  if (!parts) return children;
  // 它画在 Shadow DOM 里，另放一份透明的文字盖在上面，选中、复制和读屏都用这份。它自己不参与选中，否则复制出来有两份。
  // 它上下还各留了一段给滚动淡出，会把所在的行撑高，用同样大小的负边距抵掉。
  return <>{parts.before}<span className="relative inline-block whitespace-nowrap">
    <span className="relative z-1 inline-block w-0 text-transparent forced-color-adjust-none">{parts.shown}</span>
    <NumberFlow {...parts.flow} aria-hidden="true" animated={animated} respectMotionPreference={false}
      style={{ marginBlock: 'calc(-1 * round(nearest, 0.125em, 1px))', userSelect: 'none', pointerEvents: 'none' }} />
  </span>{parts.after}</>;
}
