import { describe, expect, it } from "vitest";

import type { HarnessPart, HarnessPartType } from "../src/harness";
import { buildMessageBlocks, wrapFinishedWork } from "../src/harnessBlocks";

function makePart(
  type: HarnessPartType,
  overrides: Partial<HarnessPart> = {},
): HarnessPart {
  return {
    id: overrides.id ?? `part-${type}`,
    session_id: "session-1",
    type,
    state: "completed",
    title: overrides.title ?? type,
    output: overrides.output ?? "",
    ...overrides,
  };
}

describe("buildMessageBlocks", () => {
  it("keeps text, tool, and text in chronological order", () => {
    const parts = [
      makePart("text", { id: "t1", output: "Hello" }),
      makePart("tool", { id: "tool-1", title: "Read a.ts", tool: "read" }),
      makePart("text", { id: "t2", output: "Done" }),
    ];

    const blocks = buildMessageBlocks(parts);

    expect(blocks.map((block) => block.kind)).toEqual([
      "text",
      "single",
      "text",
    ]);
    expect(blocks[0]).toMatchObject({ kind: "text", part: { id: "t1" } });
    expect(blocks[1]).toMatchObject({ kind: "single", part: { id: "tool-1" } });
    expect(blocks[2]).toMatchObject({ kind: "text", part: { id: "t2" } });
  });

  it("groups two or more consecutive tool calls", () => {
    const parts = [
      makePart("tool", { id: "tool-1", tool: "read", title: "Read a.ts" }),
      makePart("tool", { id: "tool-2", tool: "grep", title: "Grep foo" }),
    ];

    const blocks = buildMessageBlocks(parts);

    expect(blocks).toHaveLength(1);
    expect(blocks[0]).toMatchObject({ kind: "group" });
    if (blocks[0]?.kind === "group") {
      expect(blocks[0].parts.map((part) => part.id)).toEqual([
        "tool-1",
        "tool-2",
      ]);
    }
  });

  it("renders failed tools as standalone rows", () => {
    const parts = [
      makePart("tool", { id: "tool-1", tool: "read", title: "Read a.ts" }),
      makePart("tool", {
        id: "tool-2",
        tool: "bash",
        title: "$ false",
        state: "error",
        output: "boom",
      }),
      makePart("tool", { id: "tool-3", tool: "grep", title: "Grep foo" }),
    ];

    const blocks = buildMessageBlocks(parts);
    expect(blocks.map((block) => block.kind)).toEqual([
      "single",
      "single",
      "single",
    ]);
    expect(blocks[1]).toMatchObject({ kind: "single", part: { id: "tool-2" } });
  });

  it("breaks a run on subtask and patch cards", () => {
    const parts = [
      makePart("tool", { id: "tool-1", tool: "read" }),
      makePart("subtask", { id: "sub-1", title: "explore" }),
      makePart("tool", { id: "tool-2", tool: "grep" }),
      makePart("patch", { id: "patch-1", title: "Patch a.ts" }),
    ];

    const blocks = buildMessageBlocks(parts);

    expect(blocks.map((block) => block.kind)).toEqual([
      "single",
      "card",
      "single",
      "card",
    ]);
    expect(blocks[1]).toMatchObject({ kind: "card", part: { id: "sub-1" } });
    expect(blocks[3]).toMatchObject({ kind: "card", part: { id: "patch-1" } });
  });

  it("hides the parent task tool when a subtask part exists", () => {
    const parts = [
      makePart("tool", {
        id: "task-1",
        tool: "task",
        title: "Subagent: Find renderer",
      }),
      makePart("subtask", { id: "sub-1", title: "Find renderer" }),
      makePart("tool", { id: "read-1", tool: "read", title: "Read a.ts" }),
    ];

    const blocks = buildMessageBlocks(parts);
    expect(blocks.map((block) => block.kind)).toEqual(["card", "single"]);
    expect(blocks[0]).toMatchObject({ kind: "card", part: { id: "sub-1" } });
    expect(blocks[1]).toMatchObject({ kind: "single", part: { id: "read-1" } });
  });

  it("skips edit/write tools that already have a matching patch card", () => {
    const parts = [
      makePart("tool", {
        id: "edit-1",
        tool: "edit",
        call_id: "c1",
        title: "Edit a.ts",
      }),
      makePart("patch", {
        id: "patch-1",
        call_id: "c1",
        title: "Patch a.ts",
      }),
      makePart("tool", { id: "read-1", tool: "read", title: "Read b.ts" }),
    ];

    const blocks = buildMessageBlocks(parts);
    expect(blocks.map((block) => block.kind)).toEqual(["card", "single"]);
    expect(blocks[0]).toMatchObject({ kind: "card", part: { id: "patch-1" } });
    expect(blocks[1]).toMatchObject({ kind: "single", part: { id: "read-1" } });
  });

  it("renders an answered question as a card and never as a work item", () => {
    const parts = [
      makePart("tool", { id: "tool-1", tool: "read", title: "Read a.ts" }),
      makePart("tool", {
        id: "q-1",
        tool: "question",
        title: "Which mode?",
        output: '{"answers":["Build"]}',
        input: { arguments: '{"questions":[{"question":"Which mode?"}]}' },
      }),
      makePart("tool", { id: "tool-2", tool: "grep", title: "Grep foo" }),
    ];

    const blocks = buildMessageBlocks(parts);
    expect(blocks.map((block) => block.kind)).toEqual([
      "single",
      "card",
      "single",
    ]);
    expect(blocks[1]).toMatchObject({ kind: "card", part: { id: "q-1" } });
  });
});

