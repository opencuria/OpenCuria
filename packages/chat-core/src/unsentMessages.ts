/**
 * Messages on their way to the server.
 *
 * A message has an id of its own from its first try on, so the server counts it
 * once however often it arrives. Its text stays noted here until the server has
 * it: a try that fails, a chat left meanwhile or a page that reloads gives it
 * back to the composer. The same text sent again is the same message while the
 * server may have it, and another one once the server refused it.
 */

import type { ChatInputStorage } from "./chatInputCache";
import { isRecord } from "./records";
import { restoredDraft } from "./restoredDraft";
import { randomUuidV4 } from "./platformRandom";

/** How long the same text sent again is the same message. */
const SAME_MESSAGE_MS = 15 * 60_000;

/** Storage keys of noted messages start with this. */
const KEY_PREFIX = "unsent-message-";

/** The workspace's new chat, which has no id yet. */
export function newChatOf(workspaceId: string): string {
  return `new:${workspaceId}`;
}

/** The edit of a sent message. */
export function editOf(sessionId: string, messageId: string): string {
  return `${sessionId}:${messageId}`;
}

/** What is noted about a message the server does not have yet. */
interface NotedMessage {
  id: string;
  prompt: string;
  skillIds: string[];
  /** When it was sent first, in milliseconds; 0 for a text that was not. */
  since: number;
  /** No answer told what became of it: the server may have it. */
  unanswered: boolean;
  /** Its text is in the composer again. */
  returned: boolean;
  /** The chat shows it: the server has it after all. */
  arrived: boolean;
  /** Ids under which it was sent before this note, see `hold`. */
  sentAs: string[];
}

function isTexts(value: unknown): value is string[] {
  return (
    Array.isArray(value) && value.every((item) => typeof item === "string")
  );
}

function isNotedMessage(value: unknown): value is NotedMessage {
  return (
    isRecord(value) &&
    typeof value["id"] === "string" &&
    typeof value["prompt"] === "string" &&
    isTexts(value["skillIds"]) &&
    typeof value["since"] === "number" &&
    typeof value["unanswered"] === "boolean" &&
    typeof value["returned"] === "boolean" &&
    typeof value["arrived"] === "boolean" &&
    isTexts(value["sentAs"])
  );
}

/**
 * Whether an answer leaves open if the server has the message. It may have failed
 * after it took it, or turned the request away unread because the sign-in ended or
 * there were too many requests: the tries before may have arrived.
 */
export function isUndecided(error: unknown): boolean {
  if (!isRecord(error)) return false;
  const { status } = error;
  return (
    typeof status === "number" &&
    (status >= 500 || status === 401 || status === 429)
  );
}

/** Whether the same text sent now would still be this message. */
function isRecent(message: NotedMessage): boolean {
  return Math.abs(Date.now() - message.since) < SAME_MESSAGE_MS;
}

/** A message that is being sent. */
export interface SendingMessage {
  /** The message's `client_message_id`. */
  id: string;
  /** Sent before without an answer: the server may have it already. */
  mayBeKnown: boolean;
}

/** A text that is kept here while nobody else has it. */
export interface HeldText {
  /** The message is on its way, queued or sent. */
  release: () => void;
  /** Back to the composer; false once the text was released. */
  giveBack: () => boolean;
}

/** What a chat's composer takes over from its messages. */
export interface ReturnedTexts {
  /** Messages nobody sends any more. */
  text: string;
  skillIds: string[];
  /** Texts returned before whose messages the chat shows after all. */
  arrived: string[];
}

/**
 * The unsent messages of one client, by chat: a session id, {@link newChatOf} or
 * {@link editOf}. Without a storage (none, or a full quota) they last as long as
 * the page.
 */
export class UnsentMessages {
  private readonly noted = new Map<string, NotedMessage[]>();
  /** Ids of the messages this page is sending, and of the texts it holds. */
  private readonly sending = new Set<string>();
  private readonly held = new Set<string>();

  constructor(private readonly storage: () => ChatInputStorage | null) {}

  /**
   * The storage can be read from now on, for clients that load theirs: what it
   * has stands before what was noted until then.
   */
  restore(): void {
    const early = [...this.noted];
    this.noted.clear();
    for (const [chat, messages] of early)
      this.write(chat, [...this.read(chat), ...messages]);
  }

  /** Note the message about to be sent into `chat` and give it its id. */
  begin(
    chat: string,
    prompt: string,
    skillIds: readonly string[] = [],
  ): SendingMessage {
    const text = prompt.trim();
    const messages = this.read(chat);
    const before = messages.find(
      (message) =>
        message.prompt === text &&
        // The server keeps its refusal of an id and would only repeat it.
        message.unanswered &&
        !message.arrived &&
        isRecent(message) &&
        !this.isInUse(message),
    );
    const message = this.note(chat, text, skillIds, {
      ...(before ? { id: before.id, since: before.since } : {}),
      // Until an answer tells otherwise, also when the page ends meanwhile.
      unanswered: true,
    });
    this.sending.add(message.id);
    return { id: message.id, mayBeKnown: before !== undefined };
  }

  /**
   * Keep a text that is neither in the composer nor on its way: until its
   * message can be sent, or until the server took it out of a queue, where it is
   * known by the ids `sentAs`.
   */
  hold(
    chat: string,
    text: string,
    skillIds: readonly string[] = [],
    sentAs: readonly string[] = [],
  ): HeldText {
    const { id } = this.note(chat, text, skillIds, {
      ...{ since: 0, sentAs: [...sentAs] },
    });
    this.held.add(id);
    return {
      release: () => {
        if (this.held.delete(id)) this.sent(chat, id);
      },
      giveBack: () => {
        if (!this.held.delete(id)) return false;
        this.failed(chat, id, false);
        return true;
      },
    };
  }

