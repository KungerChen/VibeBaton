import { describe, expect, test } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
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
  test('both languages have every key, and English labels use printable ASCII and uppercase initials', () => {
    const en = leaves(ASSISTANT_STRINGS.en);
    const zh = leaves(ASSISTANT_STRINGS.zh);
    expect(zh.map(([key]) => key).sort()).toEqual(en.map(([key]) => key).sort());
    const zhByKey = new Map(zh);
    const placeholders = (text: string) => (text.match(/\{\w+\}/g) ?? []).sort();
    for (const [key, text] of en) {
      const pattern = key === 'settings.configuredSuffix' ? /^ \([A-Z][\x20-\x7E]*\)$/ : /^[A-Z][\x20-\x7E]*$/;
      expect(text, key).toMatch(pattern);
      expect(placeholders(zhByKey.get(key)!), key).toEqual(placeholders(text));
    }
    for (const [key, text] of zh) expect(text.trim(), key).not.toBe('');
  });

  test('uses the agreed tier labels and context divider', () => {
    expect(ASSISTANT_STRINGS.en.tierLabels).toEqual({
      query_on_demand: 'Can query the project on demand',
      page_only: 'Based on the current page and run list',
      offline: 'Offline guide',
    });
    expect(ASSISTANT_STRINGS.zh.tierLabels.page_only).toBe('依据当前页面与运行列表');
    expect(ASSISTANT_STRINGS.en.divider).toBe('Earlier conversation was tidied automatically');
  });

  test.each(['en', 'zh'] as const)('has all thirteen %s action labels and reusable scope and project copy', (locale) => {
    const copy = ASSISTANT_STRINGS[locale];
    expect(Object.keys(copy.actionLabels)).toHaveLength(13);
    expect(copy.projectDefault).toBe(MESSAGES[locale].settings.projectDefault);
    expect(copy.deviceOnly).toBe(MESSAGES[locale].settings.device);
    expect(copy.workspaceSwitchedHint.match(/\{project\}/g)).toEqual(['{project}']);
    expect(copy.fromProject.match(/\{project\}/g)).toEqual(['{project}']);
  });
});
