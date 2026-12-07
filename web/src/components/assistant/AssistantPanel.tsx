import './AssistantPanel.css';
import { Fragment, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { deviceReducesMotion } from '../../lib/motion';
import { typewriterFrames } from '../guided/GuidedBrainstormStep';
import { useTypewriterPref } from '../guided/typewriterStore';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import { MarkdownView } from '../ui/MarkdownView';
import { detectSecret } from './api';
import {
  assistantStore, useAssistantStore, type AssistantMessage, type AssistantStore, type DividerEntry,
} from './assistantStore';
import { ContextDivider } from './ContextDivider';
import { ASSISTANT_STRINGS } from './strings';
import { isStreamingTier } from './types';

export interface AssistantPanelProps {
  store?: AssistantStore;
  locale?: Locale;
}

function lastAssistantIndex(messages: readonly AssistantMessage[]): number {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].role === 'assistant') return index;
  }
  return -1;
}

function dividersBefore(dividers: readonly DividerEntry[], index: number): DividerEntry[] {
  return dividers.filter((divider) => divider.beforeMessageIndex === index);
}

/** Older replies show in full; only the latest completed reply uses the typewriter. */
function AssistantReply({ text, animate }: { text: string; animate: boolean }) {
  const { frames, intervalMs } = useMemo(() => typewriterFrames(text), [text]);
  // Decide once, when the reply appears. Starting the next turn hides the animation briefly;
  // it must not restart this reply if that turn ends before producing any text of its own.
  const play = useRef(animate && frames.length > 1);
  const animating = play.current;
  const [step, setStep] = useState(animating ? 0 : frames.length - 1);

  useEffect(() => {
    if (!animating) {
      setStep(frames.length - 1);
      return;
    }
    setStep(0);
    const timer = globalThis.setInterval(() => {
      setStep((current) => {
        if (current + 1 >= frames.length) {
          globalThis.clearInterval(timer);
          return frames.length - 1;
        }
        return current + 1;
      });
    }, intervalMs);
    return () => globalThis.clearInterval(timer);
  }, [animating, frames, intervalMs]);

  return <MarkdownView markdown={animating ? frames[Math.min(step, frames.length - 1)] : text} />;
}

/**
 * The assistant conversation: header, messages, thinking state and composer. The panel itself
 * owns no transport state; the store keeps the conversation across panel remounts.
 */
