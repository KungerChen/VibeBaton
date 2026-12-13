import type { InlineToken, LinkDefinition } from './types';

const ASCII_PUNCTUATION = new Set('!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~'.split(''));
const TRAILING_URL_PUNCT_RE = /[.,;:!?。，；：！？、】》]+$/;
const SAFE_PROTOCOL_RE = /^(?:https?:\/\/|mailto:)/i;
const ANGLE_AUTOLINK_RE = /^<(https?:\/\/[^\s<>]+|mailto:[^\s<>]+)>/i;
const BARE_URL_RE = /^https?:\/\/[^\s<>"'`]+/i;
const BR_TAG_RE = /^<br\s*\/?>/i;
const HARD_BREAK_BEFORE_NL_RE = /(?: {2,}|\\)$/;

export interface InlineTokenizeOptions {
  definitions?: ReadonlyMap<string, LinkDefinition>;
  allowBr?: boolean;
  allowLinks?: boolean;
}

export function isSafeLinkUrl(href: string): boolean {
  const trimmed = href.trim();
  if (!SAFE_PROTOCOL_RE.test(trimmed)) return false;
  if (/^mailto:/i.test(trimmed)) {
    const addr = trimmed.slice(7).split('?')[0];
    return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(addr);
  }
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

function isAsciiAlnum(ch: string | undefined): boolean {
  return ch !== undefined && /[A-Za-z0-9]/.test(ch);
}

function isWhitespace(ch: string | undefined): boolean {
  return ch === undefined || /\s/.test(ch);
}

function isPathAdjacent(ch: string | undefined): boolean {
  return ch === '/' || ch === '\\';
}

function isCjkChar(ch: string | undefined): boolean {
  return ch !== undefined && /[\u4E00-\u9FFF\u3400-\u4DBF\u3040-\u30FF\uAC00-\uD7AF]/.test(ch);
}

function findClosingBackticks(text: string, startAfterOpen: number, tickCount: number): number {
  let i = startAfterOpen;
  while (i < text.length) {
    if (text[i] === '`') {
      let len = 0;
      while (i + len < text.length && text[i + len] === '`') len += 1;
      if (len === tickCount) return i;
      i += len;
      continue;
    }
    i += 1;
  }
  return -1;
}

function normalizeCodeSpan(raw: string): string {
  const collapsed = raw.replace(/\r\n?|\n/g, ' ');
  if (
    collapsed.length >= 2
    && collapsed.startsWith(' ')
    && collapsed.endsWith(' ')
    && /[^ ]/.test(collapsed)
  ) {
    return collapsed.slice(1, -1);
  }
  return collapsed;
}

function findInlineParenMathEnd(text: string, start: number): number {
  let i = start;
  while (i < text.length) {
    if (text[i] === '\n') return -1;
    if (text[i] === '\\' && text[i + 1] === ')') {
      return i;
    }
    if (text[i] === '\\' && i + 1 < text.length) {
      i += 2;
      continue;
    }
    i += 1;
  }
  return -1;
}

function findInlineDollarMathEnd(text: string, openIndex: number): number {
  const prev = openIndex > 0 ? text[openIndex - 1] : undefined;
  const next = text[openIndex + 1];
  if (isAsciiAlnum(prev) || prev === '$') return -1;
  if (isWhitespace(next) || next === '$') return -1;

  let i = openIndex + 1;
  while (i < text.length) {
    const ch = text[i];
    if (ch === '\n') return -1;
    if (ch === '\\' && i + 1 < text.length) {
      i += 2;
      continue;
    }
    if (ch === '$') {
      const beforeClose = text[i - 1];
      const afterClose = text[i + 1];
      if (!isWhitespace(beforeClose) && afterClose !== '$' && !(afterClose !== undefined && /[0-9]/.test(afterClose))) {
        return i;
      }
      return -1;
    }
    i += 1;
  }
  return -1;
}

function findClosingDelimiter(
  text: string,
  openIndex: number,
  marker: string,
): number {
  const len = marker.length;
  const ch = marker[0];
  const prevOpen = openIndex > 0 ? text[openIndex - 1] : undefined;
  const afterOpen = text[openIndex + len];
  if (isWhitespace(afterOpen)) return -1;
  if (ch === '_') {
    if (isAsciiAlnum(prevOpen) || prevOpen === '_') return -1;
  } else if (ch === '*') {
    if (len === 1 && (isPathAdjacent(prevOpen) || isPathAdjacent(afterOpen))) return -1;
    if (len >= 2 && isPathAdjacent(prevOpen) && isPathAdjacent(afterOpen)) return -1;
  }

  let i = openIndex + len;
  while (i <= text.length - len) {
    if (text[i] === '\\' && i + 1 < text.length) {
      i += 2;
      continue;
    }
    if (text[i] === '`') {
      let tickLen = 0;
      while (i + tickLen < text.length && text[i + tickLen] === '`') tickLen += 1;
      const closeTicks = findClosingBackticks(text, i + tickLen, tickLen);
      if (closeTicks !== -1) {
        i = closeTicks + tickLen;
        continue;
      }
      i += tickLen;
      continue;
    }
    if (text[i] === '$' && i > openIndex + len) {
      const mathEnd = findInlineDollarMathEnd(text, i);
      if (mathEnd !== -1) {
        i = mathEnd + 1;
        continue;
      }
    }
    if (text[i] === ch && isWhitespace(text[i - 1])) {
      while (i < text.length && text[i] === ch) i += 1;
      continue;
    }
    if (text.startsWith(marker, i)) {
      const beforeClose = text[i - 1];
      const afterClose = text[i + len];
      const moreSameAfter = afterClose === ch;
      if (!moreSameAfter && !isWhitespace(beforeClose)) {
        if (ch === '_') {
          const invalidSuffix = isAsciiAlnum(afterClose)
            || afterClose === '_'
            || ((afterClose === '.' || afterClose === '/' || afterClose === '-' || afterClose === ':')
              && isAsciiAlnum(text[i + len + 1]));
          if (!invalidSuffix) return i;
        } else if (ch === '*') {
          if (len === 1 && (isPathAdjacent(beforeClose) || isPathAdjacent(afterClose))) {
            i += len;
            continue;
          }
          if (len >= 2 && isPathAdjacent(beforeClose) && isPathAdjacent(afterClose)) {
            i += len;
            continue;
          }
          return i;
        } else {
          return i;
        }
      }
    }
    i += 1;
  }
  return -1;
}

function findBracketEnd(text: string, openBracket: number): number {
  let depth = 1;
  let i = openBracket + 1;
  while (i < text.length) {
    const ch = text[i];
    if (ch === '\\' && i + 1 < text.length) {
      i += 2;
      continue;
    }
    if (ch === '`') {
      let tickLen = 0;
      while (i + tickLen < text.length && text[i + tickLen] === '`') tickLen += 1;
      const closeTicks = findClosingBackticks(text, i + tickLen, tickLen);
      if (closeTicks !== -1) {
        i = closeTicks + tickLen;
        continue;
      }
      i += tickLen;
      continue;
    }
    if (ch === '[') {
      depth += 1;
    } else if (ch === ']') {
      depth -= 1;
      if (depth === 0) return i;
    }
    i += 1;
  }
  return -1;
}

interface ParsedLinkDestination {
  href: string;
  title?: string;
  endIndex: number;
}

function parseLinkDestination(text: string, openParen: number): ParsedLinkDestination | null {
  if (text[openParen] !== '(') return null;
  let i = openParen + 1;
  while (i < text.length && /\s/.test(text[i])) i += 1;
  if (i >= text.length) return null;

  let href = '';
  if (text[i] === '<') {
    i += 1;
    const start = i;
    while (i < text.length && text[i] !== '>' && text[i] !== '\n') {
      if (text[i] === '\\' && i + 1 < text.length) i += 2;
      else i += 1;
    }
    if (text[i] !== '>') return null;
    href = text.slice(start, i).trim();
    i += 1;
  } else {
    const start = i;
    let parenDepth = 0;
    while (i < text.length) {
      const ch = text[i];
      if (ch === '\\' && i + 1 < text.length) {
        i += 2;
        continue;
      }
      if (/\s/.test(ch)) break;
      if (ch === '(') {
        parenDepth += 1;
      } else if (ch === ')') {
        if (parenDepth === 0) break;
        parenDepth -= 1;
      }
      i += 1;
    }
    href = text.slice(start, i);
  }

  if (!href) return null;
  while (i < text.length && /\s/.test(text[i])) i += 1;

  let title: string | undefined;
  if (text[i] === '"' || text[i] === "'") {
    const quote = text[i];
    i += 1;
    const titleStart = i;
    while (i < text.length && text[i] !== quote && text[i] !== '\n') {
      if (text[i] === '\\' && i + 1 < text.length) i += 2;
      else i += 1;
    }
    if (text[i] !== quote) return null;
    title = text.slice(titleStart, i).replace(/\\([\\!"#$%&'()*+,-./:;<=>?@[\]^_`{|}~])/g, '$1');
    i += 1;
    while (i < text.length && /\s/.test(text[i])) i += 1;
  }

  if (text[i] !== ')') return null;
  return { href, ...(title ? { title } : {}), endIndex: i + 1 };
}

function stripTrailingUrlPunctuation(rawUrl: string): string {
  let url = rawUrl.replace(TRAILING_URL_PUNCT_RE, '');
  while (url.endsWith(')')) {
    const opens = (url.match(/\(/g) ?? []).length;
    const closes = (url.match(/\)/g) ?? []).length;
    if (closes > opens) {
      url = url.slice(0, -1).replace(TRAILING_URL_PUNCT_RE, '');
    } else {
      break;
    }
  }
  return url;
}

function pushText(tokens: InlineToken[], value: string, mergeAdjacent: boolean): void {
  if (!value) return;
  const last = tokens[tokens.length - 1];
  if (mergeAdjacent && last?.kind === 'text') {
    last.value += value;
  } else {
    tokens.push({ kind: 'text', value });
  }
}

export function tokenizeInlineMarkdown(
  text: string,
  options?: InlineTokenizeOptions,
): InlineToken[] {
  const tokens: InlineToken[] = [];
  const definitions = options?.definitions;
  const allowBr = options?.allowBr ?? true;
  const allowLinks = options?.allowLinks ?? true;
  let plainBuffer = '';
  let i = 0;

  const flushPlain = () => {
    if (plainBuffer) {
      pushText(tokens, plainBuffer, false);
      plainBuffer = '';
    }
  };

  while (i < text.length) {
    const ch = text[i];

    // 1. Backtick code spans (highest precedence)
    if (ch === '`') {
      let tickLen = 0;
      while (i + tickLen < text.length && text[i + tickLen] === '`') tickLen += 1;
      const closeIdx = findClosingBackticks(text, i + tickLen, tickLen);
      if (closeIdx !== -1) {
        flushPlain();
        tokens.push({ kind: 'code', value: normalizeCodeSpan(text.slice(i + tickLen, closeIdx)) });
        i = closeIdx + tickLen;
        continue;
      }
      plainBuffer += text.slice(i, i + tickLen);
      i += tickLen;
      continue;
    }

    // 2. Backslash \(...\) math, hard break \\\n, and backslash punctuation escapes
    if (ch === '\\' && i + 1 < text.length) {
      const next = text[i + 1];
      if (next === '(') {
        const closeMath = findInlineParenMathEnd(text, i + 2);
        if (closeMath !== -1) {
          const expr = text.slice(i + 2, closeMath).trim();
          if (expr) {
            flushPlain();
            tokens.push({ kind: 'math', value: expr });
            i = closeMath + 2;
            continue;
          }
        }
      }
      if (next === '\n') {
        flushPlain();
        tokens.push({ kind: 'br' });
        i += 2;
        continue;
      }
      if (ASCII_PUNCTUATION.has(next)) {
        plainBuffer += next;
        i += 2;
        continue;
      }
    }

    // 3. Hard line break via trailing 2+ spaces before \n
    if (ch === ' ' && text[i + 1] === ' ') {
      let j = i;
      while (j < text.length && text[j] === ' ') j += 1;
      if (text[j] === '\n') {
        flushPlain();
        tokens.push({ kind: 'br' });
        i = j + 1;
        continue;
      }
    }

    // 4. Inline $...$ math with Pandoc currency guard
    if (ch === '$') {
      const closeMath = findInlineDollarMathEnd(text, i);
      if (closeMath !== -1) {
        flushPlain();
        tokens.push({ kind: 'math', value: text.slice(i + 1, closeMath) });
        i = closeMath + 1;
        continue;
      }
    }

    // 5. Safe <br> whitelist & angle-bracket autolinks <https://...> / <mailto:...>
    if (ch === '<') {
      if (allowBr) {
        const brMatch = BR_TAG_RE.exec(text.slice(i));
        if (brMatch) {
          flushPlain();
          tokens.push({ kind: 'br' });
          i += brMatch[0].length;
          continue;
        }
      }
      const autoMatch = allowLinks ? ANGLE_AUTOLINK_RE.exec(text.slice(i)) : null;
      if (autoMatch) {
        const href = autoMatch[1];
        if (isSafeLinkUrl(href)) {
          flushPlain();
          tokens.push({ kind: 'link', label: href, href });
          i += autoMatch[0].length;
          continue;
        }
      }
    }

    // 6. Image syntax ![alt](url) — never emit <img>; render safe link or alt text
    if (allowLinks && ch === '!' && text[i + 1] === '[') {
      const closeBracket = findBracketEnd(text, i + 1);
      if (closeBracket !== -1) {
        const alt = text.slice(i + 2, closeBracket);
        if (text[closeBracket + 1] === '(') {
          const dest = parseLinkDestination(text, closeBracket + 1);
          if (dest) {
            flushPlain();
            const label = alt || dest.href;
            if (isSafeLinkUrl(dest.href)) {
              tokens.push({
                kind: 'link',
                label,
                href: dest.href,
                ...(dest.title ? { title: dest.title } : {}),
              });
            } else {
              tokens.push({ kind: 'text', value: label });
            }
            i = dest.endIndex;
            continue;
          }
        }
      }
    }

    // 7. Markdown links [label](href "title") or [label][ref]
    if (allowLinks && ch === '[') {
      const closeBracket = findBracketEnd(text, i);
      if (closeBracket !== -1) {
        const label = text.slice(i + 1, closeBracket);
        if (text[closeBracket + 1] === '(') {
          const dest = parseLinkDestination(text, closeBracket + 1);
          if (dest) {
            flushPlain();
            if (isSafeLinkUrl(dest.href)) {
              tokens.push({
                kind: 'link',
                label,
                href: dest.href,
                ...(dest.title ? { title: dest.title } : {}),
              });
            } else {
              const fallbackTokens = tokenizeInlineMarkdown(label, options);
              if (fallbackTokens.length > 0) {
                tokens.push(...fallbackTokens);
              } else {
                tokens.push({ kind: 'text', value: label });
              }
            }
            i = dest.endIndex;
            continue;
          }
        } else if (definitions && text[closeBracket + 1] === '[') {
          const closeRef = findBracketEnd(text, closeBracket + 1);
          if (closeRef !== -1) {
            const refKey = (text.slice(closeBracket + 2, closeRef) || label).trim().toLowerCase();
            const def = definitions.get(refKey);
            if (def) {
              flushPlain();
              if (isSafeLinkUrl(def.href)) {
                tokens.push({
                  kind: 'link',
                  label,
                  href: def.href,
                  ...(def.title ? { title: def.title } : {}),
                });
              } else {
                const fallbackTokens = tokenizeInlineMarkdown(label, options);
                tokens.push(...(fallbackTokens.length > 0 ? fallbackTokens : [{ kind: 'text', value: label } as const]));
              }
              i = closeRef + 1;
              continue;
            }
          }
        }
      }
    }

    // 8. Bare GFM URLs (https://... or http://...)
    if (allowLinks && (ch === 'h' || ch === 'H') && /^https?:\/\//i.test(text.slice(i, i + 8))) {
      const prev = i > 0 ? text[i - 1] : undefined;
      if (!isAsciiAlnum(prev)) {
        const urlMatch = BARE_URL_RE.exec(text.slice(i));
        if (urlMatch) {
          const cleanUrl = stripTrailingUrlPunctuation(urlMatch[0]);
          if (cleanUrl && isSafeLinkUrl(cleanUrl)) {
            flushPlain();
            tokens.push({ kind: 'link', label: cleanUrl, href: cleanUrl });
            i += cleanUrl.length;
            continue;
          }
        }
      }
    }

    // 9. Emphasis & strikethrough
    if (ch === '*' || ch === '_' || ch === '~') {
      if (ch === '*' && text.startsWith('***', i) && text[i + 3] !== '*') {
        const closeTriple = findClosingDelimiter(text, i, '***');
        if (closeTriple !== -1) {
          flushPlain();
          tokens.push({ kind: 'bold', value: `*${text.slice(i + 3, closeTriple)}*` });
          i = closeTriple + 3;
          continue;
        }
      }
      if (ch === '_' && text.startsWith('___', i) && text[i + 3] !== '_') {
        const closeTriple = findClosingDelimiter(text, i, '___');
        if (closeTriple !== -1) {
          flushPlain();
          tokens.push({ kind: 'bold', value: `_${text.slice(i + 3, closeTriple)}_` });
          i = closeTriple + 3;
          continue;
        }
      }
      if (ch === '*' && text.startsWith('**', i) && text[i + 2] !== '*') {
        const closeDouble = findClosingDelimiter(text, i, '**');
        if (closeDouble !== -1) {
          flushPlain();
          tokens.push({ kind: 'bold', value: text.slice(i + 2, closeDouble) });
          i = closeDouble + 2;
          continue;
        }
      }
      if (ch === '_' && text.startsWith('__', i) && text[i + 2] !== '_') {
        const dunderMatch = /^__[a-z][a-z0-9_]*__(?![A-Za-z0-9_])/.exec(text.slice(i));
        if (dunderMatch && (i === 0 || !isAsciiAlnum(text[i - 1]))) {
          plainBuffer += dunderMatch[0];
          i += dunderMatch[0].length;
          continue;
        }
        const closeDouble = findClosingDelimiter(text, i, '__');
        if (closeDouble !== -1) {
          const inner = text.slice(i + 2, closeDouble);
          flushPlain();
          tokens.push({ kind: 'bold', value: inner });
          i = closeDouble + 2;
          continue;
        }
      }
      if (ch === '~' && text.startsWith('~~', i) && text[i + 2] !== '~') {
        const closeStrike = findClosingDelimiter(text, i, '~~');
        if (closeStrike !== -1) {
          flushPlain();
          tokens.push({ kind: 'strike', value: text.slice(i + 2, closeStrike) });
          i = closeStrike + 2;
          continue;
        }
      }
      if (ch === '*' && text[i + 1] !== '*') {
        const closeSingle = findClosingDelimiter(text, i, '*');
        if (closeSingle !== -1) {
          flushPlain();
          tokens.push({ kind: 'italic', value: text.slice(i + 1, closeSingle) });
          i = closeSingle + 1;
          continue;
        }
      }
      if (ch === '_' && text[i + 1] !== '_') {
        const closeSingle = findClosingDelimiter(text, i, '_');
        if (closeSingle !== -1) {
          flushPlain();
          tokens.push({ kind: 'italic', value: text.slice(i + 1, closeSingle) });
          i = closeSingle + 1;
          continue;
        }
      }
    }

    plainBuffer += ch;
    i += 1;
  }

  flushPlain();
  return tokens;
}

export function joinParagraphLines(lines: string[], breaks: boolean): string {
  if (lines.length === 0) return '';
  if (breaks) return lines.join('\n');
  let result = '';
  for (let idx = 0; idx < lines.length; idx += 1) {
    const line = lines[idx];
    if (idx === 0) {
      result = line;
      continue;
    }
    const prev = lines[idx - 1];
    if (HARD_BREAK_BEFORE_NL_RE.test(prev)) {
      result += '\n' + line;
    } else if (isCjkChar(prev[prev.length - 1]) && isCjkChar(line[0])) {
      result += line;
    } else {
      result += ' ' + line;
    }
  }
  return result;
}

export function stripInlineMarkdown(text: string, depth = 0): string {
  if (!text) return '';
  if (depth >= 6) return text;
  const tokens = tokenizeInlineMarkdown(text, { allowBr: true });
  return tokens
    .map((token) => {
      switch (token.kind) {
        case 'text':
        case 'code':
        case 'math':
          return token.value;
        case 'br':
          return ' ';
        case 'bold':
        case 'italic':
        case 'strike':
          return stripInlineMarkdown(token.value, depth + 1);
        case 'link':
          return stripInlineMarkdown(token.label, depth + 1);
      }
    })
    .join('')
    .replace(/\s+/g, ' ');
}
