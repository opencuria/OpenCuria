import { createHash } from "node:crypto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError, isNoActiveRun } from "@opencuria/client/api";
import { harnessMessageIn } from "@opencuria/chat-core/harness";
import { editOf, newChatOf } from "@opencuria/chat-core/unsentMessages";
import { OfflineStore } from "../offline/offlineStore";
import { createLocalFiles } from "../platform/localFiles";
import { __files } from "../platform/test-mocks/expo-file-system";
import { moveApp } from "../platform/test-mocks/react-native";
import { ChatDraftStore, chatDraftStore } from "./chatDrafts";
import {
  MessageWaits,
  type Delivery,
  type MessageServer,
} from "./messageOutbox";
import {
  cut,
  endWhileSending,
  messageServer,
  noActiveRun,
  phone,
} from "./messageOutbox.fixtures";

const MINUTE = 60_000;

/** Send a message that starts a run. */
function deliverTurn(
  store: ChatDraftStore,
  server: MessageServer,
  message: Parameters<Delivery["turn"]>[0],
  onNoted?: () => void,
) {
  return store.outbox.deliver(
    server,
    message,
    (delivery) => delivery.turn(message),
    onNoted,
  );
}

function send(store: ChatDraftStore, server: MessageServer, prompt: string) {
  return deliverTurn(store, server, {
    kind: "send",
    sessionId: "s1",
    input: harnessMessageIn(prompt, { model: "m" }),
  });
}

function steer(store: ChatDraftStore, server: MessageServer, prompt: string) {
  const message = {
    kind: "steer" as const,
    sessionId: "s1",
    input: harnessMessageIn(prompt, { model: "m", skillIds: ["terse"] }),
  };
  return store.outbox.deliver(server, message, (delivery) =>
    delivery.steer(message),
  );
}

/** A store of `device` whose saved drafts are loaded. */
async function opened(device = phone()) {
  const store = new ChatDraftStore(device);
  await store.ready;
  return { device, store };
}

const ids = (requests: { mock: { calls: [string, object][] } }) =>
  requests.mock.calls.map(
    ([, input]) => (input as { client_message_id?: string }).client_message_id,
  );

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  moveApp("active");
  vi.useRealTimers();
});

