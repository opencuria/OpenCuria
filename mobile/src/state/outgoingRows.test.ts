import { describe, expect, it } from "vitest";
import { OutgoingRows } from "./outgoingRows";

const row = (id: string) => ({ id, text: `Text ${id}`, skillIds: ["terse"] });

describe("OutgoingRows", () => {
  it("lists the messages of each chat in their order, each once", () => {
    const rows = new OutgoingRows();
    rows.add("s1", row("a"));
    rows.add("s1", row("b"));
    rows.add("s2", row("c"));
    rows.add("s1", row("a"));
    expect(rows.of("s1").map(({ content }) => content)).toEqual([
      "Text b",
      "Text a",
    ]);
    expect(rows.of("s2")).toMatchObject([{ id: "c", skill_ids: ["terse"] }]);
  });

  it("keeps the array of a chat until its rows change", () => {
    const rows = new OutgoingRows();
    expect(rows.of("s1")).toBe(rows.of("s2"));
    rows.add("s1", row("a"));
    const before = rows.of("s1");
    rows.add("s2", row("b"));
    expect(rows.remove("b")).toBe(true);
    expect(rows.remove("b")).toBe(false);
    expect(rows.of("s1")).toBe(before);
    expect(rows.remove("a")).toBe(true);
    expect(rows.of("s1")).toEqual([]);
  });
});
