import { act, createElement, Fragment } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, expect, test } from 'vitest';
import { mount, unmountAll } from '../../../testSupport/reactDom';
import { MarkdownView } from '../MarkdownView';
import { highlightCode } from './highlight';
import { paint } from './highlighter';

afterEach(unmountAll);

const html = (code: string, language: string) => renderToStaticMarkup(createElement(Fragment, null, paint(code, language)));
const parts = (code: string, language: string) => [...html(code, language).matchAll(/<span data-code="(\w+)">([^<]*)<\/span>/g)].map(([, kind, text]) => `${kind} ${text}`);

test.each([
  ['python', '# total\ndef add(a, b=1.5):\n    return a.f("x # y")', ['comment # total', 'keyword def', 'call add', 'number 1.5', 'call f', 'string &quot;x # y&quot;']],
  ['css', '#app { color: #fff; }', ['call #app', 'call color', 'number #fff']],
  ['c', '#include <stdio.h>\nint main() { return 0; }', ['keyword int', 'call main', 'keyword return', 'number 0']],
  ['rust', "fn first<'a>(x: &'a str) -> &'a str { x }", ['keyword fn', 'call first']],
  ['sql', "-- open orders\nSELECT id FROM orders WHERE total > 10;", ['comment -- open orders', 'keyword SELECT', 'number 10']],
  ['js', 'const answer = 42; // done', ['keyword const', 'number 42', 'comment // done']],
  ['powershell', '# list\nGet-ChildItem -Path "src"', ['comment # list', 'string &quot;src&quot;']],
  ['bat', 'rem list\nset NAME=1', ['comment rem list', 'keyword set']],
  ['python3', 'def add(): pass', ['keyword def', 'call add']],
  ['ts:src/app.ts', 'const answer = 42;', ['keyword const', 'number 42']],
  ['rust,no_run', 'fn main() {}', ['keyword fn', 'call main']],
  ['dart', 'class Order { final int total = 3; } // done', ['keyword class', 'number 3', 'comment // done']],
])('colors %s by its own rules without changing the text', (language, code, expected) => {
  expect(parts(code, language)).toEqual(expect.arrayContaining(expected));
  expect(renderToStaticMarkup(createElement(Fragment, null, code))).toBe(html(code, language).replace(/<\/?span[^>]*>/g, ''));
});

test('a hash in CSS or C does not turn the rest of the line into a comment', () => {
  expect(html('#app { color: red; }', 'css') + html('#include <stdio.h>', 'c')).not.toContain('data-code="comment"');
});

test('leaves output, diffs, untagged and very long blocks plain', () => {
  for (const language of ['', 'text', 'diff', 'output']) expect(highlightCode('return 1', language)).toBe('return 1');
  const long = 'x = 1\n'.repeat(4000);
  expect(highlightCode(long, 'python')).toBe(long);
});

test('a long block being written keeps all its text while its last lines wait for their colors, and gets them even when cut off', async () => {
  await import('./highlighter');
  const code = 'return 1\n'.repeat(500);
  const block = (streaming: boolean) => createElement(MarkdownView, { markdown: '```python\n' + code, streaming });
  const { container, render } = await mount(block(true));
  const text = () => container.find('code')!.textContent;
  const colored = () => container.findAll('SPAN', (node) => node.getAttribute('data-code') === 'keyword').length;
  await act(async () => {});
  expect(text()).toBe(code.trimEnd());
  expect(colored()).toBe(444);
  await render(block(false));
  expect(text()).toBe(code.trimEnd());
  expect(colored()).toBe(500);
});

test('code shows at once and takes its colors when they arrive', async () => {
  const { container } = await mount(createElement('code', null, highlightCode('return 1', 'python')));
  expect(container.textContent).toBe('return 1');
  await act(async () => { await import('./highlighter'); });
  expect(container.findAll('SPAN', (node) => node.getAttribute('data-code') === 'keyword').map((node) => node.textContent)).toEqual(['return']);
  expect(container.textContent).toBe('return 1');
});
