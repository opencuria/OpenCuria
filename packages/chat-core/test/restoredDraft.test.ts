import { describe, expect, it } from "vitest";
import { joinDraft, restoredDraft, revisedDraft } from "../src/restoredDraft";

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

describe("joinDraft", () => {
  it.each([
    ["", "back", "back"],
    [" \n", "back", "back"],
    ["typed\n", "back", "typed\n\nback"],
    ["typed ", "", "typed "],
  ])("puts %j before %j", (draft, returned, joined) => {
    expect(joinDraft(draft, returned)).toBe(joined);
  });
});

describe("revisedDraft", () => {
  it.each([
    ["the whole draft", "sent", ["sent"], ""],
    ["the end", "typed\n\nsent", ["sent"], "typed"],
    ["the beginning", "sent\n\ntyped", ["sent"], "typed"],
    ["the middle", "a\n\nsent\n\nb", ["sent"], "a\n\nb"],
    ["the last of two", "sent\n\nsent", ["sent"], "sent"],
    ["several", "one\n\ntwo\n\nthree", ["one", "three"], "two"],
    ["text of several paragraphs", "x\n\na\n\nb", ["a\n\nb"], "x"],
  ])("takes an arrived message out of %s", (_name, draft, arrived, left) => {
    expect(revisedDraft(draft, { text: "", arrived })).toBe(left);
  });

  it.each(["sent, and more", "more sent", "se", ""])(
    "leaves %j alone, which the user wrote",
    (draft) => {
      expect(revisedDraft(draft, { text: "", arrived: ["sent"] })).toBe(draft);
    },
  );

  it("adds what comes back behind it", () => {
    expect(
      revisedDraft("typed\n\nsent", { text: "back", arrived: ["sent"] }),
    ).toBe("typed\n\nback");
  });
});
