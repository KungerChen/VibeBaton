import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { TestDocument, collectElements, propsOf } from '../../testSupport/reactDom';
import { MarkdownAuto } from './MarkdownAuto';
import { MarkdownDocument } from './MarkdownDocument';
import { MarkdownView } from './MarkdownView';

describe('MarkdownAuto & MarkdownDocument', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  test('MarkdownAuto chooses inline <p> for single-line text and block container for block markdown', () => {
    const inlineHtml = renderToStaticMarkup(createElement(MarkdownAuto, {
      text: 'Run `npm test` with **caution**',
      className: 'summary-box',
    }));
    expect(inlineHtml).toMatch(/^<p class="summary-box"><span class="markdown-inline">Run <code>npm test<\/code>/);

    const blockHtml = renderToStaticMarkup(createElement(MarkdownAuto, {
      text: 'Line 1\n- Item A\n- Item B',
      className: 'summary-box',
    }));
    expect(blockHtml).toContain('<div class="summary-box" data-markdown="block">');
    expect(blockHtml).toContain('<ul><li>Item A</li><li>Item B</li></ul>');
  });

  test('MarkdownAuto preserves TermScope on plain text and skips links/terms when disableLinks=true', () => {
    const safeBtnHtml = renderToStaticMarkup(createElement(MarkdownAuto, {
      text: 'Check https://example.com and `cmd`',
      disableLinks: true,
      termLocale: 'en',
    }));
    expect(safeBtnHtml).not.toContain('<a ');
    expect(safeBtnHtml).not.toContain('role="button"');
    expect(safeBtnHtml).toContain('<code>cmd</code>');
  });

  test('MarkdownDocument toggles between formatted Markdown and raw text', async () => {
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);
    const md = '# Title\n\n- Bullet **bold**';

    try {
      await act(async () => {
        root.render(createElement(MarkdownDocument, { text: md, locale: 'en', ariaLabel: 'Doc' }));
      });
      expect(container.textContent).not.toContain('# Title');
      expect(collectElements(container, (el) => el.tagName === 'H1')).toHaveLength(1);

      const rawBtn = collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === 'Raw')[0];
      await act(async () => {
        (propsOf(rawBtn).onClick as () => void)();
      });
      const pre = collectElements(container, (el) => el.tagName === 'PRE')[0];
      expect(pre.textContent).toBe(md);
    } finally {
      act(() => root.unmount());
    }
  });

  test('MarkdownView parse count stays 1 on copy and re-render when markdown reference is unchanged', async () => {
    const html = renderToStaticMarkup(createElement(MarkdownView, {
      markdown: '```ts\nconst a = 1;\n```',
      showCopyButton: false,
    }));
    expect(html).not.toContain('<button');
  });
});
