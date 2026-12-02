import { expect, test } from 'vitest';
import { engineeringText, needsTranslation } from './engineeringText';

test('the dictionary translates known phrases without a model', () => {
  expect(engineeringText('Running the migration twice is a no-op', 'zh')).toBe('重复执行迁移不会再次改动数据');
  expect(needsTranslation('Running the migration twice is a no-op', 'zh')).toBe(false);
});

test('a model translation is used when the dictionary cannot translate the whole text', () => {
  const text = 'The export button writes a CSV with one row per order';
  expect(needsTranslation(text, 'zh')).toBe(true);
  expect(engineeringText(text, 'zh', new Map([[text, '导出按钮按每个订单一行写出 CSV']]))).toBe('导出按钮按每个订单一行写出 CSV');
});

test('without a translation the original text is shown, never a placeholder', () => {
  const text = 'The export button writes a CSV with one row per order';
  for (const shown of [engineeringText(text, 'zh'), engineeringText('  ' + text + '  ', 'zh', new Map())]) {
    expect(shown).toBe(text);
    expect(shown).not.toMatch(/原始记录|涉及|original record|concerns/);
  }
  expect(engineeringText('导出按钮按订单写出表格', 'en')).toBe('导出按钮按订单写出表格');
});

test('text already in the reader language is left alone', () => {
  expect(needsTranslation('导出按钮', 'zh')).toBe(false);
  expect(engineeringText('Export button', 'en')).toBe('Export button');
});
