import { describe, expect, it } from "vitest";
import {
  HARNESS_AGENT_NAMES,
  applyMentionCandidate,
  consumeSlashQuery,
  detectSlashQuery,
  filterMentionCandidates,
  filterSkillCandidates,
} from "../src/harnessMentions";

/** Agent and file rows the `@` picker shows together (harnessMentions.ts). */
const MENTION_TOTAL_LIMIT = 10;

/** File rows the `@` picker shows (harnessMentions.ts). */
const MENTION_FILE_LIMIT = 8;

describe("harnessMentions", () => {
  it("restricts to agents for agent: queries and to files for file: queries", () => {
    const agentsOnly = filterMentionCandidates("agent:pl", [
      "/workspace/plan.md",
    ]);
    expect(agentsOnly.length).toBeGreaterThan(0);
    expect(agentsOnly.every((c) => c.kind === "agent")).toBe(true);
    expect(agentsOnly.some((c) => c.insert === "agent:plan")).toBe(true);

    const filesOnly = filterMentionCandidates("file:src", [
      "/workspace/src/a.ts",
      "/workspace/README.md",
    ]);
    expect(filesOnly.length).toBe(1);
    expect(filesOnly[0]).toMatchObject({
      kind: "file",
      label: "src/a.ts",
      insert: "file:/workspace/src/a.ts",
    });
  });

  it("ranks basename matches first and caps the file list", () => {
    const ranked = filterMentionCandidates("util", [
      "/workspace/src/utility/readme.md",
      "/workspace/notes-util.md",
      "/workspace/src/utils.ts",
    ]).filter((candidate) => candidate.kind === "file");
    expect(ranked.map((candidate) => candidate.label)).toEqual([
      "src/utils.ts",
      "notes-util.md",
      "src/utility/readme.md",
    ]);

    const many = Array.from(
      { length: 20 },
      (_, index) => `/workspace/f${String(index)}.ts`,
    );
    const capped = filterMentionCandidates("", many);
    const files = capped.filter((candidate) => candidate.kind === "file");
    expect(files.length).toBeLessThanOrEqual(MENTION_FILE_LIMIT);
    expect(capped.length).toBe(MENTION_TOTAL_LIMIT);
    expect(
      capped.filter((candidate) => candidate.kind === "agent").length,
    ).toBe(HARNESS_AGENT_NAMES.length);
  });

  it("inserts the chosen candidate with @ prefix and trailing space", () => {
    const result = applyMentionCandidate("fix @pla", 8, {
      kind: "agent",
      label: "@agent:plan",
      insert: "agent:plan",
    });
    expect(result.text).toBe("fix @agent:plan ");
    expect(result.cursor).toBe(result.text.length);
  });

  it("detects a slash skill query but ignores absolute paths", () => {
    expect(detectSlashQuery("/lint", 5)).toBe("lint");
    expect(detectSlashQuery("hello /rev", 10)).toBe("rev");
    expect(detectSlashQuery("/workspace/foo", 14)).toBeNull();
    expect(detectSlashQuery("no slash", 8)).toBeNull();
  });

  it("filters skills by name and consumes the slash query", () => {
    const skills = [
      { id: "s1", name: "Lint rules" },
      { id: "s2", name: "Review" },
    ];
    const hits = filterSkillCandidates("lin", skills);
    expect(hits).toEqual([
      { kind: "skill", label: "Lint rules", insert: "s1" },
    ]);
    const consumed = consumeSlashQuery("hello /lin", 10);
    expect(consumed.text).toBe("hello ");
  });
});
