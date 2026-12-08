import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { collectElements, propsOf, TestDocument } from '../testSupport/reactDom';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import { MESSAGES } from '../i18n/messages';
import { PlaybackBar } from './PlaybackBar';
import type { PlaybackBarProps } from './types';

function barProps(overrides: Partial<PlaybackBarProps> = {}): PlaybackBarProps {
  return {
    scenario: 'happy_path',
    onScenarioChange: vi.fn(),
    replayActive: false,
    onToggleReplay: vi.fn(),
    onExitReplay: vi.fn(),
    activeCaseId: 'official-stage1',
    activeCaseTitle: 'Stage 1',
    isCustomCaseActive: false,
    replayCaseLabel: 'Stage 1 real-run replay (60×)',
    savedCases: [],
    summaryPill: '1h 47m · 14/14 tasks · sanitized replay',
    onSelectReplayCase: vi.fn(),
    onImportCaseRequest: vi.fn(),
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
  };
}

function renderBar(overrides: Partial<PlaybackBarProps> = {}): string {
  return renderToStaticMarkup(createElement(PlaybackBar, barProps(overrides)));
}

describe('PlaybackBar mode clarity and transport controls', () => {
  test.each([
    ['happy_path', 'Rehearses a smooth pass'],
    ['gate_retry', 'Rehearses a failed check'],
    ['escalate', 'Rehearses a tough review'],
  ] as const)('describes the %s script and associates the hint with the scenarios', (scenario, description) => {
    const html = renderBar({ scenario });
    expect(html).toContain('data-scenario-hint="' + scenario + '"');
    expect(html).toContain('aria-live="polite"');
    const hint = html.slice(html.indexOf('playback-bar__scenario-hint'));
    expect(hint).toContain('Dry-run script');
    expect(hint).toContain(description);
    expect(html).toContain('title="' + description);
    const hintId = /<div id="([^"]+)" class="playback-bar__scenario-hint"/.exec(html)?.[1];
    expect(html).toContain('aria-describedby="' + hintId + '"');
    const replay = renderBar({ scenario, replayActive: true });
    expect(replay).not.toContain('data-scenario-hint');
    expect(replay).not.toContain('aria-describedby');
  });

  test.each([
    ['escalate', 'has no reviewer escalation step'],
    ['gate_retry', 'has no failed-check retry loop'],
  ] as const)('explains unsupported %s and switches to the recommended preset on click', async (scenario, reason) => {
    const onSwitchPresetScenario = vi.fn();
    const overrides: Partial<PlaybackBarProps> = {
      scenario, presetName: 'Starter 2-Tier Flow', onSwitchPresetScenario,
      scenarioSupport: {
        happy_path: { supported: true },
        escalate: { supported: false, recommendedPresetId: 'flagship_4tier' },
        gate_retry: { supported: false, recommendedPresetId: 'flagship_4tier' },
      },
    };
    expect(renderBar({ ...overrides, replayActive: true })).not.toContain('data-switch-preset-scenario');
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);
    try {
      await act(async () => root.render(createElement(PlaybackBar, barProps(overrides))));
      expect(container.textContent).toContain('"Starter 2-Tier Flow" ' + reason);
      expect(container.textContent).toContain('follows the same path as Happy path.');
      const [switcher] = collectElements(container, (el) => el.attributes['data-switch-preset-scenario'] === 'flagship_4tier');
      expect(switcher.textContent).toContain('Flagship 4-Tier Factory');
      expect(switcher.attributes['data-primary']).toBeUndefined();
      await act(async () => (propsOf(switcher).onClick as () => void)());
      expect(onSwitchPresetScenario).toHaveBeenCalledExactlyOnceWith('flagship_4tier', scenario);
    } finally {
      await act(async () => root.unmount());
      vi.unstubAllGlobals();
    }
  });

  test('hides summaryPill and Exit replay during normal simulation, and shows them during replay', () => {
    const simMarkup = renderBar({ replayActive: false, summaryPill: null });
    expect(simMarkup).not.toContain('playback-bar__summary-pill');
    expect(simMarkup).not.toContain(MESSAGES.en.playback.exitReplay);
    expect(simMarkup).toContain(`title="${MESSAGES.en.playback.replayTitle.replaceAll("'", '&#x27;')}"`);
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
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Happy path<\/button>/);
    expect(html).toMatch(/<button(?=[^>]*disabled="")(?=[^>]*aria-label="Play")[^>]*>/);
  });

  test('says rehearsal waits for validation only when validation failed', () => {
    const invalid = renderBar({ disabled: true, validationFailed: true, stepCount: 0, stepIndex: 0 });
    expect(invalid).toContain(MESSAGES.en.playback.waitValidation);
    expect(invalid).not.toContain(`>${MESSAGES.en.playback.ready}<`);

    // Still validating, or the simulation itself failed: no claim about validation.
    const pending = renderBar({ disabled: true, stepCount: 0, stepIndex: 0 });
    expect(pending).not.toContain(MESSAGES.en.playback.waitValidation);

    const enabled = renderBar({ disabled: false });
    expect(enabled).toContain(`>${MESSAGES.en.playback.ready}<`);
    expect(enabled).not.toContain(MESSAGES.en.playback.waitValidation);

    const replay = renderBar({ disabled: true, validationFailed: true, replayActive: true });
    expect(replay).not.toContain(MESSAGES.en.playback.waitValidation);
  });
});
