/** Snapshot types of the chat controller and the immutable copies it publishes. */

import type {
  HarnessId,
  HarnessMessage,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSession,
  HarnessSessionMode,
  HarnessSteer,
  HarnessTodo,
} from "@opencuria/chat-core/harness";

/** An empty list shared by every snapshot; it is frozen, so it stays empty. */
export function frozenEmpty<T>(): T[] {
  const empty: T[] = [];
  Object.freeze(empty);
  return empty;
}

export const EMPTY_MESSAGES = frozenEmpty<HarnessMessage>();
export const EMPTY_TODOS = frozenEmpty<HarnessTodo>();
export const EMPTY_STEERS = frozenEmpty<HarnessSteer>();
export const EMPTY_SCHEDULED = frozenEmpty<HarnessScheduledMessage>();

/** Options used when creating a conversation or sending/editing a turn. */
export interface ChatRunOptions {
  harnessId?: HarnessId;
  mode?: HarnessSessionMode;
  model?: string;
  reasoningEffort?: string;
  skillIds?: string[];
  /** Called once the message is kept on this device until the server has it. */
  onNoted?: () => void;
  /** False once the user went elsewhere: the new chat then waits in the list. */
  mayOpen?: () => boolean;
}

/** Immutable-by-convention view consumed by React's `useSyncExternalStore`. */
export interface ChatControllerSnapshot {
  sessions: HarnessSession[];
  /** Transcript of `activeSessionId`, ordered as persisted by chat-core. */
  messages: HarnessMessage[];
  todos: HarnessTodo[];
  /** Pending gates for the active session and its descendants. */
  permissions: HarnessPermissionRequest[];
  questions: HarnessQuestionRequest[];
  /** Messages queued for the active session's running turn (FIFO). */
  steers: HarnessSteer[];
  /** Messages scheduled for the active session, earliest first. */
  scheduled: HarnessScheduledMessage[];
  activeSessionId: string | null;
  activeSession: HarnessSession | null;
  /** Root-to-active-session breadcrumb, inclusive. */
  activeSessionLineage: HarnessSession[];
  workspaceId: string | null;
  loading: boolean;
  /** Only the newest messages of the open chat are loaded so far. */
  partial?: boolean;
  error: string | null;
  connected: boolean;
  /** The active session is running, or its send/create request is in flight. */
  busy: boolean;
}

/** The open chat without its transcript: all a screen around it shows. */
export type ChatShell = Omit<ChatControllerSnapshot, "messages">;

/** Where a chat comes from: the live controller or a copy saved here. */
export interface ChatSource {
  subscribe: (listener: () => void) => () => void;
  getSnapshot: () => ChatControllerSnapshot;
}

/** No chat open: what a screen shows before (or without) a controller. */
export const EMPTY_CHAT: ChatControllerSnapshot = {
  sessions: [],
  messages: [],
  todos: [],
  permissions: [],
  questions: [],
  steers: [],
  scheduled: [],
  activeSessionId: null,
  activeSession: null,
  activeSessionLineage: [],
  workspaceId: null,
  loading: false,
  error: null,
  connected: false,
  busy: false,
};

export function freezeTree<T>(value: T): T {
  if (!value || typeof value !== "object" || Object.isFrozen(value))
    return value;
  const children: unknown[] = Object.values(value);
  for (const child of children) freezeTree(child);
  return Object.freeze(value);
}

export function freezeMessages(messages: HarnessMessage[]): HarnessMessage[] {
  for (const message of messages) freezeTree(message);
  return Object.freeze(messages) as HarnessMessage[];
}

export function cloneSession(session: HarnessSession): HarnessSession {
  return {
    ...session,
    tokens: { ...session.tokens },
    skill_ids: [...session.skill_ids],
  };
}

export function cloneTodo(todo: HarnessTodo): HarnessTodo {
  return { ...todo };
}

export function cloneScheduledMessage(
  message: HarnessScheduledMessage,
): HarnessScheduledMessage {
  return { ...message, skill_ids: [...message.skill_ids] };
}

export function cloneQuestionRequest(
  request: HarnessQuestionRequest,
): HarnessQuestionRequest {
  return {
    ...request,
    questions: request.questions.map((question) => ({
      ...question,
      ...(question.options
        ? { options: question.options.map((option) => ({ ...option })) }
        : {}),
    })),
  };
}
