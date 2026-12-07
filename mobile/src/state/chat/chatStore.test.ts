import { describe, expect, it, vi } from "vitest";
import type { HarnessPermissionRequest } from "@opencuria/chat-core/harness";
import { ChatController } from "./chatController";
import type { ChatStore } from "./chatStore";
import {
  deferred,
  session,
  timeline,
  makeClient,
  openRoot,
} from "./chatController.fixtures";
import type { HarnessTimeline } from "@opencuria/client/types/harness";

describe("ChatStore", () => {
  it("keeps gated lineages and busy chats cached while evicting idle chats", async () => {
    const root = session("root");
    const child = session("child", { parent_id: "root" });
    const idle = ["s1", "s2", "s3", "s4", "s5", "s6"].map((id) => session(id));
    const { client, rows } = makeClient([
      root,
      child,
      session("busy", { status: "busy" }),
      ...idle,
    ]);
    const permission: HarnessPermissionRequest = {
      request_id: "gate-1",
      session_id: "child",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "ls",
      title: "List files",
      status: "pending",
    };
    vi.mocked(client.harness.timeline).mockImplementation((id) =>
      Promise.resolve(
        timeline(
          rows.get(id) ?? session(id),
          [],
          id === "child" ? [permission] : [],
        ),
      ),
    );
    const controller = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    for (const id of ["root", "busy", ...idle.map((row) => row.id)]) {
      await controller.openSession(id);
    }
    // Opening reports `loading` synchronously only for an evicted transcript.
    const cached = async (id: string): Promise<boolean> => {
      const opening = controller.openSession(id);
      const hit = !controller.getSnapshot().loading;
      await opening;
      return hit;
    };

    expect(await cached("root")).toBe(true);
    expect(await cached("busy")).toBe(true);
    expect(await cached("s1")).toBe(false);
    controller.dispose();
  });

  it("shows the gates of subtasks from the chat's own response", async () => {
    const root = session("root");
    const child = session("child", {
      parent_id: "root",
      agent_name: "explore",
    });
    const permission: HarnessPermissionRequest = {
      request_id: "gate-1",
      session_id: "child",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "rm -rf /tmp",
      title: "Clean temporary files",
      status: "pending",
    };
    const { client } = makeClient([root, child]);
    const release = deferred<HarnessTimeline>();
    vi.mocked(client.harness.timeline).mockImplementation((id) =>
      Promise.resolve(
        id === "root" ? timeline(root, [], [permission]) : release.promise,
      ),
    );
    const controller = new ChatController(client);
    await openRoot(controller);

    // The subtask's own transcript is still on its way.
    expect(controller.getSnapshot()).toMatchObject({
      loading: false,
      permissions: [
        expect.objectContaining({
          request_id: "gate-1",
          agent_name: "explore",
        }),
      ],
    });
    release.resolve(timeline(child));
    controller.dispose();
  });

  it("publishes stable snapshots to subscribers until they unsubscribe", async () => {
    const { client, realtime } = makeClient([session("root")]);
    realtime.isConnected = true;
    const controller = new ChatController(client);
    const store: ChatStore = controller;
    const first = store.getSnapshot();
    expect(store.getSnapshot()).toBe(first);
    expect(first).toMatchObject({ connected: true, messages: [] });
    const listener = vi.fn();
    const unsubscribe = store.subscribe(listener);
    await openRoot(controller);
    expect(listener).toHaveBeenCalled();
    expect(store.getSnapshot()).not.toBe(first);
    unsubscribe();
    unsubscribe();
    listener.mockClear();
    realtime.emit("harness.session_status", {
      session_id: "root",
      workspace_id: "workspace-a",
      status: "busy",
    });
    expect(listener).not.toHaveBeenCalled();
    store.dispose();
  });

  it("hides a failure until the next one and stops publishing once disposed", async () => {
    const { client, realtime } = makeClient([]);
    vi.mocked(client.harness.listSessions).mockRejectedValueOnce(
      new Error("Server down"),
    );
    const controller = new ChatController(client);
    const store: ChatStore = controller;
    await expect(controller.openWorkspace("workspace-a")).rejects.toThrow(
      "Server down",
    );
    expect(store.getSnapshot().error).toBe("Server down");
    const listener = vi.fn();
    store.subscribe(listener);
    store.dismissError();
    expect(store.getSnapshot().error).toBeNull();
    expect(listener).toHaveBeenCalledTimes(1);
    store.dismissError();
    expect(listener).toHaveBeenCalledTimes(1);

    const detached = vi.fn();
    store.dispose();
    store.dispose();
    expect(realtime.releases).toHaveBeenCalledTimes(1);
    expect(store.subscribe(detached)).toBeInstanceOf(Function);
    const after = store.getSnapshot();
    realtime.emit("harness.session_status", {
      session_id: "root",
      workspace_id: "workspace-a",
      status: "busy",
    });
    expect(store.getSnapshot()).toBe(after);
    expect(detached).not.toHaveBeenCalled();
    expect(() => controller.send("hi")).toThrow(
      "Chat controller has been disposed",
    );
  });
});
