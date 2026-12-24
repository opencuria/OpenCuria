import { describe, expect, it } from "vitest";
import { sameFields, sameItems } from "./same";

describe("sameItems", () => {
  it("compares lists item by item, by identity unless told otherwise", () => {
    const first = { id: 1 };
    const second = { id: 2 };
    expect(sameItems([], [])).toBe(true);
    expect(sameItems([first, second], [first, second])).toBe(true);
    expect(sameItems([first, second], [second, first])).toBe(false);
    expect(sameItems([first], [first, second])).toBe(false);
    expect(sameItems([first, second], [first])).toBe(false);
    expect(sameItems([first], [{ id: 1 }])).toBe(false);
    expect(
      sameItems([first], [{ id: 1 }], (left, right) => left.id === right.id),
    ).toBe(true);
  });
});

describe("sameFields", () => {
  it("compares the values of two objects, not deeply", () => {
    const list = [1];
    const value: { a: number; list: number[]; b?: number | undefined } = {
      a: Number.NaN,
      list,
    };
    expect(sameFields(value, value)).toBe(true);
    expect(sameFields(value, { a: Number.NaN, list })).toBe(true);
    expect(sameFields(value, { a: Number.NaN, list: [1] })).toBe(false);
    expect(sameFields(value, { a: Number.NaN, list, b: 1 })).toBe(false);
    expect(sameFields({ ...value, b: undefined }, value)).toBe(false);
  });
});
