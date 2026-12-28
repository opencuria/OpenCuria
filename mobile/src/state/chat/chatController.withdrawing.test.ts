import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { ConnectionError } from "@opencuria/client/connection";
import type {
  HarnessMessage,
  HarnessPart,
  HarnessSession,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import { buildScheduledMessage } from "@opencuria/chat-core/harness.fixtures";
import { ChatDraftStore } from "../chatDrafts";
import { ChatController } from "./chatController";
import {
  deferred,
  makeClient,
  message,
  openRoot,
  session,
  timeline,
} from "./chatController.fixtures";

const QUEUED_AT = "2026-01-01T10:00:00.000Z";
const first: Required<HarnessSteer> = {
  ...{ id: "a", content: "First", skill_ids: [], created_at: QUEUED_AT },
  client_message_ids: ["m-a"],
};
const second: Required<HarnessSteer> = {
  ...{ id: "b", content: "Second", skill_ids: ["s2"], created_at: QUEUED_AT },
  client_message_ids: ["m-b"],
};
const later = buildScheduledMessage({
  id: "later",
  session_id: "root",
  content: "Check CI",
  send_at: "2026-01-02T09:00:00.000Z",
  created_at: QUEUED_AT,
});

const lost = () => new ConnectionError();
const gone = () => new ApiRequestError(404, "gone", "not_found");

/** The answer of a run that took the steer `id`. */
function answerWith(id: string, output: string): HarnessMessage {
  const part: HarnessPart = {
    ...{ id, session_id: "root", type: "steer", state: "completed", output },
    ...{ title: "", input: {}, meta: { steer_id: id } },
  };
  return { ...message("a1", "assistant", ""), parts: [part] };
}

/** The chat "root" with a queue, and what the server says about it from now on. */
async function openQueue() {
  const root = session("root", { status: "busy" });
  const { client, realtime, rows } = makeClient([root, session("other")]);
  const { outbox } = new ChatDraftStore(null);
  const controller = new ChatController(client, { outbox: () => outbox });
  const has = (
    queue: { steers?: HarnessSteer[]; scheduled?: (typeof later)[] },
    messages: HarnessMessage[] = [],
  ) => {
    vi.mocked(client.harness.timeline).mockImplementation((id) =>
      Promise.resolve({
        ...timeline(rows.get(id) ?? root, id === "root" ? messages : []),
        steers: id === "root" ? (queue.steers ?? []) : [],
        scheduled_messages: id === "root" ? (queue.scheduled ?? []) : [],
      }),
    );
  };
  const publishSteers = (steers: HarnessSteer[]) => {
    realtime.emit("harness.steer_queue", {
      ...{ workspace_id: "workspace-a", session_id: "root", steers },
    });
  };
  has({ steers: [first, second], scheduled: [later] });
  await openRoot(controller);
  return { client, controller, outbox, has, publishSteers };
}

let chat: Awaited<ReturnType<typeof openQueue>>;
beforeEach(async () => {
  chat = await openQueue();
  return () => {
    chat.controller.dispose();
  };
});

describe("stopping a run", () => {
  it("gives back what the run had not taken, with its skills", async () => {
    const { client, controller, outbox, has } = chat;
    has({}, [answerWith("a", "First")]);
    await controller.stop();
    expect(client.harness.abort).toHaveBeenCalledWith("root");
    expect(controller.getSnapshot().steers).toEqual([]);
    expect(outbox.takeBack("root")).toEqual({
      text: "Second",
      skillIds: ["s2"],
      arrived: [],
    });
  });

  it("gives the texts back once the server is there again after a lost answer", async () => {
    const { client, controller, outbox, has } = chat;
    vi.mocked(client.harness.abort).mockRejectedValueOnce(lost());
    vi.mocked(client.harness.timeline).mockRejectedValue(lost());
    await expect(controller.stop()).rejects.toThrow(ConnectionError);
    expect(controller.getSnapshot().error).toMatch(/did not answer/);
    expect(outbox.takeBack("root").text).toBe("");

    has({});
    await controller.refresh();
    expect(controller.getSnapshot().steers).toEqual([]);
    expect(outbox.takeBack("root").text).toBe("First\n\nSecond");
  });

  it("leaves the queue as it is when the server never got the request", async () => {
    const { client, controller, outbox, publishSteers, has } = chat;
    vi.mocked(client.harness.abort).mockRejectedValueOnce(lost());
    await expect(controller.stop()).rejects.toThrow(ConnectionError);
    await controller.refresh();
    expect(controller.getSnapshot().steers).toEqual([first, second]);
    expect(outbox.takeBack("root").text).toBe("");

    // The run goes on and takes one, the other starts the next run.
    has({}, [
      answerWith("a", "First"),
      { ...message("u2", "user", "Second"), client_message_ids: ["m-b"] },
    ]);
    publishSteers([]);
    await controller.refresh();
    expect(outbox.takeBack("root").text).toBe("");
  });

  it("keeps the texts for their chat when the user is in another one", async () => {
    const { client, controller, outbox, has } = chat;
    const stopped = deferred<HarnessSession>();
    vi.mocked(client.harness.abort).mockReturnValueOnce(stopped.promise);
    const stopping = controller.stop();
    await controller.openSession("other");
    has({});
    stopped.resolve(session("root"));
    await stopping;
    expect(outbox.takeBack("other").text).toBe("");
    expect(outbox.takeBack("root").text).toBe("");

    await controller.openSession("root");
    expect(outbox.takeBack("root").text).toBe("First\n\nSecond");
  });

  it("gives the texts back when the app closes the chat before it knows", async () => {
    const { client, controller, outbox } = chat;
    vi.mocked(client.harness.abort).mockImplementationOnce(() => {
      controller.dispose();
      return Promise.reject(lost());
    });
    await expect(controller.stop()).rejects.toThrow(ConnectionError);
    expect(outbox.takeBack("root").text).toBe("First\n\nSecond");
  });

  it("does nothing without an open chat", async () => {
    const { client, controller } = chat;
    await controller.newChat("workspace-a");
    await controller.stop();
    expect(client.harness.abort).not.toHaveBeenCalled();
  });
});

describe("stopping a run while a message for it is on its way", () => {
  function steerOnItsWay() {
    const answer = deferred<Required<HarnessSteer>>();
    vi.mocked(chat.client.harness.steer).mockReturnValueOnce(answer.promise);
    return { answer, sent: chat.controller.steer("Use pnpm") };
  }

  it("starts no run with it when the stop was first", async () => {
    const { client, controller, outbox, has } = chat;
    const { answer, sent } = steerOnItsWay();
    has({}, [answerWith("a", "First"), answerWith("b", "Second")]);
    await controller.stop();
    answer.reject(new ApiRequestError(409, "ended", "no_active_run"));
    await expect(sent).rejects.toMatchObject({ code: "no_active_run" });
    expect(client.harness.send).not.toHaveBeenCalled();
    expect(outbox.takeBack("root").text).toBe("Use pnpm");
  });

  it("gives it back when the stop dropped it from the queue", async () => {
    const { controller, outbox, has } = chat;
    const { answer, sent } = steerOnItsWay();
    has({}, [answerWith("a", "First"), answerWith("b", "Second")]);
    await controller.stop();
    answer.resolve({
      ...first,
      id: "c",
      content: "Use pnpm",
      client_message_ids: ["m-c"],
    });
    await sent;
    await vi.waitFor(() => {
      expect(outbox.takeBack("root").text).toBe("Use pnpm");
    });
    expect(controller.getSnapshot().steers).toEqual([]);
  });
});

describe("withdrawing a queued message", () => {
  it("gives its text back and drops it from the queue", async () => {
    const { controller, outbox } = chat;
    await controller.withdrawSteer("b");
    await controller.withdrawScheduled("later");
    expect(controller.getSnapshot()).toMatchObject({
      steers: [first],
      scheduled: [],
    });
    expect(outbox.takeBack("root")).toEqual({
      text: "Second\n\nCheck CI",
      skillIds: ["s2"],
      arrived: [],
    });
  });

  it("gives the text back when the chat was loaded with it meanwhile", async () => {
    const { client, controller, outbox } = chat;
    const answer = deferred<Required<HarnessSteer>>();
    vi.mocked(client.harness.withdraw).mockReturnValueOnce(answer.promise);
    const withdrawing = controller.withdrawSteer("a");
    // Reconnected: the request is repeated while the message still waits.
    await controller.refresh();
    answer.resolve(first);
    await withdrawing;
    expect(outbox.takeBack("root").text).toBe("First");
  });

  it("gives the text back when an earlier try took it out unnoticed", async () => {
    const { client, controller, outbox, has } = chat;
    vi.mocked(client.harness.withdraw).mockRejectedValueOnce(gone());
    vi.mocked(client.harness.withdrawScheduledMessage).mockRejectedValueOnce(
      gone(),
    );
    has({ steers: [first] });
    await Promise.all([
      controller.withdrawSteer("b"),
      controller.withdrawScheduled("later"),
    ]);
    await vi.waitFor(() => {
      expect(controller.getSnapshot()).toMatchObject({
        steers: [first],
        scheduled: [],
      });
    });
    await controller.refresh();
    expect(outbox.takeBack("root").text).toBe("Second\n\nCheck CI");
  });

  it("does not give a message back that was sent meanwhile", async () => {
    const { client, controller, outbox, has } = chat;
    vi.mocked(client.harness.withdraw).mockRejectedValueOnce(gone());
    vi.mocked(client.harness.withdrawScheduledMessage).mockRejectedValueOnce(
      gone(),
    );
    has({}, [
      answerWith("b", "Second"),
      { ...message("u2", "user", "Check CI"), client_message_ids: ["later"] },
    ]);
    await Promise.all([
      controller.withdrawSteer("b"),
      controller.withdrawScheduled("later"),
    ]);
    await controller.refresh();
    expect(controller.getSnapshot().messages).toHaveLength(2);
    expect(outbox.takeBack("root").text).toBe("");
  });

  it("follows the queue after a lost answer", async () => {
    const { client, controller, outbox, has, publishSteers } = chat;
    vi.mocked(client.harness.withdraw).mockRejectedValueOnce(lost());
    await expect(controller.withdrawSteer("b")).rejects.toThrow(
      ConnectionError,
    );
    await controller.refresh();
    expect(outbox.takeBack("root").text).toBe("");

    // The server was only slow.
    has({ steers: [first] });
    publishSteers([first]);
    await vi.waitFor(() => {
      expect(outbox.takeBack("root").text).toBe("Second");
    });
  });

  it("follows the scheduled messages after a lost answer", async () => {
    const { client, controller, outbox, has } = chat;
    vi.mocked(client.harness.withdrawScheduledMessage).mockRejectedValueOnce(
      new ApiRequestError(500, "broken"),
    );
    has({});
    await expect(controller.withdrawScheduled("later")).rejects.toThrow(
      "broken",
    );
    await vi.waitFor(() => {
      expect(outbox.takeBack("root").text).toBe("Check CI");
    });
  });

  it("leaves a message to the server that it is sending", async () => {
    const { client, controller, outbox, has, publishSteers } = chat;
    vi.mocked(client.harness.withdraw).mockRejectedValueOnce(
      new ApiRequestError(409, "being delivered", "steer_in_flight"),
    );
    await expect(controller.withdrawSteer("b")).rejects.toThrow(
      "being delivered",
    );
    expect(controller.getSnapshot().steers).toEqual([first, second]);
    has({});
    publishSteers([]);
    await controller.refresh();
    expect(outbox.takeBack("root").text).toBe("");
  });

  it("asks nothing for a message that is no longer queued", async () => {
    const { client, controller } = chat;
    await controller.withdrawSteer("later");
    await controller.withdrawScheduled("a");
    await controller.newChat("workspace-a");
    await controller.withdrawSteer("a");
    await controller.withdrawScheduled("later");
    await controller.deleteScheduled("later");
    expect(client.harness.withdraw).not.toHaveBeenCalled();
    expect(client.harness.withdrawScheduledMessage).not.toHaveBeenCalled();
  });

  it("deletes a scheduled message without giving anything back", async () => {
    const { client, controller, outbox } = chat;
    const { withdrawScheduledMessage } = client.harness;
    vi.mocked(withdrawScheduledMessage).mockRejectedValueOnce(lost());
    await expect(controller.deleteScheduled("later")).rejects.toThrow(
      ConnectionError,
    );
    expect(controller.getSnapshot().scheduled).toEqual([later]);
    // The lost request had deleted it.
    vi.mocked(withdrawScheduledMessage).mockRejectedValueOnce(gone());
    await controller.deleteScheduled("later");
    expect(controller.getSnapshot().scheduled).toEqual([]);
    expect(outbox.takeBack("root").text).toBe("");
  });
});
