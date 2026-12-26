import './EmptyStage.css';
import type { LiveRunSnapshot } from '../../types/graph';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { ASSISTANT_STRINGS } from './strings';
import { PANEL_COPY } from './panelCopy';

/** A suggestion is the text to send, or a short label paired with the full text it puts in the composer. */
export function SuggestionChips({ label, suggestions, onPick, disabled, animated }: {
  label: string;
  suggestions: readonly (string | readonly [label: string, text: string])[];
  onPick(text: string): void;
  disabled: boolean;
  animated?: boolean;
}) {
  if (!suggestions.length) return null;
  return (
    <div className="assistant-suggestions" role="group" aria-label={label} data-animated={animated || undefined}>
      {suggestions.slice(0, 3).map((suggestion, index) => {
        const [name, text] = typeof suggestion === 'string' ? [suggestion, suggestion] : suggestion;
        return (
          <button key={`${index}-${text}`} type="button" className="assistant-suggestion" title={animated || name !== text ? text : undefined} disabled={disabled} onClick={() => onPick(text)}>
            <span aria-hidden="true">↳</span> {name}
          </button>
        );
      })}
    </div>
  );
}

const TRACK = 'M10 86 L44 86 C84 86 90 62 130 62 C170 62 176 86 216 86 L250 86';
const STEPS = [[111, 121, 'a'], [125, 135, 'b'], [139, 149, 'c']] as const;

type PromptGroup = keyof typeof PANEL_COPY.en.projectPrompts;
const PROMPT_GROUPS: Record<string, PromptGroup> = {
  PENDING: 'active', PLANNING: 'active', RUNNING: 'active',
  WAITING_HUMAN: 'waiting',
  PAUSED: 'stopped', FAILED: 'stopped', HALTED: 'stopped',
  READY_FOR_FINAL_GATE: 'review', COMPLETED: 'finished',
};

function runHint(snapshot: LiveRunSnapshot | null | undefined, run: string | null | undefined, locale: Locale) {
  const row = snapshot?.run;
  if (!row || !run || (row.run_id ?? row.id) !== run || typeof row.status !== 'string') return null;
  const lastReview = snapshot?.events.slice().reverse().find((event) => typeof event.kind === 'string'
    && ['milestone_rejected', 'milestone_passed', 'milestone_approved', 'milestone_started'].includes(event.kind));
  const rejected = lastReview?.kind === 'milestone_rejected' && typeof lastReview.milestone_id === 'string'
    && ['PAUSED', 'REJECTED', 'HALTED', 'FAILED'].includes(row.status) ? lastReview.milestone_id : null;
  const status = rejected ? rejected + (locale === 'zh' ? ' 已退回' : ' returned')
    : MESSAGES[locale].inspector.runStatuses[row.status];
  const at = rejected ? lastReview?.created_at ?? row.updated_at : row.updated_at;
  const seconds = typeof at === 'number' && Number.isFinite(at) && at > 0 ? Math.max(0, Date.now() / 1000 - at) : null;
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const age = seconds == null ? null : seconds >= 86400 ? relative.format(-Math.floor(seconds / 86400), 'day')
    : seconds >= 3600 ? relative.format(-Math.floor(seconds / 3600), 'hour')
    : seconds >= 60 ? relative.format(-Math.floor(seconds / 60), 'minute') : relative.format(0, 'second');
  return { summary: [run, status, age].filter(Boolean).join(' · '), rejected, group: PROMPT_GROUPS[row.status] };
}

export function EmptyStage({ locale, temporary, dimmed, workspace, run, snapshot, onPick, disabled }: {
  locale: Locale;
  temporary: boolean;
  dimmed: boolean;
  workspace?: string;
  run?: string | null;
  snapshot?: LiveRunSnapshot | null;
  onPick(text: string): void;
  disabled: boolean;
}) {
  const copy = PANEL_COPY[locale];
  const mode = ASSISTANT_STRINGS[locale].conversationMode;
  const stageClass = `assistant-empty-stage${temporary ? ' is-temporary' : ''}${dimmed ? ' is-dimmed' : ''}`;
  const hint = temporary ? null : runHint(snapshot, run, locale);
  const summary = temporary ? mode.temporaryHint : hint?.summary ?? [run, workspace].filter(Boolean).join(' · ');
  const displaySummary = !temporary && run && run.length > 16 && run.startsWith('run-')
    ? 'run-' + run.slice(-6) + summary.slice(run.length)
    : summary;
  const prompts = copy.projectPrompts[hint?.group ?? 'idle'];
  const questions = temporary ? copy.temporaryQuestions
    : hint?.rejected ? [copy.returnedPrompt(hint.rejected), ...prompts.slice(1)] : prompts;

  return (
    <li className="assistant-panel__empty">
      <div className="assistant-empty-stage__scene" aria-hidden="true">
        <div className={stageClass} data-assistant-empty-stage="true">
          <svg viewBox="0 0 260 148" fill="none" focusable="false">
            <path className="es-track" d={TRACK} />
            <circle className="es-cap" cx="10" cy="86" r="2" />
            <polyline className="es-cap" points="247,83 250,86 247,89" />
            <g className="es-relay">
              <path className="es-runner" pathLength="100" d={TRACK} />
            </g>
            <rect className="es-node" x="26" y="72" width="36" height="28" rx="6" />
            <polyline className="es-glyph" points="35,81 40,86 35,91" />
            <line className="es-accent es-accent-stroke es-a" x1="44" y1="91" x2="52" y2="91" />
            <circle className="es-halo" cx="130" cy="62" r="23" />
            <circle className="es-node" cx="130" cy="62" r="17" />
            <g transform="translate(130 62) rotate(-35)">
              <g className="es-baton">
                <rect className="es-baton-body" x="-13" y="-3.5" width="26" height="7" rx="3.5" />
                <rect className="es-accent es-accent-fill es-b" x="4.5" y="-3.5" width="3.5" height="7" />
              </g>
            </g>
            <path className="es-node"
              d="M204 74 h24 a6 6 0 0 1 6 6 v12 a6 6 0 0 1 -6 6 h-14 l-6 5 v-5 h-4 a6 6 0 0 1 -6 -6 v-12 a6 6 0 0 1 6 -6 z" />
            <circle className="es-accent es-accent-fill es-c" cx="209" cy="86" r="1.6" />
            <circle className="es-accent es-accent-fill es-c es-d2" cx="216" cy="86" r="1.6" />
            <circle className="es-accent es-accent-fill es-c es-d3" cx="223" cy="86" r="1.6" />
            {STEPS.map(([from, to, step]) => (
              <g key={step}>
                <line className="es-step" x1={from} y1="124" x2={to} y2="124" />
                <line className={`es-step-on es-${step}`} x1={from} y1="124" x2={to} y2="124" />
              </g>
            ))}
          </svg>
        </div>
      </div>
      <section className="assistant-empty-stage__intro">
        <div>
          <h3>{temporary ? mode.labels.temporary : copy.projectHeading}</h3>
          {summary && <p title={summary}>{displaySummary}</p>}
        </div>
        <SuggestionChips label={copy.quickPrompts} suggestions={questions}
          disabled={disabled} onPick={onPick} />
      </section>
    </li>
  );
}