describe("a message sent while the app runs", () => {
  it("is written to the phone before it leaves and forgotten once the server has it", async () => {
    const { device, store } = await opened();
    const { server, requests, runs } = messageServer();
    let written = "";
    requests.mockImplementation(() => {
      written = device.text();
    });
    await send(store, server, "Fix the bug");
    expect(written).toContain("Fix the bug");
    expect(runs).toEqual(["Fix the bug"]);
    await store.flush();
    expect(device.text()).toBe("");
    expect(store.outbox.takeBack("s1").text).toBe("");
  });

  it("gives its text back when refused, and is the same message when sent again", async () => {
    const { store } = await opened();
    const { server, requests, runs, next } = messageServer();
    const changed = vi.fn();
    store.outbox.subscribe(changed);
    next("loses the answer");
    await expect(send(store, server, "Go on")).rejects.toThrow(cut());
    expect(changed).toHaveBeenCalled();
    expect(store.outbox.takeBack("s1").text).toBe("Go on");
    expect(store.outbox.takeBack("s1").text).toBe("");

    const deliveries: boolean[] = [];
    const message = {
      kind: "send" as const,
      sessionId: "s1",
      input: harnessMessageIn("Go on", {}),
    };
    await store.outbox.deliver(server, message, (delivery: Delivery) => {
      deliveries.push(delivery.mayBeKnown);
      return delivery.turn(message);
    });
    expect(deliveries).toEqual([true]);
    expect(runs).toEqual(["Go on"]);
    expect(new Set(ids(requests)).size).toBe(1);
  });

  it("is another message after a refusal, which the server would only repeat", async () => {
    const { store } = await opened();
    const { server, requests, runs, next } = messageServer();
    const refusal = new ApiRequestError(409, "Lost.", "execution_interrupted");
    next(refusal);
    await expect(send(store, server, "Go on")).rejects.toBe(refusal);
    await send(store, server, "Go on");
    expect(runs).toEqual(["Go on"]);
    expect(new Set(ids(requests)).size).toBe(2);
  });

  it("stays the same message when the server turned a repeat away unread", async () => {
    const { store } = await opened();
    const { server, requests, runs, next } = messageServer();
    next("loses the answer", new ApiRequestError(401, "Signed out."));
    await expect(send(store, server, "Go on")).rejects.toThrow(cut());
    await expect(send(store, server, "Go on")).rejects.toThrow("Signed out.");
    await send(store, server, "Go on");
    expect(runs).toEqual(["Go on"]);
    expect(new Set(ids(requests)).size).toBe(1);
  });

  it("stays the same message when the server failed, which may have it", async () => {
    const { store } = await opened();
    const { server, requests, next } = messageServer();
    next(new ApiRequestError(500, "Internal Server Error"));
    await expect(send(store, server, "Go on")).rejects.toThrow("Internal");
    await send(store, server, "Go on");
    expect(new Set(ids(requests)).size).toBe(1);
  });

  it("still goes out when the phone cannot store it", async () => {
    const { device, store } = await opened();
    device.saveDrafts.mockRejectedValue(new Error("disk full"));
    const { server, runs } = messageServer();
    await send(store, server, "Go on");
    expect(runs).toEqual(["Go on"]);
  });

  it("goes again when the system cut its request in the background", async () => {
    const { store } = await opened();
    const { server, runs, requests, next } = messageServer();
    next("loses the answer");
    requests.mockImplementationOnce(() => {
      moveApp("background");
    });
    const sent = send(store, server, "Go on");
    await vi.advanceTimersByTimeAsync(5 * MINUTE);
    expect(requests).toHaveBeenCalledTimes(1);
    moveApp("active");
    await sent;
    expect(runs).toEqual(["Go on"]);
    expect(new Set(ids(requests)).size).toBe(1);
  });

  it("is up to the user again when the app comes back much later", async () => {
    const { store } = await opened();
    const { server, runs, requests, next } = messageServer();
    next("is away");
    requests.mockImplementationOnce(() => {
      moveApp("background");
    });
    const sent = send(store, server, "Go on").catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(16 * MINUTE);
    moveApp("active");
    await expect(sent).resolves.toEqual(cut());
    expect(runs).toEqual([]);
    expect(store.outbox.takeBack("s1").text).toBe("Go on");
  });

  it("tells a steer the server took as a regular message before from a queued one", async () => {
    const { store } = await opened();
    const { server, next } = messageServer();
    await expect(steer(store, server, "Use pnpm")).resolves.toMatchObject({
      content: "Use pnpm",
    });
    next(new ApiRequestError(409, "Sent.", "message_already_sent"));
    await expect(steer(store, server, "Use npm")).resolves.toBeNull();
    next(noActiveRun());
    await expect(steer(store, server, "Use bun")).rejects.toSatisfy(
      isNoActiveRun,
    );
  });

  it("shows a steer above the composer while the server takes long", async () => {
    const { store } = await opened();
    const { server } = messageServer();
    let answer: () => void = () => undefined;
    const waiting: MessageServer = {
      ...server,
      knowsMessageIds: () =>
        new Promise((resolve) => {
          answer = () => {
            resolve(true);
          };
        }),
    };
    const sent = steer(store, waiting, "Use pnpm");
    await vi.advanceTimersByTimeAsync(900);
    expect(store.outbox.sending("s1")).toEqual([]);
    await vi.advanceTimersByTimeAsync(200);
    expect(store.outbox.sending("s1")).toMatchObject([
      { content: "Use pnpm", skill_ids: ["terse"] },
    ]);
    answer();
    await sent;
    expect(store.outbox.sending("s1")).toEqual([]);
  });

  it("lists every message on its way for a chat without its live transcript", async () => {
    const { store } = await opened();
    const { server } = messageServer();
    const changes = vi.fn();
    store.outbox.subscribe(changes);
    const sent = send(store, server, "Go on");
    expect(changes).toHaveBeenCalled();
    expect(store.outbox.allSending("s1")).toMatchObject([{ content: "Go on" }]);
    expect(store.outbox.sending("s1")).toEqual([]);
    await sent;
    expect(store.outbox.allSending("s1")).toEqual([]);
  });

  it("takes a steer off the queue once it is sent as a regular message", async () => {
    const { store } = await opened();
    const { server, next, runs } = messageServer();
    next(noActiveRun());
    const message = {
      kind: "steer" as const,
      sessionId: "s1",
      input: harnessMessageIn("Use pnpm", {}),
    };
    await store.outbox.deliver(server, message, async (delivery) => {
      await delivery.steer(message).catch(() => undefined);
      await vi.advanceTimersByTimeAsync(1500);
      expect(store.outbox.sending("s1")).toHaveLength(1);
      const turn = delivery.turn({ ...message, kind: "send" });
      expect(store.outbox.sending("s1")).toEqual([]);
      return turn;
    });
    expect(runs).toEqual(["Use pnpm"]);
  });
});

