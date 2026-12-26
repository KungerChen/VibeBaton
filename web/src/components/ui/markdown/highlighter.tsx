import hljs from 'highlight.js/lib/common';
import dockerfile from 'highlight.js/lib/languages/dockerfile';
import dos from 'highlight.js/lib/languages/dos';
import powershell from 'highlight.js/lib/languages/powershell';
import type { ReactNode } from 'react';

hljs.registerLanguage('dockerfile', dockerfile);
hljs.registerLanguage('dos', dos);
hljs.registerLanguage('powershell', powershell);
hljs.registerAliases(['python3', 'py3'], { languageName: 'python' });

/** A language it does not know is colored by the rules of whichever of these fits best. */
const COMMON = ['bash', 'java', 'javascript', 'python', 'xml', 'yaml'];

/** The scopes of highlight.js, mapped to the five colors the stylesheet already has. */
const KIND: Readonly<Record<string, string>> = {
  comment: 'comment', quote: 'comment', doctag: 'comment',
  string: 'string', regexp: 'string', 'char.escape': 'string', link: 'string',
  number: 'number', literal: 'number', symbol: 'number',
  keyword: 'keyword', type: 'keyword', built_in: 'keyword', name: 'keyword', section: 'keyword', meta: 'keyword', 'selector-tag': 'keyword',
  'variable.language': 'keyword', title: 'call', 'title.function': 'call', 'title.function.invoke': 'call', 'title.class': 'call', 'title.class.inherited': 'call', attr: 'call', attribute: 'call', property: 'call',
  'selector-class': 'call', 'selector-id': 'call',
};

interface Token { scope?: string; children: readonly (Token | string)[] }

function element(token: Token | string, key: number): ReactNode {
  if (typeof token === 'string') return token;
  return <span key={key} data-code={token.scope && KIND[token.scope]}>{token.children.map(element)}</span>;
}

/** The token tree becomes React elements directly, never an HTML string. */
export function paint(code: string, tag: string): ReactNode {
  // Some tags carry more than the language: ts:src/app.ts, js{1,3}, rust,no_run.
  const language = tag.replace(/[:{,].*/, '');
  const result = hljs.getLanguage(language) ? hljs.highlight(code, { language }) : hljs.highlightAuto(code, COMMON);
  const { _emitter: { rootNode } } = result as unknown as { _emitter: { rootNode: Token } };
  return rootNode.children.map(element);
}
