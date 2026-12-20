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
export function searchGlossary(entries: Entries, query: string, locale: Locale): GlossaryEntry[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [...entries];
  const rank = (entry: GlossaryEntry): number => {
    const term = entry.term.toLowerCase();
    const aliases = (entry.aliases ?? []).map((item) => item.toLowerCase());
    if (term === needle || entry.id === needle || aliases.includes(needle)) return 0;
    if (term.startsWith(needle) || aliases.some((item) => item.startsWith(needle))) return 1;
    if (term.includes(needle) || entry.id.includes(needle) || aliases.some((item) => item.includes(needle))) return 2;
    const text = locale === 'zh'
      ? `${entry.oneLiner_zh}\n${entry.plainExplain_zh}`
      : `${entry.oneLiner_en}\n${entry.plainExplain_en}`;
    return text.toLowerCase().includes(needle) ? 3 : -1;
  };
  return entries
    .map((entry, index) => ({ entry, index, score: rank(entry) }))
    .filter(({ score }) => score >= 0)
    .sort((left, right) => left.score - right.score || left.index - right.index)
    .map(({ entry }) => entry);
}