describe("a message on its way when the app ends", () => {
  it("reaches a server that never got it", async () => {
    const { device, store } = await opened();
    const double = messageServer();
    const { server, runs, requests } = double;
    const restart = await endWhileSending(device, double, () =>
      send(store, server, "Go on"),
    );

    const restarted = restart();
    await restarted.ready;
    const left = [{ content: "Go on" }];
    expect(restarted.outbox.sending("s1")).toMatchObject(left);
    expect(restarted.outbox.allSending("s1")).toMatchObject(left);
    expect(restarted.outbox.takeBack("s1").text).toBe("");
    const failed = vi.fn();
    await restarted.outbox.resume(server, failed);
    expect(runs).toEqual(["Go on"]);
    expect(failed).not.toHaveBeenCalled();
    expect(restarted.outbox.sending("s1")).toEqual([]);
    // Nothing is left for the start after that.
    await restarted.outbox.resume(server, failed);
    expect(requests).toHaveBeenCalledTimes(1);
  });

  it.each(["answers", "loses the answer"] as const)(
    "is counted once by a server that has it already and %s",
    async (answer) => {
      const { device, store } = await opened();
      const double = messageServer();
      const { server, runs, requests } = double;
      const restart = await endWhileSending(
        device,
        double,
        () => send(store, server, "Go on"),
        answer,
      );
      expect(runs).toEqual(["Go on"]);
      await restart().outbox.resume(server, vi.fn());
      expect(requests).toHaveBeenCalledTimes(1);
      expect(runs).toEqual(["Go on"]);
    },
  );

  it.each([
    [
      "create" as const,
      newChatOf("w1"),
      newChatOf("w1"),
      {
        kind: "create" as const,
        workspaceId: "w1",
        input: { prompt: "Go on" },
      },
    ],
    [
      "edit" as const,
      "s1",
      editOf("s1", "m1"),
      {
        kind: "edit" as const,
        sessionId: "s1",
        messageId: "m1",
        input: { prompt: "Go on" },
      },
    ],
  ])(
    "is sent as the %s it was, or its text waits where it was written",
    async (kind, shownIn, textIn, message) => {
      const { device, store } = await opened();
      const double = messageServer();
      const { server, next, requests, runs } = double;
      const restart = await endWhileSending(device, double, () =>
        deliverTurn(store, server, message),
      );
      const accepted = vi.fn();
      await restart().outbox.resume(server, vi.fn(), accepted);
      expect(requests).toHaveBeenLastCalledWith(
        kind,
        expect.objectContaining({ prompt: "Go on" }),
      );
      expect(runs).toEqual(["Go on"]);
      const chat: unknown = expect.objectContaining({ status: "idle" });
      expect(accepted.mock.calls).toEqual([[chat, ""]]);

      const refused = restart();
      await refused.ready;
      expect(refused.outbox.sending(shownIn)).toHaveLength(1);
      next(new ApiRequestError(403, "Not allowed."));
      const failed = vi.fn();
      accepted.mockClear();
      await refused.outbox.resume(server, failed, accepted);
      expect(failed).toHaveBeenCalledWith(
        expect.objectContaining({ message: "Not allowed." }),
      );
      expect(accepted).not.toHaveBeenCalled();
      expect(refused.outbox.takeBack(textIn).text).toBe("Go on");
    },
  );

  it("joins the run it was for, or starts one when that is over", async () => {
    const { device, store } = await opened();
    const double = messageServer();
    const { server, next, requests, runs } = double;
    const restart = await endWhileSending(device, double, () =>
      steer(store, server, "Use pnpm"),
    );
    next(noActiveRun());
    const accepted = vi.fn();
    await restart().outbox.resume(server, vi.fn(), accepted);
    expect(requests.mock.calls.map(([kind]) => kind)).toEqual([
      "steer",
      "send",
    ]);
    expect(accepted.mock.calls).toEqual([
      [expect.objectContaining({ id: "s1" }), "m"],
    ]);
    expect(requests).toHaveBeenLastCalledWith(
      "send",
      expect.objectContaining({ prompt: "Use pnpm", model: "m" }),
    );
    expect(runs).toEqual(["Use pnpm"]);

    requests.mockClear();
    accepted.mockClear();
    await restart().outbox.resume(server, vi.fn(), accepted);
    expect(requests.mock.calls.map(([kind]) => kind)).toEqual(["steer"]);
    expect(runs).toEqual(["Use pnpm"]);
    expect(accepted).not.toHaveBeenCalled();
  });

  it("is not sent unasked long afterwards", async () => {
    const { device, store } = await opened();
    const double = messageServer();
    const { server, runs } = double;
    const restart = await endWhileSending(device, double, () =>
      send(store, server, "Go on"),
    );
    // Started at once, but without a network until much later.
    const early = restart();
    await early.ready;
    await vi.advanceTimersByTimeAsync(16 * MINUTE);
    const failed = vi.fn();
    await early.outbox.resume(server, failed);
    expect(failed).toHaveBeenCalledTimes(1);
    expect(early.outbox.takeBack("s1").text).toBe("Go on");

    const late = restart();
    await late.ready;
    expect(late.outbox.sending("s1")).toEqual([]);
    expect(late.outbox.takeBack("s1").text).toBe("Go on");
    await late.outbox.resume(server, failed);
    expect(runs).toEqual([]);
  });

  it("gives its text back when the server stays away", async () => {
    const { device, store } = await opened();
    const double = messageServer();
    const { server, runs, next } = double;
    const restart = await endWhileSending(device, double, () =>
      send(store, server, "Go on"),
    );
    const restarted = restart();
    next("is away");
    const failed = vi.fn();
    await restarted.outbox.resume(server, failed);
    expect(failed).toHaveBeenCalledWith(cut());
    expect(restarted.outbox.takeBack("s1").text).toBe("Go on");
    expect(runs).toEqual([]);
  });

  it("is sent by one of the app's screens only", async () => {
    const { device, store } = await opened();
    const double = messageServer();
    const { server, runs, requests } = double;
    const restart = await endWhileSending(device, double, () =>
      send(store, server, "Go on"),
    );
    const restarted = restart();
    await Promise.all([
      restarted.outbox.resume(server, vi.fn()),
      restarted.outbox.resume(server, vi.fn()),
    ]);
    expect(requests).toHaveBeenCalledTimes(1);
    expect(runs).toEqual(["Go on"]);
  });

  it("ignores notes it cannot read", async () => {
    const editedAt = new Date().toISOString();
    const { store } = await opened(
      phone([
        { key: "outgoing-messages", text: "{broken", editedAt },
        { key: "unsent-message-s1", text: '[{"id":1},7]', editedAt },
      ]),
    );
    expect(store.outbox.takeBack("s1").text).toBe("");
    const other = await opened(
      phone([{ key: "outgoing-messages", text: '{"id":"x"}', editedAt }]),
    );
    const { server, requests } = messageServer();
    await other.store.outbox.resume(server, vi.fn());
    expect(requests).not.toHaveBeenCalled();
  });
});

