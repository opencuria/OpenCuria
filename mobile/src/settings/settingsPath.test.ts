import { describe, expect, it } from "vitest";
import { pathStackMoves } from "./settingsPath";

/** A path state whose setter applies updates at once. */
function stack(initial: string[]) {
  let path = initial;
  const moves = pathStackMoves((update) => {
    path = typeof update === "function" ? update(path) : update;
  });
  return { moves, path: () => path };
}

describe("pathStackMoves", () => {
  it("pushes a page once, pops, replaces the top and returns to the root", () => {
    const { moves, path } = stack(["a"]);
    moves.push("b");
    moves.push("b");
    expect(path()).toEqual(["a", "b"]);
    moves.replace("c");
    expect(path()).toEqual(["a", "c"]);
    moves.pop();
    expect(path()).toEqual(["a"]);
    moves.popToRoot();
    expect(path()).toEqual([]);
  });
});
