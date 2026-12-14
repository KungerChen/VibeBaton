import './AssistantPanel.css';
import { Fragment, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { useI18n } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { notifyLandingData } from '../../lib/locationLanding';
import { deviceReducesMotion } from '../../lib/motion';
import { sameWorkspace, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import { typewriterFrames } from '../guided/GuidedBrainstormStep';
import { useTypewriterPref } from '../guided/typewriterStore';
import type { GuidedSessionSwitchLock } from '../guided/useGuidedSession';
import { Button } from '../ui/button';
import { formatProviderDisplay } from '../../i18n/presets';
import { MESSAGES } from '../../i18n/messages';
import { Textarea } from '../ui/input';
import { MarkdownView } from '../ui/MarkdownView';
import { detectSecret } from './api';
import {
  assistantStore, latestPendingCard, useAssistantStore, type AssistantMessage, type AssistantStore, type DividerEntry,
} from './assistantStore';
import { BoundaryCard } from './BoundaryCard';
import { ConfirmCard } from './ConfirmCard';
import { ContextDivider } from './ContextDivider';
import { MemoryDrawer } from './MemoryDrawer';
import { ModeToggle } from './ModeToggle';
import { NavigateLink } from './NavigateLink';
import { PersonaAvatar } from './PersonaAvatar';
import { revealedText, useSteadyReveal } from './steadyReveal';
import { ASSISTANT_STRINGS } from './strings';
import { isStreamingTier, workspaceName, type ConversationMode } from './types';

type OpenMemoryPanel = () => 'pending' | 'unavailable';
let openMemoryPanel: OpenMemoryPanel | undefined;
const memoryRequestListeners = new Set<() => void>();

/** Opens the assistant if it is closed and expands its memory drawer. */
export function openAssistantMemory(): ReturnType<OpenMemoryPanel> | void {
  if (memoryRequestListeners.size === 0) return openMemoryPanel?.() ?? 'pending';
  memoryRequestListeners.forEach((listener) => listener());
}

/** Register the assistant surface that can mount the panel for a memory request. */
export function registerAssistantMemoryPanel(open: OpenMemoryPanel): () => void {
  openMemoryPanel = open;
  queueMicrotask(notifyLandingData);
  return () => {
    if (openMemoryPanel === open) openMemoryPanel = undefined;
  };
}

export interface AssistantPanelProps {
  store?: AssistantStore;
  locale?: Locale;
  canSend?: boolean;
  verifiedWorkspace?: WorkspaceIdentity | null;
  lockGuidedSession?(): GuidedSessionSwitchLock | undefined;
  composerNotice?: ReactNode;
  offlineGuide?: ReactNode;
  /** Consume the memory request that opened a closed assistant surface. */
  onMemoryRequestConsumed?(): void;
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

/** Replies that already typed out once; reopening the panel remounts them and must not replay them. */
const typedReplies = new WeakSet<object>();

/** Older replies show in full; only the latest completed reply uses the typewriter, and only once. */
export function AssistantReply({ text, animate, replyKey }: { text: string; animate: boolean; replyKey: object }) {
  const { frames, intervalMs } = useMemo(() => typewriterFrames(text), [text]);
  // Decide once, when the reply appears. Starting the next turn hides the animation briefly;
  // it must not restart this reply if that turn ends before producing any text of its own.
  const play = useRef(animate && frames.length > 1 && !typedReplies.has(replyKey));
  if (play.current) typedReplies.add(replyKey);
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

  const isStreaming = animating && step < frames.length - 1;
  return <MarkdownView markdown={animating ? frames[Math.min(step, frames.length - 1)] : text} breaks streaming={isStreaming} />;
}

/** Collapsible container for model thinking process: expanded while streaming, auto-collapsed once finished. */
export function ThinkingBox({
  text,
  defaultOpen,
  streaming = false,
  label,
}: {
  text: string;
  defaultOpen: boolean;
  streaming?: boolean;
  label: string;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div
      className="assistant-thinking-box"
      data-assistant-thinking-box="true"
      data-expanded={open ? 'true' : 'false'}
    >
      <button
        type="button"
        className="assistant-thinking-box__toggle"
        data-assistant-thinking-toggle="true"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
      >
        <span className="assistant-thinking-box__chevron" aria-hidden="true">
          {open ? '▾' : '▸'}
        </span>
        <span className="assistant-thinking-box__label">{label}</span>
      </button>
      {open ? (
        <div className="assistant-thinking-box__body" data-assistant-thinking-body="true">
          <MarkdownView markdown={text} breaks streaming={streaming} />
        </div>
      ) : null}
    </div>
  );
}

/**
 * The assistant conversation: header, messages, thinking state and composer. The panel itself
 * owns no transport state; the store keeps the conversation across panel remounts.
 */
export function AssistantPanel({ store, locale: localeOverride, canSend = true, verifiedWorkspace, lockGuidedSession,
  composerNotice, offlineGuide, onMemoryRequestConsumed }: AssistantPanelProps) {
  const { locale } = useI18n();
  const language = localeOverride ?? locale;
  const copy = ASSISTANT_STRINGS[language];
  const panelStore = store ?? assistantStore;
  const state = useAssistantStore(panelStore);
  const typewriterEnabled = useTypewriterPref();
  const reducedMotion = deviceReducesMotion();
  const titleId = useId();
  const input = state.draft;
  const [secretBlocked, setSecretBlocked] = useState(false);
  const [failedCardId, setFailedCardId] = useState<string | null>(null);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const messagesRef = useRef<HTMLOListElement>(null);
  // Follow new output while the reader is at the bottom; once they scroll up, stay put and offer a jump back.
  const pinned = useRef(true);
  const [awayFromBottom, setAwayFromBottom] = useState(false);

  function scrollToLatest(smooth = false) {
    const list = messagesRef.current;
    if (!list) return;
    pinned.current = true;
    setAwayFromBottom(false);
    if (typeof list.scrollTo === 'function') list.scrollTo({ top: list.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
    else list.scrollTop = list.scrollHeight;
  }

  useEffect(() => {
    const list = messagesRef.current;
    if (!list) return;
    const onScroll = () => {
      const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 48;
      pinned.current = atBottom;
      setAwayFromBottom(!atBottom);
    };
    list.addEventListener('scroll', onScroll, { passive: true });
    // Streamed text and the typewriter grow the list without a state change here, so watch the DOM.
    const observer = typeof MutationObserver === 'undefined' ? null : new MutationObserver(() => {
      if (pinned.current) list.scrollTop = list.scrollHeight;
    });
    observer?.observe(list, { childList: true, subtree: true, characterData: true });
    return () => {
      list.removeEventListener('scroll', onScroll);
      observer?.disconnect();
    };
  }, []);

  useEffect(() => {
    const open = () => {
      panelStore.setOpen(true);
      setMemoryOpen(true);
    };
    memoryRequestListeners.add(open);
    notifyLandingData();
    return () => { memoryRequestListeners.delete(open); };
  }, [panelStore]);

  useEffect(() => {
    if (!onMemoryRequestConsumed) return;
    setMemoryOpen(true);
    onMemoryRequestConsumed();
  }, [onMemoryRequestConsumed]);

  useEffect(() => {
    // The persona is local to the machine, so the panel asks for it in the current UI language.
    void panelStore.refreshProfile(language).catch(() => {});
  }, [language, panelStore]);

  const answer = state.activeAnswer;
  const generating = answer !== null;
  const tierDecision = answer?.tierDecision ?? state.connection?.tierDecision;
  const streamingTier = tierDecision ? isStreamingTier(tierDecision) : false;
  // A non-stream reply arrives as one full-text delta and then its done event. With the typewriter
  // on, keep that text back so the finished reply can type it out instead of showing it twice.
  const typewriterReply = typewriterEnabled && !reducedMotion && !streamingTier;
  const animateReplies = typewriterReply && !generating;
  const latestAssistant = lastAssistantIndex(state.messages);
  // A streaming tier shows text as it arrives. A fast model sends a whole reply in a few chunks, so the
  // panel releases it at typing speed, and the finished message carries on from where the stream was.
  const paceStream = typewriterEnabled && !reducedMotion && streamingTier;
  const stream = useRef({ turn: 0, generating: false, repliesBefore: -1, tail: null as AssistantMessage | null });
  if (generating !== stream.current.generating) {
    if (generating) Object.assign(stream.current, { turn: stream.current.turn + 1, repliesBefore: latestAssistant, tail: null });
    // A turn stopped before any text adds no reply; an older reply must not be revealed again.
    else stream.current.tail = latestAssistant > stream.current.repliesBefore ? state.messages[latestAssistant] : null;
    stream.current.generating = generating;
  }
  const tail = stream.current.tail !== null && stream.current.tail === state.messages[latestAssistant] ? stream.current.tail : null;
  const shown = useSteadyReveal(
    answer ? answer.text : tail?.role === 'assistant' ? tail.content : '', stream.current.turn, paceStream, generating,
  );
  const paceThinking = typewriterEnabled && !reducedMotion;
  const shownThinking = useSteadyReveal(
    answer?.thinking ?? '', stream.current.turn, paceThinking, generating,
  );
  const primaryCardId = latestPendingCard(state)?.cardId;
  const workspace = state.currentWorkspace;
  const profile = state.profile;
  const personaName = profile?.name ?? copy.persona.names.default;
  const temporary = state.mode === 'temporary';
  const secretWarning = secretBlocked || state.error?.code === 'SECRET_DETECTED';
  const [now, setNow] = useState(() => Date.now());
  const answerStarted = useRef<number | null>(null);
  if (generating && answerStarted.current === null) answerStarted.current = Date.now();
  if (!generating) answerStarted.current = null;
  useEffect(() => {
    if (!generating) return;
    const timer = globalThis.setInterval(() => setNow(Date.now()), 1000);
    return () => globalThis.clearInterval(timer);
  }, [generating]);
  const elapsedSec = answerStarted.current === null ? 0 : Math.max(0, Math.floor((now - answerStarted.current) / 1000));
  // Each phase names what is really happening: plain thinking unless a tool is running.
  const phaseText = !answer ? '' : answer.status === 'tool' && answer.toolName
    ? copy.toolStatus[answer.toolName] ?? copy.status.tool : copy.status[answer.status];
  const statusText = answer && elapsedSec >= 10 ? `${phaseText} · ${language === 'zh' ? `${elapsedSec} 秒` : `${elapsedSec}s`}` : phaseText;

  function submit() {
    const message = input.trim();
    if (!message || generating || !canSend) return;
    if (detectSecret(message)) {
      setSecretBlocked(true);
      return;
    }
    setSecretBlocked(false);
    scrollToLatest();
    void panelStore.send(message, workspace);
  }

  function resetLocalState() {
    setSecretBlocked(false);
    setFailedCardId(null);
  }

  function newConversation() {
    resetLocalState();
    panelStore.newConversation();
  }

  function selectMode(mode: ConversationMode) {
    // A conversation keeps the mode it started with; switching always begins a new session.
    if (generating || mode === state.mode) return;
    resetLocalState();
    panelStore.newConversation(mode);
  }

  async function actOnCard(cardId: string, action: 'confirmCard' | 'dismissCard' | 'refreshCard') {
    setFailedCardId((failed) => failed === cardId ? null : failed);
    try {
      const result = await (action === 'confirmCard'
        ? panelStore.confirmCard(cardId, lockGuidedSession)
        : panelStore[action](cardId));
      if (result?.ok === false && (result.code === 'SESSION_BUSY'
        || (action === 'refreshCard' && result.code === 'CARD_FAILED'))) {
        setFailedCardId(cardId);
      }
    } catch {
      setFailedCardId(cardId);
    }
  }

  function renderOrigin(origin: WorkspaceIdentity | null) {
    if (!origin || !workspace || sameWorkspace(origin, workspace)) return null;
    return <p className="assistant-panel__from-project" data-assistant-from-project="true" title={origin.path}>
      {copy.fromProject.replace('{project}', () => workspaceName(origin.path))}
    </p>;
  }

  function renderMessage(message: AssistantMessage, index: number) {
    switch (message.role) {
      case 'user':
        return <p className="assistant-panel__user-text">{message.content}</p>;
      case 'assistant': {
        const origin = renderOrigin(message.workspace);
        if (!origin && !message.content && !message.thinking && !message.stopped) return null;
        return <>
          {origin}
          {message.thinking ? (
            <ThinkingBox text={message.thinking} defaultOpen={false} label={copy.thinking.done} />
          ) : null}
          {!message.content ? null : message === tail && shown < message.content.length
            ? <MarkdownView markdown={revealedText(message.content, shown)} breaks streaming />
            : <AssistantReply text={message.content} animate={animateReplies && index === latestAssistant} replyKey={message} />}
          {message.stopped ? <p className="assistant-panel__stopped">{copy.stopped}</p> : null}
        </>;
      }
      case 'card': {
        const { card } = message;
        return <ConfirmCard
          card={card}
          currentWorkspace={verifiedWorkspace === undefined ? workspace : verifiedWorkspace}
          generating={generating}
          isPrimary={card.cardId === primaryCardId}
          requestFailed={card.cardId === failedCardId}
          awaitingReceipt={card.awaitingReceipt}
          onConfirm={() => { void actOnCard(card.cardId, 'confirmCard'); }}
          onCancel={() => { void actOnCard(card.cardId, 'dismissCard'); }}
          onRefresh={() => { void actOnCard(card.cardId, 'refreshCard'); }}
          language={language}
        />;
      }
      case 'boundary':
        return <BoundaryCard boundary={message.boundary} locale={language}
          sourceWorkspace={message.sourceWorkspace} verifiedWorkspace={verifiedWorkspace} />;
      case 'navigate':
        return <NavigateLink route={message.navigate.route} label={message.navigate.label} locale={language}
          sourceWorkspace={message.sourceWorkspace} verifiedWorkspace={verifiedWorkspace} />;
    }
  }

  function renderDivider(divider: DividerEntry, key: string) {
    return (
      <li className="assistant-panel__divider" key={key}>
        <ContextDivider divider={divider} locale={language} />
      </li>
    );
  }

  const modeHintId = useId();
  const modeHint = temporary ? copy.conversationMode.temporaryHint : copy.conversationMode.projectHint;
  const connection = canSend ? state.connection : null;
  const who = connection
    ? (connection.channel === 'cli' ? formatProviderDisplay(connection.provider) : connection.dataDestination ?? connection.provider)
    : null;
  const showSeparateDestination = Boolean(
    connection?.channel === 'api' && connection.dataDestination && connection.dataDestination !== who,
  );

  return (
    <aside className="assistant-panel" data-assistant-panel="true" aria-labelledby={titleId}>
      <header className="assistant-panel__header">
        <div className="assistant-panel__top">
          <div className="assistant-panel__identity">
            <div className="assistant-panel__title-row">
              <PersonaAvatar avatar={profile?.avatar ?? 'default'} name={personaName} />
              <h2 className="assistant-panel__title" id={titleId}>{personaName}</h2>
              {temporary ? (
                <span className="assistant-panel__temporary" data-assistant-temporary="true">
                  {copy.conversationMode.labels.temporary}
                </span>
              ) : null}
            </div>
            {workspace ? (
              <p className="assistant-panel__project" data-assistant-project="true" title={workspace.path}>
                {workspaceName(workspace.path)}
              </p>
            ) : null}
          </div>
          <div className="assistant-panel__header-actions">
            <Button variant="ghost" size="sm" aria-haspopup="dialog" aria-expanded={memoryOpen}
              onClick={() => setMemoryOpen(true)}>
              {copy.memoryDrawer.title}
            </Button>
            <Button variant="ghost" size="sm" className="assistant-panel__new" onClick={newConversation}>
              {copy.newConversation}
            </Button>
          </div>
        </div>
        <div className="assistant-panel__controls-row">
          <ModeToggle mode={state.mode} onChange={selectMode} locale={language} disabled={generating}
            describedBy={modeHintId} />
          <p className="assistant-panel__meta">
            {connection && who ? (() => {
              const effortNames = MESSAGES[language].settings.effortNames as Record<string, string>;
              const effort = connection.effort ? effortNames[connection.effort] ?? connection.effort : copy.effortDefault;
              return <span className="assistant-panel__model-chip" data-assistant-model="true" data-assistant-channel={connection.channel}
                data-assistant-destination={connection.channel === 'cli' || connection.dataDestination ? 'true' : undefined}
                title={connection.dataDestination ? `${copy.dataDestination} ${connection.dataDestination}` : undefined}>
                {who} · {connection.model} · {copy.effortLabel} {effort}
              </span>;
            })() : null}
            <span className="assistant-panel__tier-badge" data-assistant-tier={state.tier}>{copy.tierLabels[state.tier]}</span>
          </p>
        </div>
        <p id={modeHintId}
          className={state.messages.length === 0 ? 'assistant-panel__mode-hint' : 'assistant-panel__mode-hint assistant-panel__mode-hint--sr'}>
          {modeHint}
        </p>
        {showSeparateDestination && connection?.dataDestination ? (
          <p className="assistant-panel__destination" data-assistant-destination="true">
            {copy.dataDestination} {connection.dataDestination}
          </p>
        ) : null}
      </header>

      <ol ref={messagesRef} className="assistant-panel__messages" aria-live="polite">
        {state.messages.map((message, index) => {
          const content = renderMessage(message, index);
          return (
            <Fragment key={`message-${index}`}>
              {dividersBefore(state.dividers, index).map((divider, dividerIndex) =>
                renderDivider(divider, `divider-${index}-${dividerIndex}`))}
              {content ? (
                <li className={`assistant-panel__message assistant-panel__message--${message.role}`} data-role={message.role}>
                  {content}
                </li>
              ) : null}
            </Fragment>
          );
        })}

        {state.dividers
          .filter((divider) => divider.beforeMessageIndex >= state.messages.length)
          .map((divider, index) => renderDivider(divider, `divider-end-${index}`))}

        {answer ? (
          <li
            className="assistant-panel__message assistant-panel__message--assistant"
            data-role="assistant"
            data-active-answer="true"
          >
            {renderOrigin(answer.workspace)}
            {answer.thinking ? (
              <ThinkingBox
                text={revealedText(answer.thinking, shownThinking)}
                defaultOpen
                streaming={generating && (!answer.text || shownThinking < answer.thinking.length)}
                label={answer.text ? copy.thinking.done : copy.thinking.active}
              />
            ) : null}
            {answer.text && !typewriterReply ? (
              <MarkdownView markdown={revealedText(answer.text, shown)} breaks streaming />
            ) : (!answer.thinking || answer.status === 'tool') ? (
              <div
                className="assistant-panel__thinking"
                role="status"
                data-thinking="true"
                data-reduced-motion={reducedMotion ? 'true' : undefined}
              >
                <span className="assistant-panel__dots" aria-hidden="true" data-thinking-dots="true">
                  <span className="assistant-panel__dot" /><span className="assistant-panel__dot" /><span className="assistant-panel__dot" />
                </span>
                <span className="assistant-panel__status">{statusText}</span>
                {elapsedSec >= 60 && <span className="assistant-panel__slow-hint">{copy.slowHint}</span>}
              </div>
            ) : null}
          </li>
        ) : null}
        {awayFromBottom && (
          <li className="assistant-panel__to-bottom-slot" aria-hidden="false">
            <Button size="sm" variant="secondary" className="assistant-panel__to-bottom" data-assistant-to-bottom="true"
              onClick={() => scrollToLatest(true)}>↓ {copy.toLatest}</Button>
          </li>
        )}
      </ol>

      {offlineGuide && <div className="assistant-panel__offline">{offlineGuide}</div>}
      {(!offlineGuide || composerNotice || input) && <div className="assistant-panel__composer">
        {composerNotice}
        <Textarea
          className="assistant-panel__input"
          value={input}
          rows={2}
          aria-label={copy.ask}
          placeholder={copy.ask}
          disabled={generating || !canSend}
          onChange={(event) => {
            panelStore.setDraft(event.currentTarget.value);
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
          <p className="assistant-panel__error" role="alert">
            {state.error.code === 'WORKSPACE_CHANGED' ? copy.workspaceChangedBeforeSend : copy.requestFailed}
          </p>
        ) : null}
        <div className="assistant-panel__actions">
          <Button
            variant={primaryCardId ? 'outline' : 'default'}
            onClick={generating ? () => { void panelStore.stop(); } : submit}
            disabled={generating ? answer?.stopping : !canSend || !input.trim()}
          >
            {generating ? copy.stop : copy.send}
          </Button>
        </div>
      </div>}
      {memoryOpen ? (
        <MemoryDrawer
          open
          onClose={() => setMemoryOpen(false)}
          locale={language}
          workspace={workspace}
        />
      ) : null}
    </aside>
  );
}