describe("a message on its way when the account is left", () => {
  it("waits for the account's next sign-in", async () => {
    const { store } = await opened();
    const first = messageServer();
    first.requests.mockImplementationOnce(first.leave);
    first.next("is away", "is away");
    await expect(send(store, first.server, "Go on")).rejects.toBeInstanceOf(
      MessageWaits,
    );
    expect(store.outbox.takeBack("s1").text).toBe("");
    expect(store.outbox.sending("s1")).toHaveLength(1);
    expect(store.outbox.allSending("s1")).toHaveLength(1);
    // Nothing of it reaches the user as a failure while nobody is signed in.
    const failed = vi.fn();
    await store.outbox.resume(first.server, failed);
    expect(failed).not.toHaveBeenCalled();

    const second = messageServer();
    await store.outbox.resume(second.server, failed);
    expect(second.runs).toEqual(["Go on"]);
    expect(store.outbox.sending("s1")).toEqual([]);
  });

  it("keeps its store until the server answered", async () => {
    const device = phone();
    const store = chatDraftStore(device);
    const release = store.retain();
    await store.ready;
    const { server } = messageServer();
    const sent = send(store, server, "Go on");
    release();
    await Promise.resolve();
    // Another screen gets the store that knows the message, not an older copy.
    expect(chatDraftStore(device)).toBe(store);
    await sent;
    await vi.advanceTimersByTimeAsync(0);
    expect(chatDraftStore(device)).not.toBe(store);
    expect(device.text()).toBe("");
  });
});

