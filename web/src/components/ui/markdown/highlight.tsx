import type { ReactNode } from 'react';

const KEYWORDS = 'abstract as async await break case catch class const continue def default del do elif else enum except export extends finally fn for from func function if impl import in interface is lambda let match new not or and pass private protected public raise return static struct super switch this throw try type var while with yield';
const VALUES = 'true false null undefined None True False self nil';
const kinds = new Map([...KEYWORDS.split(' ').map((word) => [word, 'keyword'] as const), ...VALUES.split(' ').map((word) => [word, 'number'] as const)]);
const TOKEN = /(\/\/[^\n]*|\/\*[\s\S]*?\*\/|(?:^|(?<=\s))#[^\n]*)|("""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|\b(\d[\d_]*(?:\.\d+)?)\b|([A-Za-z_$][\w$]*)(?=(\s*\()?)/g;
/** Plain text, diffs and terminal output have no syntax to color. */
const PLAIN = /^(?:|text|txt|plain|plaintext|output|log|diff|markdown|md|csv)$/i;

/** Light coloring shared by common languages: comments, strings, numbers, keywords and calls. */
export function highlightCode(code: string, language: string): ReactNode {
  if (PLAIN.test(language) || code.length > 20_000) return code;
  const parts: ReactNode[] = [];
  let end = 0;
  for (const match of code.matchAll(TOKEN)) {
    const [text, comment, string, number, word, call] = match;
    const kind = comment ? 'comment' : string ? 'string' : number ? 'number' : kinds.get(word) ?? (call ? 'call' : '');
    if (!kind) continue;
    parts.push(code.slice(end, match.index), <span key={match.index} data-code={kind}>{text}</span>);
    end = match.index + text.length;
  }
  return end ? [...parts, code.slice(end)] : code;
}
