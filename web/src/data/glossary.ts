import type { Locale } from '../i18n/messages';
import index from 'virtual:glossary-index';
import { GLOSSARY_TERM_IDS } from './glossary/manifest';
import type { GlossaryCategory, GlossaryEntry, GlossaryIndexEntry } from './glossary/types';

export { ALL_GLOSSARY_TERM_IDS, GLOSSARY_TERM_IDS } from './glossary/manifest';
export { GLOSSARY_CATEGORIES, GLOSSARY_TEXT_FIELDS } from './glossary/types';
export type { GlossaryCategory, GlossaryEntry, GlossaryIndexEntry } from './glossary/types';

export const GLOSSARY_INDEX = index;
export const GLOSSARY_INDEX_BY_ID: Readonly<Record<string, GlossaryIndexEntry | undefined>> =
  Object.fromEntries(index.map(entry => [entry.id, entry]));

type Entries = readonly GlossaryEntry[];
const loaders: Record<GlossaryCategory, () => Promise<Entries>> = {
  vibebaton: () => import('./glossary/vibebaton').then(m => m.VIBEBATON_TERMS),
  git: () => import('./glossary/git').then(m => m.GIT_TERMS),
  ai: () => import('./glossary/ai').then(m => m.AI_TERMS),
  engineering: () => import('./glossary/engineering').then(m => m.ENGINEERING_TERMS),
  web_http: () => import('./glossary/web_http').then(m => m.WEB_HTTP_TERMS),
  errors: () => import('./glossary/errors').then(m => m.ERRORS_TERMS),
};
const requests = new Map<GlossaryCategory, Promise<Entries>>();
const loaded = new Map<GlossaryCategory, Entries>();
let all: Promise<Entries> | undefined;
let entries: Entries | null = null;

export function cachedGlossary(category?: GlossaryCategory) {
  return category ? loaded.get(category) ?? null : entries;
}

export function loadGlossaryCategory(category: GlossaryCategory): Promise<Entries> {
  const existing = requests.get(category);
  if (existing) return existing;
  const request = loaders[category]().then(rows => {
    loaded.set(category, rows);
    return rows;
  }, error => {
    requests.delete(category);
    throw error;
  });
  requests.set(category, request);
  return request;
}

export function loadGlossary(): Promise<Entries> {
  const categories = Object.keys(GLOSSARY_TERM_IDS) as GlossaryCategory[];
  return all ??= Promise.all(categories.map(loadGlossaryCategory)).then(groups => {
    entries = groups.flat();
    return entries;
  }, error => {
    all = undefined;
    throw error;
  });
}

export const CATEGORY_LABELS: Readonly<Record<GlossaryCategory, Record<Locale, string>>> = {
  vibebaton: { en: 'VibeBaton', zh: 'VibeBaton 概念' },
  git: { en: 'Git', zh: 'Git 版本管理' },
  ai: { en: 'AI & Models', zh: 'AI 与模型' },
  engineering: { en: 'Engineering', zh: '软件工程' },
  web_http: { en: 'Web & HTTP', zh: 'Web 与 HTTP' },
  errors: { en: 'Errors', zh: '常见错误' },
};

/** Entries whose term, aliases, id, or localized text contains `query`; term matches rank first. */
export function searchGlossary<T extends GlossaryIndexEntry>(entries: readonly T[], query: string, locale?: Locale): T[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [...entries];
  const rank = (entry: T): number => {
    const term = entry.term.toLowerCase();
    const aliases = (entry.aliases ?? []).map((item) => item.toLowerCase());
    if (term === needle || entry.id === needle || aliases.includes(needle)) return 0;
    if (term.startsWith(needle) || aliases.some((item) => item.startsWith(needle))) return 1;
    if (term.includes(needle) || entry.id.includes(needle) || aliases.some((item) => item.includes(needle))) return 2;
    if (!locale || !('oneLiner_en' in entry)) return -1;
    const full = entry as unknown as GlossaryEntry;
    const text = locale === 'zh' ? `${full.oneLiner_zh}\n${full.plainExplain_zh}` : `${full.oneLiner_en}\n${full.plainExplain_en}`;
    return text.toLowerCase().includes(needle) ? 3 : -1;
  };
  return entries
    .map((entry, index) => ({ entry, index, score: rank(entry) }))
    .filter(({ score }) => score >= 0)
    .sort((left, right) => left.score - right.score || left.index - right.index)
    .map(({ entry }) => entry);
}

/** Search full entries in the active locale first, then append unique hits from the other locale. */
export function searchGlossaryBilingual(entries: readonly GlossaryEntry[], query: string, locale: Locale): GlossaryEntry[] {
  const matches = searchGlossary(entries, query, locale);
  if (!query.trim()) return matches;
  const seen = new Set(matches.map((entry) => entry.id));
  return [...matches, ...searchGlossary(entries, query, locale === 'zh' ? 'en' : 'zh').filter((entry) => !seen.has(entry.id))];
}
