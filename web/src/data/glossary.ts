import type { Locale } from '../i18n/messages';
import { AI_TERMS } from './glossary/ai';
import { ENGINEERING_TERMS } from './glossary/engineering';
import { ERRORS_TERMS } from './glossary/errors';
import { GIT_TERMS } from './glossary/git';
import type { GlossaryCategory, GlossaryEntry } from './glossary/types';
import { VIBEBATON_TERMS } from './glossary/vibebaton';
import { WEB_HTTP_TERMS } from './glossary/web_http';

export { ALL_GLOSSARY_TERM_IDS, GLOSSARY_TERM_IDS } from './glossary/manifest';
export { GLOSSARY_CATEGORIES, GLOSSARY_TEXT_FIELDS } from './glossary/types';
export type { GlossaryCategory, GlossaryEntry } from './glossary/types';

export const GLOSSARY_BY_CATEGORY: Readonly<Record<GlossaryCategory, readonly GlossaryEntry[]>> = {
  vibebaton: VIBEBATON_TERMS,
  git: GIT_TERMS,
  ai: AI_TERMS,
  engineering: ENGINEERING_TERMS,
  web_http: WEB_HTTP_TERMS,
  errors: ERRORS_TERMS,
};

export const GLOSSARY: readonly GlossaryEntry[] = Object.values(GLOSSARY_BY_CATEGORY).flat();

export const GLOSSARY_BY_ID: Readonly<Record<string, GlossaryEntry | undefined>> = Object.fromEntries(
  GLOSSARY.map((entry) => [entry.id, entry]),
);

export const CATEGORY_LABELS: Readonly<Record<GlossaryCategory, Record<Locale, string>>> = {
  vibebaton: { en: 'VibeBaton', zh: 'VibeBaton 概念' },
  git: { en: 'Git', zh: 'Git 版本管理' },
  ai: { en: 'AI & Models', zh: 'AI 与模型' },
  engineering: { en: 'Engineering', zh: '软件工程' },
  web_http: { en: 'Web & HTTP', zh: 'Web 与 HTTP' },
  errors: { en: 'Errors', zh: '常见错误' },
};

/** Entries whose term, aliases, id, or localized text contains `query`; term matches rank first. */
export function searchGlossary(query: string, locale: Locale): GlossaryEntry[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [...GLOSSARY];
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
  return GLOSSARY
    .map((entry, index) => ({ entry, index, score: rank(entry) }))
    .filter(({ score }) => score >= 0)
    .sort((left, right) => left.score - right.score || left.index - right.index)
    .map(({ entry }) => entry);
}
