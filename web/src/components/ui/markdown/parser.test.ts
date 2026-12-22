import { describe, expect, test } from 'vitest';
import {
  getTableMetadata,
  hasBlockMarkdown,
  isSafeHref,
  parseMarkdownBlocks as blocks,
  parseMarkdownDocument,
  stripInlineMarkdown,
  tokenizeInlineMarkdown as inline,
} from './parser';

const text = (value: string) => ({ kind: 'text', value });
const link = (href: string, label = href) => ({ kind: 'link', label, href });

describe('block adapter', () => {
  test('1: keeps pipes inside code and math cells, and records authored alignment', () => {
    const [table] = blocks('| T | E | C |\n| :-: | --- | --: |\n| `a | b` | $|x|$ | 1 |\n| x \\| y | $0.12 |\nafter');
    expect(table).toEqual({
      kind: 'table',
      headers: ['T', 'E', 'C'],
      alignments: ['center', 'left', 'right'],
      rows: [['`a | b`', '$|x|$', '1'], ['x | y', '$0.12', '']],
    });
    expect(getTableMetadata(table)).toEqual({ explicitAlignments: [true, false, true] });
  });

  test('2, 3: display math spans blank lines, and unclosed fences and math are open', () => {
    expect(blocks('para\n$$\na\n\nb\n$$\n\\[ x \\]\n```math\ny\n```')).toEqual([
      { kind: 'paragraph', text: 'para' },
      { kind: 'math', tex: 'a\n\nb' },
      { kind: 'math', tex: 'x' },
      { kind: 'math', tex: 'y' },
    ]);
    expect(blocks('$$x$$ is prose')).toEqual([{ kind: 'paragraph', text: '$$x$$ is prose' }]);
    expect(blocks('$$\ny')).toEqual([{ kind: 'math', tex: 'y', open: true }]);
    expect(blocks('```math\ny')).toEqual([{ kind: 'math', tex: 'y', open: true }]);
    expect(blocks('````ts\na\n```')).toEqual([{ kind: 'code', language: 'ts', code: 'a\n```', open: true }]);
    expect(blocks('~~~c++ title="x"\na\n~~~\n')).toEqual([{ kind: 'code', language: 'c++', code: 'a' }]);
  });

  test('9: indented code and block HTML stay paragraph text', () => {
    expect(blocks('a\n\n    code\n\nb\n<div>\n<b>x</b>\n</div>')).toEqual([
      { kind: 'paragraph', text: 'a' },
      { kind: 'paragraph', text: 'code' },
      { kind: 'paragraph', text: 'b <div> <b>x</b> </div>' },
    ]);
  });

  test('10: lists split first text, task state and children', () => {
    expect(blocks('- [x] a\n\n  more\n- [ ] b\n- c')).toEqual([{
      kind: 'list',
      ordered: false,
      items: ['a', 'b', 'c'],
      checks: [true, false, null],
      children: [[{ kind: 'paragraph', text: 'more' }], null, null],
    }]);
    expect(blocks('1. a\n2. b')).toEqual([{ kind: 'list', ordered: true, items: ['a', 'b'] }]);
    // Only the checkbox is removed; a bracketed label after it is content, in tight and loose lists.
    expect(blocks('- [ ] [1] Fix login\n- [x] [P] Build')).toEqual([{
      kind: 'list', ordered: false, items: ['[1] Fix login', '[P] Build'], checks: [false, true],
    }]);
    expect(blocks('- [ ] [1] a\n\n- [x] b')).toEqual([{ kind: 'list', ordered: false, items: ['[1] a', 'b'], checks: [false, true] }]);
    // Children indented less than the marker width still belong to the item.
    expect(blocks('10. a\n   - b\n11. c')).toEqual([{
      kind: 'list', ordered: true, items: ['a', 'c'], start: 10, children: [[{ kind: 'list', ordered: false, items: ['b'] }], null],
    }]);
  });

  test('keeps a table inside its list item', () => {
    expect(blocks('1. a\n   | H |\n   | --- |\n   | x |\n2. b')).toEqual([{
      kind: 'list', ordered: true, items: ['a', 'b'], children: [[{ kind: 'table', headers: ['H'], alignments: ['left'], rows: [['x']] }], null],
    }]);
  });

  test('parses quotes and all five alerts', () => {
    expect(blocks('> a\n> - b')).toEqual([{
      kind: 'blockquote', text: 'a\n- b', blocks: [{ kind: 'paragraph', text: 'a' }, { kind: 'list', ordered: false, items: ['b'] }],
    }]);
    for (const alert of ['note', 'tip', 'important', 'warning', 'caution']) {
      expect(blocks(`> [!${alert.toUpperCase()}]\n> body`)).toEqual([
        { kind: 'blockquote', text: 'body', blocks: [{ kind: 'paragraph', text: 'body' }], alert },
      ]);
    }
  });

  test('joins soft wraps, keeps raw lines on request, and normalizes line endings once', () => {
    let calls = 0;
    const source = Object.assign(new String('中文\r\n换行\r\nab\r\ncd  \r\nef'), {
      replace(this: string, pattern: RegExp, value: string) { calls += 1; return String(this).replace(pattern, value); },
    }) as unknown as string;
    expect(blocks(source)).toEqual([{ kind: 'paragraph', text: '中文换行 ab cd  \nef' }]);
    expect(calls).toBe(1);
    expect(parseMarkdownDocument('a\nb', { preserveParagraphLines: true }).blocks).toEqual([{ kind: 'paragraph', text: 'a\nb' }]);
    expect(blocks('a\nb\n---\nT\n===')).toEqual([
      { kind: 'paragraph', text: 'a b' }, { kind: 'hr' }, { kind: 'heading', level: 1, text: 'T' },
    ]);
  });

  test('limits nesting depth instead of overflowing the stack', () => {
    const depth = [...Array(100).keys()];
    const quotes = depth.map((i) => `${'> '.repeat(i + 1)}q${i}`).join('\n');
    const lists = depth.map((i) => `${'  '.repeat(i)}- l${i}`).join('\n');
    expect(JSON.stringify(blocks(quotes))).toContain('q99');
    expect(JSON.stringify(blocks(lists))).toContain('l99');
    expect(() => blocks(`${'>'.repeat(20000)} x\n\n${'- '.repeat(20000)}x`)).not.toThrow();
  });

  test('detects block Markdown', () => {
    for (const sample of ['a\nb', '# h', '- a', '2. a', '> q', '---', '```js', '$$x$$', '\\[x\\]']) expect(hasBlockMarkdown(sample)).toBe(true);
    for (const sample of ['plain', '#tag', '**b**', '$x$', '-5']) expect(hasBlockMarkdown(sample)).toBe(false);
  });
});

