import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { ConnectionError } from "@opencuria/client/connection";
import { buildScheduledMessage } from "@opencuria/chat-core/harness.fixtures";
import type {
  ScheduledTask,
  ScheduledTaskInput,
} from "@opencuria/chat-core/scheduledTasks";
import { buildScheduledTask } from "@opencuria/chat-core/scheduledTasks.fixtures";
import { ChatDraftStore } from "../chatDrafts";
import { ChatController } from "./chatController";
import {
  makeClient,
  message,
  openRoot,
  session,
  timeline,
} from "./chatController.fixtures";

const lost = () => new ConnectionError();
const sent = () => new ApiRequestError(409, "Sent.", "message_already_sent");
const NINE = new Date("2026-01-02T09:00:00.000Z");
const TEN = new Date("2026-01-02T10:00:00.000Z");

/** What a server keeps by the id the app gives each; its answers can get lost. */
function keeper<T>() {
  const rows = new Map<string, T>();
  let losesNext = false;
  return {
    rows,
    loseNextAnswer: () => {
      losesNext = true;
    },
    put: (id: string | null | undefined, row: T): Promise<T> => {
      rows.set(id ?? `nameless-${String(rows.size)}`, row);
      const isLost = losesNext;
      losesNext = false;
      return isLost ? Promise.reject(lost()) : Promise.resolve(row);
    },
  };
}

/** A server that keeps one scheduled message and task for each id. */
async function schedulingServer(knowsMessageIds = true) {
  const root = session("root");
  const { client } = makeClient([root]);
  const messages = keeper<ReturnType<typeof buildScheduledMessage>>();
  const tasks = keeper<ScheduledTask>();
  vi.mocked(client.harness.timeline).mockImplementation(() =>
    Promise.resolve({
      ...timeline(root),
      scheduled_messages: [...messages.rows.values()],
    }),
  );
  const schedule = vi.mocked(client.harness.scheduleMessage);
  schedule.mockImplementation((session_id, input) => {
    const { client_message_id: known, send_at } = input;
    const row = buildScheduledMessage({
      ...{ session_id, send_at, content: input.prompt.trim() },
      client_message_ids: known ? [known] : [],
    });
    return messages.put(known, { ...row, id: `row-${known ?? "nameless"}` });
  });
  const create = vi.fn((input: ScheduledTaskInput) =>
    tasks.put(
      input.client_message_id,
      buildScheduledTask({
        workspace_id: input.workspace_id,
        prompt: input.prompt.trim(),
        local_time: input.local_time ?? "",
      }),
    ),
  );
  Object.assign(client.scheduledTasks, { create });
  const { outbox } = new ChatDraftStore(null);
  const controller = new ChatController(client, {
    outbox: () => outbox,
    knowsMessageIds: () => Promise.resolve(knowsMessageIds),
  });
  await openRoot(controller);
  return { client, messages, tasks, schedule, create, controller, outbox };
}

let server: Awaited<ReturnType<typeof schedulingServer>>;
beforeEach(async () => {
  server = await schedulingServer();
  return () => {
    server.controller.dispose();
  };
});

describe("scheduling a message in an open chat", () => {
  it("shows it and keeps no text of it", async () => {
    const { controller, outbox, messages } = server;
    const onNoted = vi.fn();
    const skillIds = ["skill-1"];
    await controller.schedule(" Check CI ", NINE, { skillIds, onNoted });
    expect(onNoted).toHaveBeenCalledTimes(1);
    expect(controller.getSnapshot().scheduled).toEqual([
      ...messages.rows.values(),
    ]);
    expect(outbox.takeBack("root").text).toBe("");
  });

  it("schedules the same text once after a lost answer, at the time asked last", async () => {
    const { controller, outbox, messages } = server;
    messages.loseNextAnswer();
    await expect(
      controller.schedule("Check CI", NINE, { skillIds: ["skill-1"] }),
    ).rejects.toThrow(ConnectionError);
    expect(outbox.takeBack("root")).toEqual({
      ...{ text: "Check CI", skillIds: ["skill-1"], arrived: [] },
    });

    await controller.schedule("Check CI", TEN);
    expect([...messages.rows.values()]).toMatchObject([
      { content: "Check CI", send_at: TEN.toISOString() },
    ]);
    // The same words once more are another message.
    await controller.schedule("Check CI", TEN);
    expect(messages.rows.size).toBe(2);
  });

  it("takes the text out of the draft once the chat shows the message", async () => {
    const { controller, outbox, messages } = server;
    messages.loseNextAnswer();
    await expect(controller.schedule("Check CI", NINE)).rejects.toThrow(
      ConnectionError,
    );
    expect(outbox.takeBack("root").text).toBe("Check CI");
    await controller.refresh();
    expect(controller.getSnapshot().scheduled).toHaveLength(1);
    expect(outbox.takeBack("root").arrived).toEqual(["Check CI"]);
  });

  it("shows the chat when the message was sent since", async () => {
    const { client, controller, outbox, schedule } = server;
    schedule.mockRejectedValueOnce(sent());
    vi.mocked(client.harness.timeline).mockResolvedValueOnce(
      timeline(session("root"), [message("u1", "user", "Check CI")]),
    );
    await expect(controller.schedule("Check CI", NINE)).resolves.toBeNull();
    expect(controller.getSnapshot()).toMatchObject({
      messages: [{ content: "Check CI" }],
      scheduled: [],
    });
    expect(outbox.takeBack("root").text).toBe("");
  });

  it("passes a refusal on and gives the text back", async () => {
    const { controller, outbox, schedule } = server;
    schedule.mockRejectedValueOnce(
      new ApiRequestError(409, "full", "scheduled_messages_full"),
    );
    await expect(controller.schedule("Check CI", NINE)).rejects.toThrow("full");
    expect(controller.getSnapshot().scheduled).toEqual([]);
    expect(outbox.takeBack("root").text).toBe("Check CI");
    await expect(controller.schedule("  ", NINE)).rejects.toThrow("empty");
  });

  // LEGACY(server-without-version)
  it("gives a server before 1.0 no id, which it would not read", async () => {
    const { controller, schedule } = await schedulingServer(false);
    await controller.schedule("Check CI", NINE);
    expect(schedule.mock.lastCall?.[1]).not.toHaveProperty("client_message_id");
  });
});

describe("scheduling a new chat", () => {
  const input: ScheduledTaskInput = {
    name: "Check CI",
    workspace_id: "workspace-a",
    prompt: "Check CI\n",
    recurrence: "once",
    run_date: "2026-01-02",
    local_time: "09:00",
    timezone_name: "Europe/Berlin",
  };

  it("creates one task after a lost answer, at the time asked last", async () => {
    const { controller, tasks, outbox } = server;
    tasks.loseNextAnswer();
    const onNoted = vi.fn();
    await expect(controller.scheduleChat(input, onNoted)).rejects.toThrow(
      ConnectionError,
    );
    expect(onNoted).toHaveBeenCalledTimes(1);
    expect(outbox.takeBack("new:workspace-a").text).toBe("Check CI");
    await expect(
      controller.scheduleChat({ ...input, local_time: "10:30" }),
    ).resolves.toMatchObject({ local_time: "10:30" });
    expect(tasks.rows.size).toBe(1);
    expect(outbox.takeBack("new:workspace-a").text).toBe("");
  });

  it("creates none when an earlier try started the chat", async () => {
    const { controller, create, tasks } = server;
    create.mockRejectedValueOnce(sent());
    await expect(controller.scheduleChat(input)).resolves.toBeNull();
    expect(tasks.rows.size).toBe(0);
  });
});
