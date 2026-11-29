import { GLOSSARY_BY_ID } from '../../data/glossary';
import type { Locale } from '../../i18n/messages';

export interface TermCardContent {
  id: string;
  term: string;
  oneLiner: string;
  plain: string;
  pro: string;
  related: { id: string; term: string }[];
}

/** Localized popover content for a term, or null when the id is not in the glossary. */
export function termCardContent(termId: string, locale: Locale): TermCardContent | null {
  const entry = GLOSSARY_BY_ID[termId];
  if (!entry || entry.id !== termId) return null;
  const zh = locale === 'zh';
  return {
    id: entry.id,
    term: entry.term,
    oneLiner: zh ? entry.oneLiner_zh : entry.oneLiner_en,
    plain: zh ? entry.plainExplain_zh : entry.plainExplain_en,
    pro: zh ? entry.proExplain_zh : entry.proExplain_en,
    related: entry.related.flatMap((id) => {
      const target = GLOSSARY_BY_ID[id];
      return target ? [{ id, term: target.term }] : [];
    }),
  };
}
