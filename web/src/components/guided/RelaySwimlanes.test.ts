import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
import type { RelayTimelineCall } from '../../api/client';
import { RelaySwimlanes, type RelayTimelineResponse } from './RelaySwimlanes';

function visibleText(html: string): string {
  return html
    .replace(/<[^>]+>/g, ' ')
    .replace(/&#x27;|&apos;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, '&')
    .replace(/\s+/g, ' ');
}

const TIMELINE_WITH_UNKNOWN: RelayTimelineResponse = {
  calls: 3,
  lanes: [
    {
      model: 'gpt-6.2-sol@max',
      bars: [
        {
          event_id: 1,
          artifact_key: 'k1',
          role: 'critical_executor',
          model: 'gpt-6.2-sol@max',
          task_id: 'T1',
          milestone_id: 'M1',
          start: 100,
          end: 112.5,
          duration_sec: 12.5,
          open: false,
          status: 'ok',
        },
        {
          event_id: 2,
          artifact_key: 'k2',
          role: 'critical_executor',
          model: 'gpt-6.2-sol@max',
          task_id: 'T2',
          milestone_id: 'M1',
          start: 115,
          end: 120,
          duration_sec: 5,
          open: false,
          status: 'ok',
        },
      ],
    },
    {
      model: '',
      bars: [
        {
          event_id: 3,
          artifact_key: null,
          role: 'tactical_planner',
          model: '',
          task_id: null,
          milestone_id: null,
          start: 121,
          end: 125,
          duration_sec: 4,
          open: false,
          status: 'ok',
        },
      ],
    },
  ],
  range: { start: 100, end: 125 },
};

describe('RelaySwimlanes', () => {
  test('renders one lane per model, one bar per call, and Unknown model when lane.model is empty', () => {
    const enHtml = renderToStaticMarkup(
      createElement(RelaySwimlanes, { timeline: TIMELINE_WITH_UNKNOWN, locale: 'en' }),
    );
    expect(enHtml).toContain(`aria-label="${MESSAGES.en.guided.swimlanes.aria}"`);
    expect(enHtml.match(/data-lane="/g)).toHaveLength(TIMELINE_WITH_UNKNOWN.lanes.length);
    expect(enHtml.match(/data-open="(?:true|false)"/g)).toHaveLength(TIMELINE_WITH_UNKNOWN.calls);

    const enText = visibleText(enHtml);
    expect(enText).toContain('gpt-6.2-sol');
    expect(enText).toContain(MESSAGES.en.guided.swimlanes.unknownModel);
    expect(enText).toContain(MESSAGES.en.guided.swimlanes.callsSummary(3, 2));

    const zhHtml = renderToStaticMarkup(
      createElement(RelaySwimlanes, { timeline: TIMELINE_WITH_UNKNOWN, locale: 'zh' }),
    );
    const zhText = visibleText(zhHtml);
    expect(zhText).toContain(MESSAGES.zh.guided.swimlanes.unknownModel);
    expect(zhText).toContain(MESSAGES.zh.guided.swimlanes.callsSummary(3, 2));
  });

  test('open-ended call renders data-open="true" and visible inline End not recorded text', () => {
    const openTimeline: RelayTimelineResponse = {
      calls: 2,
      lanes: [
        {
          model: 'claude-opus-5-5@medium',
          bars: [
            {
              event_id: 10,
              artifact_key: 'k10',
              role: 'tactical_planner',
              model: 'claude-opus-5-5@medium',
              task_id: null,
              milestone_id: null,
              start: 200,
              end: 210,
              duration_sec: 10,
              open: false,
              status: 'ok',
            },
            {
              event_id: 11,
              artifact_key: 'k11',
              role: 'milestone_reviewer',
              model: 'claude-opus-5-5@medium',
              task_id: null,
              milestone_id: 'M1',
              start: 220,
              end: null,
              duration_sec: null,
              open: true,
              status: null,
            },
          ],
        },
      ],
      range: { start: 200, end: 220 },
    };

    const html = renderToStaticMarkup(
      createElement(RelaySwimlanes, { timeline: openTimeline, locale: 'en' }),
    );
    expect(html).toContain('data-open="false"');
    expect(html).toContain('data-open="true"');
    expect(visibleText(html)).toContain(MESSAGES.en.guided.swimlanes.openEnded);

    const closedOnly: RelayTimelineResponse = {
      calls: 1,
      lanes: [{ ...openTimeline.lanes[0], bars: [openTimeline.lanes[0].bars[0]] }],
      range: { start: 200, end: 210 },
    };
    const closedHtml = renderToStaticMarkup(
      createElement(RelaySwimlanes, { timeline: closedOnly, locale: 'en' }),
    );
    expect(closedHtml).not.toContain('data-open="true"');
    expect(visibleText(closedHtml)).not.toContain(MESSAGES.en.guided.swimlanes.openEnded);
  });

  test('empty timeline renders noCalls message', () => {
    const empty: RelayTimelineResponse = { calls: 0, lanes: [], range: null };
    const enHtml = renderToStaticMarkup(createElement(RelaySwimlanes, { timeline: empty, locale: 'en' }));
    const zhHtml = renderToStaticMarkup(createElement(RelaySwimlanes, { timeline: empty, locale: 'zh' }));
    expect(visibleText(enHtml)).toContain(MESSAGES.en.guided.dock.noCalls);
    expect(visibleText(zhHtml)).toContain(MESSAGES.zh.guided.dock.noCalls);
  });

  test('bars that start before or end after the recorded range stay inside the chart', () => {
    const bar = (eventId: number, start: number, end: number): RelayTimelineCall => ({
      event_id: eventId,
      artifact_key: `k${eventId}`,
      role: 'critical_executor',
      model: 'model',
      task_id: null,
      milestone_id: null,
      start,
      end,
      duration_sec: end - start,
      open: false,
      status: 'ok',
    });
    const timeline: RelayTimelineResponse = {
      calls: 3,
      lanes: [{ model: 'model', bars: [bar(1, 90, 105), bar(2, 115, 200), bar(3, 100, 125)] }],
      range: { start: 100, end: 125 },
    };

    const html = renderToStaticMarkup(createElement(RelaySwimlanes, { timeline, locale: 'en' }));
    const bars = [...html.matchAll(/style="left:\s*(-?[\d.]+)%\s*;\s*width:\s*(-?[\d.]+)%\s*"/g)]
      .map(([, left, width]) => ({ left: Number(left), width: Number(width) }));
    expect(bars).toHaveLength(3);
    for (const positioned of bars) {
      expect(positioned.left).toBeGreaterThanOrEqual(0);
      expect(positioned.left + positioned.width).toBeLessThanOrEqual(100);
    }
    const hasBar = (left: number, width: number) => bars.some(
      (positioned) => Math.abs(positioned.left - left) < 1e-6 && Math.abs(positioned.width - width) < 1e-6,
    );
    expect(hasBar(0, 60)).toBe(true);
    expect(hasBar(60, 40)).toBe(true);
    expect(hasBar(0, 100)).toBe(true);
  });
});
