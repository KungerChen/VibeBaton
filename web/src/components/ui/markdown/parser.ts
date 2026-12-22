import { Marked, Tokenizer, type MarkedExtension, type Token, type TokenizerExtension, type Tokens } from 'marked';
import type { AlertKind, InlineToken, LinkDefinition, MarkdownBlock, TableMetadata } from './types';

/**
 * Adapter from `marked` tokens to our MarkdownBlock / InlineToken shapes.
 *
 * `marked` owns the grammar. The overrides below only cover display math, GitHub alerts, table cells holding
 * code or math pipes, CJK-friendly emphasis, engineering identifiers, and plain-text HTML. No HTML is produced.
 */

const MAX_BLOCK_DEPTH = 8;
const MAX_STRIP_DEPTH = 6;

// One `$...$` span: no space inside either end, and no digit after the close, so "$5-$10" stays currency.
const DOLLAR_MATH = String.raw`\$(?![\s$])(?:\\[\s\S]|[^\\$\s]|[^\S\n](?!\$))+\$(?![$\d])`;
const DOLLAR_MATH_RE = new RegExp(`^${DOLLAR_MATH}`);
const PAREN_MATH_RE = /^\\\(((?:\\[^)]|[^\\\n])+)\\\)/;
const DISPLAY_MATH_RE = /^[ \t]*(?:\$\$([\s\S]*?)(\$\$[ \t]*(?:\n|$)|$)|\\\[([\s\S]*?)(\\\][ \t]*(?:\n|$)|$))/;
const ALERT_RE = /^[ \t]*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*(?:\n|$)/i;
const QUOTE_LINES_RE = /^(?: {0,3}>[^\n]*(?:\n|$))+/;
const PIPE_LINES_RE = /^(?:[^\n|]*\|[^\n]*(?:\n|$))+/;
const SETEXT_LINE_RE = /^[^\n]+\n {0,3}(?:=+|-{2,})[ \t]*(?:\n|$)/;
const LIST_MARKER_RE = /^ *(?:[-*+]|\d{1,9}[.)]) {1,4}(?=\S)/;
const CELL_PARTS_RE = /\\\||[^\\|]+|[\s\S]/g;
const CELL_PARTS_AWARE_RE = new RegExp(
  String.raw`\\\||(${'`'}+)(?:[^${'`'}]|[^${'`'}][\s\S]*?[^${'`'}])\1(?!${'`'})|${'`'}+|${DOLLAR_MATH}|[^\\|${'`'}$]+|[\s\S]`,
  'g',
);
const CJK = '[\\u4E00-\\u9FFF\\u3400-\\u4DBF\\u3040-\\u30FF\\uAC00-\\uD7AF]';
const SOFT_BREAK_RE = new RegExp(`(?: {2,}|\\\\)\\n|(${CJK})\\n(?=${CJK})|\\n`, 'g');
const BLOCK_START_RE =
  /^(?:#{1,6}\s+\S|`{3,}[^`]*$|~{3}|(?:[-*+]|\d+[.)])\s+\S|>|(?:-\s*){3,}$|(?:_\s*){3,}$|(?:\*\s*){3,}$|\$\$.+\$\$$|\\\[.+\\\]$)/;

// Spans whose content must not open or close emphasis: code, links, autolinks and math.
const EMPHASIS_SKIP_RE = new RegExp([
  /(`+)[^`]+\1(?!`)/.source,
  /\[(?:[^[\]`]|`[^`]*`)*?\]\((?:\\[\s\S]|[^\\()]|\((?:\\[\s\S]|[^\\()])*\))*\)/.source,
  /<(?:https?|mailto):[^\s<>]*>/.source,
  DOLLAR_MATH,
].join('|'), 'g');
const BR_TAG_RE = /^<br\s*\/?>/i;
const BARE_URL_RE = /^https?:\/\/[^\s<>"'`。，；：！？、】》]+/i;
const DUNDER_RE = /^__[a-z][a-z0-9_]*__(?![A-Za-z0-9_])/;

const tableMetadata = new WeakMap<object, TableMetadata>();

export function getTableMetadata(block: object): TableMetadata | undefined {
  return tableMetadata.get(block);
}

export function isSafeHref(href: string): boolean {
  const trimmed = href.trim();
  if (/^mailto:/i.test(trimmed)) {
    return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed.slice(7).split('?')[0]);
  }
  if (!/^https?:\/\//i.test(trimmed)) return false;
  try {
    return /^https?:$/.test(new URL(trimmed).protocol);
  } catch {
    return false;
  }
}

/** Split a table row; only when the plain split misses the column count are code and math pipes protected. */
function splitTableRow(line: string, columns?: number): string[] {
  const body = line.trim().replace(/^\|/, '').replace(/(^|[^\\])\|$/, '$1');
  const split = (parts: RegExp) => {
    const cells = [''];
    for (const [part] of body.matchAll(parts)) {
      if (part === '|') cells.push('');
      else cells[cells.length - 1] += part === '\\|' ? '|' : part;
    }
    return cells.map((cell) => cell.trim());
  };
  const plain = split(CELL_PARTS_RE);
  if (columns === undefined || plain.length === columns) return plain;
  const aware = split(CELL_PARTS_AWARE_RE);
  return aware.length === columns ? aware : plain;
}

function matchDisplayMath(src: string): { raw: string; tex: string; open: boolean } | undefined {
  const match = DISPLAY_MATH_RE.exec(src);
  if (!match) return undefined;
  const dollar = match[1] !== undefined;
  const body = match[1] ?? match[3];
  const open = !(match[2] ?? match[4]);
  const [firstLine] = body.split('\n', 1);
  // Text after a closing marker, or after an opening `$$` that spans lines, means this is ordinary prose.
  if (firstLine.includes(dollar ? '$$' : '\\]')) return undefined;
  if (dollar && firstLine.trim() && (open || firstLine !== body)) return undefined;
  return { raw: match[0], tex: body.trim(), open };
}

const extensions: TokenizerExtension[] = [
  {
    name: 'displayMath',
    level: 'block',
    tokenizer(src) {
      const math = matchDisplayMath(src);
      return math && { type: 'displayMath', ...math };
    },
  },
  {
    name: 'adjacentDef',
    level: 'block',
    tokenizer(src) {
      if (blockDepth > 0 || this.lexer.state.lastToken?.type !== 'paragraph') return undefined;
      const def = base.def.call(this.lexer.tokenizer, src);
      if (!def) return undefined;
      if (!this.lexer.tokens.links[def.tag]) {
        this.lexer.tokens.links[def.tag] = { href: def.href, title: def.title };
      }
      return { type: 'adjacentDef', raw: def.raw };
    },
  },
  {
    name: 'alertMarker',
    level: 'block',
    tokenizer(src, tokens) {
      const match = tokens.length === 0 && this.lexer.state.inBlockquote ? ALERT_RE.exec(src) : null;
      return match ? { type: 'alertMarker', raw: match[0], text: match[0].trim(), alert: match[1].toLowerCase() } : undefined;
    },
  },
  {
    name: 'inlineMath',
    level: 'inline',
    tokenizer(src, tokens) {
      if (src[0] === '$' && /[A-Za-z0-9$]/.test(tokens.at(-1)?.raw.slice(-1) ?? '')) return undefined;
      const match = DOLLAR_MATH_RE.exec(src) ?? PAREN_MATH_RE.exec(src);
      const text = match && (match[1]?.trim() ?? match[0].slice(1, -1));
      return match && text ? { type: 'inlineMath', raw: match[0], text } : undefined;
    },
  },
];

/**
 * Line up under-indented children (`10. a` followed by `   - b`), which models write often, with their item's
 * content. Only the leading list is returned, so the caller maps the token back by line count.
 */
function markerKind(marker: string): string {
  const trimmed = marker.trim();
  return /^\d/.test(trimmed) ? trimmed.slice(-1) : trimmed[0];
}

function alignListChildren(src: string): string {
  const siblingIndent = src.search(/\S/) + 1;
  const firstMarker = LIST_MARKER_RE.exec(src)?.[0];
  const listKind = firstMarker ? markerKind(firstMarker) : '';
  let result = '';
  let content = 0;
  let shift: number | null = 0; // null until the item's first indented line sets it
  let afterBlank = false;
  for (const [line] of src.matchAll(/[^\n]*\n|[^\n]+$/g)) {
    const blank = !line.trim();
    const indent = /^[ \t]*/.exec(line)![0].replace(/\t/g, '    ').length;
    if (!blank && indent <= siblingIndent) {
      const marker = LIST_MARKER_RE.exec(line)?.[0];
      if (!marker && afterBlank) break;
      if (marker && listKind && markerKind(marker) !== listKind) break;
      content = marker?.length ?? content;
      shift = marker ? null : 0;
    } else if (!blank) {
      shift ??= Math.max(0, content - indent);
    }
    result += blank ? line : ' '.repeat(shift ?? 0) + line;
    afterBlank = blank;
  }
  return result;
}

let blockDepth = 0;

/** Run a recursive block rule, or decline it so the source stays paragraph text once nesting is too deep. */
function nested<T>(parse: () => T): T | undefined {
  if (blockDepth >= MAX_BLOCK_DEPTH) return undefined;
  blockDepth += 1;
  try {
    return parse();
  } finally {
    blockDepth -= 1;
  }
}

const isSpace = (ch: string | undefined) => ch === undefined || /\s/.test(ch);

/**
 * Match emphasis by delimiter runs; a run closes when it follows a non-space character. CommonMark's punctuation
 * rule is skipped on purpose because it leaves `**重点：**内容` unparsed. `masked` is marked's copy of the full
 * inline source with code, links, math and escapes blanked out.
 */
function matchEmphasis(src: string, masked: string): { raw: string; text: string; size: number } | undefined {
  const marker = /^(?:\*{1,3}(?!\*)|_{1,3}(?!_)|~~(?!~))/.exec(src)?.[0];
  if (!marker || isSpace(src[marker.length])) return undefined;
  const size = marker.length;
  const ch = marker[0];
  const start = masked.length - src.length;
  // Glob and path stars such as `src/**` or `lib/*.ts` are not emphasis.
  const isPathStar = (before = '', after = '') => (
    ch === '*' && Number(/[\\/]/.test(before)) + Number(/[\\/]/.test(after)) >= Math.min(size, 2)
  );
  if (isPathStar(masked[start - 1], src[size])) return undefined;
  if (ch === '_' && (/\w/.test(masked[start - 1] ?? '') || DUNDER_RE.test(src))) return undefined;

  const runs = ch === '*' ? /\*+/g : ch === '_' ? /_+/g : /~+/g;
  runs.lastIndex = start + size;
  for (let run = runs.exec(masked); run; run = runs.exec(masked)) {
    const length = run[0].length;
    const end = run.index + length;
    const close = end - size;
    // A double run inside single emphasis is nested bold, not a close.
    if (isSpace(masked[run.index - 1]) || length < size || (size === 1 && length === 2)) continue;
    if (isPathStar(masked[close - 1], masked[end])) continue;
    if (ch === '_' && /^[./:-]?[A-Za-z0-9]/.test(masked.slice(end, end + 2))) continue;
    const inner = src.slice(size, close - start);
    return { raw: src.slice(0, end - start), text: size === 3 ? ch + inner + ch : inner, size };
  }
  return undefined;
}

/** Drop trailing punctuation and unbalanced closing parentheses from a bare URL. */
function trimBareUrl(raw: string): string {
  let extra = raw.split(')').length - raw.split('(').length;
  let end = raw.length;
  while (/[.,;:!?]/.test(raw[end - 1] ?? '') || (raw[end - 1] === ')' && extra > 0)) {
    end -= 1;
    if (raw[end] === ')') extra -= 1;
  }
  return raw.slice(0, end);
}

const base = Tokenizer.prototype;
const decline = () => undefined;

const grammar: MarkedExtension = {
  gfm: true,
  extensions,
  tokenizer: {
    code: decline,
    html: decline,
    def(src) {
      return blockDepth > 0 ? undefined : base.def.call(this, src);
    },
    blockquote(src) {
      const lines = QUOTE_LINES_RE.exec(src)?.[0];
      return lines ? nested(() => base.blockquote.call(this, lines)) : undefined;
    },
    list(src) {
      const state = this.lexer.state;
      const saved = blockDepth > 0 && state.lastToken?.type === 'text' ? state.lastToken : undefined;
      if (saved) state.lastToken = undefined;
      try {
        if (!LIST_MARKER_RE.test(src)) return nested(() => base.list.call(this, src));
        const token = nested(() => base.list.call(this, alignListChildren(src)));
        return token && { ...token, raw: src.split('\n', token.raw.split('\n').length).join('\n') };
      } finally {
        if (saved) state.lastToken = saved;
      }
    },
    table(src) {
      const lines = PIPE_LINES_RE.exec(src)?.[0].replace(/\n$/, '').split('\n') ?? [];
      if (lines.length < 2) return undefined;
      const rule = splitTableRow(lines[1]);
      const headers = splitTableRow(lines[0], rule.length);
      if (rule.length !== headers.length || !rule.every((cell) => /^:?-+:?$/.test(cell))) return undefined;
      // marked decides where the table ends and how columns align; cells are split again from the raw rows.
      const row = (cells: string[]) => `|${cells.join('|')}|`;
      const shape = [row(headers.map(() => 'x')), row(rule), ...lines.slice(2)];
      const token = base.table.call(this, shape.join('\n'));
      if (!token) return undefined;
      const toCell = (text: string) => ({ text, tokens: [], header: false, align: null });
      const used = lines.slice(0, token.rows.length + 2);
      const rows = used.slice(2).map((line) => {
        const cells = splitTableRow(line, headers.length);
        return headers.map((_, i) => toCell(cells[i] ?? ''));
      });
      return { ...token, raw: used.join('\n'), header: headers.map(toCell), rows };
    },
    lheading(src) {
      // Only a single line can become a Setext heading; `a\nb\n---` is a paragraph and a rule.
      return this.lexer.state.lastToken?.type !== 'paragraph' && SETEXT_LINE_RE.test(src) ? false : undefined;
    },
    paragraph(src) {
      const token = base.paragraph.call(this, src);
      if (!token) return token;
      for (const { index } of token.raw.matchAll(/\n/g)) {
        const rest = src.slice(index + 1);
        const interrupts = Boolean(matchDisplayMath(rest))
          || (blockDepth === 0 && /^ {0,3}\[[^\]\n]+\]:[ \t]+\S/.test(rest) && Boolean(base.def.call(this, rest)))
          || (blockDepth > 0 && /^ {0,3}\d{1,9}[.)] {1,4}\S/.test(rest));
        if (interrupts) {
          this.lexer.inlineQueue.pop();
          return base.paragraph.call(this, src.slice(0, index));
        }
      }
      return token;
    },
    tag(src) {
      const raw = BR_TAG_RE.exec(src)?.[0];
      return raw ? { type: 'html', raw, text: raw, block: false, inLink: false, inRawBlock: false } : undefined;
    },
    link(src) {
      const token = base.link.call(this, src);
      if (!token?.href) return undefined;
      return { ...token, text: this.rules.inline.link.exec(src)?.[1] ?? token.text };
    },
    reflink(src, links) {
      // Only [label][ref] and [label][]; a lone [label] stays text.
      const match = this.rules.inline.reflink.exec(src) ?? this.rules.inline.nolink.exec(src);
      if (!match || !/\]\[[^[\]]*\]$/.test(match[0])) return undefined;
      const token = base.reflink.call(this, src, links);
      return token && token.type !== 'text' ? { ...token, text: match[1] } : token;
    },
    emStrong(src, masked) {
      const match = src[0] === '~' ? undefined : matchEmphasis(src, masked);
      return match && { type: match.size === 1 ? 'em' : 'strong', raw: match.raw, text: match.text, tokens: [] };
    },
    del(src, masked) {
      const match = src[0] === '~' ? matchEmphasis(src, masked) : undefined;
      return match && { type: 'del', raw: match.raw, text: match.text, tokens: [] };
    },
    autolink: (src) => (/^<(?:https?:\/\/|mailto:)/i.test(src) ? false : undefined),
    url(src) {
      const href = trimBareUrl(BARE_URL_RE.exec(src)?.[0] ?? '');
      return isSafeHref(href) ? { type: 'link', raw: href, href, text: href, autolink: true, tokens: [] } : undefined;
    },
    inlineText(src) {
      // Stop before the next `$` so the inlineMath extension gets a turn.
      const dollar = src.indexOf('$', 1);
      return base.inlineText.call(this, dollar === -1 ? src : src.slice(0, dollar));
    },
  },
};

