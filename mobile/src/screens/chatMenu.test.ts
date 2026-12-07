import { describe, expect, it, vi } from "vitest";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import { buildConversation } from "../workspaceChat/workspaceChat.fixtures";
import {
  chatMenuActions,
  conversationRowAction,
  runChatMenuAction,
} from "./chatMenu";

type Host = Parameters<typeof chatMenuActions>[0];

const session = buildHarnessSession({ id: "s1" });
const conversation = buildConversation("s1");

/** A main chat with its session open in a workspace; nothing in flight. */
function host(overrides: Partial<Host> = {}): Host {
  return {
    offline: false,
    subagent: null,
    isTransitioning: false,
    workspace: buildWorkspace(),
    draft: "",
    activeConversation: conversation,
    actionBusy: false,
    chat: { activeSession: session },
    openSheet: vi.fn(),
    openRelatedChat: vi.fn(),
    rename: vi.fn(),
    confirmDelete: vi.fn(),
    ...overrides,
  };
}
const subagent = (rootId: string | null) => ({
  parentId: "parent",
  rootId,
  title: "Review",
  subtitle: "Reviewer",
  backTitle: "Main",
});
const ids = (chat: Host, tools = true) =>
  chatMenuActions(chat, tools).map(({ id }) => id);

describe("chatMenuActions", () => {
  it("offers switching, renaming, scheduling and deleting in a main chat", () => {
    const actions = chatMenuActions(host(), true);
    expect(actions.map(({ id }) => id)).toEqual([
      "workspace",
      "rename",
      "schedule",
      "delete",
    ]);
    expect(actions.find(({ id }) => id === "schedule")?.title).toBe(
      "New scheduled task",
    );
    expect(actions.find(({ id }) => id === "delete")).toMatchObject({
      destructive: true,
      disabled: false,
    });
  });

  it("schedules the typed prompt when there is one", () => {
    const actions = chatMenuActions(host({ draft: " Ship it " }), true);
    expect(actions.find(({ id }) => id === "schedule")?.title).toBe(
      "Schedule this prompt",
    );
    expect(
      chatMenuActions(host({ draft: "  " }), true).find(
        ({ id }) => id === "schedule",
      )?.title,
    ).toBe("New scheduled task");
  });

  it("leaves out what a new chat without workspace cannot do", () => {
    expect(
      ids(
        host({
          chat: { activeSession: null },
          activeConversation: null,
          workspace: null,
        }),
      ),
    ).toEqual(["workspace"]);
  });

  it("disables renaming and deleting while the chat changes", () => {
    const actions = chatMenuActions(host({ isTransitioning: true }), true);
    expect(actions.find(({ id }) => id === "rename")?.disabled).toBe(true);
    expect(actions.find(({ id }) => id === "delete")?.disabled).toBe(true);
    const busy = chatMenuActions(host({ actionBusy: true }), true);
    expect(busy.find(({ id }) => id === "rename")?.disabled).toBe(false);
    expect(busy.find(({ id }) => id === "delete")?.disabled).toBe(true);
  });

  it("offers a subagent's tools, the way back and switching", () => {
    const nested = chatMenuActions(host({ subagent: subagent("root") }), false);
    expect(nested.map(({ id }) => id)).toEqual(["tools", "root", "workspace"]);
    expect(nested[0]?.disabled).toBe(true);
    expect(ids(host({ subagent: subagent(null) }))).toEqual([
      "tools",
      "workspace",
    ]);
    expect(
      chatMenuActions(host({ subagent: subagent(null) }), true)[0]?.disabled,
    ).toBe(false);
  });

  it("has nothing to change offline", () => {
    expect(ids(host({ offline: true }))).toEqual([]);
    expect(ids(host({ offline: true, subagent: subagent("root") }))).toEqual(
      [],
    );
  });
});

describe("runChatMenuAction", () => {
  it("opens the sheets of switching, tools and scheduling", () => {
    const chat = host();
    for (const id of ["workspace", "tools", "schedule"])
      runChatMenuAction(chat, id);
    expect(vi.mocked(chat.openSheet).mock.calls).toEqual([
      ["workspaces"],
      ["tools"],
      ["schedule-prompt"],
    ]);
  });

  it("renames the open session and deletes its conversation", () => {
    const chat = host();
    runChatMenuAction(chat, "rename");
    runChatMenuAction(chat, "delete");
    expect(chat.rename).toHaveBeenCalledWith(session);
    expect(chat.confirmDelete).toHaveBeenCalledWith(conversation);
    const empty = host({
      chat: { activeSession: null },
      activeConversation: null,
    });
    runChatMenuAction(empty, "rename");
    runChatMenuAction(empty, "delete");
    expect(empty.rename).not.toHaveBeenCalled();
    expect(empty.confirmDelete).not.toHaveBeenCalled();
  });

  it("goes back to the main chat of a nested subagent", () => {
    const nested = host({ subagent: subagent("root") });
    runChatMenuAction(nested, "root");
    expect(nested.openRelatedChat).toHaveBeenCalledWith("root");
    const direct = host({ subagent: subagent(null) });
    runChatMenuAction(direct, "root");
    expect(direct.openRelatedChat).not.toHaveBeenCalled();
  });

  it("ignores unknown actions, also inherited object keys", () => {
    const chat = host();
    expect(() => {
      runChatMenuAction(chat, "toString");
      runChatMenuAction(chat, "__proto__");
      runChatMenuAction(chat, "archive");
    }).not.toThrow();
    expect(chat.openSheet).not.toHaveBeenCalled();
  });
});

describe("conversationRowAction", () => {
  it("renames, marks read or confirms deleting a row", () => {
    const chat = {
      rename: vi.fn(),
      markConversation: vi.fn(() => Promise.resolve()),
      confirmDelete: vi.fn(),
    };
    const act = conversationRowAction(chat);
    act(conversation, "rename");
    act(conversation, "read");
    act(conversation, "delete");
    expect(chat.rename).toHaveBeenCalledWith(conversation);
    expect(chat.markConversation).toHaveBeenCalledWith(conversation);
    expect(chat.confirmDelete).toHaveBeenCalledWith(conversation);
  });
});
