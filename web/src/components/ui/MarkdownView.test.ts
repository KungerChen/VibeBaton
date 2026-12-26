import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { TestDocument, collectElements, propsOf } from '../../testSupport/reactDom';
import { MarkdownView, parseMarkdownBlocks, tokenizeInlineMarkdown } from './MarkdownView';
import { parseMarkdownForDisplay } from './markdown/streaming';

const SAMPLE_BATTLE_REPORT = `# VibeBaton Run Report — \`run-20261121-081454-e815d5\`

- **Status**: \`READY_FOR_FINAL_GATE\`
- **Tasks**: \`15/15\` passed

## Efficiency & Guardrail Highlights

| Metric | Value | Why It Matters |
| :--- | :---: | ---: |
| Mechanical gate Catches | **0** | Defects fixed locally |
| Circuit-Breaker Escalations | **2** | Handed off to Specialist tier |

## Task Breakdown

\`\`\`text
M1 -> M2 -> M3
\`\`\`

All 3 milestone(s) passed mechanical gates. [Docs](https://example.com) and [Bad](javascript:alert(1))`;

describe('MarkdownView parser', () => {
  test('parses headings, lists, aligned GFM tables, code blocks, and summary paragraphs', () => {
    const blocks = parseMarkdownBlocks(SAMPLE_BATTLE_REPORT);

    expect(blocks[0]).toEqual({
      kind: 'heading',
      level: 1,
      text: 'VibeBaton Run Report — `run-20261121-081454-e815d5`',
    });
    expect(blocks[1]).toEqual({
      kind: 'list',
      ordered: false,
      items: ['**Status**: `READY_FOR_FINAL_GATE`', '**Tasks**: `15/15` passed'],
    });
    expect(blocks[2]).toEqual({
      kind: 'heading',
      level: 2,
      text: 'Efficiency & Guardrail Highlights',
    });
    expect(blocks[3]).toEqual({
      kind: 'table',
      headers: ['Metric', 'Value', 'Why It Matters'],
      alignments: ['left', 'center', 'right'],
      rows: [
        ['Mechanical gate Catches', '**0**', 'Defects fixed locally'],
        ['Circuit-Breaker Escalations', '**2**', 'Handed off to Specialist tier'],
      ],
    });
    expect(blocks[5]).toEqual({ kind: 'code', language: 'text', code: 'M1 -> M2 -> M3' });
    expect(blocks[6]).toMatchObject({ kind: 'paragraph' });
  });

  test('tokenizes inline code, bold, safe https links, and leaves unsafe URLs as plain text', () => {
    const tokens = tokenizeInlineMarkdown(
      '**Status**: `READY` · *note* · [Docs](https://example.com) · [Unsafe](javascript:alert(1))',
    );

    expect(tokens).toContainEqual({ kind: 'bold', value: 'Status' });
    expect(tokens).toContainEqual({ kind: 'code', value: 'READY' });
    expect(tokens).toContainEqual({ kind: 'italic', value: 'note' });
    expect(tokens).toContainEqual({ kind: 'link', label: 'Docs', href: 'https://example.com' });
    expect(tokens.some((token) => token.kind === 'link' && token.href.startsWith('javascript:'))).toBe(false);
  });

  test('shows only the label of a link to a local path', () => {
    expect(tokenizeInlineMarkdown('See [cli.py](D:/repo/src/cli.py:190) now')).toEqual([
      { kind: 'text', value: 'See ' }, { kind: 'text', value: 'cli.py' }, { kind: 'text', value: ' now' },
    ]);
  });

  test('reuses definitions Map reference across monotonic streaming chunks until definitions change', () => {
    const step1 = parseMarkdownForDisplay('# Heading\n\nFirst para', { streaming: true, cache: null });
    const step2 = parseMarkdownForDisplay('# Heading\n\nFirst para more', { streaming: true, cache: step1.cache });
    expect(step2.definitions).toBe(step1.definitions);
    expect(step2.cache.definitions).toBe(step1.definitions);
    expect(step2.blocks[0]).toBe(step1.blocks[0]);

    const step3 = parseMarkdownForDisplay(
      '# Heading\n\nFirst para more\n\n[docs]: https://example.com "Docs"',
      { streaming: true, cache: step2.cache },
    );
    expect(step3.definitions).not.toBe(step2.definitions);
    expect(step3.definitions.get('docs')).toEqual({ href: 'https://example.com', title: 'Docs' });

    const step4 = parseMarkdownForDisplay(
      '# Heading\n\nFirst para more\n\n[docs]: https://example.com "Docs"\n\nTail chunk',
      { streaming: true, cache: step3.cache },
    );
    expect(step4.definitions).toBe(step3.definitions);
    expect(step4.cache.definitions).toBe(step3.definitions);
    expect(step4.blocks[0]).toBe(step3.blocks[0]);

    const step5 = parseMarkdownForDisplay(
      '# Heading\n\nFirst para more\n\n[docs]: https://example.org "Docs"\n\nTail chunk',
      { streaming: true, cache: step4.cache },
    );
    expect(step5.definitions).not.toBe(step4.definitions);
    expect(step5.definitions.get('docs')).toEqual({ href: 'https://example.org', title: 'Docs' });
  });
});

