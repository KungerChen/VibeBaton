import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import type { Locale } from '../../i18n/messages';
import { BriefingRunBlock, type BriefingRunBlockProps } from './BriefingRunBlock';

const since = { event_id: 1, at: 1764460800 };
const digest: BriefingRunBlockProps['run'] = {
  run_id: 'run-plan-check',
  status: 'RUNNING',
  since,
  event_count: 1,
  first_event_id: 2,
  last_event_id: 2,
  first_event_at: since.at + 1,
  last_event_at: since.at + 1,
  counts: {
    run_completed: 0,
    run_failed: 0,
    run_paused: 0,
    run_resumed: 0,
    milestones_passed: 0,
    milestones_rejected: 0,
    tasks_passed: 0,
    tasks_failed: 0,
    tasks_escalated: 0,
    gate_passed: 0,
    gate_failed: 0,
    decisions_resolved: 0,
    other: 0,
  },
  notable_total: 0,
  notable: [],
  waiting: [],
  has_failure: false,
  has_waiting: false,
  target: { stage: 'build' },
};

function render(locale: Locale, warningCount?: number) {
  const counts = warningCount === undefined ? digest.counts : { ...digest.counts, plan_lint_warnings: warningCount };
  return renderToStaticMarkup(createElement(BriefingRunBlock, {
    run: { ...digest, counts }, locale, cursorEventId: since.event_id,
    onOpenRun: vi.fn(), onOpenItem: vi.fn(), onMarkRead: vi.fn(),
  }));
}

describe('BriefingRunBlock plan check count', () => {
  const marker = 'data-briefing-count="plan_lint_warnings"';

  describe.each([
    ['en', 'Plan check warnings'],
    ['zh', '计划体检警告'],
  ] as const)('%s', (locale, label) => {
    test.each([2, 0])('shows %i warnings with a localized label and a plain count', (count) => {
      expect(render(locale, count)).toContain(`${marker}><dt>${label}</dt><dd>${count}</dd>`);
    });

    test('omits the row for a pre-Phase 11 response without the count', () => {
      expect(render(locale)).not.toContain(marker);
    });
  });
});
