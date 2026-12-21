import './QuestionCard.css';
import { useId, useRef, useState, type KeyboardEvent } from 'react';
import type { Locale } from '../../i18n/messages';
import { sameWorkspace, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import type { QuestionEdit } from './assistantStore';
import { ASSISTANT_STRINGS } from './strings';
import { workspaceName, type QuestionAnswer, type QuestionItem, type QuestionView } from './types';

export interface QuestionCardProps {
  question: QuestionView;
  locale: Locale;
  /** The verified project. A question from another project stays visible but cannot be answered here. */
  currentWorkspace: WorkspaceIdentity | null;
  /** The panel cannot send right now (generating, locked, cooling down or offline). */
  disabled?: boolean;
  /** Unsent edits kept by the store. They take precedence over the last sent answers. */
  edit?: QuestionEdit;
  onEdit?(edit: QuestionEdit): void;
  onSubmit(answers: readonly QuestionAnswer[]): void;
}

type Answers = Readonly<Record<string, QuestionAnswer>>;

function initialAnswers(question: QuestionView): Answers {
  return Object.fromEntries((question.answers ?? []).map((answer) => [answer.questionId, answer]));
}

function initialDrafts(question: QuestionView): Readonly<Record<string, string>> {
  return Object.fromEntries((question.answers ?? []).flatMap((answer) =>
    answer.custom !== undefined ? [[answer.questionId, answer.custom]] : []));
}

/** The next unanswered question after `from`, wrapping around; null once every question has an answer. */
function nextUnanswered(questions: readonly QuestionItem[], answers: Answers, from: number): number | null {
  for (let offset = 1; offset <= questions.length; offset += 1) {
    const index = (from + offset) % questions.length;
    if (!answers[questions[index].id]) return index;
  }
  return null;
}

/**
 * One to four questions from the assistant. A single question sends on the first choice; several
 * questions step one at a time and send together once every question has an answer.
 */
export function QuestionCard({ question, locale, currentWorkspace, disabled = false, edit, onEdit, onSubmit }: QuestionCardProps) {
  const copy = ASSISTANT_STRINGS[locale].question;
  const send = ASSISTANT_STRINGS[locale].send;
  const promptId = useId();
  const optionsRef = useRef<HTMLDivElement>(null);
  const [answers, setAnswers] = useState<Answers>(() => edit?.answers ?? initialAnswers(question));
  const [drafts, setDrafts] = useState(() => edit?.drafts ?? initialDrafts(question));
  const [step, setStep] = useState(0);

  const { questions } = question;
  const total = questions.length;
  const multi = total > 1;
  const index = Math.min(step, total - 1);
  const item = questions[index];
  const answer = answers[item.id];
  const draft = drafts[item.id] ?? '';
  const answered = questions.filter((entry) => answers[entry.id]).length;
  const origin = { path: question.workspacePath, generation: question.workspaceGeneration };
  const elsewhere = !sameWorkspace(currentWorkspace, origin);
  const locked = question.status !== 'pending' || elsewhere || disabled;
  const status = question.status === 'answered' ? copy.answered
    : question.status === 'submitting' ? copy.submitting
      : elsewhere ? copy.fromProject.replace('{project}', () => workspaceName(question.workspacePath)) : null;

  function submitAll(next: Answers) {
    const list = questions.map((entry) => next[entry.id]);
    if (!locked && list.every(Boolean)) onSubmit(list);
  }

  function record(nextAnswers: Answers, nextDrafts: Readonly<Record<string, string>>) {
    setAnswers(nextAnswers);
    setDrafts(nextDrafts);
    onEdit?.({ answers: nextAnswers, drafts: nextDrafts });
  }

  function choose(next: QuestionAnswer, advance: boolean) {
    if (locked) return;
    const updated = { ...answers, [next.questionId]: next };
    record(updated, drafts);
    if (!multi) {
      submitAll(updated);
      return;
    }
    if (!advance) return;
    const target = nextUnanswered(questions, updated, index);
    if (target !== null) setStep(target);
  }

  function editCustom(text: string) {
    let next = answers;
    if (multi && !locked) {
      // In a group, typed text is the answer as soon as it is not blank.
      const { [item.id]: previous, ...rest } = answers;
      if (text.trim()) next = { ...rest, [item.id]: { questionId: item.id, custom: text } };
      else if (previous?.custom !== undefined) next = rest;
    }
    record(next, { ...drafts, [item.id]: text });
  }

  function commitCustom() {
    if (draft.trim()) choose({ questionId: item.id, custom: draft }, true);
  }

  function moveStep(delta: number) {
    if (multi) setStep(Math.max(0, Math.min(total - 1, index + delta)));
  }

  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target as Element;
    if (target.tagName === 'INPUT') return;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      if (!multi) return;
      event.preventDefault();
      moveStep(event.key === 'ArrowLeft' ? -1 : 1);
    } else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      const options = Array.from(optionsRef.current?.querySelectorAll<HTMLElement>('[data-question-option]') ?? []);
      const current = options.indexOf(target as HTMLElement);
      if (current === -1) return;
      event.preventDefault();
      options[(current + (event.key === 'ArrowUp' ? -1 : 1) + options.length) % options.length]?.focus();
    }
  }

  return (
    <section className="assistant-question-card" data-question-card="true" data-status={question.status}
      data-multi={multi || undefined} aria-labelledby={promptId} onKeyDown={onKeyDown}>
      {multi && (
        <div className="assistant-question-card__stepper">
          <button type="button" className="assistant-question-card__step" aria-label={copy.previous} title={copy.previous}
            data-question-step="previous" disabled={index === 0} onClick={() => moveStep(-1)}>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M10 4L6 8l4 4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <span className="assistant-question-card__count" data-question-count="true">{`${index + 1} / ${total}`}</span>
          <button type="button" className="assistant-question-card__step" aria-label={copy.next} title={copy.next}
            data-question-step="next" disabled={index === total - 1} onClick={() => moveStep(1)}>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M6 4l4 4-4 4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <span className="assistant-question-card__dots" aria-hidden="true">
            {questions.map((entry, position) => (
              <span key={entry.id} className="assistant-question-card__dot" data-question-dot="true"
                data-current={position === index || undefined} data-answered={answers[entry.id] ? 'true' : undefined} />
            ))}
          </span>
        </div>
      )}
      <p className="assistant-question-card__prompt" id={promptId}>{item.prompt}</p>
      <div className="assistant-question-card__options" role="group" aria-labelledby={promptId} ref={optionsRef}>
        {item.options.map((option) => (
          <button key={option.id} type="button" className="assistant-question-card__option" data-question-option={option.id}
            aria-pressed={answer?.optionId === option.id} disabled={locked}
            onClick={() => choose({ questionId: item.id, optionId: option.id }, true)}>
            <span className="assistant-question-card__label">
              {option.label}
              {option.recommended && <span className="assistant-question-card__badge">{copy.recommended}</span>}
            </span>
            {option.description && <span className="assistant-question-card__description">{option.description}</span>}
          </button>
        ))}
        {item.allowCustom && (
          <div className="assistant-question-card__custom" data-selected={answer?.custom !== undefined || undefined}>
            <input type="text" className="assistant-question-card__input" data-question-custom="true"
              aria-label={copy.custom} placeholder={copy.customPlaceholder} value={draft} disabled={locked}
              onChange={(event) => editCustom(event.target.value)}
              onKeyDown={(event) => {
                // An Enter that confirms an IME composition must not send.
                if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.keyCode === 229) return;
                event.preventDefault();
                commitCustom();
              }} />
            {!multi && (
              <button type="button" className="assistant-question-card__send" aria-label={send} title={send}
                data-question-send="true" disabled={locked || !draft.trim()} onClick={commitCustom}>
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <path d="M8 12.5V3.5M4.25 7.25L8 3.5l3.75 3.75" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </button>
            )}
          </div>
        )}
      </div>
      {(multi || status) && (
        <div className="assistant-question-card__footer">
          {status && <p className="assistant-question-card__status" role="status">{status}</p>}
          {multi && question.status === 'pending' && (
            <button type="button" className="assistant-question-card__submit" data-question-submit="true"
              disabled={locked || answered < total} onClick={() => submitAll(answers)}>
              {copy.submit.replace('{answered}', String(answered)).replace('{total}', String(total))}
            </button>
          )}
        </div>
      )}
    </section>
  );
}