// Module-local instances; the global `marked` is never touched.
const withLinks = new Marked(grammar);
const withoutLinks = new Marked(grammar, {
  tokenizer: { link: decline, reflink: decline, autolink: decline, url: decline },
});

/** Join soft-wrapped lines: no space between CJK characters, and authored hard breaks survive. */
function joinSoftBreaks(text: string, preserveLines: boolean): string {
  if (preserveLines) return text;
  return text.replace(SOFT_BREAK_RE, (match: string, cjk?: string) => cjk ?? (match.length > 1 ? match : ' '));
}

function toFencedBlock({ raw, lang, text }: Tokens.Code): MarkdownBlock {
  const fence = /^ *(`+|~+)/.exec(raw)?.[1] ?? '';
  const lastLine = /\n(.*)$/.exec(raw.trimEnd())?.[1].trim() ?? '';
  const closed = lastLine.startsWith(fence) && !lastLine.replaceAll(fence[0], '');
  const open = closed ? {} : { open: true as const };
  const language = lang?.split(/\s+/)[0] ?? '';
  if (/^math$/i.test(language)) return { kind: 'math', tex: text.trim(), ...open };
  return { kind: 'code', language, code: text.replace(/\n$/, ''), ...open };
}

function toListBlock(token: Tokens.List, preserveLines: boolean): MarkdownBlock {
  const parts = token.items.map((item) => {
    const body = item.tokens.filter((child) => child.type !== 'checkbox');
    const rest = body.findIndex((child) => child.type !== 'text' && child.type !== 'paragraph');
    const lead = rest === -1 ? body : body.slice(0, rest);
    const text = lead.map((child) => (child as Tokens.Text).text).join('\n').replace(/\n[ \t]+/g, '\n');
    const children = rest === -1 ? [] : toBlocks(body.slice(rest), preserveLines);
    return {
      // marked puts the checkbox source back into the text of loose items only.
      text: joinSoftBreaks(item.task && item.loose ? text.replace(/^\[[^\]]\]\s+/, '') : text, preserveLines),
      check: item.task ? item.checked === true : null,
      children: children.length > 0 ? children : null,
    };
  });
  return {
    kind: 'list',
    ordered: token.ordered,
    items: parts.map((part) => part.text),
    ...(token.start && token.start !== 1 ? { start: token.start } : {}),
    ...(parts.some((part) => part.check !== null) ? { checks: parts.map((part) => part.check) } : {}),
    ...(parts.some((part) => part.children) ? { children: parts.map((part) => part.children) } : {}),
  };
}

function toQuoteBlock({ text, tokens }: Tokens.Blockquote, preserveLines: boolean): MarkdownBlock {
  const alert = tokens[0]?.type === 'alertMarker' ? (tokens[0] as Tokens.Generic).alert as AlertKind : undefined;
  const blocks = toBlocks(alert ? tokens.slice(1) : tokens, preserveLines);
  return {
    kind: 'blockquote',
    text: alert ? text.split('\n').slice(1).join('\n') : text,
    ...(blocks.length > 0 ? { blocks } : {}),
    ...(alert ? { alert } : {}),
  };
}

function toTableBlock({ header, rows, align }: Tokens.Table): MarkdownBlock {
  const block: MarkdownBlock = {
    kind: 'table',
    headers: header.map((cell) => cell.text),
    alignments: align.map((value) => value ?? 'left'),
    rows: rows.map((row) => row.map((cell) => cell.text)),
  };
  tableMetadata.set(block, { explicitAlignments: align.map((value) => value !== null) });
  return block;
}

function toBlocks(tokens: Token[], preserveLines: boolean): MarkdownBlock[] {
  const blocks: MarkdownBlock[] = [];
  let paragraph: string[] = [];
  const flush = () => {
    if (paragraph.length > 0) {
      blocks.push({ kind: 'paragraph', text: joinSoftBreaks(paragraph.join('\n'), preserveLines) });
    }
    paragraph = [];
  };
  for (const token of tokens as Tokens.Generic[]) {
    // Declined rules (HTML, over-deep nesting) can split one paragraph into adjacent tokens; collect them again.
    if (token.type === 'paragraph' || token.type === 'text' || token.type === 'alertMarker') {
      paragraph.push(token.text);
      continue;
    }
    flush();
    if (token.type === 'heading') blocks.push({ kind: 'heading', level: token.depth, text: token.text });
    else if (token.type === 'code') blocks.push(toFencedBlock(token as Tokens.Code));
    else if (token.type === 'displayMath') {
      blocks.push({ kind: 'math', tex: token.tex, ...(token.open ? { open: true } : {}) });
    } else if (token.type === 'list') blocks.push(toListBlock(token as Tokens.List, preserveLines));
    else if (token.type === 'blockquote') blocks.push(toQuoteBlock(token as Tokens.Blockquote, preserveLines));
    else if (token.type === 'table') blocks.push(toTableBlock(token as Tokens.Table));
    else if (token.type === 'hr') blocks.push({ kind: 'hr' });
  }
  flush();
  return blocks;
}

export function parseMarkdownDocument(
  markdown: string,
  options?: { preserveParagraphLines?: boolean },
): { blocks: MarkdownBlock[]; definitions: Map<string, LinkDefinition> } {
  // Tests count parses through this single .replace call on the incoming value.
  const source = String(markdown.replace(/\r\n?/g, '\n'));
  const lexer = new withLinks.Lexer(withLinks.defaults);
  // HTML is plain text here, so an HTML line must not end the list item above it.
  const { rules } = lexer.tokenizer;
  lexer.tokenizer.rules = { ...rules, other: { ...rules.other, htmlBeginRegex: () => /(?!)/ } };
  // Block tokens only: render.tsx tokenizes inline Markdown itself.
  const blocks = toBlocks(lexer.blockTokens(source), options?.preserveParagraphLines ?? false);
  const definitions = new Map<string, LinkDefinition>();
  for (const [key, { href, title }] of Object.entries(lexer.tokens.links)) {
    definitions.set(key, { href: href ?? '', ...(title ? { title } : {}) });
  }
  return { blocks, definitions };
}

export function parseMarkdownBlocks(markdown: string): MarkdownBlock[] {
  return parseMarkdownDocument(markdown).blocks;
}

export function hasBlockMarkdown(text: string): boolean {
  return /[\r\n]/.test(text) || BLOCK_START_RE.test(text.trim());
}

const INLINE_KINDS: Record<string, 'code' | 'bold' | 'italic' | 'strike' | 'math' | undefined> = {
  codespan: 'code', strong: 'bold', em: 'italic', del: 'strike', inlineMath: 'math',
};

export function tokenizeInlineMarkdown(
  text: string,
  options: { definitions?: ReadonlyMap<string, LinkDefinition>; allowBr?: boolean; allowLinks?: boolean } = {},
): InlineToken[] {
  const instance = options.allowLinks === false ? withoutLinks : withLinks;
  const lexer = new instance.Lexer(instance.defaults);
  const { rules } = lexer.tokenizer;
  lexer.tokenizer.rules = { ...rules, inline: { ...rules.inline, blockSkip: EMPHASIS_SKIP_RE } };
  if (options.definitions && text.includes('[')) {
    for (const [key, definition] of options.definitions) lexer.tokens.links[key] = definition;
  }

  const result: InlineToken[] = [];
  let plain = '';
  const push = (...tokens: InlineToken[]) => {
    if (plain) result.push({ kind: 'text', value: plain });
    plain = '';
    result.push(...tokens);
  };
  for (const token of lexer.inlineTokens(text) as Tokens.Generic[]) {
    const value: string = token.text;
    const kind = INLINE_KINDS[token.type];
    if (kind) push({ kind, value });
    else if (token.type === 'escape') plain += value;
    else if (token.type === 'br' || (token.type === 'html' && options.allowBr !== false)) push({ kind: 'br' });
    else if ((token.type === 'link' || token.type === 'image') && isSafeHref(token.href)) {
      const label = value || (token.type === 'image' ? token.href : '');
      push({ kind: 'link', label, href: token.href, ...(token.title ? { title: token.title } : {}) });
    } else if (token.type === 'link' && !token.autolink) {
      // An unsafe link leaves only its label, kept apart from the surrounding text.
      const label = tokenizeInlineMarkdown(value, options);
      push(...(label.length > 0 ? label : [{ kind: 'text', value } as const]));
    } else if (token.type === 'image') push({ kind: 'text', value: value || token.href });
    else plain += token.raw;
  }
  push();
  return result;
}

export function stripInlineMarkdown(text: string, depth = 0): string {
  if (!text || depth >= MAX_STRIP_DEPTH) return text;
  return tokenizeInlineMarkdown(text).map((token) => {
    if (token.kind === 'br') return ' ';
    if (token.kind === 'link') return stripInlineMarkdown(token.label, depth + 1);
    return token.kind === 'text' || token.kind === 'code' || token.kind === 'math'
      ? token.value
      : stripInlineMarkdown(token.value, depth + 1);
  }).join('').replace(/\s+/g, ' ');
}
