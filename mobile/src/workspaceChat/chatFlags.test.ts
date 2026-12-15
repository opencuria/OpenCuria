import { describe, expect, it } from "vitest";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import { EMPTY_CHAT } from "../state/chat/chatSnapshot";
import { chatFlags, type ChatFlagInput } from "./chatFlags";

const workspace = buildWorkspace({ id: "w1" });
const navigation = {
  workspaceId: "w1",
  navigation: { workspaceId: "w1", revision: 2, newChat: true },
  completedRevision: 2,
};

function flags(change: Partial<ChatFlagInput> = {}) {
  return chatFlags({
    chat: { ...EMPTY_CHAT, workspaceId: "w1" },
    navigation,
    offline: false,
    workspaces: [workspace],
    workspace,
    lockedWorkspaceId: null,
    loading: false,
    workspacesError: null,
    harness: "native",
    model: "fast",
    ...change,
  });
}

describe("chatFlags", () => {
  it("takes messages once the latest navigation's chat is on screen", () => {
    expect(flags()).toMatchObject({
      navigationReady: true,
      ready: true,
      chatUnavailable: false,
      missingModel: false,
      needsSetup: false,
      steering: false,
      isTransitioning: false,
    });
    expect(
      flags({ navigation: { ...navigation, completedRevision: 1 } }),
    ).toMatchObject({ navigationReady: false, chatUnavailable: true });
    expect(
      flags({ chat: { ...EMPTY_CHAT, workspaceId: "w1", loading: true } }),
    ).toMatchObject({ navigationReady: false });
  });

  it("never sends offline, into a busy workspace or a subtask", () => {
    expect(flags({ offline: true })).toMatchObject({
      ready: false,
      chatUnavailable: true,
    });
    const operating = buildWorkspace({
      id: "w1",
      active_operation: "capturing_image",
    });
    expect(flags({ workspace: operating })).toMatchObject({
      ready: false,
      isTransitioning: true,
    });
    const subtask = buildHarnessSession({ id: "s2", parent_id: "s1" });
    expect(
      flags({
        chat: {
          ...EMPTY_CHAT,
          workspaceId: "w1",
          activeSessionId: "s2",
          activeSession: subtask,
        },
      }),
    ).toMatchObject({ activeIsSubtask: true, chatUnavailable: true });
  });

  it("steers a running agent and asks for a model in a new native chat", () => {
    const running = buildHarnessSession({ id: "s1", status: "busy" });
    const chat = {
      ...EMPTY_CHAT,
      workspaceId: "w1",
      activeSessionId: "s1",
      activeSession: running,
    };
    expect(flags({ chat }).steering).toBe(true);
    expect(flags({ model: "" }).missingModel).toBe(true);
    expect(flags({ model: "", harness: "claude" }).missingModel).toBe(false);
    expect(flags({ model: "", chat }).missingModel).toBe(false);
  });

  it("guides the first run only when no workspace is listed", () => {
    const gone = buildWorkspace({ id: "w1", status: "deleted" });
    expect(flags({ workspaces: [gone] }).needsSetup).toBe(true);
    expect(flags({ workspaces: [] }).needsSetup).toBe(true);
    // A workspace shared for previews only takes no chats.
    const previewed = buildWorkspace({ id: "w2", access: "previews" });
    expect(flags({ workspaces: [previewed] }).needsSetup).toBe(true);
    expect(
      flags({ workspaces: [{ ...previewed, access: "use" }] }).needsSetup,
    ).toBe(false);
    expect(flags({ workspaces: [], loading: true }).needsSetup).toBe(false);
    expect(flags({ workspaces: [], workspacesError: "x" }).needsSetup).toBe(
      false,
    );
    expect(flags({ workspaces: [], lockedWorkspaceId: "w1" }).needsSetup).toBe(
      false,
    );
  });
});
