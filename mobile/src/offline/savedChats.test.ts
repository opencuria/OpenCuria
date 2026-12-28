import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  HarnessMessage,
  HarnessSession,
  HarnessConversation,
} from "@opencuria/chat-core/harness";
import type { ConversationWorkspace } from "@opencuria/chat-core/conversationGroups";
import type { ChatControllerSnapshot } from "../state/chat/chatSnapshot";
import type { SavedTranscript } from "./offlineStore";
import {
  SavedChatView,
  SavedChatWriter,
  groupSavedConversations,
  savedConversations,
} from "./savedChats";
import { createOptimisticPrompt } from "@opencuria/chat-core/optimisticPrompts";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { nth } from "../platform/expectations.fixtures";

/** Delay before an opened chat is saved (savedChats.ts). */
const SAVE_DELAY_MS = 1_000;

/** How often a streaming reply is saved (savedChats.ts). */
const STREAMING_SAVE_DELAY_MS = 10_000;

function session(
  id: string,
  extra: Partial<HarnessSession> = {},
): HarnessSession {
  return buildHarnessSession({
    id,
    workspace_id: "ws-1",
    title: `Chat ${id}`,
    model: "m",
    ...extra,
  });
}

function message(id: string, content = id): HarnessMessage {
  return {
    id,
    session_id: "s1",
    role: "assistant",
    content,
    parts: [],
  };
}

function conversation(
  id: string,
  extra: Partial<HarnessConversation> = {},
): HarnessConversation {
  return {
    harness_id: "native",
    reasoning_effort: "",
    manual_unread: false,
    needs_attention: false,
    attention_kind: "",
    session_id: id,
    workspace_id: "ws-1",
    workspace_name: "dev",
    title: `Chat ${id}`,
    status: "idle",
    mode: "build",
    agent_name: "build",
    model: "m",
    unread: false,
    updated_at: "2026-11-07T10:00:00Z",
    last_message_at: "2026-11-07T10:00:00Z",
    ...extra,
  };
}

function account(transcripts: Record<string, SavedTranscript> = {}) {
  return {
    loadChat: vi.fn((id: string) => Promise.resolve(transcripts[id] ?? null)),
    markOpened: vi.fn<(id: string) => Promise<void>>(() => Promise.resolve()),
    saveChat: vi.fn<
      (
        transcript: SavedTranscript,
        row: HarnessConversation | null,
      ) => Promise<void>
    >(() => Promise.resolve()),
  };
}

/** Each group's name, state and chats. */
function summary(groups: ReturnType<typeof groupSavedConversations>) {
  return groups.map((group) => [
    group.name,
    group.online,
    group.conversations.map((row) => row.session_id),
  ]);
}

describe("saved chat list", () => {
  it("lists saved chats without live states and groups them by workspace", () => {
    const rows = savedConversations([
      {
        sessionId: "s1",
        workspaceId: "ws-1",
        conversation: conversation("s1", {
          status: "busy",
          unread: true,
          needs_attention: true,
        }),
        openedAt: "",
        savedAt: "",
      },
      {
        sessionId: "child",
        workspaceId: "ws-1",
        conversation: null,
        openedAt: "",
        savedAt: "",
      },
    ]);
    expect(rows).toEqual([
      expect.objectContaining({
        session_id: "s1",
        status: "idle",
        unread: false,
        needs_attention: false,
      }),
    ]);

    const stopped: ConversationWorkspace = {
      id: "ws-2",
      name: "Stopped",
      status: "stopped",
      runner_online: false,
    };
    const groups = groupSavedConversations(
      [stopped],
      [
        conversation("a", { workspace_id: "ws-2" }),
        conversation("b", {
          workspace_id: "ws-3",
          workspace_name: "Archive",
          last_message_at: "2026-11-07T11:00:00Z",
        }),
        conversation("c", {
          workspace_id: "ws-3",
          workspace_name: "Archive",
          last_message_at: "2026-11-07T12:00:00Z",
        }),
      ],
    );
    expect(summary(groups)).toEqual([
      ["Archive", false, ["c", "b"]],
      ["Stopped", false, ["a"]],
    ]);
  });
});

describe("SavedChatView", () => {
  it("shows a saved chat as it was, with nothing running", async () => {
    const saved = account({
      s1: {
        session: session("s1", { status: "busy" }),
        sessions: [
          session("root"),
          session("s1", { status: "busy", parent_id: "root" }),
        ],
        messages: [message("m1")],
        todos: [],
      },
    });
    const view = new SavedChatView(saved);
    const listener = vi.fn();
    view.subscribe(listener);

    const opening = view.open("ws-1", "s1");
    expect(view.getSnapshot()).toMatchObject({
      loading: true,
      activeSessionId: "s1",
      workspaceId: "ws-1",
    });
    await opening;

    const chat = view.getSnapshot();
    expect(chat).toMatchObject({
      loading: false,
      busy: false,
      connected: false,
      error: null,
      activeSessionId: "s1",
      activeSession: { id: "s1", status: "idle" },
      workspaceId: "ws-1",
      permissions: [],
      questions: [],
    });
    expect(chat.messages.map((row) => row.id)).toEqual(["m1"]);
    expect(chat.activeSessionLineage.map((row) => row.id)).toEqual([
      "root",
      "s1",
    ]);
    expect(Object.isFrozen(chat.messages)).toBe(true);
    expect(saved.markOpened).toHaveBeenCalledWith("s1");
    expect(listener).toHaveBeenCalled();
  });

  it("says when a chat is not saved and shows an empty workspace", async () => {
    const view = new SavedChatView(account());
    await view.open("ws-1", "missing");
    expect(view.getSnapshot()).toMatchObject({
      activeSessionId: "missing",
      activeSession: null,
      error: "This chat is not saved on this device.",
    });
    await view.open("ws-2");
    expect(view.getSnapshot()).toMatchObject({
      workspaceId: "ws-2",
      activeSessionId: null,
      error: null,
      messages: [],
    });
  });
});

