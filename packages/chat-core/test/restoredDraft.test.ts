import { describe, expect, it } from "vitest";
import { restoredDraft } from "../src/restoredDraft";

describe("restoredDraft", () => {
  it("joins the texts and keeps each skill once", () => {
    expect(
      restoredDraft([
        { content: "first", skill_ids: ["a", "b"] },
        { content: "  ", skill_ids: ["b", "c"] },
        { content: "second", skill_ids: [] },
      ]),
    ).toEqual({ text: "first\n\nsecond", skillIds: ["a", "b", "c"] });
  });

  it("takes messages of a server that names no skills", () => {
    expect(restoredDraft([{ content: "first" }])).toEqual({
      text: "first",
      skillIds: [],
    });
    expect(restoredDraft([])).toEqual({ text: "", skillIds: [] });
  });
});
