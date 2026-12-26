import { describe, expect, test, vi } from 'vitest';
import {
  ALL_GLOSSARY_TERM_IDS,
  CATEGORY_LABELS,
  loadGlossary,
  loadGlossaryCategory,
  GLOSSARY_INDEX,
  GLOSSARY_INDEX_BY_ID,
  GLOSSARY_CATEGORIES,
  GLOSSARY_TERM_IDS,
  GLOSSARY_TEXT_FIELDS,
  searchGlossary,
} from './glossary';

const GLOSSARY = await loadGlossary();
const CJK_PATTERN = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
const HAN_PATTERN = /\p{Script=Han}/u;
const KEBAB_ID = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const CONDESCENDING_PATTERN = /小白|菜鸟|傻瓜|笨蛋|noob|dummy/i;
const ALL_IDS = new Set(ALL_GLOSSARY_TERM_IDS);

describe('glossary categories', () => {
  test.each(GLOSSARY_CATEGORIES)('category: %s', async (category) => {
    const entries = await loadGlossaryCategory(category);
    expect(entries.length).toBeGreaterThanOrEqual(2);

    for (const entry of entries) {
      const where = `${category}/${entry.id}`;
      expect(entry.category, where).toBe(category);
      expect(entry.id, where).toMatch(KEBAB_ID);
      expect(entry.id.trim(), where).not.toBe('');
      expect(entry.term.trim(), where).not.toBe('');
      expect(entry.term, where).not.toMatch(CJK_PATTERN);
      for (const field of GLOSSARY_TEXT_FIELDS) {
        const text = entry[field];
        expect(text.trim(), `${where}.${field} is empty`).not.toBe('');
        if (field.endsWith('_zh')) expect(text, `${where}.${field} lacks Han`).toMatch(HAN_PATTERN);
        else expect(text, `${where}.${field} contains CJK`).not.toMatch(CJK_PATTERN);
      }
      expect(entry.related.length, `${where}.related`).toBeGreaterThan(0);
      expect(entry.related, `${where}.related includes itself`).not.toContain(entry.id);
      expect(new Set(entry.related).size, `${where}.related has duplicates`).toBe(entry.related.length);
      for (const related of entry.related) {
        expect(ALL_IDS.has(related), `${where}.related "${related}" is not a manifest id`).toBe(true);
      }
    }

    expect(entries.map(({ id }) => id), `${category}: ids equal manifest`).toEqual([...GLOSSARY_TERM_IDS[category]]);
  });
});

