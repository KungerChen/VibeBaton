import { joinParagraphLines, tokenizeInlineMarkdown } from './inline';
import type { AlertKind, LinkDefinition, MarkdownBlock, TableAlign, TableMetadata } from './types';

const TABLE_SEPARATOR_RE =
  /^\s*\|?(?:\s*:?-{1,}:?\s*\|)+\s*:?-{1,}:?\s*\|?\s*$|^\s*\|\s*:?-{1,}:?\s*\|\s*$/;
const HEADING_RE = /^(#{1,6})\s+(.+?)\s*$/;
const FENCE_OPEN_RE = /^(`{3,}|~{3,})(.*)$/;
const HR_RE = /^(?:(?:-\s*){3,}|(?:_\s*){3,}|(?:\*\s*){3,})$/;
const SETEXT_H1_RE = /^=+\s*$/;
const SETEXT_H2_RE = /^-{2,}\s*$/;
const UL_RE = /^(\s*)([-*+])\s+(.*)$/;
const OL_RE = /^(\s*)(\d+)([.)])\s+(.*)$/;
const TASK_PREFIX_RE = /^\[([ xX])\]\s+(.*)$/;
const QUOTE_RE = /^>\s?(.*)$/;
const ALERT_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$/i;
const LINK_DEF_RE = /^\s{0,3}\[([^\]]+)\]:\s*<?([^\s>]+)>?(?:\s+(?:"([^"]*)"|'([^']*)'))?\s*$/;

const MAX_BLOCK_DEPTH = 8;

const TABLE_EXPLICIT_ALIGNMENTS = new WeakMap<object, TableMetadata>();

export function getTableExplicitAlignments(block: object): TableMetadata | undefined {
  return TABLE_EXPLICIT_ALIGNMENTS.get(block);
}

function splitTableRowStrict(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith('|')) trimmed = trimmed.slice(1);
  if (trimmed.endsWith('|') && !trimmed.endsWith('\\|')) trimmed = trimmed.slice(0, -1);

  const cells: string[] = [];
  let current = '';
  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i];
    if (ch === '\\' && trimmed[i + 1] === '|') {
      current += '|';
      i += 1;
      continue;
    }
    if (ch === '|') {
      cells.push(current.trim());
      current = '';
      continue;
    }
    current += ch;
  }
  cells.push(current.trim());
  return cells;
}

function splitTableRowCodeAndMathAware(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith('|')) trimmed = trimmed.slice(1);
  if (trimmed.endsWith('|') && !trimmed.endsWith('\\|')) trimmed = trimmed.slice(0, -1);

  const cells: string[] = [];
  let current = '';
  let i = 0;

  while (i < trimmed.length) {
    const ch = trimmed[i];
    if (ch === '\\' && trimmed[i + 1] === '|') {
      current += '|';
      i += 2;
      continue;
    }
    if (ch === '`') {
      let tickLen = 0;
      while (i + tickLen < trimmed.length && trimmed[i + tickLen] === '`') tickLen += 1;
      let close = i + tickLen;
      let found = -1;
      while (close < trimmed.length) {
        if (trimmed[close] === '`') {
          let closeLen = 0;
          while (close + closeLen < trimmed.length && trimmed[close + closeLen] === '`') closeLen += 1;
          if (closeLen === tickLen) {
            found = close;
            break;
          }
          close += closeLen;
          continue;
        }
        close += 1;
      }
      if (found !== -1) {
        current += trimmed.slice(i, found + tickLen);
        i = found + tickLen;
        continue;
      }
    }
    if (ch === '$' && trimmed[i + 1] !== '$') {
      const prev = i > 0 ? trimmed[i - 1] : undefined;
      const next = trimmed[i + 1];
      if ((prev === undefined || !/[A-Za-z0-9$]/.test(prev)) && next !== undefined && !/\s/.test(next)) {
        let close = i + 1;
        let found = -1;
        while (close < trimmed.length) {
          if (trimmed[close] === '\\' && close + 1 < trimmed.length) {
            close += 2;
            continue;
          }
          if (trimmed[close] === '$') {
            const after = trimmed[close + 1];
            if (!/\s/.test(trimmed[close - 1]) && after !== '$' && !(after !== undefined && /[0-9]/.test(after))) {
              found = close;
            }
            break;
          }
          close += 1;
        }
        if (found !== -1) {
          current += trimmed.slice(i, found + 1);
          i = found + 1;
          continue;
        }
      }
    }
    if (ch === '|') {
      cells.push(current.trim());
      current = '';
      i += 1;
      continue;
    }
    current += ch;
    i += 1;
  }
  cells.push(current.trim());
  return cells;
}