describe('MarkdownView rendering', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  test('parses again only when the markdown changes', async () => {
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);
    // The parser starts by normalising line endings, so a counting `replace` counts the parses.
    let parses = 0;
    const markdown = Object.assign(new String('# First'), {
      replace(this: string, pattern: RegExp, replacement: string) { parses += 1; return String(this).replace(pattern, replacement); },
    }) as unknown as string;
    const draw = async (text: string, tick: number) => {
      await act(async () => { root.render(createElement('section', { 'data-tick': tick }, createElement(MarkdownView, { markdown: text }))); });
    };
    try {
      await draw(markdown, 1);
      await draw(markdown, 2);
      expect(parses).toBe(1);
      expect(container.textContent).toBe('First');
      await draw('# Second', 3);
      expect(container.textContent).toBe('Second');
    } finally {
      act(() => root.unmount());
    }
  });

  test('keeps the text visible until the first complete formula loads and typesets in place', async () => {
    const document = Object.assign(new TestDocument(), { compatMode: 'CSS1Compat' });
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);
    try {
      const math = (kind: string) => collectElements(container, (el) => el.className === 'markdown-view__math-' + kind);
      act(() => root.render(createElement(MarkdownView, { markdown: 'Value $x^2$\n\n$$\ny', streaming: true })));
      expect(container.textContent).toContain('Value x^2');
      expect(math('pending')).toHaveLength(2);
      await act(async () => { await vi.dynamicImportSettled(); });
      expect(math('inline')).toHaveLength(1);
      expect(math('pending')[0].textContent).toContain('y');
      act(() => root.render(createElement(MarkdownView, { markdown: '$$y$$' })));
      expect(math('block')).toHaveLength(1);
    } finally {
      act(() => root.unmount());
    }
  });

  test('renders inline code inside bold text', () => {
    expect(renderToStaticMarkup(createElement(MarkdownView, { markdown: '**`src/cli.py`** changed' })))
      .toContain('<strong><code>src/cli.py</code></strong> changed');
  });

  test('adds a copy button to fenced code blocks in the selected language', () => {
    const fenced = renderToStaticMarkup(createElement(MarkdownView, {
      markdown: '```sh\nnpm test\n```',
      locale: 'zh',
    }));
    expect(fenced).toContain('class="markdown-view__copy"');
    expect(fenced).toContain('复制代码');
    expect(fenced).toContain('<pre data-command="true"><code>npm test</code></pre>');

    const inline = renderToStaticMarkup(createElement(MarkdownView, { markdown: '`npm test`' }));
    expect(inline).not.toContain('markdown-view__copy');
  });

  test('copies fenced code and briefly shows the copied label without re-parsing', async () => {
    vi.useFakeTimers();
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);
    const copyButton = () => collectElements(container, (element) =>
      element.tagName === 'BUTTON' && element.className.includes('markdown-view__copy'))[0];
    let parses = 0;
    const markdown = Object.assign(new String('```ts\nconst answer = 42;\n```'), {
      replace(this: string, pattern: RegExp, replacement: string) {
        parses += 1;
        return String(this).replace(pattern, replacement);
      },
    }) as unknown as string;

    try {
      await act(async () => {
        root.render(createElement(MarkdownView, { markdown }));
      });
      expect(copyButton()?.textContent).toBe('Copy code');
      expect(parses).toBe(1);

      await act(async () => {
        await (propsOf(copyButton()!).onClick as () => Promise<void>)();
      });
      expect(writeText).toHaveBeenCalledWith('const answer = 42;');
      expect(copyButton()?.textContent).toBe('Copied');
      expect(parses).toBe(1);

      await act(async () => {
        vi.advanceTimersByTime(2000);
      });
      expect(copyButton()?.textContent).toBe('Copy code');
      expect(parses).toBe(1);
    } finally {
      act(() => root.unmount());
    }
  });

  test('shows distinct icon feedback on clipboard rejection and successful retry', async () => {
    vi.useFakeTimers();
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const writeText = vi.fn<(text: string) => Promise<void>>()
      .mockRejectedValueOnce(new Error('Clipboard blocked'))
      .mockResolvedValueOnce(undefined);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);

    try {
      await act(async () => {
        root.render(createElement(MarkdownView, { markdown: '```sh\nnpm test\n```', copyStyle: 'icon' }));
      });
      const button = collectElements(container, (element) => element.tagName === 'BUTTON')[0];
      const copy = () => act(async () => { await (propsOf(button).onClick as () => Promise<void>)(); });
      expect(button.getAttribute('aria-label')).toBe('Copy code');

      await copy();
      expect(button.getAttribute('data-copy-failed')).toBe('true');
      expect(button.getAttribute('aria-label')).toBe('Copy failed. Select and copy the code.');
      expect(button.getAttribute('data-copied')).toBeNull();

      await copy();
      expect(button.getAttribute('data-copy-failed')).toBeNull();
      expect(button.getAttribute('data-copied')).toBe('true');
      expect(button.getAttribute('aria-label')).toBe('Copied');
      expect(writeText).toHaveBeenLastCalledWith('npm test');
      await act(async () => { vi.advanceTimersByTime(2000); });
      expect(button.getAttribute('aria-label')).toBe('Copy code');
    } finally {
      act(() => root.unmount());
    }
  });


  test('drops the copied label when the code at the same block changes', async () => {
    vi.useFakeTimers();
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);
    const copyButton = () => collectElements(container, (element) =>
      element.tagName === 'BUTTON' && element.className.includes('markdown-view__copy'))[0];
    const draw = async (code: string) => {
      await act(async () => {
        root.render(createElement(MarkdownView, { markdown: `\`\`\`ts\n${code}\n\`\`\``, locale: 'zh' }));
      });
    };

    try {
      await draw('one');
      await act(async () => {
        await (propsOf(copyButton()!).onClick as () => Promise<void>)();
      });
      expect(writeText).toHaveBeenLastCalledWith('one');
      expect(copyButton()?.textContent).toBe('已复制');

      await draw('two');
      expect(container.textContent).toContain('two');
      expect(copyButton()?.textContent).toBe('复制代码');

      await act(async () => {
        await (propsOf(copyButton()!).onClick as () => Promise<void>)();
      });
      expect(writeText).toHaveBeenLastCalledWith('two');
      expect(copyButton()?.textContent).toBe('已复制');
    } finally {
      act(() => root.unmount());
    }
  });
});
