function fenceJson(formattedJson: string): string {
  let maxTicks = 0;
  for (const match of formattedJson.matchAll(/`+/g)) {
    if (match[0].length > maxTicks) maxTicks = match[0].length;
  }
  const fence = '`'.repeat(Math.max(3, maxTicks + 1));
  return `${fence}json\n${formattedJson}\n${fence}`;
}

function findMatchingJsonEnd(source: string, start: number): number {
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = start; i < source.length; i += 1) {
    const ch = source[i];
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch === '\\') {
        escaped = true;
      } else if (ch === '"') {
        inString = false;
      }
      continue;
    }
    if (ch === '"') {
      inString = true;
    } else if (ch === '{' || ch === '[') {
      depth += 1;
    } else if (ch === '}' || ch === ']') {
      depth -= 1;
      if (depth === 0) return i;
      if (depth < 0) return -1;
    }
  }
  return -1;
}

function fenceEmbeddedJsonBlocks(raw: string): string {
  let out = '';
  let pos = 0;
  let inFence: { char: '`' | '~'; length: number } | null = null;

  while (pos < raw.length) {
    const nl = raw.indexOf('\n', pos);
    const lineEnd = nl === -1 ? raw.length : nl;
    const rawLine = raw.slice(pos, lineEnd);
    const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
    const newline = nl === -1 ? '' : '\n';

    if (inFence) {
      const closeMatch = /^ {0,3}(`{3,}|~{3,})[ \t]*$/.exec(line);
      if (closeMatch && closeMatch[1][0] === inFence.char && closeMatch[1].length >= inFence.length) {
        inFence = null;
      }
      out += rawLine + newline;
      pos = nl === -1 ? raw.length : nl + 1;
      continue;
    }

    const openMatch = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (openMatch) {
      const char = openMatch[1][0] as '`' | '~';
      if (!(char === '`' && openMatch[2].includes('`'))) {
        inFence = { char, length: openMatch[1].length };
        out += rawLine + newline;
        pos = nl === -1 ? raw.length : nl + 1;
        continue;
      }
    }

    if (line.startsWith('{') || line.startsWith('[')) {
      const closeIdx = findMatchingJsonEnd(raw, pos);
      if (closeIdx !== -1) {
        const nextNl = raw.indexOf('\n', closeIdx + 1);
        const afterClose = raw.slice(closeIdx + 1, nextNl === -1 ? raw.length : nextNl);
        if (/^[ \t\r]*$/.test(afterClose)) {
          const slice = raw.slice(pos, closeIdx + 1);
          if (slice.includes('\n')) {
            try {
              const parsed: unknown = JSON.parse(slice);
              if (parsed !== null && typeof parsed === 'object') {
                out += fenceJson(JSON.stringify(parsed, null, 2)) + (nextNl === -1 ? '' : '\n');
                pos = nextNl === -1 ? raw.length : nextNl + 1;
                continue;
              }
            } catch {
              // Fall through and emit the line unchanged if it is not valid JSON.
            }
          }
        }
      }
    }

    out += rawLine + newline;
    pos = nl === -1 ? raw.length : nl + 1;
  }

  return out;
}

/** Format a JSON or Markdown model artifact into displayable Markdown. */
export function toArtifactMarkdown(raw: string): string {
  const text = raw.trim();
  if (!text.startsWith('{') && !text.startsWith('[')) return fenceEmbeddedJsonBlocks(raw);
  try {
    const value: unknown = JSON.parse(text);
    if (!value || typeof value !== 'object') return fenceEmbeddedJsonBlocks(raw);
    const summary = Array.isArray(value) ? undefined : ['summary', 'result', 'message']
      .map((key) => (value as Record<string, unknown>)[key])
      .find((part): part is string => typeof part === 'string' && part.trim() !== '');
    const formattedJson = JSON.stringify(value, null, 2);
    const jsonBlock = fenceJson(formattedJson);
    return summary ? summary.trim() + '\n\n' + jsonBlock : jsonBlock;
  } catch {
    return fenceEmbeddedJsonBlocks(raw);
  }
}
