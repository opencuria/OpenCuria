import { describe, expect, it } from "vitest";
import { session } from "./chatController.fixtures";
import { cloneSession } from "./chatSnapshot";
import { SnapshotList } from "./snapshotList";

describe("SnapshotList", () => {
  it("copies only the items of a list that changed", () => {
    const root = session("root");
    const other = session("other");
    const list = new SnapshotList(cloneSession);
    const first = list.of([root, other]);
    expect(first).toEqual([root, other]);
    expect(first[0]).not.toBe(root);
    expect(Object.isFrozen(first)).toBe(true);
    expect(Object.isFrozen(first[0]?.tokens)).toBe(true);
    expect(Object.isFrozen(root)).toBe(false);
    expect(list.of([root, other])).toBe(first);
    expect(list.copy(root)).toBe(first[0]);

    const renamed = { ...root, title: "Renamed" };
    const second = list.of([renamed, other]);
    expect(second).not.toBe(first);
    expect(second[0]).toMatchObject({ title: "Renamed" });
    expect(second[1]).toBe(first[1]);
    expect(first[0]).toMatchObject({ title: "root" });
    expect(list.of([])).toEqual([]);
  });
});
