import { describe, expect, it } from "vitest";
import { shareEqual } from "../src/structuralSharing";

const byId = (item: unknown) =>
  typeof item === "object" && item !== null && "id" in item
    ? item.id
    : undefined;

describe("shareEqual", () => {
  it("returns the previous value when nothing changed", () => {
    const previous = { list: [{ id: 1, tags: ["a"] }], count: 2, empty: null };
    const next = { list: [{ id: 1, tags: ["a"] }], count: 2, empty: null };
    expect(shareEqual(previous, next)).toBe(previous);
    expect(shareEqual("same", "same")).toBe("same");
  });

  it("keeps unchanged parts of a changed value", () => {
    const previous = { a: { x: 1 }, b: { y: [1, 2] }, c: 1 };
    const shared = shareEqual(previous, {
      a: { x: 1 },
      b: { y: [1, 3] },
      c: 1,
    });
    expect(shared).toEqual({ a: { x: 1 }, b: { y: [1, 3] }, c: 1 });
    expect(shared).not.toBe(previous);
    expect(shared.a).toBe(previous.a);
    expect(shared.b).not.toBe(previous.b);
  });

  it.for([
    ["an added key", { a: 1 }, { a: 1, b: 2 }],
    ["a removed key", { a: 1, b: 2 }, { a: 1 }],
    ["a renamed key", { a: 1, b: undefined }, { a: 1, c: undefined }],
    ["a longer array", [1], [1, 2]],
    ["a shorter array", [1, 2], [1]],
    ["another type", { a: [1] }, { a: { 0: 1 } }],
    ["a changed primitive", { a: 1 }, { a: "1" }],
  ] as const)("takes the next value after %s", ([, previous, next]) => {
    const shared = shareEqual(previous, next);
    expect(shared).not.toBe(previous);
    expect(shared).toEqual(next);
  });

  it("matches array items by key, so an inserted item keeps the others", () => {
    const first = { id: "c1", parents: ["c0"] };
    const second = { id: "c0", parents: [] };
    const previous = [first, second];
    const shared = shareEqual(
      previous,
      [
        { id: "c2", parents: ["c1"] },
        { id: "c1", parents: ["c0"] },
        { id: "c0", parents: [] },
      ],
      byId,
    );
    expect(shared).toHaveLength(3);
    expect(shared[1]).toBe(first);
    expect(shared[2]).toBe(second);
    // Without keys, items are compared by position.
    const positional = shareEqual(previous, [
      { id: "c2", parents: ["c1"] },
      { id: "c1", parents: ["c0"] },
      { id: "c0", parents: [] },
    ]);
    expect(positional[1]).not.toBe(first);
    expect(positional[1]).toEqual(first);
  });

  it("compares keyless items by position and rejects a changed keyed item", () => {
    const previous = [{ id: "a", value: 1 }, 7];
    const shared = shareEqual(previous, [{ id: "a", value: 2 }, 7], byId);
    expect(shared).toEqual([{ id: "a", value: 2 }, 7]);
    expect(shared).not.toBe(previous);
    expect(shareEqual(previous, [{ id: "a", value: 1 }, 7], byId)).toBe(
      previous,
    );
  });
});
