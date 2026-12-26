import { parseMarkdownDocument } from './parser';
import type { LinkDefinition, MarkdownBlock } from './types';

const HALF_SEPARATOR_RE = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;
const HALF_LINK_RE = /\[([^\]\n]+)\]\(([^)\n]*)$/;

function stripTrailingMarker(text: string): string {
  // Smooth isolated dangling markers at the very end of a streaming frame.
  return text.replace(/(?:\*{1,3}|_{1,2}|~~|`+)$/, (marker, offset, full) => {
    const prev = offset > 0 ? full[offset - 1] : '';
    if (marker === '`' || marker === '~~' || marker === '**' || marker === '***') {
      return !prev || /\s/.test(prev) ? '' : marker;
    }
    if ((marker === '*' || marker === '_') && (!prev || /\s/.test(prev))) {
      return '';
    }
    return marker;
  });
}

function closeUnclosedInlineTail(text: string): string {
  // Strip incomplete link tail like `[label](https://...` -> `label`
  let repaired = text.replace(HALF_LINK_RE, '$1');
  repaired = stripTrailingMarker(repaired);

  // Close open inline code span if odd backtick span at end
  let i = 0;
  let openTicks = 0;
  while (i < repaired.length) {
    if (repaired[i] === '\\' && i + 1 < repaired.length) {
      i += 2;
      continue;
    }
    if (repaired[i] === '`') {
      let len = 0;
      while (i + len < repaired.length && repaired[i + len] === '`') len += 1;
      if (openTicks === 0) {
        openTicks = len;
      } else if (len === openTicks) {
        openTicks = 0;
      }
      i += len;
      continue;
    }
    i += 1;
  }
  if (openTicks > 0) {
    return repaired + '`'.repeat(openTicks);
  }

  // Close single-line trailing unclosed ** or ~~ on the last line
  const lastNl = repaired.lastIndexOf('\n');
  const tailLine = repaired.slice(lastNl + 1);
  if ((tailLine.match(/\*\*/g)?.length ?? 0) % 2 === 1) {
    const idx = tailLine.lastIndexOf('**');
    if (idx !== -1 && idx + 2 < tailLine.length && !/\s/.test(tailLine[idx + 2])) {
      repaired += '**';
    }
  }
  if ((tailLine.match(/~~/g)?.length ?? 0) % 2 === 1) {
    const idx = tailLine.lastIndexOf('~~');
    if (idx !== -1 && idx + 2 < tailLine.length && !/\s/.test(tailLine[idx + 2])) {
      repaired += '~~';
    }
  }
  return repaired;
}

export function repairStreamingTail(blocks: MarkdownBlock[]): MarkdownBlock[] {
  if (blocks.length === 0) return blocks;
  const lastIndex = blocks.length - 1;
  const last = blocks[lastIndex];

  if (last.kind === 'paragraph') {
    const lines = last.text.split('\n');
    const lastLine = lines[lines.length - 1] ?? '';
    // A header row followed by a half-written separator row (`| --- | --`) renders cleanly as a table preview.
    if (lines.length === 2 && lines[0].includes('|') && HALF_SEPARATOR_RE.test(lastLine.trim())) {
      const headers = lines[0].trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
      if (headers.length > 0) {
        const next = blocks.slice();
        next[lastIndex] = {
          kind: 'table',
          headers,
          alignments: headers.map(() => 'left'),
          rows: [],
        };
        return next;
      }
    }
    const repairedText = closeUnclosedInlineTail(last.text);
    if (repairedText !== last.text) {
      const next = blocks.slice();
      next[lastIndex] = { kind: 'paragraph', text: repairedText };
      return next;
    }
  }

  return blocks;
}

export interface StreamingParseCache {
  prevMarkdown: string;
  blocks: MarkdownBlock[];
  definitions: Map<string, LinkDefinition>;
}

function sameDefinitions(
  a: Map<string, LinkDefinition>,
  b: Map<string, LinkDefinition>,
): boolean {
  if (a === b) return true;
  if (a.size !== b.size) return false;
  if (a.size === 0) return true;
  for (const [key, def] of a) {
    const other = b.get(key);
    if (!other || other.href !== def.href || other.title !== def.title) {
      return false;
    }
  }
  return true;
}

export function parseMarkdownForDisplay(
  markdown: string,
  options: { streaming?: boolean; cache?: StreamingParseCache | null },
): { blocks: MarkdownBlock[]; definitions: Map<string, LinkDefinition>; cache: StreamingParseCache } {
  const doc = parseMarkdownDocument(markdown, { preserveParagraphLines: true });
  const blocks = options.streaming ? repairStreamingTail(doc.blocks) : doc.blocks;

  // Reuse stable prefix block object references when streaming grows monotonically so block memos skip re-render.
  const prev = options.cache;
  const definitionsEqual = prev ? sameDefinitions(prev.definitions, doc.definitions) : false;
  const definitions = prev && definitionsEqual ? prev.definitions : doc.definitions;
  if (
    options.streaming
    && prev
    && markdown.startsWith(prev.prevMarkdown)
    && definitionsEqual
    && prev.blocks.length > 1
    && blocks.length >= prev.blocks.length
  ) {
    const stableCount = prev.blocks.length - 1;
    let prefixIdentical = true;
    for (let i = 0; i < stableCount; i += 1) {
      if (JSON.stringify(prev.blocks[i]) !== JSON.stringify(blocks[i])) {
        prefixIdentical = false;
        break;
      }
    }
    if (prefixIdentical) {
      const merged = blocks.slice();
      for (let i = 0; i < stableCount; i += 1) {
        merged[i] = prev.blocks[i];
      }
      const nextCache: StreamingParseCache = {
        prevMarkdown: markdown,
        blocks: merged,
        definitions,
      };
      return { blocks: merged, definitions, cache: nextCache };
    }
  }

  const nextCache: StreamingParseCache = {
    prevMarkdown: markdown,
    blocks,
    definitions,
  };
  return { blocks, definitions, cache: nextCache };
}