describe("wrapFinishedWork", () => {
  /** The blocks of the one workedFor shell that a closing text follows. */
  function shellBlocks(parts: HarnessPart[]) {
    const wrapped = wrapFinishedWork(buildMessageBlocks(parts));
    expect(wrapped.map((block) => block.kind)).toEqual(["workedFor", "text"]);
    const shell = wrapped[0];
    if (shell?.kind !== "workedFor") throw new Error("expected workedFor");
    return shell.blocks;
  }

  it("wraps the initial text plus tools, thoughts, and patches into one workedFor shell", () => {
    const parts = [
      makePart("text", { id: "t1", output: "Hello" }),
      makePart("tool", { id: "tool-1", tool: "read" }),
      makePart("tool", { id: "tool-2", tool: "grep" }),
      makePart("reasoning", { id: "r1", output: "hmm" }),
      makePart("patch", { id: "patch-1", title: "Patch a.ts" }),
      makePart("text", { id: "t2", output: "Done" }),
    ];

    const blocks = shellBlocks(parts);
    expect(blocks.map((block) => block.kind)).toEqual([
      "text",
      "group",
      "single",
      "card",
    ]);
  });

  it("keeps interleaved text->tool->text->tool->text in strict chronological order inside one shell", () => {
    const parts = [
      makePart("text", { id: "t1", output: "Looking" }),
      makePart("tool", { id: "tool-1", tool: "read", title: "Read a.ts" }),
      makePart("text", { id: "t2", output: "mid note" }),
      makePart("tool", { id: "tool-2", tool: "grep", title: "Grep foo" }),
      makePart("text", { id: "t3", output: "Done" }),
    ];

    const blocks = shellBlocks(parts);
    // Never hoist tools above the intervening text: exact flat order stays.
    expect(blocks.map((block) => block.kind)).toEqual([
      "text",
      "single",
      "text",
      "single",
    ]);
    expect(
      blocks.map((block) =>
        block.kind === "text" || block.kind === "single" ? block.part.id : "",
      ),
    ).toEqual(["t1", "tool-1", "t2", "tool-2"]);
  });

  it("keeps error and answered question cards inside the shell in order", () => {
    const parts = [
      makePart("text", { id: "t1", output: "Trying" }),
      makePart("tool", {
        id: "tool-err",
        tool: "bash",
        state: "error",
        title: "$ false",
        output: "boom",
      }),
      makePart("tool", {
        id: "q-1",
        tool: "question",
        title: "Which mode?",
        output: '{"answers":["Build"]}',
        input: { arguments: '{"questions":[{"question":"Which mode?"}]}' },
      }),
      makePart("text", { id: "t2", output: "Done" }),
    ];

    const blocks = shellBlocks(parts);
    expect(blocks.map((block) => block.kind)).toEqual([
      "text",
      "single",
      "card",
    ]);
  });
});

describe("steer blocks", () => {
  it("renders delivered steers as their own blocks that break tool runs", () => {
    const blocks = buildMessageBlocks([
      makePart("tool", { id: "tool-1", tool: "read" }),
      makePart("tool", { id: "tool-2", tool: "grep" }),
      makePart("steer", {
        id: "steer-1",
        output: "Use pnpm",
        meta: { steer_id: "s1" },
      }),
      makePart("tool", { id: "tool-3", tool: "bash" }),
      makePart("tool", { id: "tool-4", tool: "edit" }),
    ]);

    expect(blocks.map((block) => block.kind)).toEqual([
      "group",
      "steer",
      "group",
    ]);
    expect(blocks[1]).toMatchObject({ kind: "steer", part: { id: "steer-1" } });
  });

  it("keeps the steer visible outside Worked for and splits the timeline chronologically", () => {
    const wrapped = wrapFinishedWork(
      buildMessageBlocks([
        makePart("text", { id: "t1", output: "Looking" }),
        makePart("tool", { id: "tool-1", tool: "read" }),
        makePart("steer", { id: "steer-1", output: "Use pnpm" }),
        makePart("text", { id: "t2", output: "Switching" }),
        makePart("tool", { id: "tool-2", tool: "bash" }),
        makePart("text", { id: "t3", output: "Done" }),
      ]),
    );

    expect(wrapped.map((block) => block.kind)).toEqual([
      "workedFor",
      "steer",
      "workedFor",
      "text",
    ]);
    const [first, , second] = wrapped;
    if (first?.kind !== "workedFor" || second?.kind !== "workedFor") {
      throw new Error("expected workedFor shells");
    }
    expect(first.blocks.map((block) => block.kind)).toEqual(["text", "single"]);
    expect(second.blocks.map((block) => block.kind)).toEqual([
      "text",
      "single",
    ]);
    // The user's steer is never nested inside any collapsed card.
    for (const shell of [first, second]) {
      expect(shell.blocks.some((block) => block.kind === "steer")).toBe(false);
    }
  });
});
