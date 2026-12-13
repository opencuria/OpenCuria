import { describe, expect, it, vi } from "vitest";
import { ChatController } from "./chatController";
import type { ChatSync } from "./chatSync";
import { session, makeClient, openRoot } from "./chatController.fixtures";

describe("ChatSync", () => {
  it("does not mark manual-unread sessions as read when opened", async () => {
    const root = session("root", { manual_unread: true, unread: true });
    const { client } = makeClient([root]);
    const controller: ChatSync = new ChatController(client);
    await openRoot(controller);
    expect(client.harness.markRead).not.toHaveBeenCalled();
    controller.dispose();
  });

  it("marks the open chat read when a reconnect finds its run finished meanwhile", async () => {
    const { client, realtime, rows } = makeClient([
      session("root", { status: "busy" }),
    ]);
    const controller: ChatSync = new ChatController(client);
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
    const controller: ChatSync = new ChatController(client, {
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
    const controller: ChatSync = new ChatController(client);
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

  it("shows a manual unread marker at once and puts the old one back on failure", async () => {
    const { client, rows } = makeClient([session("root")]);
    const controller: ChatSync = new ChatController(client);
    await openRoot(controller);
    const unread = () =>
      controller.getSnapshot().sessions.find((row) => row.id === "root");
    let fail: (error: Error) => void = () => undefined;
    vi.mocked(client.harness.markUnread).mockReturnValueOnce(
      new Promise((_resolve, reject) => {
        fail = reject;
      }),
    );
    const marking = controller.markUnread();
    const again = controller.markUnread();
    expect(unread()).toMatchObject({ unread: true, manual_unread: true });
    fail(new Error("offline"));
    await expect(marking).rejects.toThrow("offline");
    await expect(again).rejects.toThrow("offline");
    expect(unread()).toMatchObject({ unread: false, manual_unread: false });
    expect(client.harness.markUnread).toHaveBeenCalledTimes(1);
    rows.set("root", { ...session("root"), manual_unread: true });
    await controller.markUnread("root");
    expect(client.harness.markUnread).toHaveBeenCalledTimes(2);
    controller.dispose();
  });

  it("clears a manual unread marker only when forced", async () => {
    const root = session("root", { manual_unread: true, unread: true });
    const { client } = makeClient([root]);
    const controller: ChatSync = new ChatController(client);
    await openRoot(controller);
    await controller.markRead("root");
    expect(client.harness.markRead).not.toHaveBeenCalled();
    await controller.markRead("root", true);
    expect(client.harness.markRead).toHaveBeenCalledWith("root");
    expect(
      controller.getSnapshot().sessions.find((row) => row.id === "root"),
    ).toMatchObject({ unread: false, manual_unread: false });
    controller.dispose();
  });
});
