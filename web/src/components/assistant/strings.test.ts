import { describe, expect, test } from 'vitest';
import { ASSISTANT_STRINGS } from './strings';

function leaves(copy: object, prefix = ''): [string, string][] {
  return Object.entries(copy).flatMap(([key, value]) => {
    const path = `${prefix}${key}`;
    if (typeof value === 'string') return [[path, value]];
    if (typeof value === 'object' && value !== null && !Array.isArray(value)) return leaves(value, `${path}.`);
    throw new Error(`Expected text at ${path}`);
  });
}

describe('Assistant copy', () => {
  test('both languages have every key, and English is printable ASCII with an uppercase first letter', () => {
    const en = leaves(ASSISTANT_STRINGS.en);
    const zh = leaves(ASSISTANT_STRINGS.zh);
    expect(zh.map(([key]) => key).sort()).toEqual(en.map(([key]) => key).sort());
    for (const [key, text] of en) expect(text, key).toMatch(/^[A-Z][\x20-\x7E]*$/);
    for (const [key, text] of zh) expect(text.trim(), key).not.toBe('');
  });

  test('uses the agreed tier labels and context divider', () => {
    expect(ASSISTANT_STRINGS.en.tierLabels).toEqual({
      query_on_demand: 'Can query the project on demand',
      page_only: 'Based on the current page only',
      offline: 'Offline guide',
    });
    expect(ASSISTANT_STRINGS.en.divider).toBe('Earlier conversation was tidied automatically');
  });
});