describe('inline adapter', () => {
  test('4, 5, 6: identifiers, CJK punctuation, nested emphasis and paths', () => {
    const literal = 'run_id __init__.py __proto__ _private_var 2 * 3 * 4 src/**/*.ts';
    expect(inline(literal)).toEqual([text(literal)]);
    expect(inline('**重点：**内容')).toEqual([{ kind: 'bold', value: '重点：' }, text('内容')]);
    expect(inline('***x***')).toEqual([{ kind: 'bold', value: '*x*' }]);
    expect(inline('**a *b* `**`** _c_')).toEqual([{ kind: 'bold', value: 'a *b* `**`' }, text(' '), { kind: 'italic', value: 'c' }]);
  });

  test('a literal trailing star does not pair with later bold markers', () => {
    expect(inline('UI-P*），见下。\n**状态**')).toEqual([text('UI-P*），见下。\n'), { kind: 'bold', value: '状态' }]);
  });

  test('7, 8: trims bare URLs and leaves www, e-mail and single tildes alone', () => {
    expect(inline('见 https://a.com/b。 然后')).toEqual([text('见 '), link('https://a.com/b'), text('。 然后')]);
    expect(inline('(https://a.com/x(y)).')).toEqual([text('('), link('https://a.com/x(y)'), text(').')]);
    expect(inline(`https://a.com/${')'.repeat(20000)}`)[0]).toEqual(link('https://a.com/'));
    // The replaced parser only trimmed at the end of the URL and kept `。然后` in the link here.
    expect(inline('https://a.com/b。然后')).toEqual([link('https://a.com/b'), text('。然后')]);
    expect(inline('www.foo.com a@b.com ~one~')).toEqual([text('www.foo.com a@b.com ~one~')]);
    expect(inline('~~two~~')).toEqual([{ kind: 'strike', value: 'two' }]);
  });

  test('9, 11: inline HTML, unsafe links and images never become markup', () => {
    expect(inline('<b>x</b><br/>y')).toEqual([text('<b>x</b>'), { kind: 'br' }, text('y')]);
    expect(inline('a<br>b', { allowBr: false })).toEqual([text('a<br>b')]);
    expect(inline('See [cli.py](D:/repo/src/cli.py:190) now')).toEqual([text('See '), text('cli.py'), text(' now')]);
    expect(inline('[**x** y](javascript:alert(1))[z](data:text/html,hi)')).toEqual([{ kind: 'bold', value: 'x' }, text(' y'), text('z')]);
    expect(inline('![logo](https://a.com/i.png)![alt](D:/i.png)')).toEqual([link('https://a.com/i.png', 'logo'), text('alt')]);
    expect(inline('[a](https://a.com) https://b.com', { allowLinks: false })).toEqual([text('[a](https://a.com) https://b.com')]);
    expect(['https://a.com', 'mailto:a@b.co', 'javascript:x', 'data:x', '/a', 'mailto:a'].map(isSafeHref)).toEqual([true, true, false, false, false, false]);
  });

  test('separates math from currency', () => {
    for (const plain of ['from $0.12 to $0.45', '$5-$10', '$HOME/bin']) expect(inline(plain)).toEqual([text(plain)]);
    expect(inline('$a^2$ and \\(b|c\\)')).toEqual([{ kind: 'math', value: 'a^2' }, text(' and '), { kind: 'math', value: 'b|c' }]);
  });

  test('resolves reference links, first definition first', () => {
    const { blocks: parsed, definitions } = parseMarkdownDocument('[Docs]: https://a.com "T"\n[docs]: https://b.com\n[bad]: javascript:x\n\n[Guide][DOCS]');
    expect(parsed).toEqual([{ kind: 'paragraph', text: '[Guide][DOCS]' }]);
    expect([...definitions]).toEqual([['docs', { href: 'https://a.com', title: 'T' }], ['bad', { href: 'javascript:x' }]]);
    expect(inline('[Guide][DOCS] [docs][] [x][bad] [y][none]', { definitions })).toEqual([
      { ...link('https://a.com', 'Guide'), title: 'T' }, text(' '), { ...link('https://a.com', 'docs'), title: 'T' }, text(' '), text('x'), text(' [y][none]'),
    ]);
  });

  test('strips inline Markdown', () => {
    expect(stripInlineMarkdown('Run **`pytest`** and [*docs*](https://a.com)<br>now')).toBe('Run pytest and docs now');
  });

  test('L0 regressions: nested def labels, linear alternating lists, table row validation, nested ordered tasks, adjacent defs, spaced alerts', () => {
    expect(blocks('- [P0]: 修复登录\n- [P1]: done')).toEqual([{ kind: 'list', ordered: false, items: ['[P0]: 修复登录', '[P1]: done'] }]);
    const alt = '- a\n* b\n'.repeat(1500);
    const t0 = performance.now();
    expect(blocks(alt).length).toBe(3000);
    expect(performance.now() - t0).toBeLessThan(500);
    const nonTable = blocks('| heading |\n| - | OK |\n| - | FAIL |');
    expect(nonTable[0].kind).toBe('paragraph');
    expect(JSON.stringify(nonTable)).toContain('OK');
    const nestedTask = blocks('- [ ] a\n  2) [x] verify\n  3) [ ] merge\n- [x] b');
    expect(nestedTask[0]).toMatchObject({ kind: 'list', ordered: false, checks: [false, true] });
    expect((nestedTask[0] as { children?: unknown[] }).children?.[0]).toEqual([
      { kind: 'list', ordered: true, start: 2, items: ['verify', 'merge'], checks: [true, false] },
    ]);
    const adj = parseMarkdownDocument('[Guide][id]\n[id]: https://example.com');
    expect(adj.blocks).toEqual([{ kind: 'paragraph', text: '[Guide][id]' }]);
    expect(adj.definitions.get('id')).toEqual({ href: 'https://example.com' });
    expect(blocks('>  [!NOTE]\n> body')[0]).toMatchObject({ kind: 'blockquote', alert: 'note' });
  });
});
