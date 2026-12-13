import { describe, expect, it, vi } from "vitest";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import type { DraftFollowRule } from "../state/useChatDraft";
import { buildConversation } from "./workspaceChat.fixtures";
import {
  chatNavigationActions,
  type NavigationActionInput,
} from "./chatNavigationActions";
import { ChatNavigator } from "./chatNavigator";

const ready = buildWorkspace({ id: "w1", status: "running" });
const other = buildWorkspace({ id: "w2", status: "running" });
const stopped = buildWorkspace({ id: "w3", status: "stopped" });

function setup(overrides: Partial<NavigationActionInput> = {}) {
  const navigator = new ChatNavigator();
  const follows: (DraftFollowRule | null)[] = [];
  const input: NavigationActionInput = {
    navigator,
    workspaceId: "w1",
    workspaces: [ready, other, stopped],
    workspace: ready,
    ready: true,
    followDraft: (rule) => {
      follows.push(rule);
      return () => undefined;
    },
    endEdit: vi.fn(),
    setAttachments: vi.fn(),
    setSheet: vi.fn(),
    setSkillIds: vi.fn(),
    setError: vi.fn(),
    carrySelection: vi.fn(),
    onNavigationRequest: vi.fn(),
    ...overrides,
  };
  const target = () => {
    const { navigation } = navigator.getSnapshot();
    if (!navigation) return null;
    return Object.fromEntries(
      Object.entries(navigation).filter(([key]) => key !== "revision"),
    );
  };
  return { input, actions: chatNavigationActions(input), follows, target };
}

describe("chatNavigationActions", () => {
  it("navigates with the next chat's own draft and ends a prompt edit", () => {
    const { input, actions, follows, target } = setup();
    actions.requestNavigation("w2", { sessionId: "s1" });
    expect(target()).toEqual({ workspaceId: "w2", sessionId: "s1" });
    expect(follows).toEqual([null]);
    expect(input.endEdit).toHaveBeenCalled();
    expect(input.onNavigationRequest).toHaveBeenCalledWith(
      expect.objectContaining({
        workspaceId: "w2",
        sessionId: "s1",
        revision: 1,
      }),
    );
  });

  it("opens a list's chat without the sheet and attachments", () => {
    const { input, actions, target } = setup();
    actions.openConversation(buildConversation("s7", { workspace_id: "w2" }));
    expect(target()).toEqual({ workspaceId: "w2", sessionId: "s7" });
    expect(input.setAttachments).toHaveBeenCalledWith([]);
    expect(input.setSheet).toHaveBeenCalledWith(null);
  });

  it("opens a new chat in a chosen workspace when it is ready for one", () => {
    const { input, actions, target } = setup();
    actions.chooseWorkspace(other);
    expect(target()).toEqual({ workspaceId: "w2", newChat: true });
    expect(input.setSkillIds).toHaveBeenCalledWith([]);
    expect(input.setError).toHaveBeenCalledWith(null);
    actions.openWorkspace(stopped);
    expect(target()).toEqual({ workspaceId: "w3", newChat: false });
  });

  it("moves a new chat with its selection, following its draft there", () => {
    const { input, actions, follows, target } = setup();
    actions.moveNewChat("w2");
    expect(input.carrySelection).toHaveBeenCalled();
    expect(target()).toEqual({ workspaceId: "w2", newChat: true });
    const rule = follows.at(-1);
    if (!rule) throw new Error("No follow rule.");
    expect(rule({ workspaceId: "w1" }, { workspaceId: "w2" })).toBe(true);
    expect(rule({ workspaceId: "w1" }, { workspaceId: "w3" })).toBe(false);
    expect(
      rule({ workspaceId: "w1", sessionId: "s1" }, { workspaceId: "w2" }),
    ).toBe(false);
    expect(
      rule({ workspaceId: "w1" }, { workspaceId: "w2", sessionId: "s2" }),
    ).toBe(false);
  });

  it("does not move a new chat to an unknown or the same workspace", () => {
    const { input, actions, target } = setup();
    actions.moveNewChat("w1");
    actions.moveNewChat("missing");
    expect(target()).toBeNull();
    expect(input.carrySelection).not.toHaveBeenCalled();
  });

  it("starts a new chat only in a ready workspace", () => {
    const { input, actions, target } = setup();
    actions.newChat();
    expect(target()).toEqual({ workspaceId: "w1", newChat: true });
    expect(input.setSheet).toHaveBeenCalledWith(null);
    const notReady = setup({ ready: false });
    notReady.actions.newChat();
    expect(notReady.target()).toBeNull();
    const none = setup({ workspace: null });
    none.actions.newChat();
    expect(none.target()).toBeNull();
  });

  it("opens a related chat in the workspace on screen", () => {
    const { actions, target } = setup();
    actions.openRelatedChat("parent");
    expect(target()).toEqual({ workspaceId: "w1", sessionId: "parent" });
    const nowhere = setup({ workspaceId: null });
    nowhere.actions.openRelatedChat("parent");
    expect(nowhere.target()).toBeNull();
  });
});