export function splitTableRow(line: string, expectedCols?: number): string[] {
  const strict = splitTableRowStrict(line);
  if (expectedCols !== undefined && strict.length !== expectedCols) {
    const aware = splitTableRowCodeAndMathAware(line);
    if (aware.length === expectedCols) {
      return aware;
    }
  }
  return strict;
}

function parseTableAlignments(line: string, colCount: number): { alignments: TableAlign[]; explicit: boolean[] } {
  const cells = splitTableRowStrict(line);
  const alignments: TableAlign[] = [];
  const explicit: boolean[] = [];
  for (let index = 0; index < colCount; index += 1) {
    const cell = cells[index] ?? '';
    const left = cell.startsWith(':');
    const right = cell.endsWith(':');
    explicit.push(left || right);
    if (left && right) alignments.push('center');
    else if (right) alignments.push('right');
    else alignments.push('left');
  }
  return { alignments, explicit };
}

function stripTrailingHeadingHashes(text: string): string {
  return text.replace(/\s+#+\s*$/, '').trim();
}

function parseFenceOpen(trimmedLine: string): { char: '`' | '~'; length: number; language: string } | null {
  const match = FENCE_OPEN_RE.exec(trimmedLine);
  if (!match) return null;
  const fence = match[1];
  const char = fence[0] as '`' | '~';
  const info = match[2].trim();
  if (char === '`' && info.includes('`')) return null;
  const language = info.split(/\s+/)[0] ?? '';
  return { char, length: fence.length, language };
}

function isFenceClose(trimmedLine: string, char: '`' | '~', minLength: number): boolean {
  if (!trimmedLine.startsWith(char)) return false;
  let i = 0;
  while (i < trimmedLine.length && trimmedLine[i] === char) i += 1;
  if (i < minLength) return false;
  return trimmedLine.slice(i).trim() === '';
}

function isBlockStart(line: string, nextLine: string | undefined): boolean {
  const trimmed = line.trim();
  if (!trimmed) return true;
  if (HEADING_RE.test(trimmed) || parseFenceOpen(trimmed) !== null || HR_RE.test(trimmed)) return true;
  if (trimmed.startsWith('$$') || trimmed.startsWith('\\[')) return true;
  if (UL_RE.test(line) || OL_RE.test(line) || QUOTE_RE.test(trimmed)) return true;
  if (trimmed.includes('|') && nextLine !== undefined && TABLE_SEPARATOR_RE.test(nextLine.trim())) return true;
  return false;
}

function indentWidth(raw: string): number {
  let width = 0;
  for (const ch of raw) {
    width += ch === '\t' ? 4 : 1;
  }
  return width;
}

function stripIndent(line: string, count: number): string {
  let removed = 0;
  let idx = 0;
  while (idx < line.length && removed < count) {
    if (line[idx] === '\t') {
      removed += 4;
      idx += 1;
    } else if (line[idx] === ' ') {
      removed += 1;
      idx += 1;
    } else {
      break;
    }
  }
  return line.slice(idx);
}

function collectDefinitions(lines: string[]): { bodyLines: string[]; definitions: Map<string, LinkDefinition> } {
  const definitions = new Map<string, LinkDefinition>();
  const bodyLines: string[] = [];
  let inFence: { char: '`' | '~'; length: number } | null = null;

  for (const line of lines) {
    const trimmed = line.trim();
    if (inFence) {
      if (isFenceClose(trimmed, inFence.char, inFence.length)) inFence = null;
      bodyLines.push(line);
      continue;
    }
    const fence = parseFenceOpen(trimmed);
    if (fence) {
      inFence = { char: fence.char, length: fence.length };
      bodyLines.push(line);
      continue;
    }
    const defMatch = LINK_DEF_RE.exec(line);
    if (defMatch) {
      const key = defMatch[1].trim().toLowerCase();
      const href = defMatch[2];
      const title = defMatch[3] ?? defMatch[4];
      if (!definitions.has(key)) {
        definitions.set(key, { href, ...(title ? { title } : {}) });
      }
      continue;
    }
    bodyLines.push(line);
  }
  return { bodyLines, definitions };
}

function parseListBlock(
  lines: string[],
  startIndex: number,
  ordered: boolean,
  baseIndent: number,
  depth: number,
  definitions: Map<string, LinkDefinition>,
  tableMeta: WeakMap<object, TableMetadata>,
  preserveParagraphLines: boolean,
): { block: MarkdownBlock; nextIndex: number } {
  const items: string[] = [];
  const checks: (boolean | null)[] = [];
  const children: (MarkdownBlock[] | null)[] = [];
  let startNumber = 1;
  let listDelimiter = '';
  let hasTask = false;
  let hasChildren = false;
  let i = startIndex;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();
    if (!trimmed) break;

    const match = ordered ? OL_RE.exec(line) : UL_RE.exec(line);
    if (!match) break;

    const itemIndent = indentWidth(match[1]);
    if (itemIndent !== baseIndent) break;
    const itemDelimiter = ordered ? match[3] : match[2];
    if (items.length === 0) {
      listDelimiter = itemDelimiter;
      if (ordered) startNumber = Number.parseInt(match[2], 10) || 1;
    } else if (itemDelimiter !== listDelimiter) {
      break;
    }

    let firstLineText = ordered ? match[4] : match[3];
    let checkState: boolean | null = null;
    const taskMatch = TASK_PREFIX_RE.exec(firstLineText);
    if (taskMatch) {
      hasTask = true;
      checkState = taskMatch[1].toLowerCase() === 'x';
      firstLineText = taskMatch[2];
    }

    const firstLines = [firstLineText];
    const childRawLines: string[] = [];
    const contentIndent = baseIndent + (ordered ? match[2].length + 2 : 2);
    i += 1;

    while (i < lines.length) {
      const nextLine = lines[i];
      const nextTrimmed = nextLine.trim();

      if (!nextTrimmed) {
        // Look ahead past blank lines to see if indented child blocks belong to this item or list continues
        let lookahead = i + 1;
        while (lookahead < lines.length && !lines[lookahead].trim()) lookahead += 1;
        if (lookahead >= lines.length) {
          i = lookahead;
          break;
        }
        const afterBlank = lines[lookahead];
        const afterIndent = indentWidth(/^\s*/.exec(afterBlank)?.[0] ?? '');
        const siblingMatch = ordered ? OL_RE.exec(afterBlank) : UL_RE.exec(afterBlank);
        if (siblingMatch && indentWidth(siblingMatch[1]) === baseIndent) {
          i = lookahead;
          break;
        }
        if (afterIndent >= contentIndent) {
          if (childRawLines.length > 0 || firstLines.length > 0) childRawLines.push('');
          i += 1;
          continue;
        }
        break;
      }

      const currentIndent = indentWidth(/^\s*/.exec(nextLine)?.[0] ?? '');
      const sameMarker = ordered ? OL_RE.exec(nextLine) : UL_RE.exec(nextLine);
      if (sameMarker && indentWidth(sameMarker[1]) === baseIndent) break;
      const otherMarker = ordered ? UL_RE.exec(nextLine) : OL_RE.exec(nextLine);
      if (otherMarker && indentWidth(otherMarker[1]) === baseIndent) break;

      if (currentIndent > baseIndent) {
        const stripped = stripIndent(nextLine, Math.min(currentIndent, contentIndent));
        const strippedTrim = stripped.trim();
        if (
          childRawLines.length === 0
          && !UL_RE.test(stripped)
          && !OL_RE.test(stripped)
          && parseFenceOpen(strippedTrim) === null
          && !QUOTE_RE.test(strippedTrim)
          && !HEADING_RE.test(strippedTrim)
          && !strippedTrim.startsWith('$$')
          && !strippedTrim.startsWith('\\[')
        ) {
          firstLines.push(stripped);
        } else {
          childRawLines.push(stripped);
        }
        i += 1;
        continue;
      }

      // Lazy continuation line without blank line
      if (!isBlockStart(nextLine, lines[i + 1]) && childRawLines.length === 0) {
        firstLines.push(nextTrimmed);
        i += 1;
        continue;
      }
      break;
    }

    items.push(joinParagraphLines(firstLines, preserveParagraphLines));
    checks.push(checkState);
    if (childRawLines.length > 0 && depth < MAX_BLOCK_DEPTH) {
      hasChildren = true;
      children.push(
        parseLines(childRawLines, depth + 1, definitions, tableMeta, preserveParagraphLines),
      );
    } else {
      children.push(null);
    }
  }

  const block: Extract<MarkdownBlock, { kind: 'list' }> = {
    kind: 'list',
    ordered,
    items,
  };
  if (ordered && startNumber !== 1) block.start = startNumber;
  if (hasTask) block.checks = checks;
  if (hasChildren) block.children = children;
  return { block, nextIndex: i };
}

