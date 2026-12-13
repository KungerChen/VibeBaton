import { describe, expect, test, vi } from 'vitest';
import { formatBlockedScope } from './blockedScope';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const scope = (in_milestone: number, later_milestones: number, later_tasks: number) =>
  ({ in_milestone, later_milestones, later_tasks });

describe('formatBlockedScope', () => {
  test('says what waits in this milestone and after it, in Chinese', () => {
    expect(formatBlockedScope(scope(3, 2, 7), 'zh')).toBe('阻塞本里程碑 3 个任务，后续还有 2 个里程碑、7 个任务等待执行');
    expect(formatBlockedScope(scope(0, 2, 7), 'zh')).toBe('后续还有 2 个里程碑、7 个任务等待执行');
    expect(formatBlockedScope(scope(3, 0, 0), 'zh')).toBe('阻塞本里程碑 3 个任务');
  });

  test('says the same in English, in ASCII only', () => {
    const all = formatBlockedScope(scope(3, 2, 7), 'en');
    const later = formatBlockedScope(scope(0, 2, 7), 'en');
    const here = formatBlockedScope(scope(3, 0, 0), 'en');
    expect(all).toBe('Holds up 3 tasks in this milestone, plus 2 later milestones with 7 tasks.');
    expect(later).toBe('Holds up 2 later milestones with 7 tasks.');
    expect(here).toBe('Holds up 3 tasks in this milestone.');
    for (const sentence of [all, later, here]) expect(sentence).toMatch(/^[\x20-\x7e]+$/);
  });

  test('uses the singular for one, and leaves out a part that counts nothing', () => {
    expect(formatBlockedScope(scope(1, 1, 1), 'en')).toBe('Holds up 1 task in this milestone, plus 1 later milestone with 1 task.');
    expect(formatBlockedScope(scope(0, 1, 0), 'en')).toBe('Holds up 1 later milestone.');
    expect(formatBlockedScope(scope(0, 1, 0), 'zh')).toBe('后续还有 1 个里程碑等待执行');
  });

  test.each(['en', 'zh'] as const)('says nothing when all three are zero or the count is missing (%s)', (locale) => {
    expect(formatBlockedScope(scope(0, 0, 0), locale)).toBe('');
    expect(formatBlockedScope(undefined, locale)).toBe('');
    expect(formatBlockedScope(null, locale)).toBe('');
    // A value that is not a count, such as what an inherited key returns, counts as nothing.
    const table: Record<string, unknown> = {};
    expect(formatBlockedScope(table.constructor as never, locale)).toBe('');
    expect(formatBlockedScope({ in_milestone: -1, later_milestones: Number.NaN, later_tasks: '7' } as never, locale)).toBe('');
  });
});

describe('where the sentence is shown', () => {
  test.each([
    ['DecisionInbox.css', '.decision-inbox__blocked'],
    ['ContextDrawer.css', '.run-decision__blocked'],
    ['GuidedDecisionModal.css', '.guided-decision__blocked'],
  ])('%s sets the counts in tabular figures, without animation', (file, selector) => {
    const css = readFileSync(new URL(`../components/guided/${file}`, import.meta.url), 'utf8');
    const rule = new RegExp(`${selector.replace('.', '\\.')}\\s*\\{([^}]*)\\}`).exec(css)?.[1] ?? '';
    expect(rule).toMatch(/font-variant-numeric:\s*tabular-nums\s*;/);
    expect(rule).not.toMatch(/animation|transition/);
  });
});
