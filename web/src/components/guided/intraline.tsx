import type { ReactNode } from 'react';
import type { RunDiffLine } from '../../api/client';

type Range = readonly [start: number, end: number];

/** 英文按词比较，空白自成一段，中文和符号逐字比较。 */
const TOKEN = /[A-Za-z0-9_$]+|\s+|[^A-Za-z0-9_$\s]/gu;
/** 除去空白，相同部分不超过四成时视为整行重写，逐段标记只会添乱。 */
const MIN_SAME = 0.4;
/** 超长行（压缩过的代码）不比较，避免拖慢展开。 */
const MAX_TOKENS = 400;

function extend(list: Range[], start: number, end: number) {
  const last = list.at(-1);
  if (last && last[1] === start) list[list.length - 1] = [last[0], end];
  else list.push([start, end]);
}

/** 两行之间真正改动的片段，用最长公共子序列求出；整行重写时返回 null。 */
function changedRanges(before: string, after: string): readonly [Range[], Range[]] | null {
  const a: readonly string[] = before.match(TOKEN) ?? [];
  const b: readonly string[] = after.match(TOKEN) ?? [];
  if (a.length > MAX_TOKENS || b.length > MAX_TOKENS) return null;
  const size = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) size[i][j] = a[i] === b[j] ? size[i + 1][j + 1] + 1 : Math.max(size[i + 1][j], size[i][j + 1]);
  }
  const left: Range[] = [];
  const right: Range[] = [];
  let i = 0, j = 0, x = 0, y = 0, same = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      same += a[i].trim().length; x += a[i].length; y += b[j].length; i++; j++;
    } else if (j >= b.length || (i < a.length && size[i + 1][j] >= size[i][j + 1])) {
      extend(left, x, x + a[i].length); x += a[i].length; i++;
    } else {
      extend(right, y, y + b[j].length); y += b[j].length; j++;
    }
  }
  const solid = (text: string) => text.replace(/\s+/g, '').length;
  return same / Math.max(solid(before), solid(after), 1) <= MIN_SAME ? null : [left, right];
}

/** 每段差异只算一次：展开、写批注都会重渲染整张表。 */
const cache = new WeakMap<readonly RunDiffLine[], ReadonlyMap<number, readonly Range[]>>();

/** 连续的删除行后面紧跟连续的新增行时，按先后一一配对。 */
function hunkRanges(lines: readonly RunDiffLine[]): ReadonlyMap<number, readonly Range[]> {
  const known = cache.get(lines);
  if (known) return known;
  const found = new Map<number, readonly Range[]>();
  for (let i = 0; i < lines.length;) {
    if (lines[i].type !== 'del') { i++; continue; }
    const dels = i;
    while (lines[i]?.type === 'del') i++;
    const adds = i;
    while (lines[i]?.type === 'add') i++;
    for (let k = 0; k < Math.min(adds - dels, i - adds); k++) {
      const ranges = changedRanges(lines[dels + k].text, lines[adds + k].text);
      if (ranges) { found.set(dels + k, ranges[0]); found.set(adds + k, ranges[1]); }
    }
  }
  cache.set(lines, found);
  return found;
}

/** 一行的显示内容：改动的片段包一层 span，其余原样输出。 */
export function intraline(lines: readonly RunDiffLine[], index: number): ReactNode {
  const { text } = lines[index];
  const ranges = hunkRanges(lines).get(index);
  if (!ranges?.length) return text;
  const parts: ReactNode[] = [];
  let at = 0;
  for (const [start, end] of ranges) {
    parts.push(text.slice(at, start), <span key={start} className="signoff-diff__change">{text.slice(start, end)}</span>);
    at = end;
  }
  return [...parts, text.slice(at)];
}