  /** A message sent into the chat has no answer yet. */
  isSending(chat: string): boolean {
    return this.read(chat).some((message) => this.sending.has(message.id));
  }

  /**
   * Whether the noted message `id` may be sent once more, which then begins: a
   * page left it behind on its way, or its answer got lost. Not once it is in
   * the composer again or too old to be sent unasked.
   */
  resume(chat: string, id: string): boolean {
    const message = this.find(chat, id);
    if (
      !message?.unanswered ||
      message.returned ||
      this.sending.has(id) ||
      !isRecent(message)
    )
      return false;
    this.sending.add(id);
    return true;
  }

  /** Whether the message `id` may go once more, not sent too long ago for that. */
  mayRepeat(chat: string, id: string): boolean {
    const message = this.find(chat, id);
    return message !== undefined && isRecent(message);
  }

  /** The server has the message. */
  sent(chat: string, id: string): void {
    this.sending.delete(id);
    this.write(
      chat,
      this.read(chat).filter((message) => message.id !== id),
    );
  }

  /** The server refused the message, or may have it all the same (`unanswered`). */
  failed(chat: string, id: string, unanswered: boolean): void {
    this.sending.delete(id);
    this.write(
      chat,
      this.read(chat).map((message) =>
        message.id === id ? { ...message, unanswered } : message,
      ),
    );
  }

  /**
   * The server shows messages with these ids: what is noted of them in `chats`
   * is over, although their answers got lost. The same words sent again are
   * another message then. Texts held here are left to their holder: a message
   * being taken out of a queue may still show there. Returns whether that
   * changes a composer.
   */
  settle(chats: readonly string[], ids: ReadonlySet<string>): boolean {
    let changed = false;
    for (const chat of ids.size > 0 ? chats : []) {
      const messages = this.read(chat);
      const isShown = ({ id, sentAs, arrived }: NotedMessage) =>
        !arrived &&
        !this.held.has(id) &&
        [id, ...sentAs].some((known) => ids.has(known));
      if (!messages.some(isShown)) continue;
      changed = true;
      this.write(
        chat,
        messages.map((message) =>
          isShown(message) ? { ...message, arrived: true } : message,
        ),
      );
    }
    return changed;
  }

  /** What the chat's composer is to change, once. */
  takeBack(chat: string): ReturnedTexts {
    const messages = this.read(chat);
    const left = messages.filter(
      (message) => !message.returned && !this.isInUse(message),
    );
    const isOver = (message: NotedMessage) =>
      message.returned && message.arrived;
    // Nothing will tell more about a text that the server never got.
    const isDone = (message: NotedMessage) =>
      isOver(message) ||
      (left.includes(message) && !message.since && !message.sentAs.length);
    const arrived = messages.filter(isOver).map(({ prompt }) => prompt);
    if (left.length + arrived.length > 0)
      this.write(
        chat,
        messages
          .filter((message) => !isDone(message))
          .map((message) =>
            left.includes(message) ? { ...message, returned: true } : message,
          ),
      );
    return {
      ...restoredDraft(
        left.map(({ prompt, skillIds }) => ({
          content: prompt,
          skill_ids: skillIds,
        })),
      ),
      arrived,
    };
  }

  /** Forget everything, as when the user signs out; the storage is the caller's. */
  clear(): void {
    this.noted.clear();
    this.sending.clear();
    this.held.clear();
  }

  private find(chat: string, id: string): NotedMessage | undefined {
    return this.read(chat).find((message) => message.id === id);
  }

  private isInUse({ id }: NotedMessage): boolean {
    return this.sending.has(id) || this.held.has(id);
  }

  /** Note a message, in place of the one that has its id. */
  private note(
    chat: string,
    prompt: string,
    skillIds: readonly string[],
    known: Partial<NotedMessage>,
  ): NotedMessage {
    const message: NotedMessage = {
      ...{ id: randomUuidV4(), prompt, skillIds: [...skillIds] },
      ...{ since: Date.now(), unanswered: false, returned: false },
      ...{ arrived: false, sentAs: [], ...known },
    };
    this.write(chat, [
      ...this.read(chat).filter(
        (other) =>
          other.id !== message.id && (!other.returned || isRecent(other)),
      ),
      message,
    ]);
    return message;
  }

  private read(chat: string): NotedMessage[] {
    const noted = this.noted.get(chat);
    if (noted) return noted;
    try {
      const text = this.storage()?.getItem(KEY_PREFIX + chat);
      const stored: unknown = text ? JSON.parse(text) : null;
      return Array.isArray(stored) ? stored.filter(isNotedMessage) : [];
    } catch {
      return [];
    }
  }

  /** Save the chat's notes without those of messages that are over. */
  private write(chat: string, noted: NotedMessage[]): void {
    const messages = noted.filter(
      (message) =>
        !message.arrived || message.returned || this.isInUse(message),
    );
    if (messages.length > 0) this.noted.set(chat, messages);
    else this.noted.delete(chat);
    try {
      const storage = this.storage();
      if (messages.length > 0)
        storage?.setItem(KEY_PREFIX + chat, JSON.stringify(messages));
      else storage?.removeItem(KEY_PREFIX + chat);
    } catch {
      // Still noted for as long as the page lives.
    }
  }
}