describe("SavedChatWriter", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  function source(initial: Partial<ChatControllerSnapshot>) {
    const listeners = new Set<() => void>();
    let snapshot: ChatControllerSnapshot = {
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
      workspaceId: "ws-1",
      loading: false,
      error: null,
      connected: true,
      busy: false,
      ...initial,
    };
    return {
      subscribe: (listener: () => void) => {
        listeners.add(listener);
        return () => listeners.delete(listener);
      },
      getSnapshot: () => snapshot,
      update(next: Partial<ChatControllerSnapshot>) {
        snapshot = { ...snapshot, ...next };
        for (const listener of listeners) listener();
      },
    };
  }

  it("saves the chat being read soon after it opens, with its list row", () => {
    const s1 = session("s1");
    const chat = source({
      activeSessionId: "s1",
      activeSession: s1,
      sessions: [s1, session("other")],
      messages: [message("m1")],
    });
    const saved = account();
    const row = conversation("s1");
    const stop = new SavedChatWriter(chat, saved, () => row).start();

    expect(saved.saveChat).not.toHaveBeenCalled();
    vi.advanceTimersByTime(SAVE_DELAY_MS);
    expect(saved.saveChat).toHaveBeenCalledTimes(1);
    expect(saved.saveChat).toHaveBeenCalledWith(
      {
        session: s1,
        sessions: [s1],
        messages: [message("m1")],
        todos: [],
      },
      row,
    );

    // Unchanged content (a new snapshot with the same rows) is not saved again.
    chat.update({ connected: false });
    vi.advanceTimersByTime(SAVE_DELAY_MS);
    expect(saved.saveChat).toHaveBeenCalledTimes(1);
    stop();
  });

  it("saves a streaming reply now and then and switching chats at once", () => {
    const s1 = session("s1");
    const first = [message("m1")];
    const chat = source({
      activeSessionId: "s1",
      activeSession: s1,
      sessions: [s1],
      messages: first,
      busy: true,
    });
    const saved = account();
    const stop = new SavedChatWriter(chat, saved, () => null).start();
    vi.advanceTimersByTime(SAVE_DELAY_MS);
    expect(saved.saveChat).toHaveBeenCalledTimes(1);

    chat.update({ messages: [...first, message("m2")] });
    vi.advanceTimersByTime(SAVE_DELAY_MS);
    expect(saved.saveChat).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(STREAMING_SAVE_DELAY_MS);
    expect(saved.saveChat).toHaveBeenCalledTimes(2);

    chat.update({ messages: [...first, message("m2", "more")] });
    const s2 = session("s2");
    chat.update({
      activeSessionId: "s2",
      activeSession: s2,
      sessions: [s2],
      messages: [message("x1")],
      busy: false,
    });
    // The pending save of the previous chat ran right away.
    expect(saved.saveChat).toHaveBeenCalledTimes(3);
    expect(nth(saved.saveChat.mock.calls, 2)[0]).toMatchObject({
      session: { id: "s1" },
    });

    // Stopping saves what is pending.
    stop();
    expect(saved.saveChat).toHaveBeenCalledTimes(4);
    expect(nth(saved.saveChat.mock.calls, 3)[0]).toMatchObject({
      session: { id: "s2" },
    });
  });

  it("waits with a chat until its last message has arrived", () => {
    const s1 = session("s1");
    const sent = createOptimisticPrompt({ sessionId: "s1", content: "Go on" });
    const chat = source({
      activeSessionId: "s1",
      activeSession: s1,
      sessions: [s1],
      messages: [message("m1")],
    });
    const saved = account();
    const stop = new SavedChatWriter(chat, saved, () => null).start();
    vi.advanceTimersByTime(SAVE_DELAY_MS);
    chat.update({ messages: [message("m1"), sent] });
    vi.advanceTimersByTime(STREAMING_SAVE_DELAY_MS);
    // Read offline, it would say "Sending…" for good.
    expect(saved.saveChat).toHaveBeenCalledTimes(1);

    const arrived = { ...sent, id: "m2" };
    chat.update({ messages: [message("m1"), arrived] });
    vi.advanceTimersByTime(SAVE_DELAY_MS);
    expect(saved.saveChat).toHaveBeenCalledTimes(2);
    expect(nth(saved.saveChat.mock.calls, 1)[0]).toMatchObject({
      messages: [message("m1"), arrived],
    });
    stop();
  });

  it("does not save a chat that is still loading or empty, and no row for subtasks", () => {
    const child = session("child", { parent_id: "s1" });
    const chat = source({
      activeSessionId: "child",
      activeSession: child,
      sessions: [child],
      messages: [],
    });
    const saved = account();
    const describeChat = vi.fn(() => conversation("child"));
    const stop = new SavedChatWriter(chat, saved, describeChat).start();
    chat.update({ loading: true, messages: [message("m1")] });
    vi.advanceTimersByTime(SAVE_DELAY_MS);
    expect(saved.saveChat).not.toHaveBeenCalled();

    chat.update({ loading: false });
    vi.advanceTimersByTime(SAVE_DELAY_MS);
    expect(saved.saveChat).toHaveBeenCalledWith(
      expect.objectContaining({ session: child }),
      null,
    );
    expect(describeChat).not.toHaveBeenCalled();
    stop();
  });
});
