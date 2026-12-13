/** Format a JSON or Markdown model artifact into displayable Markdown. */
export function toArtifactMarkdown(raw: string): string {
  const text = raw.trim();
  if (!text.startsWith('{') && !text.startsWith('[')) return raw;
  try {
    const value: unknown = JSON.parse(text);
    if (!value || typeof value !== 'object') return raw;
    const summary = Array.isArray(value) ? undefined : ['summary', 'result', 'message']
      .map((key) => (value as Record<string, unknown>)[key])
      .find((part): part is string => typeof part === 'string' && part.trim() !== '');
    const formattedJson = JSON.stringify(value, null, 2);
    const jsonBlock = '```json\n' + formattedJson + '\n```';
    return summary ? summary.trim() + '\n\n' + jsonBlock : jsonBlock;
  } catch {
    return raw;
  }
}
