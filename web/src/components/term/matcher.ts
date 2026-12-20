import { GLOSSARY_INDEX } from '../../data/glossary';
import type { Locale } from '../../i18n/messages';

export const FORBIDDEN_TERM_SELECTOR = 'button, a, input, textarea, select, summary, label, [role="tab"], pre, code, .react-flow__node, .react-flow__viewport, [data-term-skip]';

export function isInsideForbiddenZone(el: Element) {
  return Boolean(el.closest?.(FORBIDDEN_TERM_SELECTOR));
}

type Segment = { text: string; termId: string | null };
type Hit = { start: number; end: number; termId: string };

// Run each exclusion over the previous result. Masking uses UTF-16 offsets so
// the renderer always slices the untouched source, even around emoji and CRLFs.
const exclusions = [
  /^ {0,3}(`{3,})[^`\n]*\r?\n[\s\S]*?(?:^ {0,3}\1`*[ \t]*\r?$|(?![\s\S]))/gm,
  /(?<!`)(`+)(?!`)[\s\S]*?(?<!`)\1(?!`)/g,
  /(?:https?|file):\/\/[^\s<>"'，。；）]+/gi,
  /(["'])(?:[A-Za-z]:|\.{1,2}|~|[\w.@-]+)?[/\\][^\r\n]*?\1/g,
  /(?<![^\s<>"'`，。；、：（）！？])(?=[^\s<>"'`，。；、：（）！？]*[/\\])[^\s<>"'`，。；、：（）！？]+/gu,
  /(?<![A-Za-z0-9_-])[0-9a-fA-F]{7,40}(?![A-Za-z0-9_-])/g,
];

function patterns(locale: Locale) {
  return GLOSSARY_INDEX.filter((entry) => entry.autoMatch === true).flatMap((entry) =>
    [entry.term, ...(entry.aliases ?? [])].flatMap((phrase) => {
      const escaped = phrase.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      if (/\p{Script=Han}/u.test(phrase)) {
        return [...phrase].length < 3 ? [] : [{ termId: entry.id, regex: new RegExp(escaped, 'gu') }];
      }
      const plural = locale === 'en' && /[a-z]$/i.test(phrase) ? '(?:e?s)?' : '';
      const sensitive = entry.matchCase || (/[A-Z]/.test(phrase) && phrase === phrase.toUpperCase());
      const source = String.raw`(?<![A-Za-z0-9_/\\-])(?<!\.[A-Za-z0-9_])(?<![A-Za-z0-9_]\.)${escaped}${plural}(?![A-Za-z0-9_/\\-])(?!\.[A-Za-z0-9_])`;
      return [{ termId: entry.id, regex: new RegExp(source, sensitive ? 'g' : 'gi') }];
    }));
}

const matchers = { en: patterns('en'), zh: patterns('zh') };

export function matchScopeText(text: string, locale: Locale): Segment[] {
  const prose = exclusions.reduce((masked, pattern) => masked.replace(pattern, (match) => '\0'.repeat(match.length)), text);
  const hits: Hit[] = [];
  for (const { termId, regex } of matchers[locale]) {
    for (const match of prose.matchAll(regex)) {
      hits.push({ start: match.index!, end: match.index! + match[0].length, termId });
    }
  }
  // Reserve longest phrases first, including their later occurrences, so a shorter
  // word inside a repeated phrase cannot acquire a different meaning.
  hits.sort((a, b) => (b.end - b.start) - (a.end - a.start) || a.start - b.start);
  const occupied = new Uint8Array(text.length);
  const first = new Map<string, Hit>();
  for (const hit of hits) {
    if (occupied.subarray(hit.start, hit.end).includes(1)) continue;
    occupied.fill(1, hit.start, hit.end);
    if (hit.start < (first.get(hit.termId)?.start ?? Infinity)) first.set(hit.termId, hit);
  }
  const segments: Segment[] = [];
  let offset = 0;
  for (const { start, end, termId } of [...first.values()].sort((a, b) => a.start - b.start)) {
    if (offset < start) segments.push({ text: text.slice(offset, start), termId: null });
    segments.push({ text: text.slice(start, end), termId });
    offset = end;
  }
  if (offset < text.length || !segments.length) segments.push({ text: text.slice(offset), termId: null });
  return segments;
}
