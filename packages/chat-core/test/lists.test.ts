import { describe, expect, it } from "vitest";
import {
  consecutivePairs,
  findLastItem,
  firstAndLast,
  itemAt,
  lastItem,
} from "../src/lists";

describe("checked list access", () => {
  it("reads the last item of a list, if any", () => {
    expect(lastItem([3, 4])).toBe(4);
    expect(lastItem<number>([])).toBeUndefined();
  });

  it("finds the last match without looking at the items before it", () => {
    const seen: number[] = [];
    const even = (item: number) => {
      seen.push(item);
      return item % 2 === 0;
    };
    expect(findLastItem([2, 4, 5], even)).toBe(4);
    expect(seen).toEqual([5, 4]);
    expect(findLastItem([1, 3], even)).toBeUndefined();
  });

  it("returns present items and throws for missing ones", () => {
    expect(itemAt([3, 4], 1)).toBe(4);
    expect(() => itemAt([3, 4], 2)).toThrow(RangeError);
    expect(() => itemAt([], 0)).toThrow("No item at index 0");
  });

  it("gives the ends of a non-empty list", () => {
    expect(firstAndLast([7])).toEqual([7, 7]);
    expect(firstAndLast([1, 2, 3])).toEqual([1, 3]);
    expect(() => firstAndLast([])).toThrow(RangeError);
  });

  it("pairs each item with its predecessor", () => {
    expect(consecutivePairs([1, 2, 4])).toEqual([
      [1, 2],
      [2, 4],
    ]);
    expect(consecutivePairs([1])).toEqual([]);
  });
});
