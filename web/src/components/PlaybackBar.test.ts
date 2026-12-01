import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import { MESSAGES } from '../i18n/messages';
import { PlaybackBar } from './PlaybackBar';
import type { PlaybackBarProps } from './types';

function renderBar(overrides: Partial<PlaybackBarProps> = {}): string {
  return renderToStaticMarkup(createElement(PlaybackBar, {
    scenario: 'happy_path',
    onScenarioChange: vi.fn(),
    replayActive: false,
    onToggleReplay: vi.fn(),
    onExitReplay: vi.fn(),
    activeCaseId: 'official-stage1',
    activeCaseTitle: 'Stage 1',
    isCustomCaseActive: false,
    replayCaseLabel: 'Tutorial: Stage 1 (60×)',
    savedCases: [],
    summaryPill: '1h 47m · 14/14 tasks · sanitized replay',
    onSelectReplayCase: vi.fn(),
    onImportCaseRequest: vi.fn(),
    onResetTutorialCase: vi.fn(),
    playing: false,
    onPlayPause: vi.fn(),
    onStepBack: vi.fn(),
    onStep: vi.fn(),
    onReset: vi.fn(),
    speed: 1,
    onSpeedChange: vi.fn(),
    stepIndex: 2,
    stepCount: 10,
    currentEvent: null,
    disabled: false,
    ...overrides,
  }));
}

describe('PlaybackBar mode clarity and transport controls', () => {
  test.each([
    ['happy_path', 'Simulates a clean run'],
    ['gate_retry', 'Simulates a mechanical gate failing'],
    ['escalate', 'Simulates a reviewer escalating'],
  ] as const)('describes the %s script and associates the hint with the scenarios', (scenario, description) => {
    const html = renderBar({ scenario });
    expect(html).toMatch(new RegExp('<p id="([^"]+)"[^>]*data-scenario-hint="' + scenario + '"[^>]*aria-live="polite"[^>]*>'));
    const hint = html.slice(html.indexOf('playback-bar__scenario-hint'));
    expect(hint).toContain('Dry-run script');
    expect(hint).toContain(description);
    expect(html).toContain('title="' + description);
    const hintId = /<p id="([^"]+)" class="playback-bar__scenario-hint"/.exec(html)?.[1];
    expect(html).toContain('aria-describedby="' + hintId + '"');
    const replay = renderBar({ scenario, replayActive: true });
    expect(replay).not.toContain('data-scenario-hint');
    expect(replay).not.toContain('aria-describedby');
  });

  test('hides summaryPill and Exit Replay during normal simulation, and shows them during replay', () => {
    const simMarkup = renderBar({ replayActive: false, summaryPill: null });
    expect(simMarkup).not.toContain('playback-bar__summary-pill');
    expect(simMarkup).not.toContain(MESSAGES.en.playback.exitReplay);
    expect(simMarkup).toContain(`title="${MESSAGES.en.playback.replayTitle}"`);
    expect(simMarkup).toContain(`aria-label="${MESSAGES.en.playback.stepBack}"`);

    const replayMarkup = renderBar({
      replayActive: true,
      summaryPill: '1h 47m · 14/14 tasks · sanitized replay',
    });
    expect(replayMarkup).toContain('playback-bar__summary-pill');
    expect(replayMarkup).toContain('1h 47m · 14/14 tasks · sanitized replay');
    expect(replayMarkup).toContain(MESSAGES.en.playback.exitReplay);
  });

  test('disables simulation scenarios and transport when playback is disabled', () => {
    const html = renderBar({ disabled: true });
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Happy Path<\/button>/);
    expect(html).toMatch(/<button(?=[^>]*disabled="")(?=[^>]*aria-label="Play")[^>]*>/);
  });
});
