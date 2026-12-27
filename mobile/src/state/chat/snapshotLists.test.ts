import { describe, expect, it } from "vitest";
import type {
  HarnessPermissionRequest,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import { session } from "./chatController.fixtures";
import { SnapshotLists } from "./snapshotLists";

describe("SnapshotLists", () => {
  it("shows a session in the lineage by its copy in the list", () => {
    const root = session("root");
    const lists = new SnapshotLists();
    const [copy] = lists.sessions.of([root, session("other")]);
    expect(lists.lineage.of([root])[0]).toBe(copy);
  });

  it("copies queued steers and permission requests", () => {
    const steer: HarnessSteer = {
      id: "s1",
      content: "Faster",
      skill_ids: ["terse"],
      client_message_ids: [],
      created_at: "2026-01-01T00:00:00Z",
    };
    const permission: HarnessPermissionRequest = {
      request_id: "p1",
      session_id: "root",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "ls",
      title: "List files",
      status: "pending",
    };
    const lists = new SnapshotLists();
    const [steerCopy] = lists.steers.of([steer]);
    const [permissionCopy] = lists.permissions.of([permission]);
    expect(steerCopy).toEqual(steer);
    expect(steerCopy).not.toBe(steer);
    expect(permissionCopy).toEqual(permission);
    expect(permissionCopy).not.toBe(permission);
    expect(Object.isFrozen(steer) || Object.isFrozen(permission)).toBe(false);
  });
});
