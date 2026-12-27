import './AssistantPanel.css';
import { Fragment, lazy, memo, Suspense, useEffect, useId, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { useI18n } from '../../i18n';
import type { LiveRunSnapshot } from '../../types/graph';
import type { Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { dispatchBlueprintCarryIn } from '../../lib/blueprintCarryIn';
import { notifyLandingData } from '../../lib/locationLanding';
import { useReducedMotion } from '../../lib/motion';
import { sameWorkspace, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import { typewriterFrames } from '../guided/GuidedBrainstormStep';
import { useTypewriterPref } from '../guided/typewriterStore';
import type { GuidedSessionSwitchLock } from '../guided/useGuidedSession';
import { Chevron } from '../ui/Chevron';
import { MarkdownView } from '../ui/MarkdownView';
import { detectSecret } from './api';
import {
  assistantStore, latestPendingCard, useAssistantStore, useQuotaCoolingDown,
  type ActiveAnswer, type AssistantMessage, type AssistantStore, type DividerEntry,
} from './assistantStore';
import { AssistantToolbar, type AssistantControls } from './AssistantToolbar';
import { BoundaryCard } from './BoundaryCard';
import { CompactBanner } from './CompactBanner';
import { ComposerGhostInput } from './ComposerGhostInput';
import { ConfirmCard } from './ConfirmCard';
import { ContextDivider } from './ContextDivider';
import { EmptyStage, SuggestionChips } from './EmptyStage';
import { ModeToggle } from './ModeToggle';
import { NavigateLink } from './NavigateLink';
import { PANEL_COPY } from './panelCopy';
import { PersonaAvatar } from './PersonaAvatar';
import { QuestionCard } from './QuestionCard';
import { createRevealPace, revealedText, useSteadyReveal, type RevealPace } from './steadyReveal';
import { ASSISTANT_STRINGS } from './strings';
import { isStreamingTier, workspaceName, type ConversationMode } from './types';
import { useAssistantScroll } from './useAssistantScroll';

import type { MemoryDrawerProps } from './MemoryDrawer';

function FailedMemoryDrawer({ onClose, locale }: MemoryDrawerProps) {
  return (
    <div className="assistant-panel__notice" role="alert">
      <span>{locale === 'zh' ? '记忆抽屉加载失败，请刷新重试。' : 'Failed to load memory drawer. Refresh and try again.'}</span>
      <button type="button" onClick={onClose}>{locale === 'zh' ? '关闭' : 'Close'}</button>
    </div>
  );
}

const MemoryDrawer = lazy<React.ComponentType<MemoryDrawerProps>>(() =>
  import('./MemoryDrawer')
    .then(({ MemoryDrawer: Drawer }) => ({ default: Drawer }))
    .catch(() => ({ default: FailedMemoryDrawer })),
);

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
  controls?: AssistantControls;
  liveSnapshot?: LiveRunSnapshot | null;
  loadingLabel?: string;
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

const ATTACHMENT_ROLES: ReadonlySet<AssistantMessage['role']> = new Set(['card', 'boundary', 'navigate', 'question']);

/** Where a message sits in a run of adjacent attachments; a lone attachment is not grouped. */
export function attachmentGroup(messages: readonly AssistantMessage[], index: number): 'start' | 'middle' | 'end' | undefined {
  const attached = (at: number) => at >= 0 && at < messages.length && ATTACHMENT_ROLES.has(messages[at].role);
  if (!attached(index)) return undefined;
  const before = attached(index - 1);
  const after = attached(index + 1);
  return before && after ? 'middle' : before ? 'end' : after ? 'start' : undefined;
}

function dividersBefore(dividers: readonly DividerEntry[], index: number): DividerEntry[] {
  return dividers.filter((divider) => divider.beforeMessageIndex === index);
}

/** Replies that already typed out once; reopening the panel remounts them and must not replay them. */
const typedReplies = new WeakSet<object>();
const thinkingTimes = new WeakMap<AssistantMessage, number>();

/** Older replies show in full; only the latest completed reply uses the typewriter, and only once. */
export function AssistantReply({ text, animate, replyKey, locale, reducedMotion = false }: {
  text: string; animate: boolean; replyKey: object; locale?: Locale; reducedMotion?: boolean;
}) {
  const { frames, intervalMs } = useMemo(() => typewriterFrames(text), [text]);
  // Decide once, when the reply appears. Starting the next turn hides the animation briefly;
  // it must not restart this reply if that turn ends before producing any text of its own.
  const play = useRef(animate && frames.length > 1 && !typedReplies.has(replyKey));
  if (reducedMotion) play.current = false;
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
  return <MarkdownView markdown={animating ? frames[Math.min(step, frames.length - 1)] : text} locale={locale} copyStyle="icon" breaks streaming={isStreaming} />;
}

/** The button directly follows the reply's Markdown: a selection wholly inside it is carried instead of the whole reply. */
function CarryIn({ text, workspace, copy }: { text: string; workspace: WorkspaceIdentity; copy: typeof PANEL_COPY[Locale]['carryIn'] }) {
  const [result, setResult] = useState<'done' | 'failed'>();
  return <>
    <button type="button" className="assistant-panel__carry" onMouseDown={(event) => event.preventDefault()} onClick={(event) => {
      const reply = event.currentTarget.previousElementSibling;
      const selection = window.getSelection();
      const selected = selection && reply?.contains(selection.anchorNode) && reply.contains(selection.focusNode) ? `${selection}` : '';
      setResult(dispatchBlueprintCarryIn(selected.trim() ? selected : text, workspace) ? 'done' : 'failed');
    }}>{copy.action}</button>
    {result && <p className="assistant-panel__stopped" role="status">{copy[result]}</p>}
  </>;
}

/** Collapsible container for model thinking process: expanded while streaming, auto-collapsed once finished. */
export function ThinkingBox({
  text,
  defaultOpen,
  streaming = false,
  label,
  locale,
  onToggle,
  thinking = false,
}: {
  text: string;
  defaultOpen: boolean;
  streaming?: boolean;
  label: string;
  locale?: Locale;
  onToggle?(): void;
  thinking?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = useId();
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
        aria-controls={bodyId}
        onClick={() => {
          onToggle?.();
          setOpen((current) => !current);
        }}
      >
        <Chevron open={open} />
        <span className="assistant-thinking-box__label">{label}</span>
        {thinking && <ThinkingDots />}
      </button>
      <div id={bodyId} className="assistant-thinking-box__content" inert={!open} aria-hidden={!open}>
        <div className="assistant-thinking-box__fold">
          <div className="assistant-thinking-box__body" data-assistant-thinking-body={open ? 'true' : undefined}>
            <MarkdownView markdown={text} locale={locale} copyStyle="icon" breaks streaming={streaming} />
          </div>
        </div>
      </div>
    </div>
  );
}

function ThinkingDots() {
  return (
    <span className="assistant-panel__dots" aria-hidden="true" data-thinking-dots="true">
      <span className="assistant-panel__dot" /><span className="assistant-panel__dot" /><span className="assistant-panel__dot" />
    </span>
  );
}

function hasForeignOrigin(origin: WorkspaceIdentity | null, workspace: WorkspaceIdentity | null): origin is WorkspaceIdentity {
  return Boolean(origin && workspace && !sameWorkspace(origin, workspace));
}

function OriginTag({ origin, workspace, fromProject }: {
  origin: WorkspaceIdentity | null;
  workspace: WorkspaceIdentity | null;
  fromProject: string;
}) {
  if (!hasForeignOrigin(origin, workspace)) return null;
  return (
    <p className="assistant-panel__from-project" data-assistant-from-project="true" title={origin.path}>
      {fromProject.replace('{project}', () => workspaceName(origin.path))}
    </p>
  );
}

interface TailReplyProps {
  text: string;
  turn: number;
  paceStream: boolean;
  revealRef: RefObject<RevealPace>;
  animate: boolean;
  replyKey: object;
  locale: Locale;
  reducedMotion: boolean;
  carryInWorkspace: WorkspaceIdentity | null;
  carryInCopy: typeof PANEL_COPY[Locale]['carryIn'];
}

/** Isolates 30ms steady reveal for the settled tail reply so AssistantPanel does not re-render per tick. */
function TailReply({
  text, turn, paceStream, revealRef, animate, replyKey, locale, reducedMotion, carryInWorkspace, carryInCopy,
}: TailReplyProps) {
  const shown = useSteadyReveal(text, turn, paceStream, false, revealRef);
  if (shown < text.length) {
    return <MarkdownView markdown={revealedText(text, shown)} locale={locale} copyStyle="icon" breaks streaming />;
  }
  return (
    <>
      <AssistantReply text={text} animate={animate} replyKey={replyKey} locale={locale} reducedMotion={reducedMotion} />
      {carryInWorkspace && <CarryIn text={text} workspace={carryInWorkspace} copy={carryInCopy} />}
    </>
  );
}

interface ActiveAnswerItemProps {
  answer: ActiveAnswer;
  turn: number;
  startedAt: number;
  firstTextAt: number | null;
  paceStream: boolean;
  paceThinking: boolean;
  typewriterReply: boolean;
  reducedMotion: boolean;
  language: Locale;
  workspace: WorkspaceIdentity | null;
  revealRef: RefObject<RevealPace>;
  onKeepReading(): void;
}

/** Isolates 30ms reveal ticks and 1s elapsed timer for the active streaming answer from AssistantPanel. */
const ActiveAnswerItem = memo(function ActiveAnswerItem({
  answer, turn, startedAt, firstTextAt, paceStream, paceThinking, typewriterReply,
  reducedMotion, language, workspace, revealRef, onKeepReading,
}: ActiveAnswerItemProps) {
  const copy = ASSISTANT_STRINGS[language];
  const design = PANEL_COPY[language];
  const shown = useSteadyReveal(answer.text, turn, paceStream, true, revealRef);
  const shownThinking = useSteadyReveal(answer.thinking, turn, paceThinking, true);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = globalThis.setInterval(() => setNow(Date.now()), 1000);
    return () => globalThis.clearInterval(timer);
  }, []);
  const elapsedSec = Math.max(0, Math.floor((now - startedAt) / 1000));
  const thoughtSec = firstTextAt === null ? elapsedSec
    : Math.max(0, Math.floor((firstTextAt - startedAt) / 1000));
  // Each phase names what is really happening: plain thinking unless a tool is running.
  const phaseText = answer.status === 'tool' && answer.toolName
    ? copy.toolStatus[answer.toolName] ?? copy.status.tool : copy.status[answer.status];
  const statusText = elapsedSec >= 10 ? `${phaseText} · ${language === 'zh' ? `${elapsedSec} 秒` : `${elapsedSec}s`}` : phaseText;

  return (
    <li className="assistant-panel__message assistant-panel__message--assistant" data-role="assistant" data-active-answer="true" data-streaming-text={Boolean(answer.text && !typewriterReply) || undefined}>
      <OriginTag origin={answer.workspace} workspace={workspace} fromProject={copy.fromProject} />
      {answer.thinking && (
        <ThinkingBox
          text={revealedText(answer.thinking, shownThinking)}
          defaultOpen
          thinking={!answer.text}
          streaming={!answer.text || shownThinking < answer.thinking.length}
          label={answer.text ? (thoughtSec ? design.thoughtFor(thoughtSec) : copy.thinking.done)
            : (elapsedSec ? design.thinkingFor(elapsedSec) : copy.thinking.active)}
          locale={language}
          onToggle={onKeepReading}
        />
      )}
      {answer.text && !typewriterReply ? (
        <MarkdownView markdown={revealedText(answer.text, shown)} locale={language} copyStyle="icon" breaks streaming />
      ) : (!answer.thinking || answer.status === 'tool') ? (
        <div className="assistant-panel__thinking" role="status" data-thinking="true"
          data-reduced-motion={reducedMotion ? 'true' : undefined}>
          <span className="assistant-panel__status">{statusText}</span>
          <ThinkingDots />
          {elapsedSec >= 60 && <span className="assistant-panel__slow-hint">{copy.slowHint}</span>}
        </div>
      ) : null}
    </li>
  );
});

/**
 * The assistant conversation: header, messages, thinking state and composer. The panel itself
 * owns no transport state; the store keeps the conversation across panel remounts.
 */
export function AssistantPanel({ store, locale: localeOverride, canSend = true, verifiedWorkspace, lockGuidedSession,
  controls, liveSnapshot, loadingLabel, composerNotice, offlineGuide, onMemoryRequestConsumed }: AssistantPanelProps) {
  const { locale } = useI18n();
  const language = localeOverride ?? locale;
  const copy = ASSISTANT_STRINGS[language];
  const design = PANEL_COPY[language];
  const panelStore = store ?? assistantStore;
  const state = useAssistantStore(panelStore);
  const typewriterEnabled = useTypewriterPref();
  const reducedMotion = useReducedMotion();
  const titleId = useId();
  const input = state.draft;
  const [secretBlocked, setSecretBlocked] = useState(false);
  const [failedCardId, setFailedCardId] = useState<string | null>(null);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const scroll = useAssistantScroll(reducedMotion);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const modeRef = useRef<HTMLButtonElement>(null);
  const memoryRef = useRef<HTMLButtonElement>(null);
  const modelTriggerRef = useRef<HTMLButtonElement>(null);
  const toastRef = useRef<HTMLDivElement>(null);
  const [inputFocused, setInputFocused] = useState(false);
  const [toastOpen, setToastOpen] = useState(false);
  const [toastHovered, setToastHovered] = useState(false);
  const [toastFocused, setToastFocused] = useState(false);
  const toastRemaining = useRef(4000);

  useEffect(() => {
    if (!toastOpen || toastHovered || toastFocused) return;
    const started = Date.now();
    const timer = globalThis.setTimeout(() => setToastOpen(false), toastRemaining.current);
    return () => {
      globalThis.clearTimeout(timer);
      toastRemaining.current = Math.max(0, toastRemaining.current - (Date.now() - started));
    };
  }, [toastOpen, toastHovered, toastFocused]);

  useEffect(() => {
    if (toastOpen) return;
    const toast = toastRef.current;
    if (toast?.contains(toast.ownerDocument.activeElement)) modeRef.current?.focus();
    setToastHovered(false);
    setToastFocused(false);
  }, [toastOpen]);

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
  const compacting = state.compactPhase === 'compacting';
  const locked = compacting || state.busyCardId !== null;
  const composerDisabled = generating || locked || !canSend;
  const coolingDown = useQuotaCoolingDown(state.quotas[state.connection?.provider ?? '']?.quota);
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
  const paceThinking = typewriterEnabled && !reducedMotion;
  const revealRef = useRef<RevealPace>(createRevealPace());
  const stream = useRef({
    turn: 0, generating: false, repliesBefore: -1, tail: null as AssistantMessage | null,
    startedAt: 0, firstTextAt: null as number | null,
  });
  if (generating !== stream.current.generating) {
    if (generating) {
      Object.assign(stream.current, {
        turn: stream.current.turn + 1, repliesBefore: latestAssistant, tail: null, startedAt: Date.now(), firstTextAt: null,
      });
    } else {
      // A stopped turn without a reply must never replay an older assistant message.
      stream.current.tail = latestAssistant > stream.current.repliesBefore ? state.messages[latestAssistant] : null;
      if (stream.current.tail) {
        const elapsed = (stream.current.firstTextAt ?? Date.now()) - stream.current.startedAt;
        thinkingTimes.set(stream.current.tail, Math.max(0, Math.floor(elapsed / 1000)));
      }
    }
    stream.current.generating = generating;
  }
  if (answer?.text && stream.current.firstTextAt === null) stream.current.firstTextAt = Date.now();
  const tail = stream.current.tail !== null && stream.current.tail === state.messages[latestAssistant] ? stream.current.tail : null;
  const primaryCardId = latestPendingCard(state)?.cardId;
  const workspace = state.currentWorkspace;
  const profile = state.profile;
  const personaName = profile?.name ?? copy.persona.names.default;
  const temporary = state.mode === 'temporary';
  const secretWarning = secretBlocked || state.error?.code === 'SECRET_DETECTED';

  function setDraft(text: string) {
    panelStore.setDraft(text);
    setSecretBlocked(false);
  }

  function pickSuggestion(text: string) {
    if (composerDisabled) return;
    setDraft(text);
    inputRef.current?.focus();
  }

  function submit() {
    const message = input.trim();
    if (!message || composerDisabled || coolingDown) return;
    if (detectSecret(message)) {
      setSecretBlocked(true);
      return;
    }
    setSecretBlocked(false);
    setToastOpen(false);
    scroll.scrollToLatest();
    void panelStore.send(message, workspace);
  }

  function resetLocalState() {
    setSecretBlocked(false);
    setFailedCardId(null);
  }

  function newConversation() {
    if (locked) return;
    resetLocalState();
    setToastOpen(false);
    scroll.scrollToLatest();
    panelStore.newConversation();
  }

  function selectMode(mode: ConversationMode) {
    // A conversation keeps the mode it started with; switching always begins a new session.
    if (generating || locked || mode === state.mode) return;
    resetLocalState();
    scroll.scrollToLatest();
    panelStore.newConversation(mode);
    toastRemaining.current = 4000;
    setToastOpen(mode === 'temporary');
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

  function renderMessage(message: AssistantMessage, index: number) {
    switch (message.role) {
      case 'user':
        return <p className="assistant-panel__user-text">{message.content}</p>;
      case 'assistant': {
        const foreignOrigin = hasForeignOrigin(message.workspace, workspace);
        if (!foreignOrigin && !message.content && !message.thinking && !message.stopped) return null;
        const duration = thinkingTimes.get(message);
        const thinkingLabel = duration ? design.thoughtFor(duration) : copy.thinking.done;
        const carryInWorkspace = workspace && message.workspace && !foreignOrigin ? message.workspace : null;
        return <>
          <OriginTag origin={message.workspace} workspace={workspace} fromProject={copy.fromProject} />
          {message.thinking ? (
            <ThinkingBox text={message.thinking} defaultOpen={false} label={thinkingLabel} locale={language}
              onToggle={scroll.keepReading} />
          ) : null}
          {!message.content ? null : message === tail ? (
            <TailReply
              text={message.content}
              turn={stream.current.turn}
              paceStream={paceStream}
              revealRef={revealRef}
              animate={animateReplies && index === latestAssistant}
              replyKey={message}
              locale={language}
              reducedMotion={reducedMotion}
              carryInWorkspace={carryInWorkspace}
              carryInCopy={design.carryIn}
            />
          ) : (
            <>
              <AssistantReply text={message.content} animate={animateReplies && index === latestAssistant} replyKey={message} locale={language}
                reducedMotion={reducedMotion} />
              {carryInWorkspace && <CarryIn text={message.content} workspace={carryInWorkspace} copy={design.carryIn} />}
            </>
          )}
          {message.stopped ? <p className="assistant-panel__stopped">{copy.stopped}</p> : null}
        </>;
      }
      case 'card': {
        const { card } = message;
        return <ConfirmCard
          card={card}
          currentWorkspace={verifiedWorkspace === undefined ? workspace : verifiedWorkspace}
          generating={generating}
          busy={locked}
          isPrimary={!generating && !locked && card.cardId === primaryCardId}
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
      case 'question': {
        const { groupId } = message.question;
        return <QuestionCard question={message.question} locale={language}
          currentWorkspace={verifiedWorkspace === undefined ? workspace : verifiedWorkspace}
          disabled={composerDisabled || coolingDown}
          edit={message.edit} onEdit={(edit) => panelStore.editQuestion(groupId, edit)}
          onSubmit={(answers) => {
            setSecretBlocked(false);
            scroll.scrollToLatest();
            void panelStore.answerQuestion(groupId, answers);
          }} />;
      }
    }
  }

  function renderDivider(divider: DividerEntry, key: string) {
    return (
      <li className="assistant-panel__divider" key={key}>
        <ContextDivider divider={divider} locale={language} onToggle={scroll.keepReading} />
      </li>
    );
  }

  const modeHintId = useId();
  const lockedHintId = useId();
  const modeHint = temporary ? copy.conversationMode.temporaryHint : copy.conversationMode.projectHint;
  const showEmpty = state.messages.length === 0 && !answer && state.dividers.length === 0;
  const showSuggestions = !showEmpty && !generating && state.suggestions.length > 0;
  const compactedBefore = state.dividers.reduce((index, entry) =>
    entry.kind === 'compacted' ? Math.max(index, entry.beforeMessageIndex) : index, 0);
  const lockedHint = state.busyCardId ? design.cardBusy : compacting ? design.compactBusy : undefined;
  const connection = canSend ? state.connection : null;
  const destination = connection?.channel === 'cli' ? formatProviderDisplay(connection.provider) : connection?.dataDestination;
  const hasConnectionDetails = connection && destination;

  return (
    <aside className="assistant-panel" data-assistant-panel="true" aria-labelledby={titleId}
      data-reduced-motion={reducedMotion || undefined}
      onKeyDown={(event) => {
        if (showEmpty || memoryOpen || event.defaultPrevented || !event.altKey || event.ctrlKey || event.metaKey
          || event.nativeEvent.isComposing || event.currentTarget.querySelector?.('[data-assistant-popup]:not([aria-hidden="true"]):not([hidden])')) return;
        if (event.key === 'ArrowUp') {
          event.preventDefault();
          scroll.jumpToPrevious();
        } else if (event.key === 'ArrowDown') {
          event.preventDefault();
          scroll.scrollToLatest(true);
        }
      }}>
      <header className="assistant-panel__header">
        <div className="assistant-panel__title-row">
          {profile && profile.avatar !== 'default'
            ? <PersonaAvatar avatar={profile.avatar} name={personaName} size={24} />
            : <span className="assistant-panel__brand" title={personaName} aria-hidden="true">V</span>}
          <h2 className="assistant-panel__title" id={titleId} title={personaName}>VibeBaton</h2>
          {temporary && <span className="assistant-panel__temporary" data-assistant-temporary="true">{design.temporaryBadge}</span>}
        </div>
        <div className="assistant-panel__header-actions">
          <ModeToggle mode={state.mode} onChange={selectMode} locale={language} disabled={generating || locked}
            buttonRef={modeRef} describedBy={modeHintId} />
          <button type="button" className="assistant-panel__icon" aria-label={copy.memoryDrawer.title} title={copy.memoryDrawer.title}
            aria-haspopup="dialog" aria-expanded={memoryOpen} ref={memoryRef} onClick={() => setMemoryOpen(true)}>
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M3 8a5 5 0 1 0 1.46-3.54L3 6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
              <path d="M3 3.2V6h2.8M8 5.2V8l2 1.2" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <button type="button" className="assistant-panel__icon assistant-panel__new" aria-label={copy.newConversation}
            title={copy.newConversation} disabled={locked} onClick={newConversation}>
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M9.5 2.5H4a1.5 1.5 0 0 0-1.5 1.5v8A1.5 1.5 0 0 0 4 13.5h8a1.5 1.5 0 0 0 1.5-1.5V6.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
              <path d="M12.75 2.25a1.06 1.06 0 0 1 1.5 1.5L9 9l-2 .5.5-2 5.25-5.25Z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
            </svg>
          </button>
        </div>
        <div className="assistant-panel__sr-only">
          <p id={modeHintId}>{modeHint}</p>
          {workspace && <span data-assistant-project="true" title={workspace.path}>{workspaceName(workspace.path)}</span>}
          {hasConnectionDetails && (
            <span data-assistant-model="true" data-assistant-destination="true" data-assistant-channel={connection.channel}
              title={`${copy.dataDestination} ${destination}`}>
              {destination} · {connection.model}
            </span>
          )}
          <span data-assistant-tier={state.tier}>{copy.tierLabels[state.tier]}</span>
        </div>
      </header>

      <div className="assistant-panel__conversation" data-empty={showEmpty || undefined}>
        <div className="assistant-panel__toast" data-open={toastOpen} aria-hidden={!toastOpen} inert={!toastOpen} ref={toastRef}
          onMouseEnter={() => setToastHovered(true)} onMouseLeave={() => setToastHovered(false)}
          onFocus={() => setToastFocused(true)} onBlur={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget)) setToastFocused(false);
          }}>
          <span role="status">{toastOpen ? design.temporaryOn : ''}</span>
          <button type="button" disabled={locked || generating} onClick={() => {
            if (panelStore.undoTemporaryConversation()) {
              modeRef.current?.focus();
              setToastOpen(false);
            }
          }}>{design.undo}</button>
        </div>
        <div className="assistant-panel__viewport" ref={scroll.viewport} tabIndex={-1}>
          <ol ref={scroll.transcript} className="assistant-panel__messages" aria-live="polite">
            {showEmpty && !offlineGuide && <EmptyStage locale={language} temporary={temporary} dimmed={inputFocused}
              workspace={workspace ? workspaceName(workspace.path) : undefined} run={state.view.run_id}
              snapshot={!temporary && workspace && (!liveSnapshot?.run?.repo_path || liveSnapshot.run.repo_path === workspace.path)
                ? liveSnapshot : null}
              disabled={composerDisabled} onPick={pickSuggestion} />}
            {state.messages.map((message, index) => {
              const content = renderMessage(message, index);
              const next = state.messages[index + 1];
              const turnEnd = message.role !== 'user' && (next?.role === 'user' || !next && !generating);
              return (
                <Fragment key={`message-${index}`}>
                  {dividersBefore(state.dividers, index).map((divider, dividerIndex) =>
                    renderDivider(divider, `divider-${index}-${dividerIndex}`))}
                  {content ? (
                    <li className={`assistant-panel__message assistant-panel__message--${message.role}`} data-role={message.role}
                      data-compacted={index < compactedBefore || undefined} data-turn-end={turnEnd || undefined}
                      data-attachment-group={attachmentGroup(state.messages, index)}
                      data-settled-reply={message === tail || undefined}>
                      {content}
                    </li>
                  ) : null}
                </Fragment>
              );
            })}
            {state.dividers
              .filter((divider) => divider.beforeMessageIndex >= state.messages.length)
              .map((divider, index) => renderDivider(divider, `divider-end-${index}`))}
            {answer && (
              <ActiveAnswerItem
                answer={answer}
                turn={stream.current.turn}
                startedAt={stream.current.startedAt}
                firstTextAt={stream.current.firstTextAt}
                paceStream={paceStream}
                paceThinking={paceThinking}
                typewriterReply={typewriterReply}
                reducedMotion={reducedMotion}
                language={language}
                workspace={workspace}
                revealRef={revealRef}
                onKeepReading={scroll.keepReading}
              />
            )}
            {showSuggestions && (
              <li className="assistant-panel__followups">
                <SuggestionChips label={design.followups} suggestions={state.suggestions} onPick={pickSuggestion}
                  disabled={composerDisabled} animated />
              </li>
            )}
          </ol>
        </div>
        <div className="assistant-panel__navigation" hidden={showEmpty}>
          <button type="button" className="assistant-panel__nav" data-assistant-to-previous="true"
            aria-label={design.previousTurn} title={`${design.previousTurn} (Alt+↑)`}
            aria-hidden={!scroll.navigation.previous} inert={!scroll.navigation.previous}
            onClick={() => {
              scroll.viewport.current?.focus({ preventScroll: true });
              scroll.jumpToPrevious();
            }}>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M4.5 9.5L8 6l3.5 3.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <button type="button" className="assistant-panel__nav" data-assistant-to-bottom="true"
            aria-label={copy.toLatest} title={`${copy.toLatest} (Alt+↓)`}
            aria-hidden={!scroll.navigation.latest} inert={!scroll.navigation.latest}
            data-generating={generating || undefined}
            onClick={() => {
              scroll.viewport.current?.focus({ preventScroll: true });
              scroll.scrollToLatest(true);
            }}>
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M4.5 6.5L8 10l3.5-3.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        </div>
      </div>

      {offlineGuide && <div className="assistant-panel__offline">{offlineGuide}</div>}
      {(!offlineGuide || composerNotice || input) && (
        <div className="assistant-panel__composer">
          {composerNotice}
          <CompactBanner store={panelStore} locale={language} onLocate={scroll.locateDivider}
            windowTokens={state.connection?.window_tokens} onSwitchModel={() => modelTriggerRef.current?.click()} />
          <div className="assistant-panel__composer-card" data-temporary={temporary || undefined}
            onMouseDown={(event) => {
              if (!composerDisabled && !(event.target instanceof Element && event.target.closest('button, textarea, a, [data-assistant-popup]'))) {
                event.preventDefault();
                inputRef.current?.focus();
              }
            }}>
            <ComposerGhostInput inputRef={inputRef} value={input} disabled={composerDisabled} popupOpen={memoryOpen}
              label={design.inputLabel} placeholder={temporary ? design.temporaryPlaceholder : design.inputPlaceholder}
              hint={design.ghostHint} prediction={showSuggestions ? state.suggestions[0] : undefined}
              predictionKey={`${state.sessionId}-${stream.current.turn}-${latestAssistant}`}
              describedBy={lockedHint ? lockedHintId : undefined}
              onChange={setDraft} onSubmit={submit} onFocusChange={setInputFocused} />
            {lockedHint && <p id={lockedHintId} className="assistant-panel__lock-hint" role="status">{lockedHint}</p>}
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
              {loadingLabel ? (
                <div className="assistant-tools assistant-tools__loading" data-assistant-loading="true" role="status" aria-atomic="true">
                  <span className="assistant-tools__relay" aria-hidden="true"><span /><span /><span /></span>
                  {loadingLabel}
                </div>
              ) : (
                <AssistantToolbar store={panelStore} locale={language} controls={controls} disabled={generating || locked}
                  modelTriggerRef={modelTriggerRef} />
              )}
              <button type="button" className="assistant-panel__send"
                data-primary={generating || !locked && !primaryCardId ? 'true' : undefined}
                aria-label={generating ? copy.stop : copy.send}
                title={generating ? copy.stop : coolingDown ? design.cooldown : copy.send}
                data-mode={generating ? 'stop' : 'send'}
                onClick={generating ? () => { void panelStore.stop(); } : submit}
                disabled={locked || (generating ? answer.stopping : !canSend || coolingDown || !input.trim())}
              >
                <svg className="assistant-panel__send-arrow" width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <path d="M8 12.5V3.5M4.25 7.25L8 3.5l3.75 3.75" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
                <span className="assistant-panel__send-stop" aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>
      )}
      {memoryOpen ? (
        <Suspense fallback={null}>
          <MemoryDrawer open onClose={() => {
            setMemoryOpen(false);
            memoryRef.current?.focus();
          }} locale={language} workspace={workspace} />
        </Suspense>
      ) : null}
    </aside>
  );
}
