import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';
import type { BriefingCounts, BriefingRunDigest } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { BriefingRunBlock } from './BriefingRunBlock';

const BASE_COUNTS: BriefingCounts = {
  run_completed: 0, run_failed: 1, run_paused: 0, run_resumed: 0, milestones_passed: 0, milestones_rejected: 0,
  tasks_passed: 0, tasks_failed: 1, tasks_escalated: 0, gate_passed: 0, gate_failed: 1, decisions_resolved: 0, other: 0,
};

function digest(counts: BriefingCounts): BriefingRunDigest {
  return {
    run_id: 'run-a', status: 'FAILED', since: { event_id: 1, at: 1764460800 }, event_count: 9,
    first_event_id: 2, last_event_id: 10, first_event_at: 1764460900, last_event_at: 1764461200, counts,
    notable_total: 1,
    notable: [{
      event_id: 7, type: 'task_scope_extended', kind: 'task_scope_extended', created_at: 1764461000,
      milestone_id: null, task_id: 'M1-T1', message: 'Added tests/test_api.py to M1-T1 allowed_paths', exit_code: null,
    }],
    waiting: [], has_failure: true, has_waiting: false, target: { stage: 'build' },
  };
}

function render(counts: BriefingCounts, locale: Locale = 'en') {
  return renderToStaticMarkup(createElement(BriefingRunBlock, {
    run: digest(counts), cursorEventId: 1, locale, onOpenRun() {}, onOpenItem() {}, onMarkRead() {},
  }));
}

describe('failure counts in the briefing', () => {
  test('a run without failure handling keeps the thirteen familiar counts', () => {
    const html = render(BASE_COUNTS);
    expect(html.match(/data-briefing-count=/g)).toHaveLength(13);
    expect(html).not.toContain('data-briefing-count="diagnoses"');
  });

  test.each(['en', 'zh'] as const)('diagnoses and a person\'s and the engine\'s retries are shown apart in %s', (locale) => {
    const copy = MESSAGES[locale].guided.briefing.counts;
    const html = render({
      ...BASE_COUNTS, diagnoses: 1, failure_actions: 2, failure_actions_auto: 1, diagnosis_activity: 0,
    }, locale);
    for (const [key, value] of [['diagnoses', 1], ['failure_actions', 2], ['failure_actions_auto', 1]] as const) {
      expect(html).toContain(`data-briefing-count="${key}"><dt>${copy[key]}</dt><dd>`);
      // Neutral counts render as plain numbers since the approval-activity counts list.
      expect(html).toMatch(new RegExp(`data-briefing-count="${key}">.*?>${value}(?:</span>)?</dd>`));
    }
    expect(html).not.toContain('data-briefing-count="diagnosis_activity"');
    // The engine's retries use the neutral badge, never the gate-receipt green.
    expect(html).not.toContain('--status-passed');
    expect(html).toContain(locale === 'en' ? 'Allowed Paths Extended' : '白名单已扩大');
  });
});
