import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { ConnectionError } from "@opencuria/client/connection";
import { ChatDraftStore } from "../chatDrafts";
import { MessageWaits } from "../messageOutbox";
import { ChatController } from "./chatController";
import {
  message,
  session,
  timeline,
  timelineKept,
  makeClient,
  openRoot,
} from "./chatController.fixtures";
import { buildScheduledMessage } from "@opencuria/chat-core/harness.fixtures";

describe("ChatController steering and scheduled messages", () => {
  it("queues a steer for the running turn and keeps socket snapshots authoritative", async () => {
    const root = session("root", { status: "busy" });
    const { client, realtime } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);

    await controller.steer("Use pnpm", {
      model: "model-v1",
      skillIds: ["skill-1"],
    });

    expect(client.harness.steer).toHaveBeenCalledWith("root", {
      prompt: "Use pnpm",
      client_message_id: expect.any(String) as string,
      skill_ids: ["skill-1"],
    });
    expect(controller.getSnapshot().steers).toMatchObject([
      { id: "steer-Use pnpm", skill_ids: ["skill-1"] },
    ]);
    realtime.emit("harness.steer_queue", {
      workspace_id: "workspace-a",
      session_id: "root",
      steers: [],
    });
    expect(controller.getSnapshot().steers).toEqual([]);
    realtime.emit("harness.steer_queue", {
      workspace_id: "workspace-b",
      session_id: "root",
      steers: [
        { id: "foreign", content: "x", skill_ids: [], created_at: "now" },
      ],
    });
    expect(controller.getSnapshot().steers).toEqual([]);
    controller.dispose();
  });

  it("sends a regular turn when the run ended before the steer arrived", async () => {
    const root = session("root", { status: "busy" });
    const { client } = makeClient([root]);
    vi.mocked(client.harness.steer).mockRejectedValueOnce(
      new ApiRequestError(409, "ended", "no_active_run"),
    );
    const controller = new ChatController(client);
    await openRoot(controller);

    await controller.steer("Also add tests", {
      model: "model-v2",
      skillIds: ["skill-1"],
    });

    expect(client.harness.send).toHaveBeenCalledWith(
      "root",
      expect.objectContaining({
        prompt: "Also add tests",
        model: "model-v2",
        skill_ids: ["skill-1"],
      }),
    );
    // Still the same message: a steer that did join is not run again.
    const [, steered] = vi.mocked(client.harness.steer).mock.lastCall ?? [];
    const [, sent] = vi.mocked(client.harness.send).mock.lastCall ?? [];
    expect(sent?.client_message_id).toBe(steered?.client_message_id);
    controller.dispose();
  });

  it("shows a steer the server took as a regular message before", async () => {
    const root = session("root", { status: "busy" });
    const { client } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    vi.mocked(client.harness.steer).mockRejectedValueOnce(
      new ApiRequestError(409, "known", "message_already_sent"),
    );
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [message("u1", "user", "Use pnpm")]),
    );

    await controller.steer("Use pnpm");

    expect(client.harness.send).not.toHaveBeenCalled();
    expect(controller.getSnapshot()).toMatchObject({
      steers: [],
      messages: [{ id: "u1" }],
    });
    controller.dispose();
  });

  it("does not repeat a steer to a server that would run it twice", async () => {
    const root = session("root", { status: "busy" });
    const { client } = makeClient([root]);
    const controller = new ChatController(client, {
      knowsMessageIds: () => Promise.resolve(false),
    });
    await openRoot(controller);
    await controller.steer("Use pnpm");
    expect(client.harness.steer).toHaveBeenCalledWith("root", {
      prompt: "Use pnpm",
      skill_ids: [],
    });
    controller.dispose();
  });

  it("sends what an earlier start of the app left on its way", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    const { outbox } = new ChatDraftStore(null);
    const first = new ChatController(client, { outbox: () => outbox });
    await openRoot(first);
    // Signed out before the server answered.
    vi.mocked(client.harness.send).mockImplementationOnce(() => {
      first.dispose();
      return Promise.reject(new ConnectionError());
    });
    await expect(first.send("Go on")).rejects.toBeInstanceOf(MessageWaits);
    const [, lost] = vi.mocked(client.harness.send).mock.lastCall ?? [];

    const next = new ChatController(client, { outbox: () => outbox });
    const onFailed = vi.fn();
    await next.resumeMessages(onFailed);
    expect(client.harness.send).toHaveBeenLastCalledWith("root", lost);
    expect(onFailed).not.toHaveBeenCalled();
    expect(outbox.takeBack("root").text).toBe("");
    next.dispose();
  });

  it("hydrates scheduled messages from the timeline and follows snapshots", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    const later = buildScheduledMessage({
      id: "s-2",
      session_id: "root",
      content: "Later",
      send_at: "2026-01-03T09:00:00.000Z",
      created_at: "2026-01-01T00:00:00.000Z",
    });
    vi.mocked(client.harness.timeline).mockResolvedValueOnce({
      ...timeline(root),
      scheduled_messages: [later],
    });
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(controller.getSnapshot().scheduled).toEqual([later]);

    const sendAt = new Date("2026-01-02T09:00:00.000Z");
    await controller.schedule("Check CI", sendAt, { model: "model-v1" });
    expect(client.harness.scheduleMessage).toHaveBeenCalledWith(
      "root",
      expect.objectContaining({
        prompt: "Check CI",
        send_at: sendAt.toISOString(),
        model: "model-v1",
      }),
    );
    // Earliest first, whatever order the messages arrived in.
    expect(controller.getSnapshot().scheduled.map((row) => row.id)).toEqual([
      "scheduled-1",
      "s-2",
    ]);
    realtime.emit("harness.scheduled_messages", {
      workspace_id: "workspace-a",
      session_id: "root",
      messages: [{ ...later, status: "failed", error: "Workspace stopped" }],
    });
    expect(controller.getSnapshot().scheduled).toEqual([
      { ...later, status: "failed", error: "Workspace stopped" },
    ]);

    await controller.sendScheduledNow("s-3");
    expect(client.harness.sendScheduledMessage).toHaveBeenCalledWith(
      "root",
      "s-3",
    );
    controller.dispose();
  });

  it("loads the user message of a run this client did not start", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    vi.mocked(client.harness.timeline).mockClear();

    realtime.emit("harness.session_status", {
      workspace_id: "workspace-a",
      session_id: "root",
      status: "busy",
      message_id: "assistant-9",
      user_message_id: "user-9",
    });

    await vi.waitFor(() => {
      expect(timelineKept(client, "root")).toBe(true);
    });
    controller.dispose();
  });
});
