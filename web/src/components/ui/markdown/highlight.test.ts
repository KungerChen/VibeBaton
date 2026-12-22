import { createElement, Fragment } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, test } from 'vitest';
import { highlightCode } from './highlight';

const html = (code: string, language: string) => renderToStaticMarkup(createElement(Fragment, null, highlightCode(code, language)));

test('colors comments, strings, numbers, keywords and calls without changing the text', () => {
  const code = '# total\ndef add(a, b=1.5):\n    return f(a, "x # y")';
  expect(html(code, 'python')).toBe('<span data-code="comment"># total</span>\n<span data-code="keyword">def</span> <span data-code="call">add</span>(a, b=<span data-code="number">1.5</span>):\n    <span data-code="keyword">return</span> <span data-code="call">f</span>(a, <span data-code="string">&quot;x # y&quot;</span>)');
});

test('leaves output, diffs, untagged and very long blocks plain', () => {
  for (const language of ['', 'text', 'diff', 'output']) expect(highlightCode('return 1', language)).toBe('return 1');
  const long = 'x = 1\n'.repeat(4000);
  expect(highlightCode(long, 'python')).toBe(long);
});
