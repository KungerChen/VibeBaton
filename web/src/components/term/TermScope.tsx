import { useMemo } from 'react';
import { useI18n } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { matchScopeText } from './matcher';
import { Term } from './Term';
import { useTermLensStore } from './termStore';

export function TermScope({ text, locale }: { text: string; locale?: Locale }) {
  const context = useI18n();
  const language = locale ?? context.locale;
  const { on } = useTermLensStore();
  const segments = useMemo(() => on ? matchScopeText(text, language) : [], [on, text, language]);
  return <>{on ? segments.map(({ text: part, termId }) => termId
    ? <Term key={termId} id={termId} explicit={false}>{part}</Term> : part) : text}</>;
}