describe('glossary totals', () => {
  test('manifest lists at least 37 kebab-case ids per category and 222 overall', () => {
    for (const category of GLOSSARY_CATEGORIES) {
      expect(GLOSSARY_TERM_IDS[category].length, category).toBeGreaterThanOrEqual(37);
      for (const id of GLOSSARY_TERM_IDS[category]) expect(id).toMatch(KEBAB_ID);
    }
    expect(ALL_GLOSSARY_TERM_IDS.length).toBeGreaterThanOrEqual(222);
    expect(ALL_IDS.size).toBe(ALL_GLOSSARY_TERM_IDS.length);
  });

  test('glossary contains at least 220 entries', () => {
    expect(GLOSSARY.length).toBeGreaterThanOrEqual(220);
  });

  test('glossary has no duplicate ids and indexes every entry', () => {
    const ids = GLOSSARY.map(({ id }) => id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids).toEqual(ALL_GLOSSARY_TERM_IDS);
    expect(GLOSSARY_INDEX).toEqual(GLOSSARY.map(({ id, term, aliases, matchCase, autoMatch, category }) =>
      ({ id, term, aliases, matchCase, autoMatch, category })));
    for (const entry of GLOSSARY_INDEX) expect(GLOSSARY_INDEX_BY_ID[entry.id]).toBe(entry);
  });

  test('production imports category bodies only dynamically', () => {
    const sources = import.meta.glob<string>('../**/*.{ts,tsx,js,jsx}', { query: '?raw', import: 'default', eager: true });
    for (const [path, source] of Object.entries(sources)) {
      if (/\.test\.[jt]sx?$/.test(path)) continue;
      const prefix = path.startsWith('./glossary/') ? "(?:[^'\"]*/glossary/|\\./)" : "[^'\"]*/glossary/";
      const pattern = "\\b(?:from|import)\\s*['\"]" + prefix + "(" + GLOSSARY_CATEGORIES.join('|') + ")(?:\\.ts)?['\"]";
      expect(source, path).not.toMatch(new RegExp(pattern));
    }
  });

  test('category and full requests share promises and evict failures', async () => {
    vi.resetModules();
    vi.doMock('./glossary/git', () => { throw new Error('offline'); });
    const fresh = await import('./glossary');
    try {
      const request = fresh.loadGlossaryCategory('git');
      expect(fresh.loadGlossaryCategory('git')).toBe(request);
      await expect(fresh.loadGlossary()).rejects.toThrow();
    } finally {
      vi.doUnmock('./glossary/git');
    }
    const retry = fresh.loadGlossary();
    expect(await retry).toEqual(GLOSSARY);
    expect(fresh.loadGlossary()).toBe(retry);
    const git = fresh.loadGlossaryCategory('git');
    expect(await git).toBe(fresh.cachedGlossary('git'));
    expect(fresh.loadGlossaryCategory('git')).toBe(git);
  });

  test('all six categories are present with bilingual labels', () => {
    expect([...GLOSSARY_CATEGORIES]).toEqual(['vibebaton', 'git', 'ai', 'engineering', 'web_http', 'errors']);
    expect(Object.keys(GLOSSARY_TERM_IDS).sort()).toEqual([...GLOSSARY_CATEGORIES].sort());
    expect(new Set(GLOSSARY.map(({ category }) => category))).toEqual(new Set(GLOSSARY_CATEGORIES));
    for (const category of GLOSSARY_CATEGORIES) {
      expect(CATEGORY_LABELS[category].en).not.toMatch(CJK_PATTERN);
      expect(CATEGORY_LABELS[category].zh).toMatch(HAN_PATTERN);
    }
  });

  test('condescension sweep: glossary, UI messages, and brainstorm prompts', async () => {
    for (const entry of GLOSSARY) {
      for (const field of ['term', ...GLOSSARY_TEXT_FIELDS] as const) {
        expect(entry[field], `${entry.id}.${field}`).not.toMatch(CONDESCENDING_PATTERN);
      }
    }
    // The frontend dependencies omit @types/node, so type only the Node API used here.
    const { readFileSync } = await vi.importActual<{
      readFileSync(path: URL, encoding: 'utf8'): string;
    }>('node:fs');
    for (const path of ['../i18n/messages.ts', '../../../src/vibebaton/brainstorm.py']) {
      const source = readFileSync(new URL(path, import.meta.url), 'utf8');
      expect(source.length, path).toBeGreaterThan(0);
      expect(source, path).not.toMatch(CONDESCENDING_PATTERN);
    }
  });
});

describe('glossary helpers', () => {
  test('searchGlossary ranks term matches first and searches localized text', () => {
    expect(searchGlossary(GLOSSARY, '', 'en')).toHaveLength(GLOSSARY.length);
    expect(searchGlossary(GLOSSARY, '  rfc ', 'en')[0]?.id).toBe('rfc');
    expect(searchGlossary(GLOSSARY, 'commit', 'en')[0]?.id).toBe('commit');
    expect(searchGlossary(GLOSSARY, '时光机', 'zh').map(({ id }) => id)).toContain('repository');
    expect(searchGlossary(GLOSSARY, '时光机', 'en')).toEqual([]);
    expect(searchGlossary(GLOSSARY, 'zzz-no-such-term', 'en')).toEqual([]);
  });

  test('only reviewed technical entries opt into automatic matching', () => {
    const reviewed = [
      'rfc', 'plan-dag', 'milestone', 'gate', 'critical-task', 'routine-task',
      'allowed-paths', 'mechanical-gate', 'ai-review', 'final-gate', 'sign-off', 'rollback',
      'circuit-breaker', 'quota-cooldown', 'fallback-chain', 'dev-branch', 'waiting-human',
      'commit', 'branch', 'merge', 'rebase', 'worktree', 'diff',
      'pull-request', 'repository',
      'unit-test', 'integration-test', 'end-to-end-test', 'regression', 'lint', 'type-check',
      'ci', 'refactor', 'lockfile', 'acceptance-criteria',
      'merge-conflict', 'rate-limit', 'timeout', 'exit-code', 'stack-trace', 'test-failure',
      'flaky-test', 'dirty-working-tree',
    ];
    expect(GLOSSARY.filter((entry) => entry.autoMatch).map((entry) => entry.id).sort()).toEqual(reviewed.sort());
  });

  test('search includes unflagged terms and reviewed Chinese aliases', () => {
    expect(searchGlossary(GLOSSARY, 'build', 'en')[0].id).toBe('build');
    for (const query of ['合并冲突', '冲突 合并', 'mergeconflict', 'conflict merge']) expect(searchGlossary(GLOSSARY, query)[0].id, query).toBe('merge-conflict');
    // Only names ignore separators: in a sentence, "rag" is not inside "their agent".
    expect(searchGlossary([{ ...GLOSSARY[0], oneLiner_en: 'their agent' }], 'rag', 'en')).toEqual([]);
  });
});