function parseLines(
  lines: string[],
  depth: number,
  definitions: Map<string, LinkDefinition>,
  tableMeta: WeakMap<object, TableMetadata>,
  preserveParagraphLines: boolean,
): MarkdownBlock[] {
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // 1. Fenced code block (3+ backticks or tildes; ```math becomes math block)
    const fence = parseFenceOpen(trimmed);
    if (fence) {
      i += 1;
      const codeLines: string[] = [];
      let closed = false;
      while (i < lines.length) {
        if (isFenceClose(lines[i].trim(), fence.char, fence.length)) {
          closed = true;
          i += 1;
          break;
        }
        codeLines.push(lines[i]);
        i += 1;
      }
      if (/^math$/i.test(fence.language)) {
        const mathBlock: Extract<MarkdownBlock, { kind: 'math' }> = {
          kind: 'math',
          tex: codeLines.join('\n').trim(),
        };
        if (!closed) mathBlock.open = true;
        blocks.push(mathBlock);
      } else {
        const codeBlock: Extract<MarkdownBlock, { kind: 'code' }> = {
          kind: 'code',
          language: fence.language,
          code: codeLines.join('\n'),
        };
        if (!closed) codeBlock.open = true;
        blocks.push(codeBlock);
      }
      continue;
    }

    // 2. Display math blocks: $$...$$ or \[...\]
    if (trimmed.startsWith('$$')) {
      const rest = trimmed.slice(2);
      const sameLineEnd = rest.indexOf('$$');
      if (sameLineEnd !== -1 && rest.slice(sameLineEnd + 2).trim() === '') {
        blocks.push({ kind: 'math', tex: rest.slice(0, sameLineEnd).trim() });
        i += 1;
        continue;
      }
      if (rest.trim() === '') {
        i += 1;
        const mathLines: string[] = [];
        let closed = false;
        while (i < lines.length) {
          const curTrim = lines[i].trim();
          if (curTrim.endsWith('$$')) {
            const beforeClose = curTrim.slice(0, -2).trim();
            if (beforeClose) mathLines.push(beforeClose);
            closed = true;
            i += 1;
            break;
          }
          mathLines.push(lines[i]);
          i += 1;
        }
        const mathBlock: Extract<MarkdownBlock, { kind: 'math' }> = {
          kind: 'math',
          tex: mathLines.join('\n').trim(),
        };
        if (!closed) mathBlock.open = true;
        blocks.push(mathBlock);
        continue;
      }
    }

    if (trimmed.startsWith('\\[')) {
      const rest = trimmed.slice(2);
      const sameLineEnd = rest.indexOf('\\]');
      if (sameLineEnd !== -1 && rest.slice(sameLineEnd + 2).trim() === '') {
        blocks.push({ kind: 'math', tex: rest.slice(0, sameLineEnd).trim() });
        i += 1;
        continue;
      }
      if (rest.trim() === '' || !rest.includes('\\]')) {
        i += 1;
        const mathLines: string[] = rest.trim() ? [rest] : [];
        let closed = false;
        while (i < lines.length) {
          const curTrim = lines[i].trim();
          const closeIdx = curTrim.indexOf('\\]');
          if (closeIdx !== -1 && curTrim.slice(closeIdx + 2).trim() === '') {
            const beforeClose = curTrim.slice(0, closeIdx).trim();
            if (beforeClose) mathLines.push(beforeClose);
            closed = true;
            i += 1;
            break;
          }
          mathLines.push(lines[i]);
          i += 1;
        }
        const mathBlock: Extract<MarkdownBlock, { kind: 'math' }> = {
          kind: 'math',
          tex: mathLines.join('\n').trim(),
        };
        if (!closed) mathBlock.open = true;
        blocks.push(mathBlock);
        continue;
      }
    }

    // 3. ATX Heading (h1-h6)
    const headingMatch = HEADING_RE.exec(trimmed);
    if (headingMatch) {
      blocks.push({
        kind: 'heading',
        level: headingMatch[1].length as 1 | 2 | 3 | 4 | 5 | 6,
        text: stripTrailingHeadingHashes(headingMatch[2]),
      });
      i += 1;
      continue;
    }

    // 4. Horizontal Rule
    if (HR_RE.test(trimmed)) {
      blocks.push({ kind: 'hr' });
      i += 1;
      continue;
    }

    // 5. GFM Table
    const nextLine = lines[i + 1];
    if (trimmed.includes('|') && nextLine !== undefined && TABLE_SEPARATOR_RE.test(nextLine.trim())) {
      const headers = splitTableRow(trimmed);
      const { alignments, explicit } = parseTableAlignments(nextLine, headers.length);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().includes('|')) {
        const rawCells = splitTableRow(lines[i], headers.length);
        const normalized = Array.from({ length: headers.length }, (_, idx) => rawCells[idx] ?? '');
        rows.push(normalized);
        i += 1;
      }
      const tableBlock: Extract<MarkdownBlock, { kind: 'table' }> = {
        kind: 'table',
        headers,
        alignments,
        rows,
      };
      tableMeta.set(tableBlock, { explicitAlignments: explicit });
      blocks.push(tableBlock);
      continue;
    }

    // 6. Blockquote & GitHub Alerts
    if (QUOTE_RE.test(trimmed)) {
      const quoteLines: string[] = [];
      while (i < lines.length && QUOTE_RE.test(lines[i].trim())) {
        const match = QUOTE_RE.exec(lines[i].trim());
        quoteLines.push(match?.[1] ?? '');
        i += 1;
      }
      let alert: AlertKind | undefined;
      let innerLines = quoteLines;
      const alertMatch = quoteLines.length > 0 ? ALERT_RE.exec(quoteLines[0].trim()) : null;
      if (alertMatch) {
        alert = alertMatch[1].toLowerCase() as AlertKind;
        innerLines = quoteLines.slice(1);
      }
      const innerBlocks = depth < MAX_BLOCK_DEPTH
        ? parseLines(innerLines, depth + 1, definitions, tableMeta, preserveParagraphLines)
        : undefined;
      const quoteBlock: Extract<MarkdownBlock, { kind: 'blockquote' }> = {
        kind: 'blockquote',
        text: innerLines.join('\n'),
      };
      if (innerBlocks && innerBlocks.length > 0) quoteBlock.blocks = innerBlocks;
      if (alert) quoteBlock.alert = alert;
      blocks.push(quoteBlock);
      continue;
    }

    // 7. Unordered / Ordered Lists (with recursive nesting & task items)
    const ulMatch = UL_RE.exec(line);
    if (ulMatch) {
      const parsed = parseListBlock(
        lines,
        i,
        false,
        indentWidth(ulMatch[1]),
        depth,
        definitions,
        tableMeta,
        preserveParagraphLines,
      );
      blocks.push(parsed.block);
      i = parsed.nextIndex;
      continue;
    }

    const olMatch = OL_RE.exec(line);
    if (olMatch) {
      const parsed = parseListBlock(
        lines,
        i,
        true,
        indentWidth(olMatch[1]),
        depth,
        definitions,
        tableMeta,
        preserveParagraphLines,
      );
      blocks.push(parsed.block);
      i = parsed.nextIndex;
      continue;
    }

    // 8. Paragraph (also checks single-line Setext heading)
    const paraLines: string[] = [];
    let setextLevel: 1 | 2 | null = null;
    while (i < lines.length) {
      if (paraLines.length === 1) {
        const candidate = lines[i].trim();
        if (SETEXT_H1_RE.test(candidate)) {
          setextLevel = 1;
          i += 1;
          break;
        }
        if (SETEXT_H2_RE.test(candidate) && !candidate.includes(' ')) {
          setextLevel = 2;
          i += 1;
          break;
        }
      }
      if (paraLines.length > 0 && isBlockStart(lines[i], lines[i + 1])) break;
      paraLines.push(lines[i].trimStart());
      i += 1;
    }
    if (setextLevel !== null) {
      blocks.push({ kind: 'heading', level: setextLevel, text: paraLines[0].trim() });
    } else {
      blocks.push({
        kind: 'paragraph',
        text: joinParagraphLines(paraLines, preserveParagraphLines),
      });
    }
  }

  return blocks;
}

