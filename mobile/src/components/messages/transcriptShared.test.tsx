import type { HarnessPart } from "@opencuria/chat-core/harness";
import { blockKey, formatTime, stepLabel, toolInput } from "./transcriptShared";

const part = (overrides: Partial<HarnessPart> = {}): HarnessPart => ({
  id: "p1",
  session_id: "s1",
  type: "tool",
  title: "",
  state: "completed",
  output: "",
  ...overrides,
});

describe("toolInput", () => {
  it("shows the parsed arguments", () => {
    const shown = toolInput(
      part({ input: { tool: "bash", arguments: '{"command":"ls"}' } }),
    );
    expect(JSON.parse(shown)).toEqual({ command: "ls" });
    expect(shown).toBe('{\n  "command": "ls"\n}');
  });

  it("shows the other input without the tool id when there are no arguments", () => {
    expect(
      JSON.parse(toolInput(part({ input: { tool: "mcp", query: "x" } }))),
    ).toEqual({ query: "x" });
    expect(toolInput(part({ input: { tool: "mcp" } }))).toBe("");
    expect(toolInput(part())).toBe("");
  });

  it("names the keys of input that is no JSON", () => {
    const cyclic: Record<string, unknown> = { size: 1 };
    cyclic["self"] = cyclic;
    expect(toolInput(part({ input: { arguments: cyclic } }))).toBe(
      "size, self",
    );
  });
});

describe("stepLabel", () => {
  it("labels an edit by its file and counts its lines", () => {
    expect(
      stepLabel(
        part({
          type: "patch",
          display: { path: "src/app/main.ts/", additions: 12, deletions: 3 },
        }),
      ),
    ).toEqual({ label: "Edited main.ts", note: "+12 −3" });
  });

  it("finds an edit's file in its meta or title, and notes a failure", () => {
    expect(
      stepLabel(
        part({ type: "patch", state: "error", meta: { path: "/a/b.py" } }),
      ),
    ).toEqual({ label: "Edited b.py", note: "failed" });
    expect(stepLabel(part({ type: "patch", title: "notes.md" }))).toEqual({
      label: "Edited notes.md",
      note: "",
    });
  });

  it("never shows a meta path that is no text", () => {
    expect(
      stepLabel(
        part({ type: "patch", meta: { path: { nested: true } }, title: "" }),
      ),
    ).toEqual({ label: "Edited file", note: "" });
    expect(
      stepLabel(part({ type: "patch", display: { path: "" } })).label,
    ).toBe("Edited file");
  });

  it("labels thoughts, compactions and tools", () => {
    expect(
      stepLabel(part({ type: "reasoning", display: { summary: "Plan" } })),
    ).toEqual({ label: "Thought", note: "Plan" });
    expect(stepLabel(part({ type: "compaction" }))).toEqual({
      label: "Context compacted",
      note: "",
    });
    expect(
      stepLabel(part({ type: "compaction", title: "Summarized 40 turns" })),
    ).toEqual({ label: "Summarized 40 turns", note: "" });
    expect(
      stepLabel(
        part({
          tool: "read",
          state: "error",
          input: { arguments: { path: "/w/a.ts" } },
        }),
      ),
    ).toEqual({ label: "Read a.ts", note: "failed" });
  });

  it("names a detail-less tool part by the tool its projection shows", () => {
    expect(stepLabel(part({ display: { tool: "todowrite" } })).label).toBe(
      "Update todos",
    );
    expect(
      stepLabel(part({ tool: "question", display: { tool: "todowrite" } }))
        .label,
    ).toBe("Question");
  });

  it("falls back to the title or the part type", () => {
    expect(stepLabel(part({ type: "subtask", title: "Review" }))).toEqual({
      label: "Review",
      note: "",
    });
    expect(stepLabel(part({ type: "step-finish", state: "error" }))).toEqual({
      label: "step-finish",
      note: "failed",
    });
  });
});

describe("formatTime", () => {
  it("formats hours and minutes, and nothing for an invalid time", () => {
    const expected = new Intl.DateTimeFormat(undefined, {
      hour: "numeric",
      minute: "2-digit",
    }).format(new Date("2026-12-07T09:05:00Z"));
    expect(formatTime("2026-12-07T09:05:00Z")).toBe(expected);
    expect(formatTime("soon")).toBe("");
  });
});

describe("blockKey", () => {
  it("keys blocks by their first part, stable while runs grow", () => {
    const first = part({ id: "a" });
    expect(blockKey({ kind: "text", part: first }, 4)).toBe("text:a");
    expect(
      blockKey({ kind: "activity", parts: [first, part({ id: "b" })] }, 4),
    ).toBe("activity:a");
    expect(blockKey({ kind: "activity", parts: [] }, 4)).toBe("activity:4");
    expect(
      blockKey(
        { kind: "workedFor", blocks: [{ kind: "steer", part: first }] },
        2,
      ),
    ).toBe("workedFor:steer:a");
    expect(blockKey({ kind: "workedFor", blocks: [] }, 2)).toBe("workedFor:2");
  });
});
