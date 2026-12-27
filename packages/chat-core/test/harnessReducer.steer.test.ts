import { describe, expect, it } from "vitest";
import type { HarnessMessage, HarnessPart } from "../src/harness";
import {
  applyPartDelta,
  hasDeliveredSteer,
  steerMessageIds,
} from "../src/harnessReducer";
import { mergeBusyFetchedMessages } from "../src/harnessSnapshots";
import { itemAt } from "../src/lists";

function makePart(
  type: HarnessPart["type"],
  overrides: Partial<HarnessPart> = {},
): HarnessPart {
  return {
    id: `part-${type}`,
    session_id: "session-1",
    type,
    state: "completed",
    title: "",
    output: "",
    ...overrides,
  };
}

function makeMessage(id: string, parts: HarnessPart[] = []): HarnessMessage {
  return {
    id,
    session_id: "session-1",
    role: "assistant",
    content: "",
    parts,
  };
}

describe("shared harness steering", () => {
  it("reduces a delivered steer as a distinct, idempotent timeline part", () => {
    const messages: HarnessMessage[] = [
      {
        id: "user-1",
        session_id: "session-1",
        role: "user",
        content: "Start",
        parts: [],
      },
    ];

    applyPartDelta(
      messages,
      "session-1",
      { text: "Before" },
      {
        messageId: "assistant-1",
        partId: "text-1",
        partPosition: 0,
      },
    );
    applyPartDelta(
      messages,
      "session-1",
      { reasoning: "Thinking" },
      {
        messageId: "assistant-1",
        partId: "reasoning-1",
        partPosition: 1,
      },
    );
    applyPartDelta(
      messages,
      "session-1",
      { steer: "Use pnpm", steer_id: "steer-1" },
      { messageId: "assistant-1", partId: "steer-part-1", partPosition: 2 },
    );
    const assistant = applyPartDelta(
      messages,
      "session-1",
      { text: "After" },
      {
        messageId: "assistant-1",
        partId: "text-2",
        partPosition: 3,
      },
    );

    expect(assistant.content).toBe("BeforeAfter");
    expect(
      assistant.parts.map(({ id, type, state }) => [id, type, state]),
    ).toEqual([
      ["text-1", "text", "completed"],
      ["reasoning-1", "reasoning", "completed"],
      ["steer-part-1", "steer", "completed"],
      ["text-2", "text", "running"],
    ]);
    const steer = itemAt(assistant.parts, 2);
    expect(steer).toMatchObject({
      output: "Use pnpm",
      meta: { steer_id: "steer-1" },
      position: 2,
    });
    expect(hasDeliveredSteer(messages, "steer-1")).toBe(true);
    expect(hasDeliveredSteer(messages, "missing")).toBe(false);

    applyPartDelta(
      messages,
      "session-1",
      { steer: "Use pnpm", steer_id: "steer-1" },
      { messageId: "assistant-1", partId: "steer-part-1" },
    );
    expect(
      assistant.parts.filter((part) => part.type === "steer"),
    ).toHaveLength(1);
  });

  it("keeps the skills a steer was sent with", () => {
    const steer = {
      steer: "Use pnpm",
      steer_id: "steer-1",
      skill_ids: ["skill-1"],
    };
    const at = { messageId: "assistant-1", partId: "steer-part-1" };
    const messages: HarnessMessage[] = [];

    const assistant = applyPartDelta(messages, "session-1", steer, at);

    const meta = { steer_id: "steer-1", skill_ids: ["skill-1"] };
    expect(itemAt(assistant.parts, 0).meta).toEqual(meta);
    // A replay completes a part that came without them.
    itemAt(assistant.parts, 0).meta = { steer_id: "steer-1" };
    applyPartDelta(messages, "session-1", steer, at);
    expect(itemAt(assistant.parts, 0).meta).toEqual(meta);
  });

  it.each([
    ["live", { meta: { client_message_ids: ["sent-1", 7] } }, ["sent-1"]],
    ["saved", { display: { client_message_ids: ["sent-1"] } }, ["sent-1"]],
    ["older", { meta: { steer_id: "steer-1" } }, []],
  ])("knows a %s steer by the ids it was sent with", (_kind, part, ids) => {
    expect(steerMessageIds(makePart("steer", part))).toEqual(ids);
    expect(steerMessageIds(makePart("text", part))).toEqual([]);
  });

  it("keeps the ids of a live steer", () => {
    const messages: HarnessMessage[] = [];
    const assistant = applyPartDelta(
      messages,
      "session-1",
      { steer: "Use pnpm", steer_id: "s", client_message_ids: ["sent-1"] },
      { messageId: "assistant-1", partId: "steer-part-1" },
    );
    expect(steerMessageIds(itemAt(assistant.parts, 0))).toEqual(["sent-1"]);
  });

  it("reconciles a live steer with its server-backed part", () => {
    const livePart = makePart("steer", {
      id: "server-steer-1",
      output: "Use pnpm",
      meta: { steer_id: "steer-1" },
    });
    const live = makeMessage("assistant-1", [livePart]);
    const server = makeMessage("assistant-1", [
      makePart("steer", {
        id: "server-steer-1",
        output: "Use pnpm",
        meta: { steer_id: "steer-1" },
        position: 3,
      }),
    ]);

    const merged = mergeBusyFetchedMessages([live], [server]);

    expect(merged[0]?.parts).toHaveLength(1);
    expect(merged[0]?.parts[0]).toMatchObject({
      id: "server-steer-1",
      type: "steer",
      output: "Use pnpm",
      meta: { steer_id: "steer-1" },
    });
  });
});

describe("hasDeliveredSteer", () => {
  it("reads the id of steer parts only, live or from a timeline", () => {
    const message = (part: HarnessPart): HarnessMessage => ({
      id: "m",
      session_id: "session-1",
      role: "assistant",
      content: "",
      parts: [part],
    });
    const timeline = makePart("steer", { display: { steer_id: "steer-2" } });
    const text = makePart("text", { meta: { steer_id: "steer-3" } });
    expect(hasDeliveredSteer([message(timeline)], "steer-2")).toBe(true);
    expect(hasDeliveredSteer([message(text)], "steer-3")).toBe(false);
  });
});