export function AssistantPanel({ store, locale: localeOverride }: AssistantPanelProps) {
  const { locale } = useI18n();
  const copy = ASSISTANT_STRINGS[localeOverride ?? locale];
  const panelStore = store ?? assistantStore;
  const state = useAssistantStore(panelStore);
  const typewriterEnabled = useTypewriterPref();
  const reducedMotion = deviceReducesMotion();
  const titleId = useId();
  const [input, setInput] = useState('');
  const [secretBlocked, setSecretBlocked] = useState(false);

  const answer = state.activeAnswer;
  const generating = answer !== null;
  const streamingTier = state.connection ? isStreamingTier(state.connection.tierDecision) : false;
  // A non-stream reply arrives as one full-text delta and then its done event. With the typewriter
  // on, keep that text back so the finished reply can type it out instead of showing it twice.
  const typewriterReply = typewriterEnabled && !reducedMotion && !streamingTier;
  const animateReplies = typewriterReply && !generating;
  const latestAssistant = lastAssistantIndex(state.messages);
  const secretWarning = secretBlocked || state.error?.code === 'SECRET_DETECTED';
  const statusText = answer ? copy.status[answer.status] : '';

  function submit() {
    const message = input.trim();
    if (!message || generating) return;
    if (detectSecret(message)) {
      setSecretBlocked(true);
      return;
    }
    setSecretBlocked(false);
    setInput('');
    void panelStore.send(message);
  }

  function newConversation() {
    setInput('');
    setSecretBlocked(false);
    panelStore.newConversation();
  }

  function renderDivider(divider: DividerEntry, key: string) {
    return (
      <li className="assistant-panel__divider" key={key}>
        <ContextDivider divider={divider} locale={localeOverride ?? locale} />
      </li>
    );
  }

  return (
    <aside className="assistant-panel" data-assistant-panel="true" aria-labelledby={titleId}>
      <header className="assistant-panel__header">
        <div className="assistant-panel__identity">
          <h2 className="assistant-panel__title" id={titleId}>{copy.title}</h2>
          <p className="assistant-panel__meta">
            {state.connection ? (
              <>
                <span data-assistant-channel="true">{copy.channel}: {state.connection.channel}</span>
                <span data-assistant-model="true">{copy.model}: {state.connection.model}</span>
              </>
            ) : null}
            <span data-assistant-tier={state.tier}>{copy.tierLabels[state.tier]}</span>
          </p>
          {state.connection && state.connection.dataDestination ? (
            <p className="assistant-panel__destination" data-assistant-destination="true">
              {copy.dataDestination} {state.connection.dataDestination}
            </p>
          ) : null}
        </div>
        <Button variant="ghost" size="sm" className="assistant-panel__new" onClick={newConversation}>
          {copy.newConversation}
        </Button>
      </header>

      <ol className="assistant-panel__messages" aria-live="polite">
        {state.messages.map((message, index) => (
          <Fragment key={`message-${index}`}>
            {dividersBefore(state.dividers, index).map((divider, dividerIndex) =>
              renderDivider(divider, `divider-${index}-${dividerIndex}`))}
            <li
              className={`assistant-panel__message assistant-panel__message--${message.role}`}
              data-role={message.role}
            >
              {message.role === 'assistant' ? (
                <AssistantReply text={message.content} animate={animateReplies && index === latestAssistant} />
              ) : (
                <p className="assistant-panel__user-text">{message.content}</p>
              )}
              {message.role === 'assistant' && message.stopped ? (
                <p className="assistant-panel__stopped">{copy.stopped}</p>
              ) : null}
            </li>
          </Fragment>
        ))}

        {state.dividers
          .filter((divider) => divider.beforeMessageIndex >= state.messages.length)
          .map((divider, index) => renderDivider(divider, `divider-end-${index}`))}

        {answer ? (
          <li
            className="assistant-panel__message assistant-panel__message--assistant"
            data-role="assistant"
            data-active-answer="true"
          >
            {answer.text && !typewriterReply ? (
              <MarkdownView markdown={answer.text} />
            ) : (
              <div
                className="assistant-panel__thinking"
                role="status"
                data-thinking="true"
                data-reduced-motion={reducedMotion ? 'true' : undefined}
              >
                <span className="assistant-panel__dots" aria-hidden="true">
                  <span className="assistant-panel__dot" />
                  <span className="assistant-panel__dot" />
                  <span className="assistant-panel__dot" />
                </span>
                <span className="assistant-panel__status">{statusText}</span>
              </div>
            )}
          </li>
        ) : null}
      </ol>

      <div className="assistant-panel__composer">
        <Textarea
          className="assistant-panel__input"
          value={input}
          rows={2}
          aria-label={copy.ask}
          placeholder={copy.ask}
          disabled={generating}
          onChange={(event) => {
            setInput(event.currentTarget.value);
            setSecretBlocked(false);
          }}
          onKeyDown={(event) => {
            if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent?.isComposing) return;
            event.preventDefault();
            submit();
          }}
        />
        {secretWarning ? (
          <p className="assistant-panel__warning" role="alert">
            {copy.secretWarning}{' '}
            <a className="assistant-panel__settings-link" href="#/settings/assistant">{copy.setUp}</a>
          </p>
        ) : null}
        {state.error && !secretWarning ? (
          <p className="assistant-panel__error" role="alert">{copy.requestFailed}</p>
        ) : null}
        <div className="assistant-panel__actions">
          <Button
            variant="default"
            primary
            onClick={generating ? () => { void panelStore.stop(); } : submit}
            disabled={generating ? answer?.stopping : !input.trim()}
          >
            {generating ? copy.stop : copy.send}
          </Button>
        </div>
      </div>
    </aside>
  );
}
