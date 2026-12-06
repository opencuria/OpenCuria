import { describe, expect, it, vi } from "vitest";
import { ChatController } from "./chatController";
import { session, makeClient, openRoot } from "./chatController.fixtures";

describe("ChatController", () => {
  it("does not mark manual-unread sessions as read when opened", async () => {
    const root = session("root", { manual_unread: true, unread: true });
    const { client } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(client.harness.markRead).not.toHaveBeenCalled();
    controller.dispose();
  });

  it("marks the open chat read when a reconnect finds its run finished meanwhile", async () => {
    const { client, realtime, rows } = makeClient([
      session("root", { status: "busy" }),
    ]);
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(client.harness.markRead).not.toHaveBeenCalled();

    // The run finished while the app was in the background.
    rows.set("root", session("root", { status: "idle", unread: true }));
    expect(realtime.reconnect).not.toBeNull();
    realtime.reconnect?.();
    await vi.waitFor(() => {
      expect(client.harness.markRead).toHaveBeenCalledWith("root");
    });
    expect(controller.getSnapshot().sessions[0]).toMatchObject({
      status: "idle",
      unread: false,
    });
    controller.dispose();
  });

  it("leaves a run that finished in the background unread until the app is shown", async () => {
    let visible = true;
    const { client, realtime, rows } = makeClient([
      session("root", { status: "busy" }),
    ]);
    const controller = new ChatController(client, {
      isVisible: () => visible,
    });
    await openRoot(controller);

    visible = false;
    realtime.emit("harness.session_status", {
      workspace_id: "workspace-a",
      session_id: "root",
      status: "idle",
    });
    await vi.waitFor(() => {
      expect(controller.getSnapshot().sessions[0]).toMatchObject({
        status: "idle",
        unread: true,
      });
    });
    expect(client.harness.markRead).not.toHaveBeenCalled();

    // Back in the foreground, the refresh reads the chat on screen.
    visible = true;
    rows.set("root", session("root", { status: "idle", unread: true }));
    await controller.refresh();
    await vi.waitFor(() => {
      expect(client.harness.markRead).toHaveBeenCalledWith("root");
    });
    controller.dispose();
  });

  it("keeps a manual-unread marker when a refresh reconciles the open chat", async () => {
    const { client, rows } = makeClient([session("root", { status: "busy" })]);
    const controller = new ChatController(client);
    await openRoot(controller);

    rows.set(
      "root",
      session("root", { status: "idle", unread: true, manual_unread: true }),
    );
    await controller.refresh();
    expect(client.harness.markRead).not.toHaveBeenCalled();
    expect(controller.getSnapshot().sessions[0]?.unread).toBe(true);
    controller.dispose();
  });
});
