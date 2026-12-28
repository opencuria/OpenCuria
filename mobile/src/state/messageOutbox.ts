/**
 * The messages of one account on their way to its server. Each is written to
 * this device before it leaves and carries an id by which the server counts it
 * once, so a message arrives exactly once: also when the answer gets lost, the
 * system suspends the app or ends it. The text of a message that did not get
 * through goes back to its chat's draft (`takeBack`).
 */

import type { ChatInputStorage } from "@opencuria/chat-core/chatInputCache";
import type {
  HarnessMessageIn,
  HarnessSession,
  HarnessSessionCreateIn,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import { isRecord } from "@opencuria/chat-core/records";
import {
  UnsentMessages,
  editOf,
  isTurnedAway,
  newChatOf,
  type HeldText,
  type ReturnedTexts,
} from "@opencuria/chat-core/unsentMessages";
import { isNoActiveRun, isUnanswered, unlessSent } from "@opencuria/client/api";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { watchForeground } from "../platform/foreground";
import { OutgoingRows } from "./outgoingRows";

/** A message that is answered sooner shows in its place at once. */
export const SHOW_SENDING_AFTER_MS = 1000;
/** Storage key of the messages on their way. */
const OUTGOING = "outgoing-messages";

/** A message that starts a chat. */
interface CreateMessage {
  kind: "create";
  workspaceId: string;
  input: HarnessSessionCreateIn;
}

/** A message that starts a run in an open chat. */
interface SendMessage {
  kind: "send";
  sessionId: string;
  input: HarnessMessageIn;
}

/** A sent message with a new text; the chat starts over from it. */
interface EditMessage {
  kind: "edit";
  sessionId: string;
  messageId: string;
  input: HarnessMessageIn;
}

type TurnMessage = CreateMessage | SendMessage | EditMessage;

/**
 * A message into a running turn. Its input is that of a regular message, which
 * it becomes once the run is over.
 */
interface SteerMessage {
  kind: "steer";
  sessionId: string;
  input: HarnessMessageIn;
}

type OutgoingMessage = TurnMessage | SteerMessage;

/** A message the server sends later. */
interface LaterMessage {
  /** Key of its text, see `UnsentMessages`. */
  chat: string;
  prompt: string;
  skillIds: readonly string[] | undefined;
  /** Called as soon as the message is kept here. */
  onNoted: (() => void) | undefined;
}

/** One sign-in's server. */
export interface MessageServer {
  harness: Pick<
    OpenCuriaClient["harness"],
    "createSession" | "send" | "steer" | "edit"
  >;
  /** Whether the server counts a message that arrives twice once. */
  knowsMessageIds: () => Promise<boolean>;
  /** The sign-in ended: what is on its way waits for the account's next one. */
  isGone: () => boolean;
}

/** Gives the server the message being delivered. */
export interface Delivery {
  /** Sent before without an answer: the server may have it already. */
  mayBeKnown: boolean;
  turn: (message: TurnMessage) => Promise<HarnessSession>;
  /** Null when the server took the message as a regular one before. */
  steer: (message: SteerMessage) => Promise<HarnessSteer | null>;
}

/** Where the outbox keeps its messages: the account's saved drafts. */
export interface OutboxStorage extends ChatInputStorage {
  readonly ready: Promise<void>;
  flush: () => Promise<void>;
  /** Keep this storage in use for its account until released. */
  retain: () => () => void;
}

/** The message waits on this device until its account is signed in again. */
export class MessageWaits extends Error {
  constructor() {
    super("The message is sent once you are signed in again.");
  }
}

/** The text of a message as `UnsentMessages` notes it. */
interface NotedText {
  chat: string;
  id: string;
}

interface OutgoingRecord extends NotedText {
  message: OutgoingMessage;
}

/** Gives the server a message, with its id if the server knows such ids. */
type Send<A> = (id: string | undefined) => Promise<A>;

/** Posts a noted message. */
type Post = <A>(send: Send<A>) => Promise<A>;

function isOutgoing(value: unknown): value is OutgoingRecord {
  return (
    isRecord(value) &&
    typeof value["chat"] === "string" &&
    typeof value["id"] === "string" &&
    isRecord(value["message"]) &&
    isRecord(value["message"]["input"])
  );
}

/** Where the text of `message` goes when it does not get through. */
function textKey(message: OutgoingMessage): string {
  switch (message.kind) {
    case "create":
      return newChatOf(message.workspaceId);
    case "edit":
      return editOf(message.sessionId, message.messageId);
    case "send":
    case "steer":
      return message.sessionId;
  }
}

/** The chat that shows `message`. */
function chatOf(message: OutgoingMessage): string {
  return message.kind === "create"
    ? newChatOf(message.workspaceId)
    : message.sessionId;
}

function sendTurn(
  { harness }: MessageServer,
  message: TurnMessage,
  id: string | undefined,
): Promise<HarnessSession> {
  const known = id === undefined ? {} : { client_message_id: id };
  switch (message.kind) {
    case "create":
      return harness.createSession(message.workspaceId, {
        ...message.input,
        ...known,
      });
    case "send":
      return harness.send(message.sessionId, { ...message.input, ...known });
    case "edit":
      return harness.edit(message.sessionId, message.messageId, {
        ...message.input,
        ...known,
      });
  }
}

function sendSteer(
  { harness }: MessageServer,
  { sessionId, input }: SteerMessage,
  id: string | undefined,
): Promise<HarnessSteer | null> {
  return unlessSent(
    harness.steer(sessionId, {
      prompt: input.prompt,
      skill_ids: input.skill_ids ?? [],
      ...(id === undefined ? {} : { client_message_id: id }),
    }),
  );
}

export class MessageOutbox {
  private readonly unsent: UnsentMessages;
  /** Messages the server did not confirm yet, in the order they were sent. */
  private outgoing: OutgoingRecord[] = [];
  /** Ids of the messages a request is running for; the others wait. */
  private readonly running = new Set<string>();
  private restored = false;
  /** The rows of all of them, and of those the transcript does not show. */
  private readonly all = new OutgoingRows();
  private readonly apart = new OutgoingRows();
  private readonly listeners = new Set<() => void>();

  constructor(private readonly storage: OutboxStorage) {
    // Before the saved texts are loaded, writing would replace them.
    this.unsent = new UnsentMessages(() => (this.restored ? storage : null));
  }

  /**
   * Take over what an earlier process of the app left behind, once the storage
   * is loaded: messages wait for `resume`, texts for `takeBack`.
   */
  restore(): void {
    this.restored = true;
    this.unsent.restore();
    for (const record of this.readOutgoing())
      if (this.unsent.resume(record.chat, record.id)) {
        this.note(record);
        this.showApart(record);
      }
    this.save();
  }

  /**
   * Called when a chat's text can be taken back or its messages on their way
   * change. Returns an unsubscribe.
   */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /**
   * The messages on their way into `chat` that its transcript does not show:
   * steers the server takes long to answer and what an earlier process left
   * behind.
   */
  sending(chat: string): readonly HarnessSteer[] {
    return this.apart.of(chat);
  }

  /** All messages on their way into `chat`; a saved transcript has none. */
  allSending(chat: string): readonly HarnessSteer[] {
    return this.all.of(chat);
  }

  /** What the chat's draft is to take over from its messages, once. */
  takeBack(chat: string): ReturnedTexts {
    return this.unsent.takeBack(chat);
  }

  /** Keep a text that is neither in a draft nor on its way. */
  hold(...text: Parameters<UnsentMessages["hold"]>): HeldText {
    const held = this.unsent.hold(...text);
    return {
      release: held.release,
      giveBack: () => {
        const isBack = held.giveBack();
        if (isBack) this.changed();
        return isBack;
      },
    };
  }

  /** The server shows messages with these ids, see `UnsentMessages.settle`. */
  settle(...shown: Parameters<UnsentMessages["settle"]>): void {
    if (this.unsent.settle(...shown)) this.changed();
  }

  /**
   * Send `message` with `request`, which gives it to the server through its
   * `Delivery`. `onNoted` is called as soon as the message is kept here. A
   * rejection means the text can be taken back, except for `MessageWaits`.
   */
  async deliver<T>(
    server: MessageServer,
    message: OutgoingMessage,
    request: (delivery: Delivery) => Promise<T>,
    onNoted?: () => void,
  ): Promise<T> {
    if (!this.restored) await this.storage.ready;
    onNoted?.();
    const chat = textKey(message);
    const { prompt, skill_ids: skillIds } = message.input;
    const { id, mayBeKnown } = this.unsent.begin(chat, prompt, skillIds);
    const record = { chat, id, message };
    this.note(record);
    this.save();
    const timer =
      message.kind === "steer"
        ? setTimeout(() => {
            this.showApart(record);
          }, SHOW_SENDING_AFTER_MS)
        : undefined;
    try {
      return await this.run(server, record, (post) =>
        request({
          mayBeKnown,
          turn: (turn) => {
            // It has its place in the transcript now.
            clearTimeout(timer);
            if (this.apart.remove(record.id)) this.changed();
            return post((known) => sendTurn(server, turn, known));
          },
          steer: (steer) => post((known) => sendSteer(server, steer, known)),
        }),
      );
    } finally {
      clearTimeout(timer);
    }
  }

  /**
   * Give the server a message for `chat` that it sends later. Unlike others it
   * does not go once more after the app ended: its time may have passed.
   */
  async schedule<A>(
    server: MessageServer,
    message: LaterMessage,
    send: Send<A>,
  ): Promise<A> {
    if (!this.restored) await this.storage.ready;
    message.onNoted?.();
    const { chat, prompt, skillIds } = message;
    const { id } = this.unsent.begin(chat, prompt, skillIds);
    const release = this.storage.retain();
    try {
      await this.storage.flush();
      const answer = await this.post(server, { chat, id }, send);
      this.unsent.sent(chat, id);
      return answer;
    } catch (error) {
      this.failed({ chat, id }, error);
      throw error;
    } finally {
      release();
      this.changed();
    }
  }

  /**
   * Send what an earlier process or sign-in left on its way, each message under
   * the id it had. One that does not get through is reported with its reason,
   * and its text can be taken back; `onAccepted` gets the chat of one that
   * started a run and the model it asked for.
   */
  async resume(
    server: MessageServer,
    onFailed: (error: unknown) => void,
    onAccepted?: (chat: HarnessSession, model: string) => void,
  ): Promise<void> {
    await this.storage.ready;
    for (const record of [...this.outgoing]) {
      if (this.running.has(record.id) || !this.outgoing.includes(record))
        continue;
      try {
        const chat = await this.run(server, record, (post) =>
          this.sendAgain(server, record, post),
        );
        if (chat) onAccepted?.(chat, record.message.input.model ?? "");
      } catch (error) {
        if (error instanceof MessageWaits) return;
        onFailed(error);
      }
    }
  }

  /** The chat of the run it started; null when it joined a running one. */
  private async sendAgain(
    server: MessageServer,
    record: OutgoingRecord,
    post: Post,
  ): Promise<HarnessSession | null> {
    if (!(await server.knowsMessageIds()) || !this.mayRepeat(record))
      throw new Error("The message was not sent in time. Your text is kept.");
    const { message } = record;
    return post(async (id) => {
      if (message.kind !== "steer") return sendTurn(server, message, id);
      try {
        await sendSteer(server, message, id);
        return null;
      } catch (error) {
        if (!isNoActiveRun(error)) throw error;
        return sendTurn(server, { ...message, kind: "send" }, id);
      }
    });
  }

  /** Run the request of a noted message and note how it ended. */
  private async run<T>(
    server: MessageServer,
    record: OutgoingRecord,
    request: (post: Post) => Promise<T>,
  ): Promise<T> {
    const release = this.storage.retain();
    this.running.add(record.id);
    // Nothing leaves before the message survives the end of the app.
    const written = this.storage.flush();
    try {
      const answer = await request(async (send) => {
        await written;
        return this.post(server, record, send);
      });
      this.unsent.sent(record.chat, record.id);
      this.finish(record);
      return answer;
    } catch (error) {
      if (server.isGone()) {
        this.showApart(record);
        throw new MessageWaits();
      }
      this.failed(record, error);
      this.finish(record);
      throw error;
    } finally {
      this.running.delete(record.id);
      release();
    }
  }

  /**
   * Post under the message's id; once more when the app was in the background
   * meanwhile, which cuts requests that would have been answered.
   */
  private async post<A>(
    server: MessageServer,
    text: NotedText,
    send: Send<A>,
  ): Promise<A> {
    // LEGACY(server-without-version): it would run a repeated message twice, so
    // without its id the client sends it once.
    if (!(await server.knowsMessageIds())) return send(undefined);
    for (;;) {
      const app = watchForeground();
      try {
        return await send(text.id);
      } catch (error) {
        if (!isUnanswered(error) || !app.wasAway()) throw error;
        await app.returned();
        if (server.isGone() || !this.mayRepeat(text)) throw error;
      } finally {
        app.stop();
      }
    }
  }

  /** Not for a message the user sent long ago: they decide about it. */
  private mayRepeat({ chat, id }: NotedText): boolean {
    return this.unsent.mayRepeat(chat, id);
  }

  private failed({ chat, id }: NotedText, error: unknown): void {
    this.unsent.failed(chat, id, isUnanswered(error) || isTurnedAway(error));
  }

  private finish(record: OutgoingRecord): void {
    this.outgoing = this.outgoing.filter((other) => other !== record);
    this.save();
    this.all.remove(record.id);
    this.apart.remove(record.id);
    this.changed();
  }

  private note(record: OutgoingRecord): void {
    this.outgoing.push(record);
    this.show(record, this.all);
  }

  private showApart(record: OutgoingRecord): void {
    this.show(record, this.apart);
  }

  private show({ id, message }: OutgoingRecord, rows: OutgoingRows): void {
    const { input } = message;
    rows.add(chatOf(message), {
      id,
      text: input.prompt,
      skillIds: input.skill_ids ?? [],
    });
    this.changed();
  }

  private changed(): void {
    for (const listener of [...this.listeners]) listener();
  }

  private readOutgoing(): OutgoingRecord[] {
    try {
      const stored: unknown = JSON.parse(
        this.storage.getItem(OUTGOING) ?? "[]",
      );
      return Array.isArray(stored) ? stored.filter(isOutgoing) : [];
    } catch {
      return [];
    }
  }

  private save(): void {
    if (this.outgoing.length > 0)
      this.storage.setItem(OUTGOING, JSON.stringify(this.outgoing));
    else if (this.storage.getItem(OUTGOING) !== null)
      this.storage.removeItem(OUTGOING);
  }
}
