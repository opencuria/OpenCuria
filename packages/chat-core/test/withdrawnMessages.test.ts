import { describe, expect, it } from "vitest";
import type { HarnessMessage, HarnessPart, HarnessSteer } from "../src/harness";
import { buildScheduledMessage } from "../src/harness.fixtures";
import { UnsentMessages } from "../src/unsentMessages";
import {
  messageIds,
  WithdrawnMessages,
  type LoadedChat,
} from "../src/withdrawnMessages";

function steer(id: string, content = "Use pnpm"): HarnessSteer {
  return {
    ...{ id, content, skill_ids: ["skill-1"], client_message_ids: [`m-${id}`] },
    created_at: "2026-01-01T10:00:00.000Z",
  };
}

const due = buildScheduledMessage({
  id: "due",
  session_id: "root",
  content: "Check CI",
  client_message_ids: ["m-due"],
});

/** A user message with these client ids, or an answer with these parts. */
function row(ids: string[], parts: HarnessPart[] = []): HarnessMessage {
  return {
    ...{ id: "row", session_id: "root", content: "Use pnpm", parts },
    role: parts.length > 0 ? "assistant" : "user",
    client_message_ids: ids,
  };
}

/** A steer as the run took it. */
function steerPart(id: string, ids?: string[]): HarnessPart {
  return {
    ...{ id, session_id: "root", type: "steer", state: "completed" },
    ...{ title: "", input: {}, output: "Use pnpm" },
    meta: { steer_id: id, ...(ids ? { client_message_ids: ids } : {}) },
  };
}

function chat(change: Partial<LoadedChat> = {}): LoadedChat {
  return { messages: [], steers: [], scheduled: [], ...change };
}

function setup() {
  const unsent = new UnsentMessages(() => null);
  return {
    withdrawn: new WithdrawnMessages(() => unsent),
    back: (sessionId = "root") => unsent.takeBack(sessionId).text,
    unsent,
  };
}

describe("a message sent into a run the user stops", () => {
  it("has nothing to do with stops of other chats and earlier ones", () => {
    const { withdrawn } = setup();
    withdrawn.beginStop("root", [])("unknown");
    const stop = withdrawn.watchStop("root");
    withdrawn.beginStop("other", []);
    expect(stop.isStopped()).toBe(false);
    stop.queued(steer("a"));
    expect(withdrawn.waits("root")).toBe(false);
  });

  it("goes back when the stop dropped it from the queue", () => {
    const { withdrawn, back } = setup();
    const stop = withdrawn.watchStop("root");
    const ended = withdrawn.beginStop("root", []);
    expect(stop.isStopped()).toBe(true);
    stop.queued(steer("a"));
    withdrawn.settle("root", chat({ steers: [steer("a")] }));
    expect(back()).toBe("");
    ended("unknown");
    withdrawn.settle("root", chat());
    expect(back()).toBe("Use pnpm");
  });

  it("stays when the run took it before", () => {
    const { withdrawn, back } = setup();
    const stop = withdrawn.watchStop("root");
    withdrawn.beginStop("root", [])("unknown");
    stop.queued(steer("a"));
    withdrawn.settle("root", chat({ messages: [row([], [steerPart("a")])] }));
    expect(back()).toBe("");
    expect(withdrawn.waits("root")).toBe(false);
  });

  it("may start another run when it was sent after the stop, which can drop it", () => {
    const { withdrawn, back } = setup();
    const ended = withdrawn.beginStop("root", []);
    const stop = withdrawn.watchStop("root");
    expect(stop.isStopped()).toBe(false);
    ended("unknown");
    stop.queued(steer("a"));
    withdrawn.settle("root", chat());
    expect(back()).toBe("Use pnpm");
  });
});

