/**
 * Messages being taken out of a chat's queue: by stopping the run, withdrawing
 * a steer or editing a scheduled message. The server forgets their text with
 * that. It is therefore kept on this device first, and once the chat shows that
 * a message was not sent, its text goes back to the chat's draft: also when the
 * answer got lost, the user is in another chat by then or the client ended.
 */

import type {
  HarnessMessage,
  HarnessScheduledMessage,
  HarnessSteer,
} from "./harness";
import { hasDeliveredSteer, steerMessageIds } from "./harnessReducer";
import type { HeldText } from "./unsentMessages";

/** A message the server has not sent into the chat yet. */
export type QueuedMessage = HarnessSteer | HarnessScheduledMessage;

/** What a loaded chat says about its messages. */
export interface LoadedChat {
  messages: readonly HarnessMessage[];
  steers: readonly HarnessSteer[];
  scheduled: readonly HarnessScheduledMessage[];
}

/** Keeps texts until they are back in a draft, see `UnsentMessages.hold`. */
export interface TextKeeper {
  hold: (
    chat: string,
    text: string,
    skillIds?: readonly string[],
    sentAs?: readonly string[],
  ) => HeldText;
}

/**
 * How a request to take messages out of the queue ended. "unknown" when its
 * answer got lost or does not say which were sent before: the chat loaded next
 * tells, see `settle`.
 */
export type WithdrawalOutcome = "taken out" | "refused" | "unknown";

/** Follows a message on its way into a run that the user may stop meanwhile. */
export interface StopWatch {
  /** Stopped since the message was sent: it must not start another run. */
  isStopped: () => boolean;
  /** The server queued the message. A stop may have dropped it: the chat tells. */
  queued: (steer: HarnessSteer) => void;
}

interface Kept {
  sessionId: string;
  message: QueuedMessage;
  held: HeldText;
  /** Requests for it that are not answered. */
  requests: number;
  /** Nobody loads its chat any more. */
  abandoned: boolean;
}

/** LEGACY(server-without-version): it does not tell them. */
function toldIds(message: { client_message_ids?: string[] }): string[] {
  return message.client_message_ids ?? [];
}

/** The ids by which the server knows the messages in a chat and its queues. */
export function messageIds(chat: LoadedChat): Set<string> {
  const parts = chat.messages.flatMap((message) => message.parts);
  return new Set([
    ...[...chat.messages, ...chat.steers, ...chat.scheduled].flatMap(toldIds),
    ...parts.flatMap(steerMessageIds),
  ]);
}

/** The ids the server gives `message` once it is sent; its own without others. */
function sentIds(message: QueuedMessage): string[] {
  const ids = toldIds(message);
  return ids.length > 0 ? ids : [message.id];
}

export class WithdrawnMessages {
  private readonly kept = new Map<string, Kept>();
  /** How often the user stopped the run of a chat, `open` without an answer yet. */
  private readonly stops = new Map<string, { asked: number; open: number }>();

  constructor(private readonly keeper: () => TextKeeper) {}

  /**
   * Keep the texts of `messages` while a request takes them out of the queue.
   * Returns what to call, once, when the request ended.
   */
  begin(
    sessionId: string,
    messages: readonly QueuedMessage[],
  ): (outcome: WithdrawalOutcome) => void {
    const asked = messages.map((message) => {
      const kept = this.kept.get(message.id) ?? this.keep(sessionId, message);
      kept.requests += 1;
      return kept;
    });
    return (outcome) => {
      for (const kept of asked) {
        kept.requests -= 1;
        if (outcome === "taken out") this.end(kept, true);
        // Another request for it may still take it out.
        else if (kept.requests > 0) continue;
        else if (outcome === "refused") this.end(kept, false);
        else if (kept.abandoned) this.end(kept, true);
      }
    };
  }

  /** Like `begin`, for the messages that wait when the user stops the run. */
  beginStop(
    sessionId: string,
    messages: readonly QueuedMessage[],
  ): (outcome: WithdrawalOutcome) => void {
    const stops = this.stopsOf(sessionId);
    this.stops.set(sessionId, stops);
    stops.asked += 1;
    stops.open += 1;
    const ended = this.begin(sessionId, messages);
    return (outcome) => {
      stops.open -= 1;
      ended(outcome);
    };
  }

  /** Call before a message is sent into the run of the chat. */
  watchStop(sessionId: string): StopWatch {
    const { asked, open } = this.stopsOf(sessionId);
    const isStopped = () => this.stopsOf(sessionId).asked !== asked;
    return {
      isStopped,
      queued: (steer) => {
        if (open > 0 || isStopped()) this.begin(sessionId, [steer])("unknown");
      },
    };
  }

  /** Messages of the chat wait to be found in it or given back. */
  waits(sessionId: string): boolean {
    return [...this.kept.values()].some(
      (kept) => kept.sessionId === sessionId && kept.requests === 0,
    );
  }

  /** The chat was loaded: what left its queue unsent goes back to its draft. */
  settle(sessionId: string, chat: LoadedChat): void {
    const known = messageIds(chat);
    const queued = new Set(
      [...chat.steers, ...chat.scheduled].map((message) => message.id),
    );
    for (const kept of [...this.kept.values()]) {
      const { message } = kept;
      if (
        kept.sessionId !== sessionId ||
        kept.requests > 0 ||
        queued.has(message.id)
      )
        continue;
      const isSent =
        hasDeliveredSteer(chat.messages, message.id) ||
        sentIds(message).some((id) => known.has(id));
      this.end(kept, !isSent);
    }
  }

  /** Nobody loads these chats any more; a request on its way still ends as it does. */
  abandon(): void {
    for (const kept of [...this.kept.values()]) {
      kept.abandoned = true;
      if (kept.requests === 0) this.end(kept, true);
    }
  }

  private stopsOf(sessionId: string): { asked: number; open: number } {
    return this.stops.get(sessionId) ?? { asked: 0, open: 0 };
  }

  private keep(sessionId: string, message: QueuedMessage): Kept {
    const kept: Kept = {
      ...{ sessionId, message, requests: 0, abandoned: false },
      held: this.keeper().hold(
        sessionId,
        message.content,
        message.skill_ids,
        sentIds(message),
      ),
    };
    this.kept.set(message.id, kept);
    return kept;
  }

  private end(kept: Kept, giveBack: boolean): void {
    if (this.kept.get(kept.message.id) !== kept) return;
    this.kept.delete(kept.message.id);
    if (giveBack) kept.held.giveBack();
    else kept.held.release();
  }
}
