import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, test, vi } from 'vitest';
import { Chevron } from './Chevron';

const { readFileSync, readdirSync } = await vi.importActual<{
  readFileSync(path: URL, encoding: 'utf8'): string;
  readdirSync(path: URL, options: { recursive: true }): string[];
}>('node:fs');
const root = new URL('../../', import.meta.url);

test('a dropdown points down, and a folded control says so', () => {
  expect(renderToStaticMarkup(createElement(Chevron))).toContain('data-open="true"');
  expect(renderToStaticMarkup(createElement(Chevron, { open: false }))).toContain('data-open="false"');
});

test('selects, folds and pickers share one arrow, and no page draws its own', () => {
  const css = readFileSync(new URL('components/ui/ui.css', root), 'utf8');
  expect(css).toMatch(/:root select \{[^}]*var\(--arrow\)/);
  expect(css).toMatch(/\.chevron,\r?\nsummary[^{]*\{[^}]*var\(--arrow\)/);
  for (const path of readdirSync(root, { recursive: true }).filter((name) => /\.(css|tsx)$/.test(name))) {
    expect(readFileSync(new URL(path.replaceAll('\\', '/'), root), 'utf8'), path).not.toMatch(/[▾▸▼▶⌄]|content: '›'|Chevron(Down|Right)/);
  }
});