export interface ParsedDocument {
  blocks: MarkdownBlock[];
  definitions: Map<string, LinkDefinition>;
}

export function parseMarkdownDocument(
  markdown: string,
  options?: { preserveParagraphLines?: boolean },
): ParsedDocument {
  // Call .replace directly on the incoming argument exactly once so call-count spies in tests remain accurate.
  const normalized = String(markdown.replace(/\r\n?/g, '\n'));
  const lines = normalized.split('\n');
  const { bodyLines, definitions } = collectDefinitions(lines);
  const preserveParagraphLines = options?.preserveParagraphLines ?? false;
  const blocks = parseLines(bodyLines, 0, definitions, TABLE_EXPLICIT_ALIGNMENTS, preserveParagraphLines);
  return { blocks, definitions };
}

export function parseMarkdownBlocks(markdown: string): MarkdownBlock[] {
  return parseMarkdownDocument(markdown, { preserveParagraphLines: false }).blocks;
}

export function hasBlockMarkdown(text: string): boolean {
  if (/[\r\n]/.test(text)) return true;
  const trimmed = text.trim();
  if (
    HEADING_RE.test(trimmed)
    || parseFenceOpen(trimmed) !== null
    || HR_RE.test(trimmed)
    || UL_RE.test(trimmed)
    || OL_RE.test(trimmed)
    || QUOTE_RE.test(trimmed)
  ) {
    return true;
  }
  if (/^\$\$.+\$\$$/.test(trimmed) || /^\\\[.+\\\]$/.test(trimmed)) return true;
  return false;
}

export function extractInlineTokens(
  text: string,
  definitions?: ReadonlyMap<string, LinkDefinition>,
  allowBr = true,
) {
  return tokenizeInlineMarkdown(text, { definitions, allowBr });
}
