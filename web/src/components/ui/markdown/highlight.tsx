import { useEffect, useMemo, useState, type ReactNode } from 'react';

/** Plain text, diffs and terminal output have no syntax to color. */
const PLAIN = /^(?:|text|txt|plain|plaintext|output|log|diff|markdown|md|csv)$/i;
type Paint = typeof import('./highlighter').paint;
let ready: Paint | undefined;

function Colored({ code, language, open }: { code: string; language: string; open?: boolean }) {
  const [paint, setPaint] = useState<Paint | undefined>(() => ready);
  useEffect(() => {
    if (paint) return;
    let active = true;
    import('./highlighter').then((module) => { ready = module.paint; if (active) setPaint(() => ready); }, () => {});
    return () => { active = false; };
  }, [paint]);
  // Coloring starts over each time, so a long block still being written gains color a thousand characters at a time.
  const end = open && code.length > 4000 ? code.length - code.length % 1000 : code.length;
  const done = code.slice(0, end);
  const colored = useMemo(() => paint?.(done, language) ?? done, [paint, done, language]);
  return <>{colored}{code.slice(end)}</>;
}

/** Colors come from a lazy chunk; until it arrives, and when it fails, the code stays plain. `open` means more is on its way. */
export function highlightCode(code: string, language: string, open?: boolean): ReactNode {
  return PLAIN.test(language) || code.length > 20_000 ? code : <Colored code={code} language={language} open={open} />;
}