// LEGACY(server-without-version)
describe("a text not sent when the user signs out", () => {
  const now = () => new Date();
  const digest = (value: string) =>
    Promise.resolve(createHash("sha256").update(value).digest("hex"));

  it("is offered to nobody who signs in on the phone afterwards", async () => {
    const files = createLocalFiles("opencuria-offline", "cache");
    const offline = new OfflineStore(files, digest, now);
    const first = chatDraftStore(offline.account("server|org|1"));
    const release = first.retain();
    first.setItem("chat-input-w1-s1", "typed");
    first.outbox.hold("s1", "Later", ["skill-1"]);
    await first.flush();
    const saved = await offline.account("server|org|1").loadDrafts();
    expect(saved.map((draft) => draft.text)).toContain("typed");
    // One more text just before the user leaves: its save is still to come.
    first.outbox.hold("s1", "Last words").giveBack();
    const cleared = offline.clear();
    release();
    await cleared;
    await first.flush();
    expect(__files.size).toBe(0);

    // The next user, and the same one after signing in again.
    for (const scope of ["server|org|2", "server|org|1"]) {
      const next = chatDraftStore(offline.account(scope));
      await next.ready;
      expect(next).not.toBe(first);
      expect(next.getItem("chat-input-w1-s1")).toBeNull();
      expect(next.outbox.takeBack("s1")).toEqual({
        text: "",
        skillIds: [],
        arrived: [],
      });
    }
  });
});

describe("with a server before 1.0, which would run a repeated message twice", () => {
  it("sends once, without an id, also when the system cut the request", async () => {
    const { store } = await opened();
    const { server, runs, requests, next } = messageServer({
      knowsMessageIds: false,
    });
    next("loses the answer");
    requests.mockImplementationOnce(() => {
      moveApp("background");
    });
    const sent = send(store, server, "Go on").catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(0);
    moveApp("active");
    await expect(sent).resolves.toEqual(cut());
    expect(ids(requests)).toEqual([undefined]);
    expect(runs).toEqual(["Go on"]);
    expect(store.outbox.takeBack("s1").text).toBe("Go on");
  });

  it("leaves a message from before the app ended to the user", async () => {
    const { device, store } = await opened();
    const double = messageServer({ knowsMessageIds: false });
    const { server, runs, requests } = double;
    const restart = await endWhileSending(device, double, () =>
      send(store, server, "Go on"),
    );
    const restarted = restart();
    await restarted.outbox.resume(server, vi.fn());
    expect(requests).not.toHaveBeenCalled();
    expect(runs).toEqual([]);
    expect(restarted.outbox.takeBack("s1").text).toBe("Go on");
  });

  it("steers without an id", async () => {
    const { store } = await opened();
    const { server, requests } = messageServer({ knowsMessageIds: false });
    await steer(store, server, "Use pnpm");
    expect(requests).toHaveBeenCalledWith("steer", {
      prompt: "Use pnpm",
      skill_ids: ["terse"],
    });
  });
});

describe("a text that waits for its files", () => {
  it("is in the draft again after the app ended", async () => {
    const { device, store } = await opened();
    store.outbox.hold("s1", "Look at this", ["skill-1"]);
    store.outbox.hold("s1", "And that");
    await store.flush();
    const restarted = device.restart();
    await restarted.ready;
    expect(restarted.outbox.takeBack("s2").text).toBe("");
    expect(restarted.outbox.takeBack("s1")).toEqual({
      text: "Look at this\n\nAnd that",
      skillIds: ["skill-1"],
      arrived: [],
    });
    await restarted.flush();
    expect(restarted.outbox.takeBack("s1").text).toBe("");
  });

  it("becomes the message, so only one of them survives the app", async () => {
    const { device, store } = await opened();
    const double = messageServer();
    const held = store.outbox.hold("s1", "Look at this");
    const message = {
      kind: "send" as const,
      sessionId: "s1",
      input: harnessMessageIn("Look at this\n@/workspace/a.png", {}),
    };
    const restart = await endWhileSending(device, double, () =>
      deliverTurn(store, double.server, message, held.release),
    );
    expect(held.giveBack()).toBe(false);
    const restarted = restart();
    await restarted.ready;
    expect(restarted.outbox.takeBack("s1").text).toBe("");
    expect(restarted.outbox.sending("s1")).toHaveLength(1);
  });

  it("goes back at once when its message is given up", async () => {
    const { device, store: before } = await opened();
    before.outbox.hold("s1", "Earlier");
    await before.flush();
    const store = device.restart();
    // Held before the saved ones are loaded, which must not replace them.
    const held = store.outbox.hold("s1", "Now");
    await store.ready;
    const changed = vi.fn();
    const unsubscribe = store.outbox.subscribe(changed);
    expect(held.giveBack()).toBe(true);
    expect(changed).toHaveBeenCalledTimes(1);
    expect(store.outbox.takeBack("s1").text).toBe("Earlier\n\nNow");
    unsubscribe();
    store.outbox.hold("s1", "").giveBack();
    expect(changed).toHaveBeenCalledTimes(1);
    expect(store.outbox.takeBack("s1").text).toBe("");
  });
});
