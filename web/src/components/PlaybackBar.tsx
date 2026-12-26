import './PlaybackBar.css';
import './ui/ui.css';
import { Film, Pause, Play, RotateCcw, SkipBack, SkipForward, X } from 'lucide-react';
import { type KeyboardEvent, useId } from 'react';
import { findPreset } from '../data/presets';
import { OFFICIAL_STAGE1_CASE_ID } from '../engine/caseReplay';
import { SPEEDS } from '../engine/playback';
import { useI18n } from '../i18n';
import { translateHandle, translatePresetText } from '../i18n/presets';
import { cn } from '../lib/utils';
import { SCENARIOS } from '../types/graph';
import { CASE_OPTION_PREFIX, replayToggleLabel, switcherOptions } from './playbackLabels';
import type { PlaybackBarProps } from './types';
import { Badge, type BadgeProps } from './ui/badge';
import { Button } from './ui/button';
import { MarkdownInline, stripInlineMarkdown } from './ui/MarkdownView';

const BADGE_BY_OUTCOME: Record<string, BadgeProps['variant']> = {
  pass: 'secondary',
  approve: 'secondary',
  completed: 'secondary',
  fail: 'failed',
  minor_fix: 'outline',
  escalate: 'outline',
  reject: 'failed',
};

export function PlaybackBar({
  scenario,
  onScenarioChange,
  presetName,
  scenarioSupport,
  onSwitchPresetScenario,
  replayActive = false,
  onToggleReplay,
  onExitReplay,
  activeCaseId,
  activeCaseTitle,
  isCustomCaseActive,
  replayCaseLabel,
  savedCases,
  summaryPill,
  onSelectReplayCase,
  onImportCaseRequest,
  playing,
  onPlayPause,
  onStepBack,
  onStep,
  onReset,
  speed,
  onSpeedChange,
  stepIndex,
  stepCount,
  currentEvent,
  disabled = false,
  validationFailed = false,
}: PlaybackBarProps) {
  const { locale, messages } = useI18n();
  const scenarioHintId = useId();
  const copy = messages.transfer.playback;
  const playback = messages.playback;
  const support = scenarioSupport?.[scenario];
  const unsupported = !replayActive && scenario !== 'happy_path' && support?.supported === false ? scenario : null;
  const recommended = support?.supported === false ? findPreset(support.recommendedPresetId) : undefined;
  const replayLabel = replayToggleLabel({ isCustomCaseActive, activeCaseTitle }, messages);
  const caseOptions = switcherOptions(savedCases, OFFICIAL_STAGE1_CASE_ID, messages);
  const progress = stepCount > 0 ? Math.min(100, Math.max(0, (stepIndex / stepCount) * 100)) : 0;
  const speedIndex = SPEEDS.findIndex((value) => value === speed);
  const nextSpeed = SPEEDS[(speedIndex + 1) % SPEEDS.length];
  const stepBackDisabled = disabled || stepIndex <= 0 || !onStepBack;
  const stepDisabled = disabled || stepIndex >= stepCount;
  const showCaseSelect = replayActive || savedCases.length > 0;
  const showSummaryPill = replayActive && Boolean(summaryPill);
  const outcome = currentEvent?.outcome ?? null;
  const badgeVariant = (outcome ? BADGE_BY_OUTCOME[outcome] : undefined) ?? 'outline';
  const defaultEventLabel = currentEvent
    ? [
        messages.playback.traceKinds[currentEvent.kind] ?? currentEvent.kind,
        currentEvent.edge_id ?? currentEvent.node_id,
        currentEvent.outcome ? translateHandle(currentEvent.outcome, locale) : null,
      ]
        .filter((part): part is string => Boolean(part))
        .join(' · ')
    : validationFailed && !replayActive
      ? messages.playback.waitValidation
      : messages.playback.ready;
  const eventLabel = replayActive && currentEvent?.message ? currentEvent.message : defaultEventLabel;

  const handleReplayToggle = () => {
    // A custom case's button starts (or restarts) that case instead of leaving replay.
    if (isCustomCaseActive) {
      onSelectReplayCase(activeCaseId);
      return;
    }
    onToggleReplay?.();
  };

  const handleCaseSelect = (value: string) => {
    const option = caseOptions.find((entry) => entry.value === value);
    if (!option) return;
    if (option.kind === 'case') {
      onSelectReplayCase(option.caseId);
    } else {
      onImportCaseRequest();
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (disabled) return;
    const target = event.target instanceof Element ? event.target : null;
    if (target?.closest('select, input, textarea, [contenteditable="true"]')) return;

    if (event.key === ' ') {
      if (target?.closest('button, a, [role="button"], [role="tab"], [role="switch"]')) return;
      event.preventDefault();
      onPlayPause();
    } else if (event.key === 'ArrowRight' && !stepDisabled) {
      event.preventDefault();
      onStep();
    } else if (event.key === 'ArrowLeft' && !stepBackDisabled) {
      event.preventDefault();
      onStepBack?.();
    }
  };

  return (
    <div
      className="playback-bar panel rounded-2xl border border-border-strong bg-[var(--glass-bg)] shadow-[var(--shadow-lg)] backdrop-blur-xl"
      tabIndex={0}
      onKeyDown={handleKeyDown}
    >
      <div
        className="flex flex-none items-center gap-0.5 rounded-xl border border-border bg-muted/85 p-0.5"
        role="group"
        aria-label={messages.playback.scenarioAria}
        aria-describedby={replayActive ? undefined : scenarioHintId}
      >
        {SCENARIOS.map((value) => {
          const isActive = !replayActive && scenario === value;
          return (
            <button
              key={value}
              type="button"
              disabled={disabled}
              aria-pressed={isActive}
              title={messages.playback.scenarioDescriptions[value]}
              onClick={() => onScenarioChange(value)}
              className={cn(
                'rounded-lg px-2.5 py-1 text-xs font-medium whitespace-nowrap transition-colors duration-150 ease-[var(--ease)] cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed',
                isActive
                  ? 'bg-[var(--selected-bg)] font-semibold text-[var(--selected-fg)] shadow-xs'
                  : 'text-muted-foreground hover:text-text-strong',
              )}
            >
              {messages.playback.scenarios[value]}
            </button>
          );
        })}

        {onToggleReplay && (
          <>
            <span className="mx-0.5 h-4 w-px bg-border-strong" aria-hidden="true" />
            <button
              type="button"
              aria-pressed={replayActive}
              title={isCustomCaseActive ? replayCaseLabel : messages.playback.replayTitle}
              onClick={handleReplayToggle}
              className={cn(
                'inline-flex max-w-64 items-center gap-1 rounded-lg px-2.5 py-1 text-xs font-semibold whitespace-nowrap transition-colors duration-150 ease-[var(--ease)] cursor-pointer',
                replayActive
                  ? 'bg-[var(--selected-bg)] text-[var(--selected-fg)] shadow-xs'
                  : 'text-[var(--selected-fg)] hover:bg-[var(--selected-bg)]/60',
              )}
            >
              <Film size={12} aria-hidden="true" className="shrink-0" />
              <span className="min-w-0 truncate">{replayLabel}</span>
            </button>
          </>
        )}
      </div>

      {replayActive && onExitReplay && (
        <Button
          variant="outline"
          size="xs"
          onClick={onExitReplay}
          className="shrink-0"
        >
          <X size={12} aria-hidden="true" />
          <span>{messages.playback.exitReplay}</span>
        </Button>
      )}

      {showCaseSelect && (
        <select
          className="playback-bar__case-select"
          aria-label={copy.switcherLabel}
          title={copy.switcherLabel}
          value={CASE_OPTION_PREFIX + activeCaseId}
          onChange={(event) => handleCaseSelect(event.target.value)}
        >
          {caseOptions.map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
        </select>
      )}

      <div className="flex flex-none items-center gap-1">
        <Button
          variant="outline"
          size="icon-sm"
          disabled={disabled}
          aria-label={playing ? messages.playback.pause : messages.playback.play}
          onClick={onPlayPause}
          className="rounded-lg"
        >
          {playing ? <Pause size={14} aria-hidden="true" /> : <Play size={14} aria-hidden="true" />}
        </Button>
        {onStepBack && (
          <Button
            variant="ghost"
            size="icon-sm"
            disabled={stepBackDisabled}
            aria-label={messages.playback.stepBack}
            onClick={onStepBack}
          >
            <SkipBack size={14} aria-hidden="true" />
          </Button>
        )}
        <Button
          variant="ghost"
          size="icon-sm"
          disabled={stepDisabled}
          aria-label={messages.playback.stepForward}
          onClick={onStep}
        >
          <SkipForward size={14} aria-hidden="true" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          disabled={disabled}
          aria-label={messages.playback.reset}
          onClick={onReset}
        >
          <RotateCcw size={14} aria-hidden="true" />
        </Button>
        <Button
          variant="secondary"
          size="xs"
          disabled={disabled}
          aria-label={messages.playback.speedAria(speed)}
          onClick={() => onSpeedChange(nextSpeed)}
          className="min-w-11 tabular-nums"
        >
          {speed}x
        </Button>
      </div>

      <div className="flex flex-none flex-col gap-1 w-28">
        <span className="text-xs font-medium tabular-nums text-muted-foreground whitespace-nowrap">
          {messages.playback.stepCount(stepIndex, stepCount)}
        </span>
        <div className="h-1 overflow-hidden rounded-full bg-border-strong" aria-hidden="true">
          <div
            className="h-full rounded-full bg-primary transition-[width] duration-200"
            style={{ width: `${progress}%` }}
          />
        </div>
      </div>

      {showSummaryPill ? (
        <span className="playback-bar__summary-pill" title={stripInlineMarkdown(summaryPill ?? '') || undefined}>
          <MarkdownInline text={summaryPill ?? ''} locale={locale} disableLinks />
        </span>
      ) : null}

      <Badge
        variant={badgeVariant}
        className={cn(
          'max-w-60 truncate py-1 px-2.5',
          replayActive && 'max-w-88',
        )}
        title={stripInlineMarkdown(eventLabel) || eventLabel}
      >
        <span className="truncate">
          {replayActive && currentEvent?.message ? (
            <MarkdownInline text={eventLabel} locale={locale} disableLinks />
          ) : eventLabel}
        </span>
      </Badge>
      {!replayActive && (
        <div id={scenarioHintId} className="playback-bar__scenario-hint" data-scenario-hint={scenario}>
          <span className="playback-bar__scenario-badge">{playback.scenarioModeBadge}</span>
          <span className="playback-bar__scenario-desc" role="status" aria-live="polite">
            {playback.scenarioDescriptions[scenario]}
            {unsupported && presetName && <strong className="playback-bar__scenario-unsupported">
              {playback.scenarioUnsupported[unsupported](translatePresetText(presetName, locale))}
            </strong>}
          </span>
          {unsupported && recommended && onSwitchPresetScenario && (
            <Button variant="secondary" size="xs" className="playback-bar__scenario-switch"
              data-switch-preset-scenario={recommended.id} onClick={() => onSwitchPresetScenario(recommended.id, unsupported)}>
              {playback.switchScenarioPreset(translatePresetText(recommended.name, locale), playback.scenarios[unsupported])}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
