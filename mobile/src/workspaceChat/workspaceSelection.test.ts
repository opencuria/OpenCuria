import { describe, expect, it } from "vitest";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import type { SavedChat } from "../offline/offlineStore";
import { buildConversation } from "./workspaceChat.fixtures";
import {
  firstTarget,
  latestSavedChat,
  nextWorkspace,
  savedChatRows,
  workspaceScopeKey,
} from "./workspaceSelection";

function row(
  sessionId: string,
  workspaceId: string,
  lastMessageAt = "2026-01-01T00:00:00Z",
): HarnessConversation {
  return buildConversation(sessionId, {
    workspace_id: workspaceId,
    last_message_at: lastMessageAt,
  });
}

function saved(
  sessionId: string,
  workspaceId: string,
  conversation: HarnessConversation | null = row(sessionId, workspaceId),
): SavedChat {
  return {
    sessionId,
    workspaceId,
    conversation,
    openedAt: "2026-01-01T00:00:00Z",
    savedAt: "2026-01-01T00:00:00Z",
  };
}

const stopped = buildWorkspace({ id: "stopped", status: "stopped" });
const busy = buildWorkspace({ id: "busy", has_active_session: true });
const idle = buildWorkspace({ id: "idle" });
const deleting = buildWorkspace({ id: "deleting", status: "deleting" });
// Shared by its owner for web previews only, which mobile does not show.
const previewed = buildWorkspace({ id: "previewed", access: "previews" });
const used = buildWorkspace({ id: "used", access: "use", status: "stopped" });

describe("nextWorkspace", () => {
  it("keeps the workspace shown, else picks an idle running one, else any listed", () => {
    expect(nextWorkspace([stopped, busy, idle], "busy", null)).toBe(busy);
    expect(nextWorkspace([stopped, busy, idle], "gone", null)).toBe(idle);
    expect(nextWorkspace([deleting, stopped], null, null)).toBe(stopped);
    expect(nextWorkspace([deleting], null, null)).toBeNull();
  });

  it("shows only the locked workspace, and none once it is on its way out", () => {
    expect(nextWorkspace([idle, stopped], "idle", "stopped")).toBe(stopped);
    expect(nextWorkspace([idle, deleting], null, "deleting")).toBeNull();
  });

  it("never shows a workspace shared for previews only", () => {
    expect(nextWorkspace([previewed, used], "previewed", null)).toBe(used);
    expect(nextWorkspace([previewed], null, null)).toBeNull();
    expect(nextWorkspace([previewed, idle], null, "previewed")).toBeNull();
  });
});

describe("firstTarget", () => {
  const rows = [
    row("old", "idle", "2026-01-01T00:00:00Z"),
    row("new", "idle", "2026-02-01T00:00:00Z"),
    row("other", "busy", "2026-03-01T00:00:00Z"),
  ];

  it("opens a new chat where it can start, else the workspace's chats", () => {
    const unlocked = { lockedWorkspaceId: null, initialSessionId: "old" };
    expect(firstTarget(idle, rows, unlocked)).toEqual({
      workspaceId: "idle",
      newChat: true,
    });
    expect(firstTarget(stopped, rows, unlocked)).toEqual({
      workspaceId: "stopped",
      newChat: false,
    });
  });

  it("opens the locked workspace's chat asked for, else its newest one", () => {
    expect(
      firstTarget(idle, rows, {
        lockedWorkspaceId: "idle",
        initialSessionId: "old",
      }),
    ).toEqual({ workspaceId: "idle", sessionId: "old" });
    expect(
      firstTarget(idle, rows, {
        lockedWorkspaceId: "idle",
        initialSessionId: "other",
      }),
    ).toEqual({ workspaceId: "idle", sessionId: "new" });
  });
});

describe("saved chats", () => {
  it("opens the latest listed chat, in the locked workspace when locked", () => {
    const chats = [
      saved("child", "w1", null),
      saved("a", "w1"),
      saved("b", "w2"),
    ];
    expect(latestSavedChat(chats, null)?.sessionId).toBe("a");
    expect(latestSavedChat(chats, "w2")?.sessionId).toBe("b");
    expect(latestSavedChat(chats, "w3")).toBeUndefined();
  });

  it("lists saved chats with the saved overview's fresher rows", () => {
    const fresh = { ...row("a", "w1"), title: "Renamed" };
    const rows = savedChatRows([saved("a", "w1"), saved("child", "w1", null)], {
      workspaces: [],
      conversations: [fresh],
      savedAt: "2026-01-02T00:00:00Z",
    });
    expect(rows.map((item) => item.title)).toEqual(["Renamed"]);
  });
});

describe("workspaceScopeKey", () => {
  it("follows every workspace, or only the locked one while it is listed", () => {
    expect(workspaceScopeKey([idle, busy], null)).toBe("busy\0idle");
    expect(workspaceScopeKey([idle, busy], "idle")).toBe("idle");
    expect(workspaceScopeKey([busy], "idle")).toBe("");
  });

  it("skips workspaces shared for previews only, whose events never come", () => {
    expect(workspaceScopeKey([previewed, used], null)).toBe("used");
    expect(workspaceScopeKey([previewed], "previewed")).toBe("");
  });
});
