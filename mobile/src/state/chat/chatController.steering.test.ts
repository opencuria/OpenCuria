import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { ChatController } from "./chatController";
import {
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
    controller.dispose();
  });

  it("returns undelivered steers on stop and drops withdrawn ones", async () => {
    const root = session("root", { status: "busy" });
    const { client, realtime } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    const steers = [
      { id: "a", content: "First", skill_ids: [], created_at: "now" },
      { id: "b", content: "Second", skill_ids: ["skill-2"], created_at: "now" },
    ];
    realtime.emit("harness.steer_queue", {
      workspace_id: "workspace-a",
      session_id: "root",
      steers,
    });

    expect(await controller.withdrawSteer("a")).toMatchObject({
      content: "withdrawn text",
      skill_ids: ["skill-1"],
    });
    expect(controller.getSnapshot().steers.map((steer) => steer.id)).toEqual([
      "b",
    ]);
    expect(await controller.stop()).toEqual([steers[1]]);
    expect(client.harness.abort).toHaveBeenCalledWith("root");
    expect(controller.getSnapshot().steers).toEqual([]);
    controller.dispose();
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

    vi.mocked(client.harness.withdrawScheduledMessage).mockRejectedValueOnce(
      new ApiRequestError(404, "gone", "not_found"),
    );
    expect(await controller.withdrawScheduled("s-2")).toBeNull();
    expect(controller.getSnapshot().scheduled).toEqual([]);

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
