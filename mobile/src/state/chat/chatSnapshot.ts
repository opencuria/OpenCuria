/** Snapshot types of the chat controller and the immutable copies it publishes. */

import type {
  HarnessId,
  HarnessMessage,
  HarnessPart,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSession,
  HarnessSessionMode,
  HarnessSteer,
  HarnessTodo,
} from "@opencuria/chat-core/harness";

export const EMPTY_MESSAGES = Object.freeze([]) as unknown as HarnessMessage[];
export const EMPTY_TODOS = Object.freeze([]) as unknown as HarnessTodo[];
export const EMPTY_STEERS = Object.freeze([]) as unknown as HarnessSteer[];
export const EMPTY_SCHEDULED = Object.freeze(
  [],
) as unknown as HarnessScheduledMessage[];

/** Options used when creating a conversation or sending/editing a turn. */
export interface ChatRunOptions {
  harnessId?: HarnessId;
  mode?: HarnessSessionMode;
  model?: string;
  reasoningEffort?: string;
  skillIds?: string[];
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

export function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

export function clonePart(part: HarnessPart): HarnessPart {
  return {
    ...part,
    ...(part.input ? { input: { ...part.input } } : {}),
    ...(part.meta ? { meta: { ...part.meta } } : {}),
    ...(part.display
      ? {
          display: {
            ...part.display,
            ...(part.display.preview
              ? { preview: part.display.preview.map((line) => ({ ...line })) }
              : {}),
            ...(part.display.question_rows
              ? {
                  question_rows: part.display.question_rows.map((row) => ({
                    ...row,
                    ...(row.options
                      ? {
                          options: row.options.map((option) => ({ ...option })),
                        }
                      : {}),
                  })),
                }
              : {}),
          },
        }
      : {}),
  };
}

export function cloneMessage(message: HarnessMessage): HarnessMessage {
  return {
    ...message,
    ...(message.skill_ids ? { skill_ids: [...message.skill_ids] } : {}),
    parts: message.parts.map(clonePart),
  };
}

export function freezeTree<T>(value: T): T {
  if (!value || typeof value !== "object" || Object.isFrozen(value))
    return value;
  for (const child of Object.values(value as Record<string, unknown>))
    freezeTree(child);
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
    ...(session.skill_ids ? { skill_ids: [...session.skill_ids] } : {}),
  };
}

export function cloneTodo(todo: HarnessTodo): HarnessTodo {
  return { ...todo };
}

export function cloneScheduledMessage(
  message: HarnessScheduledMessage,
): HarnessScheduledMessage {
  return {
    ...message,
    ...(message.skill_ids ? { skill_ids: [...message.skill_ids] } : {}),
  };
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
