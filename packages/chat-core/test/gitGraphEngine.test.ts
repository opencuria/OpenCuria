import { describe, expect, it } from "vitest";
import {
  EngineBranch,
  EngineVertex,
  GraphLayoutEngine,
} from "../src/gitGraphEngine";
import type { GitCommit } from "../src/gitTypes";

/** Commits in list order (children first): `"c0>c1,c2"` is c0 with parents c1 and c2. */
function history(...rows: string[]): GitCommit[] {
  return rows.map((row) => {
    const [hash = "", parents = ""] = row.split(">");
    return {
      hash,
      message: hash,
      author: "",
      timestamp: "",
      parents: parents ? parents.split(",") : [],
    };
  });
}

/** A branch's lines as `x,y>x,y`, with `!` when the transition is locked to p1. */
function drawn(branch: EngineBranch | undefined): string[] {
  return (branch?.getLines() ?? []).map(
    ({ p1, p2, lockedFirst }) =>
      `${String(p1.x)},${String(p1.y)}>${String(p2.x)},${String(p2.y)}${lockedFirst ? "!" : ""}`,
  );
}

/** Every vertex is placed and every parent reached. */
function settled(engine: GraphLayoutEngine): boolean {
  return engine.vertices.every(
    (vertex) => vertex.getNextParent() === null && !vertex.isNotOnBranch(),
  );
}

/** Run the engine and return column and colour per row. */
function layout(commits: GitCommit[], head: string | null = null) {
  const engine = new GraphLayoutEngine(commits, head);
  engine.run();
  return {
    engine,
    columns: engine.vertices.map((vertex) => vertex.getPoint().x),
    colours: engine.vertices.map((vertex) => vertex.getColour()),
  };
}

describe("EngineVertex", () => {
  it("walks its parents in order and knows merges", () => {
    const child = new EngineVertex(0);
    const first = new EngineVertex(1);
    const second = new EngineVertex(2);
    expect(child.getNextParent()).toBeNull();
    child.addParent(first);
    expect(child.isMerge()).toBe(false);
    child.addParent(second);
    expect(child.isMerge()).toBe(true);
    expect(child.getNextParent()).toBe(first);
    child.registerParentProcessed();
    expect(child.getNextParent()).toBe(second);
    child.registerParentProcessed();
    expect(child.getNextParent()).toBeNull();
  });

  it("joins only its first branch and takes that branch's colour", () => {
    const vertex = new EngineVertex(3);
    const blue = new EngineBranch(2);
    expect(vertex.isNotOnBranch()).toBe(true);
    expect(vertex.getColour()).toBe(0);
    vertex.addToBranch(blue, 1);
    vertex.addToBranch(new EngineBranch(5), 4);
    expect(vertex.getBranch()).toBe(blue);
    expect(vertex.getColour()).toBe(2);
    expect(vertex.getPoint()).toEqual({ x: 1, y: 3 });
  });

  it("hands out columns left to right and remembers what passes through", () => {
    const vertex = new EngineVertex(4);
    const target = new EngineVertex(9);
    const branch = new EngineBranch(0);
    vertex.registerUnavailablePoint(0, target, branch);
    // Only the next free column can be taken.
    vertex.registerUnavailablePoint(3, null, branch);
    expect(vertex.getNextX()).toBe(1);
    expect(vertex.getNextPoint()).toEqual({ x: 1, y: 4 });
    vertex.registerUnavailablePoint(1, null, branch);
    expect(vertex.getPointConnectingTo(target, branch)).toEqual({ x: 0, y: 4 });
    expect(vertex.getPointConnectingTo(null, branch)).toEqual({ x: 1, y: 4 });
    expect(vertex.getPointConnectingTo(target, new EngineBranch(0))).toBeNull();
  });

  it("is current only when marked", () => {
    const vertex = new EngineVertex(0);
    expect(vertex.getIsCurrent()).toBe(false);
    vertex.setCurrent();
    expect(vertex.getIsCurrent()).toBe(true);
  });
});

