import { useSyncExternalStore } from 'react';
import { ApiError } from '../../api/client';
import { assistantApi, detectSecret, type AssistantApiClient, type AssistantChat } from './api';
import { tierFromDecision } from './types';
import type { ChatChannel, ChatEvent, ChatReference, ContextDivider, Tier, TierDecision, ViewContext } from './types';

export type AssistantMessage = Readonly<
  | { role: 'user'; content: string }
  | { role: 'assistant'; content: string; stopped: boolean; references: readonly ChatReference[] }
>;

export interface DividerEntry extends ContextDivider {
  /** Insert this divider before the question whose answer triggered tidying. */
  readonly beforeMessageIndex: number;
}

export interface AssistantConnection {
  readonly channel: ChatChannel;
  readonly provider: string;
  readonly model: string;
  readonly tierDecision: Exclude<TierDecision, 'offline'>;
  /** HTTP hostname or CLI tool name, when resolved from settings. */
  readonly dataDestination: string | null;
}

type AnswerStatus = 'starting' | 'answering' | 'tool';

export interface ActiveAnswer {
  readonly text: string;
  readonly status: AnswerStatus;
  readonly toolName: string | null;
  readonly stopping: boolean;
}

export interface AssistantState {
  readonly open: boolean;
  readonly sessionId: string | null;
  readonly view: Readonly<ViewContext>;
  readonly messages: readonly AssistantMessage[];
  readonly dividers: readonly DividerEntry[];
  readonly activeAnswer: ActiveAnswer | null;
  readonly tier: Tier;
  readonly connection: AssistantConnection | null;
  readonly error: Readonly<{ code: string; message?: string }> | null;
}

const initialState: AssistantState = {
  open: false,
  sessionId: null,
  view: {},
  messages: [],
  dividers: [],
  activeAnswer: null,
  tier: 'offline',
  connection: null,
  error: null,
};

export function createAssistantStore(client: Pick<AssistantApiClient, 'startChat'> = assistantApi) {
  let state = initialState;
  let activeChat: AssistantChat | null = null;
  const listeners = new Set<() => void>();

  function update(patch: Partial<AssistantState>) {
    const keys = Object.keys(patch) as (keyof AssistantState)[];
    if (keys.every((key) => state[key] === patch[key])) return;
    state = { ...state, ...patch };
    for (const listener of listeners) listener();
  }

  function finishAnswer(
    text: string, stopped: boolean, patch: Partial<AssistantState> = {}, references: readonly ChatReference[] = [],
  ) {
    const messages: readonly AssistantMessage[] = text
      ? [...state.messages, { role: 'assistant', content: text, stopped, references }]
      : state.messages;
    update({ ...patch, messages, activeAnswer: null });
  }

  function applyEvent(event: ChatEvent, beforeMessageIndex: number) {
    const answer = state.activeAnswer;
    if (!answer) return;
    const session = { sessionId: event.session_id };
    switch (event.type) {
      case 'status':
        switch (event.phase) {
          case 'starting':
            update(session);
            return;
          case 'answering': {
            const previous = state.connection;
            const sameProvider = previous?.channel === event.channel && previous.provider === event.provider;
            update({
              ...session,
              tier: tierFromDecision(event.tier),
              connection: {
                channel: event.channel, provider: event.provider, model: event.model, tierDecision: event.tier,
                dataDestination: sameProvider ? previous.dataDestination : null,
              },
              activeAnswer: { ...answer, status: 'answering', toolName: null },
            });
            return;
          }
          case 'tool':
            update({ ...session, activeAnswer: { ...answer, status: 'tool', toolName: event.name } });
            return;
          case 'context':
            update({ ...session, dividers: [...state.dividers, { ...event.divider, beforeMessageIndex }] });
            return;
        }
        break;
      case 'delta':
        update({ ...session, activeAnswer: { ...answer, text: answer.text + event.text } });
        break;
      case 'tool':
        update({ ...session, activeAnswer: { ...answer, status: 'answering', toolName: null } });
        break;
      case 'done':
        finishAnswer(event.text, event.stopped, session, event.references);
        break;
      case 'error': {
        const offline = event.code === 'OFFLINE';
        finishAnswer(answer.text, false, {
          ...session,
          tier: offline ? 'offline' : state.tier,
          connection: offline ? null : state.connection,
          error: { code: event.code, message: event.error },
        });
        break;
      }
    }
  }

  async function send(message: string): Promise<void> {
    if (activeChat || !message.trim()) return;
    if (detectSecret(message)) {
      update({ error: { code: 'SECRET_DETECTED' } });
      return;
    }

    const beforeMessageIndex = state.messages.length;
    const chat = client.startChat({ message, session_id: state.sessionId, view: state.view }, (event) => {
      if (activeChat === chat) applyEvent(event, beforeMessageIndex);
    });
    activeChat = chat;
    update({
      messages: [...state.messages, { role: 'user', content: message }],
      activeAnswer: { text: '', status: 'starting', toolName: null, stopping: false },
      error: null,
    });

    try {
      await chat.finished;
    } catch (cause) {
      if (activeChat === chat && state.activeAnswer) {
        const { text, stopping } = state.activeAnswer;
        finishAnswer(text, stopping, {
          error: {
            code: (cause instanceof ApiError && cause.code) || 'REQUEST_FAILED',
            message: cause instanceof Error ? cause.message : undefined,
          },
        });
      }
    } finally {
      if (activeChat === chat) {
        activeChat = null;
        // A local abort can close the stream before the server's final event arrives.
        if (state.activeAnswer) finishAnswer(state.activeAnswer.text, state.activeAnswer.stopping);
      }
    }
  }

  async function stop(): Promise<void> {
    const chat = activeChat;
    const answer = state.activeAnswer;
    if (!chat || !answer) return;
    if (!answer.stopping) {
      update({ activeAnswer: { ...answer, stopping: true } });
      await chat.stop().catch(() => {});
    }
    // send() observes chat.finished and updates the transcript and any error.
    await chat.finished.catch(() => {});
  }

  function newConversation() {
    const previous = activeChat;
    activeChat = null;
    update({ sessionId: null, messages: [], dividers: [], activeAnswer: null, error: null });
    if (previous) void previous.stop().catch(() => {});
  }

  return {
    getSnapshot: () => state,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    setOpen: (open: boolean) => update({ open }),
    toggle: () => update({ open: !state.open }),
    setView(view: ViewContext) {
      const current = state.view;
      if (view.route === current.route && view.run_id === current.run_id && view.task_id === current.task_id
        && view.locale === current.locale) return;
      update({ view: { ...view } });
    },
    setConnection(connection: AssistantConnection | null) {
      update({ connection, tier: connection ? tierFromDecision(connection.tierDecision) : 'offline' });
    },
    send,
    stop,
    newConversation,
  };
}

export type AssistantStore = ReturnType<typeof createAssistantStore>;
export const assistantStore = createAssistantStore();

export function useAssistantStore(store = assistantStore): AssistantState {
  return useSyncExternalStore(store.subscribe, store.getSnapshot, () => initialState);
}
