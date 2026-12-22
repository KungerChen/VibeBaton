import { createElement } from 'react';
import { prerender } from 'react-dom/static';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';
import { MarkdownView, hasBlockMarkdown, parseMarkdownBlocks } from '../MarkdownView';
import { toArtifactMarkdown } from './artifact';
import { stripInlineMarkdown, tokenizeInlineMarkdown } from './parser';
import { parseMarkdownForDisplay, repairStreamingTail, type StreamingParseCache } from './streaming';

describe('Enhanced Markdown parser and renderer', () => {
  test('supports variable-length fences, tilde fences, and symbol/meta info strings', () => {
    const md = [
      '````markdown',
      '```bash',
      'pytest -q',
      '```',
      '````',
      '',
      '~~~~c++ title="main.cpp"',
      'int main() { return 0; }',
      '~~~~',
    ].join('\n');

    const blocks = parseMarkdownBlocks(md);
    expect(blocks).toEqual([
      { kind: 'code', language: 'markdown', code: '```bash\npytest -q\n```' },
      { kind: 'code', language: 'c++', code: 'int main() { return 0; }' },
    ]);

    const html = renderToStaticMarkup(createElement(MarkdownView, { markdown: md }));
    expect(html).toContain('class="markdown-view__code-tag">markdown<');
    expect(html).toContain('class="markdown-view__code-tag">c++<');
    expect(html).toContain('<code>```bash\npytest -q\n```</code>');
  });

  test('renders brainstorm offline 4-backtick bash fence cleanly', () => {
    const offlineSnippet = '## Verification & Acceptance Criteria\n\n````bash\npython -m unittest discover -s tests\n````\n';
    const html = renderToStaticMarkup(createElement(MarkdownView, { markdown: offlineSnippet }));
    expect(html).toContain('<pre data-command="true"><code>python -m unittest discover -s tests</code></pre>');
    expect(html).not.toContain('<p>````bash');
  });

  test('splits GFM tables with escaped pipes, code-span pipes, math pipes, and respects explicit alignment', async () => {
    const md = [
      '| Task | Type | Expr | Cost |',
      '| :---: | --- | --- | ---: |',
      '| One \\| two | `string | null` | $|x|$ | 12 |',
      '| Three | plain | $y$ | $0.12 |',
    ].join('\n');

    const blocks = parseMarkdownBlocks(md);
    expect(blocks[0]).toEqual({
      kind: 'table',
      headers: ['Task', 'Type', 'Expr', 'Cost'],
      alignments: ['center', 'left', 'left', 'right'],
      rows: [
        ['One | two', '`string | null`', '$|x|$', '12'],
        ['Three', 'plain', '$y$', '$0.12'],
      ],
    });

    const { prelude } = await prerender(createElement(MarkdownView, { markdown: md }));
    const html = await new Response(prelude).text();
    expect(html).toContain('One | two');
    expect(html).toContain('<code>string | null</code>');
    expect(html).toContain('class="katex"');
    // Numeric heuristic must not override explicit center alignment on col 0,
    // and col 3 is explicitly right-aligned.
    expect(html).toContain('style="text-align:center"');
    expect(html).toContain('style="text-align:right"');
    // Verify <br> inside table cells renders as line break while <script> stays escaped.
    const brHtml = renderToStaticMarkup(createElement(MarkdownView, {
      markdown: '| A | B |\n| - | - |\n| line1<br/>line2 | <script>alert(1)</script> |',
    }));
    expect(brHtml).toContain('line1<br/>line2');
    expect(brHtml).toContain('&lt;script&gt;alert(1)&lt;/script&gt;');
  });

  test('parses nested lists, ordered start numbers, paren lists, task items, and preserves list continuity across code blocks', () => {
    const md = [
      '3. Third step',
      '   - Nested bullet',
      '   - [x] Done subtask',
      '   - [ ] Open subtask',
      '',
      '   ```sh',
      '   echo ok',
      '   ```',
      '',
      '4. Fourth step',
      '',
      '1) Paren item',
    ].join('\n');

    const html = renderToStaticMarkup(createElement(MarkdownView, { markdown: md }));
    expect(html).toContain('<ol start="3">');
    expect(html).toContain('<pre data-command="true"><code>echo ok</code></pre>');
    expect(html).toContain('data-task="checked"');
    expect(html).toContain('data-task="unchecked"');
    expect(html).toContain('Paren item');
  });

  test('parses recursive blockquotes and all 5 GFM alert callouts without emojis', () => {
    const md = [
      '> [!NOTE]',
      '> Nested **note** with `code`',
      '> - Item inside alert',
      '',
      '> [!TIP]',
      '> Tip body',
      '',
      '> [!IMPORTANT]',
      '> Important body',
      '',
      '> [!WARNING]',
      '> Warning body',
      '',
      '> [!CAUTION]',
      '> Caution body',
    ].join('\n');

    const html = renderToStaticMarkup(createElement(MarkdownView, { markdown: md, locale: 'zh' }));
    for (const kind of ['note', 'tip', 'important', 'warning', 'caution']) {
      expect(html).toContain(`data-alert="${kind}"`);
    }
    expect(html).toContain('<strong>note</strong>');
    expect(html).toContain('<ul><li>Item inside alert</li></ul>');
  });

  test('supports h1-h6, Setext headings, hard breaks, CJK soft-wrap without extra spaces, and breaks prop', () => {
    const html = renderToStaticMarkup(createElement(MarkdownView, {
      markdown: '##### Level 5 ##\n###### Level 6\n\nTitle\n===\n\n中文第一行\n中文第二行\n\nLine A  \nLine B',
    }));
    expect(html).toContain('<h5>Level 5</h5>');
    expect(html).toContain('<h6>Level 6</h6>');
    expect(html).toContain('<h1>Title</h1>');
    expect(html).toContain('中文第一行中文第二行');
    expect(html).toContain('Line A<br/>Line B');

    const chatHtml = renderToStaticMarkup(createElement(MarkdownView, {
      markdown: 'First line\nSecond line',
      breaks: true,
    }));
    expect(chatHtml).toContain('First line<br/>Second line');
  });

  test('handles rich inline syntax while protecting engineering identifiers and currency amounts', () => {
    const md = [
      '***bold italic*** and **a *b* c** and ~~strike~~ and ``code with ` tick``',
      'and **重点：**内容',
      'and [Wiki](https://en.wikipedia.org/wiki/Foo_(bar) "Encyclopedia")',
      'and https://example.com/a(b).',
      'and run_id, __init__.py, __proto__, _private_var, 2 * 3 * 4, src/**/*.ts',
      'and Cost rose from $0.12 to $0.45 and $5-$10 and $HOME/bin and **$0.0456**.',
    ].join(' ');

    const html = renderToStaticMarkup(createElement(MarkdownView, { markdown: md }));
    expect(html).toContain('<strong><em>bold italic</em></strong>');
    expect(html).toContain('<strong>a <em>b</em> c</strong>');
    expect(html).toContain('<del>strike</del>');
    expect(html).toContain('<code>code with ` tick</code>');
    expect(html).toContain('<strong>重点：</strong>内容');
    expect(html).toContain('href="https://en.wikipedia.org/wiki/Foo_(bar)" title="Encyclopedia"');
    expect(html).toContain('href="https://example.com/a(b)"');
    // Protected identifiers and currency must NOT turn into em/strong/katex
    expect(html).toContain('run_id, __init__.py, __proto__, _private_var, 2 * 3 * 4, src/**/*.ts');
    expect(html).toContain('Cost rose from $0.12 to $0.45 and $5-$10 and $HOME/bin and <strong>$0.0456</strong>.');
    expect(html).not.toContain('class="katex"');
  });

  test('renders inline and display KaTeX math synchronously and falls back safely on invalid TeX', async () => {
    const md = [
      'Inline $a^2 + b^2 = c^2$ and \\(E = mc^2\\).',
      '',
      '$$',
      '\\int_0^1 x^2\\,dx = \\frac{1}{3}',
      '$$',
      '',
      '\\[\\sum_{i=1}^n i\\]',
      '',
      '```math',
      '\\sqrt{x+1}',
      '```',
      '',
      'Broken $\\invalidcommand{$',
    ].join('\n');

    expect(hasBlockMarkdown('$$E=mc^2$$')).toBe(true);
    expect(hasBlockMarkdown('\\[x\\]')).toBe(true);
    const view = createElement(MarkdownView, { markdown: md });
    await prerender(view);
    const html = renderToStaticMarkup(view);
    expect(html).toContain('class="katex"');
    expect(html).toContain('<math');
    expect(html).toContain('markdown-view__math-error');
    expect(html).toContain('\\invalidcommand{');
  });

  test('enforces security: escapes raw HTML, blocks dangerous schemes, never renders remote <img>, respects disableLinks & showCopyButton', () => {
    const md = [
      '<script>alert(1)</script> ![logo](https://evil.test/a.png) [xss](javascript:alert(1)) [data](data:text/html,hi) [mail](mailto:ops@example.com)',
      '',
      '- [x] Task item',
      '',
      '```sh',
      'echo hi',
      '```',
    ].join('\n');

    const normalHtml = renderToStaticMarkup(createElement(MarkdownView, { markdown: md }));
    expect(normalHtml).toContain('&lt;script&gt;alert(1)&lt;/script&gt;');
    expect(normalHtml).not.toContain('<img');
    expect(normalHtml).not.toContain('javascript:');
    expect(normalHtml).not.toContain('data:text/html');
    expect(normalHtml).toContain('href="mailto:ops@example.com"');
    expect(normalHtml).toContain('class="markdown-view__copy"');

    const lockedHtml = renderToStaticMarkup(createElement(MarkdownView, {
      markdown: md,
      disableLinks: true,
      showCopyButton: false,
    }));
    expect(lockedHtml).not.toContain('<a ');
    expect(lockedHtml).not.toContain('<button');
  });

  test('streaming tail repair stabilizes incomplete structures and matches full render at completion', () => {
    const full = 'Intro **bold**\n\n| Col A | Col B |\n| --- | --- |\n| 1 | 2 |\n\n```ts\nconst x = 1;\n```\n\n$$a+b$$';
    let cache: StreamingParseCache | null = null;

    for (let i = 1; i <= full.length; i += 3) {
      const prefix = full.slice(0, i);
      const res = parseMarkdownForDisplay(prefix, { streaming: true, cache });
      cache = res.cache;
      expect(Array.isArray(res.blocks)).toBe(true);
    }

    const finalStream = parseMarkdownForDisplay(full, { streaming: true, cache });
    const staticFinal = parseMarkdownForDisplay(full, { streaming: false, cache: null });
    expect(finalStream.blocks).toEqual(staticFinal.blocks);

    const halfTable = repairStreamingTail(parseMarkdownBlocks('| A | B |\n| --- | -'));
    expect(halfTable[0]).toMatchObject({ kind: 'table', headers: ['A', 'B'] });
  });

  test('parses a 200KB document cleanly in well under a second and strips inline markdown cleanly', () => {
    const chunk = '## Heading\n\nParagraph with **bold**, `code`, $x^2$, and [link](https://example.com).\n\n- One\n- Two\n\n';
    const big = chunk.repeat(2000); // ~200 KB
    const t0 = performance.now();
    const blocks = parseMarkdownBlocks(big);
    const elapsed = performance.now() - t0;
    expect(blocks.length).toBeGreaterThan(1000);
    expect(elapsed).toBeLessThan(1000);

    expect(stripInlineMarkdown('Run **`pytest`** and [docs](https://example.com) now')).toBe('Run pytest and docs now');
    expect(tokenizeInlineMarkdown('**`a`**')[0]).toEqual({ kind: 'bold', value: '`a`' });
  });

  test('toArtifactMarkdown auto-fences embedded multi-line JSON blocks while preserving existing fences and whole-JSON summaries', () => {
    const mixed = [
      '## Blocking Feedback',
      '{',
      '  "verdict": "MAJOR_REWORK",',
      '  "blocking_issues": [',
      '    {',
      '      "message": "bad ```code```"',
      '    }',
      '  ]',
      '}',
      '',
      '## Milestone Gate Commands',
      '- `pytest`',
    ].join('\n');

    const formatted = toArtifactMarkdown(mixed);
    expect(formatted).toContain('````json\n{\n  "verdict": "MAJOR_REWORK"');
    expect(formatted).toContain('\n````\n\n## Milestone Gate Commands');
    const html = renderToStaticMarkup(createElement(MarkdownView, { markdown: formatted }));
    expect(html).toContain('class="markdown-view__code-tag">json<');
    expect(html.replace(/<span data-code="\w+">([\s\S]*?)<\/span>/g, '$1')).toContain('&quot;verdict&quot;: &quot;MAJOR_REWORK&quot;');

    const alreadyFenced = [
      '## Blocking Feedback',
      '```json',
      '{',
      '  "verdict": "PASS"',
      '}',
      '```',
    ].join('\n');
    expect(toArtifactMarkdown(alreadyFenced)).toBe(alreadyFenced);

    const wholeDoc = JSON.stringify({ summary: 'All checks passed.', verdict: 'PASS' });
    expect(toArtifactMarkdown(wholeDoc)).toBe(
      'All checks passed.\n\n```json\n{\n  "summary": "All checks passed.",\n  "verdict": "PASS"\n}\n```',
    );
  });
});