describe("WithdrawnMessages", () => {
  it("gives a message back that a chat loaded meanwhile still showed queued", () => {
    const { unsent, withdrawn, back } = setup();
    const ended = withdrawn.begin("root", [steer("a"), due]);
    const loaded = chat({ steers: [steer("a")], scheduled: [due] });
    withdrawn.settle("root", loaded);
    unsent.settle(["root"], messageIds(loaded));
    ended("taken out");
    expect(back()).toBe("Use pnpm\n\nCheck CI");
  });

  it("gives a message back at once that the server took out", () => {
    const { unsent, withdrawn, back } = setup();
    const ended = withdrawn.begin("root", [steer("a")]);
    expect(back()).toBe("");
    ended("taken out");
    expect(unsent.takeBack("root")).toEqual({
      text: "Use pnpm",
      skillIds: ["skill-1"],
      arrived: [],
    });
    withdrawn.settle("root", chat());
    expect(back()).toBe("");
  });

  it("leaves a message alone that the server keeps", () => {
    const { withdrawn, back } = setup();
    withdrawn.begin("root", [steer("a")])("refused");
    expect(withdrawn.waits("root")).toBe(false);
    withdrawn.settle("root", chat());
    withdrawn.abandon();
    expect(back()).toBe("");
  });

  it("waits while the queue still has the message", () => {
    const { withdrawn, back } = setup();
    withdrawn.begin("root", [steer("a"), due])("unknown");
    expect(withdrawn.waits("root")).toBe(true);
    expect(withdrawn.waits("other")).toBe(false);
    withdrawn.settle("root", chat({ steers: [steer("a")], scheduled: [due] }));
    withdrawn.settle("other", chat());
    expect(back()).toBe("");
    withdrawn.settle("root", chat({ scheduled: [due] }));
    expect(back()).toBe("Use pnpm");
    withdrawn.settle("root", chat());
    expect(back()).toBe("Check CI");
    expect(withdrawn.waits("root")).toBe(false);
  });

  it("does not decide while a request for the message is on its way", () => {
    const { withdrawn, back } = setup();
    const first = withdrawn.begin("root", [steer("a")]);
    const second = withdrawn.begin("root", [steer("a")]);
    first("unknown");
    expect(withdrawn.waits("root")).toBe(false);
    withdrawn.settle("root", chat());
    expect(back()).toBe("");
    second("taken out");
    // One message comes back once, whoever asked for it.
    expect(back()).toBe("Use pnpm");
    withdrawn.abandon();
    expect(back()).toBe("");
  });

  it.each([
    ["the run took it", chat({ messages: [row([], [steerPart("a")])] })],
    [
      "it started the next run with others",
      chat({ messages: [row(["m-x", "m-a"])] }),
    ],
    [
      "it waits as another steer",
      chat({ steers: [{ ...steer("a"), id: "b" }] }),
    ],
  ])("does not give a steer back once %s", (_case, loaded) => {
    const { withdrawn, back } = setup();
    withdrawn.begin("root", [steer("a")])("unknown");
    withdrawn.settle("root", loaded);
    expect(back()).toBe("");
    expect(withdrawn.waits("root")).toBe(false);
  });

  it("is not misled by other messages with the same text", () => {
    const { withdrawn, back } = setup();
    withdrawn.begin("root", [steer("a")])("unknown");
    const messages = [row(["m-b"]), row([], [steerPart("b", ["m-c"])])];
    withdrawn.settle("root", chat({ messages, steers: [steer("c")] }));
    expect(back()).toBe("Use pnpm");
  });

  it.each([
    ["became a prompt", chat({ messages: [row(["m-due"])] })],
    [
      "joined the run",
      chat({ messages: [row([], [steerPart("new", ["m-due"])])] }),
    ],
    [
      "waits to join the run",
      chat({ steers: [{ ...steer("new"), client_message_ids: ["m-due"] }] }),
    ],
  ])("does not give a scheduled message back that %s", (_case, loaded) => {
    const { withdrawn, back } = setup();
    withdrawn.begin("root", [due])("unknown");
    withdrawn.settle("root", loaded);
    expect(back()).toBe("");
  });

  it("knows a message without a client's id by its own", () => {
    const { withdrawn, back } = setup();
    withdrawn.begin("root", [{ ...due, client_message_ids: [] }])("unknown");
    withdrawn.settle("root", chat({ messages: [row(["due"])] }));
    expect(back()).toBe("");
  });

  // LEGACY(server-without-version): it does not tell under which ids it knows them.
  it("gives a text back that a server of before 1.0 no longer shows", () => {
    const untold = <T extends object>(message: T): T => ({
      ...message,
      client_message_ids: undefined,
    });
    const { withdrawn, back } = setup();
    withdrawn.begin("root", [untold(steer("a"))])("unknown");
    const loaded = chat({ steers: [untold(steer("b"))] });
    expect(messageIds(loaded)).toEqual(new Set());
    withdrawn.settle("root", loaded);
    expect(back()).toBe("Use pnpm");
  });

  it("gives back what nobody can tell any more once the chat is gone", () => {
    const { withdrawn, back } = setup();
    const waiting = withdrawn.begin("root", [steer("a")]);
    const running = withdrawn.begin("root", [due]);
    const refused = withdrawn.begin("other", [steer("b", "Stay")]);
    waiting("unknown");
    withdrawn.abandon();
    expect(back()).toBe("Use pnpm");
    running("unknown");
    expect(back()).toBe("Check CI");
    refused("refused");
    expect(back("other")).toBe("");
    // The next chat waits for its answers again.
    withdrawn.begin("root", [steer("c")])("unknown");
    expect(back()).toBe("");
  });
});

describe("messageIds", () => {
  it("collects them from messages, steers and queues", () => {
    const loaded = chat({
      messages: [row(["m-1", "m-2"]), row([], [steerPart("s", ["m-3"])])],
      steers: [steer("4")],
      scheduled: [due],
    });
    expect([...messageIds(loaded)]).toEqual([
      "m-1",
      "m-2",
      "m-4",
      "m-due",
      "m-3",
    ]);
    expect(messageIds(chat()).size).toBe(0);
  });
});
