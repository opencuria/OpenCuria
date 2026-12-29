import { describe, expect, it } from "vitest";

import { ChatTimelineController } from "../src/chatTimelineController";
import type { HarnessMessage, HarnessPart } from "../src/harness";
import { buildHarnessSession } from "../src/harness.fixtures";
import { applyPartDelta } from "../src/harnessReducer";
import { mergeBusyFetchedMessages } from "../src/harnessSnapshots";
import { missedLength } from "../src/streamedOutput";

const PIECES = ["The ", "build ", "is ", "green ", "again."];
const COUNTS = PIECES.map((_, index) => index + 1);

/** The answer as far as its first `count` pieces go. */
function textOf(count: number): string {
  return PIECES.slice(0, count).join("");
}

function stored(count: number): HarnessMessage {
  return {
    id: "assistant-1",
    session_id: "session-1",
    role: "assistant",
    content: "",
    parts: [
      {
        id: "text-1",
        session_id: "session-1",
        type: "text",
        state: "running",
        title: "",
        output: textOf(count),
      },
    ],
  };
}

function receive(messages: HarnessMessage[], index: number): void {
  applyPartDelta(
    messages,
    "session-1",
    { text: PIECES[index] ?? "" },
    {
      messageId: "assistant-1",
      partId: "text-1",
      textOffset: textOf(index).length,
    },
  );
}

function shownPart(messages: HarnessMessage[]): HarnessPart | undefined {
  return messages[0]?.parts[0];
}

/** Every snapshot of `read` pieces that lands once `held` pieces arrived. */
const LANDINGS = COUNTS.flatMap((read) =>
  COUNTS.map((held) => ({ read, held })),
);

describe("an answer that arrives in pieces", () => {
  it.for(LANDINGS)(
    "is whole when a snapshot of $read pieces lands after $held",
    ({ read, held }) => {
      let messages: HarnessMessage[] = [];
      for (let index = 0; index < held; index += 1) receive(messages, index);
      messages = mergeBusyFetchedMessages(messages, [stored(read)]);
      // Pieces the snapshot already had still come in afterwards.
      for (let index = held; index < PIECES.length; index += 1)
        receive(messages, index);
      expect(shownPart(messages)?.output).toBe(textOf(PIECES.length));
    },
  );

  it.for(LANDINGS)(
    "gets lost pieces from a snapshot of $read that lands after $held",
    ({ read, held }) => {
      const lost = new Set([1, 2]);
      let messages: HarnessMessage[] = [];
      const take = (from: number, to: number) => {
        for (let index = from; index < to; index += 1)
          if (!lost.has(index)) receive(messages, index);
      };
      take(0, held);
      messages = mergeBusyFetchedMessages(messages, [stored(read)]);
      take(held, PIECES.length);
      const part = shownPart(messages);
      const filled = Math.max(1, Math.min(read, 3));
      expect(part?.output).toBe(textOf(filled) + PIECES.slice(3).join(""));
      expect(missedLength(part)).toBe(textOf(3).length - textOf(filled).length);
    },
  );

  it("counts every gap until a snapshot reaches behind the last one", () => {
    let messages: HarnessMessage[] = [];
    for (const index of [0, 2, 4]) receive(messages, index);
    expect(shownPart(messages)?.output).toBe("The is again.");
    expect(missedLength(shownPart(messages))).toBe("build green ".length);

    messages = mergeBusyFetchedMessages(messages, [stored(1)]);
    expect(shownPart(messages)?.output).toBe("The is again.");
    messages = mergeBusyFetchedMessages(messages, [stored(3)]);
    expect(shownPart(messages)?.output).toBe("The build is again.");
    expect(missedLength(shownPart(messages))).toBe("green ".length);
    messages = mergeBusyFetchedMessages(messages, [stored(4)]);
    expect(shownPart(messages)).toMatchObject({ output: textOf(5) });
    expect(missedLength(shownPart(messages))).toBe(0);
  });

  it("takes only the new end of a piece that a snapshot has in half", () => {
    const messages = [stored(1)];
    applyPartDelta(
      messages,
      "session-1",
      { reasoning: "abcdef" },
      { messageId: "assistant-1", partId: "thought", textOffset: 0 },
    );
    applyPartDelta(
      messages,
      "session-1",
      { reasoning: "defghi" },
      { messageId: "assistant-1", partId: "thought", textOffset: 3 },
    );
    expect(messages[0]?.parts[1]?.output).toBe("abcdefghi");
  });

  it("appends pieces that do not say where they start", () => {
    // LEGACY(worker-without-ownership)
    const messages = [stored(1)];
    applyPartDelta(
      messages,
      "session-1",
      { text: "build " },
      { messageId: "assistant-1", partId: "text-1" },
    );
    expect(shownPart(messages)?.output).toBe("The build ");
    expect(missedLength(shownPart(messages))).toBe(0);
  });
});

describe("a snapshot requested while the run went on, landing after its end", () => {
  /** The transcript after a load of `read` pieces that the end overtook. */
  async function settled(
    held: number[],
    read: number,
  ): Promise<HarnessPart | undefined> {
    let status: "busy" | "idle" = "busy";
    let messages: HarnessMessage[] = [];
    for (const index of held) receive(messages, index);
    const controller = new ChatTimelineController({
      load: () => {
        status = "idle";
        return Promise.resolve({ messages: [stored(read)], older_count: 0 });
      },
      read: () => messages,
      write: (_sessionId, next) => {
        messages = next;
      },
      sessions: () => [buildHarnessSession({ id: "session-1", status })],
      retainedSessionIds: () => ["session-1"],
      forget: () => undefined,
    });
    await controller.fetch("session-1");
    return shownPart(messages);
  }

  it.for([
    { held: [0, 1, 2, 3, 4], read: 3, output: textOf(5) },
    { held: [0, 1], read: 4, output: textOf(4) },
    { held: [0, 3, 4], read: 4, output: textOf(5) },
    { held: [0, 4], read: 2, output: "The build again." },
  ])("joins pieces $held with $read stored ones", async (example) => {
    const part = await settled(example.held, example.read);
    expect(part?.output).toBe(example.output);
  });
});