describe("EngineBranch", () => {
  it("keeps its colour and lines in drawing order", () => {
    const branch = new EngineBranch(7);
    branch.addLine({ x: 0, y: 0 }, { x: 0, y: 1 }, false);
    branch.addLine({ x: 0, y: 1 }, { x: 1, y: 2 }, true);
    expect(branch.getColour()).toBe(7);
    expect(branch.getLines()).toEqual([
      { p1: { x: 0, y: 0 }, p2: { x: 0, y: 1 }, lockedFirst: false },
      { p1: { x: 0, y: 1 }, p2: { x: 1, y: 2 }, lockedFirst: true },
    ]);
  });
});

describe("GraphLayoutEngine", () => {
  it("draws a linear history as one straight branch", () => {
    const { engine, columns, colours } = layout(history("a>b", "b>c", "c"));
    expect(columns).toEqual([0, 0, 0]);
    expect(colours).toEqual([0, 0, 0]);
    expect(engine.branches).toHaveLength(1);
    expect(drawn(engine.branches[0])).toEqual(["0,0>0,1", "0,1>0,2"]);
  });

  it("puts a side branch in the next column and joins it at the fork", () => {
    // m merges f into b; f and b fork from base.
    const { engine, columns, colours } = layout(
      history("m>b,f", "f>base", "b>base", "base"),
    );
    expect(columns).toEqual([0, 1, 0, 0]);
    expect(colours).toEqual([0, 1, 0, 0]);
    expect(engine.vertex(0).isMerge()).toBe(true);
    const side = engine.branches.find((branch) => branch.getColour() === 1);
    // The side branch ends with a transition back into the main column.
    expect(drawn(side)).toEqual(["0,0>1,1!", "1,1>1,2", "1,2>0,3"]);
  });

  it("reaches every parent of a merge through its own side branch", () => {
    const { engine } = layout(
      history("tip>main,topic", "main>m2", "topic>m2", "m2>root", "root"),
    );
    expect(settled(engine)).toBe(true);
    expect(engine.branches.map((branch) => branch.getColour())).toEqual([0, 1]);
  });

  it("draws a merge of a parent already on the branch as a loop of that branch", () => {
    // m merges a and b while a descends from b: b is placed before m's
    // second parent is drawn, so the merge line belongs to b's branch.
    const { engine, columns } = layout(history("m>a,b", "a>b", "b"));
    expect(columns).toEqual([0, 0, 0]);
    expect(engine.branches).toHaveLength(1);
    expect(drawn(engine.branches[0])).toEqual([
      "0,0>0,1",
      "0,1>0,2",
      "0,0>1,1!",
      "1,1>0,2!",
    ]);
  });

  it("ends branches at the shallow boundary and marks HEAD", () => {
    const { engine, columns } = layout(history("a>b", "b>outside"), "b");
    expect(columns).toEqual([0, 0]);
    expect(engine.vertices.map((vertex) => vertex.getIsCurrent())).toEqual([
      false,
      true,
    ]);
    expect(settled(engine)).toBe(true);
    expect(
      layout(history("a"), "unknown").engine.vertex(0).getIsCurrent(),
    ).toBe(false);
  });

  it("reuses a colour once its branch has ended", () => {
    // Two separate roots: the second branch starts after the first ended.
    const { colours, engine } = layout(history("a>b", "b", "c>d", "d"));
    expect(engine.branches).toHaveLength(2);
    expect(colours).toEqual([0, 0, 0, 0]);
    // Overlapping branches need distinct colours.
    expect(layout(history("x>z", "y>z", "z")).colours).toEqual([0, 1, 0]);
  });

  it("refuses rows outside the commit list", () => {
    const engine = new GraphLayoutEngine(history("a"), null);
    expect(() => engine.vertex(1)).toThrow(RangeError);
    expect(() => engine.vertex(-1)).toThrow("No graph vertex -1");
  });
});
