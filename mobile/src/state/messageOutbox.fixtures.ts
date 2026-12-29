/** A phone and a server for tests of messages on their way (Vitest). */
import { vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { ConnectionError } from "@opencuria/client/connection";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import type { SavedDraft } from "../offline/offlineStore";
import { ChatDraftStore } from "./chatDrafts";
import type { MessageServer } from "./messageOutbox";

/** The drafts file of an account on the phone. */
export function phone(saved: SavedDraft[] = []) {
  let drafts = saved;
  return {
    loadDrafts: vi.fn(() => Promise.resolve(drafts)),
    saveDrafts: vi.fn((next: SavedDraft[]) => {
      drafts = next;
      return Promise.resolve();
    }),
    saved: () => drafts,
    text: () => drafts.map((draft) => draft.text).join("\n"),
    /** The app starts again with what is written now. */
    restart: () => new ChatDraftStore(phone([...drafts])),
  };
}

type Answer = "answers" | "loses the answer" | "is away" | Error;

/** Like a request the network or the system cut. */
export const cut = () => new ConnectionError();

/**
 * A server that counts a message with a known id once. `next` says what happens
 * to the following requests; afterwards it answers.
 */
export function messageServer(options: { knowsMessageIds?: boolean } = {}) {
  const { knowsMessageIds = true } = options;
  /** Prompts the server runs, in order. */
  const runs: string[] = [];
  const ids = new Set<string>();
  const answers: Answer[] = [];
  let gone = false;
  const requests = vi.fn<(kind: string, input: object) => void>();

  async function take<T>(
    kind: string,
    input: { prompt: string; client_message_id?: string | null },
    result: T,
  ): Promise<T> {
    requests(kind, input);
    await Promise.resolve();
    const answer = answers.shift() ?? "answers";
    if (answer === "is away") throw cut();
    if (answer instanceof Error) throw answer;
    const id = input.client_message_id;
    if (!id || !ids.has(id)) runs.push(input.prompt);
    if (id) ids.add(id);
    if (answer === "loses the answer") throw cut();
    return result;
  }

  const server: MessageServer = {
    harness: {
      createSession: (workspaceId, input) =>
        take(
          "create",
          input,
          buildHarnessSession({ id: "new", workspace_id: workspaceId }),
        ),
      send: (id, input) => take("send", input, buildHarnessSession({ id })),
      steer: (_id, input) =>
        take("steer", input, {
          id: "steer",
          client_message_ids: [],
          content: input.prompt,
          skill_ids: input.skill_ids ?? [],
          created_at: "2026-12-26T00:00:00Z",
        }),
      edit: (id, _messageId, input) =>
        take("edit", input, buildHarnessSession({ id })),
    },
    knowsMessageIds: () => Promise.resolve(knowsMessageIds),
    isGone: () => gone,
  };
  return {
    server,
    runs,
    requests,
    next: (...next: Answer[]) => {
      answers.push(...next);
    },
    /** The user signs out or changes the account. */
    leave: () => {
      gone = true;
    },
  };
}

/** The run ended before a steer reached it. */
export const noActiveRun = () =>
  new ApiRequestError(409, "No run.", "no_active_run");

/**
 * The app ends right when the message `send` sends leaves the phone: nothing it
 * learns afterwards is written. Returns what starts the app again.
 */
export async function endWhileSending(
  device: ReturnType<typeof phone>,
  { requests, next }: ReturnType<typeof messageServer>,
  send: () => Promise<unknown>,
  answer: Answer = "is away",
): Promise<() => ChatDraftStore> {
  let written: SavedDraft[] | undefined;
  next(answer);
  requests.mockImplementationOnce(() => {
    written = device.saved();
  });
  await send().catch(() => undefined);
  if (!written) throw new Error("No message left the phone.");
  const left = written;
  requests.mockClear();
  return () => new ChatDraftStore(phone(left));
}
