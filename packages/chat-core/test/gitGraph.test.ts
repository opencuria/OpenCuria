import { describe, expect, it } from "vitest";
import { computeGitGraphLayout, filterReachableCommits } from "../src/gitGraph";
import type { GitCommit } from "../src/gitTypes";
import { present } from "./testUtils";

function makeCommit(
  hash: string,
  parents: string[],
  hoursAgo: number,
): GitCommit {
  return {
    hash,
    message: `commit ${hash}`,
    author: "Test Author",
    timestamp: new Date(Date.now() - hoursAgo * 3_600_000).toISOString(),
    parents,
  };
}

describe("computeGitGraphLayout (engine port)", () => {
  it("lays out a linear history on one branch / colour", () => {
    const commits = [
      makeCommit("c0", ["c1"], 1),
      makeCommit("c1", ["c2"], 2),
      makeCommit("c2", [], 3),
    ];
    const layout = computeGitGraphLayout(commits);

    expect(layout.vertices.map((v) => v.hash)).toEqual(["c0", "c1", "c2"]);
    expect(layout.vertices.map((v) => v.x)).toEqual([0, 0, 0]);
    expect(layout.branches).toHaveLength(1);
    expect(present(layout.branches[0]).colour).toBe(0);
    // Vertical segments only, no transitions.
    for (const seg of present(layout.branches[0]).segments) {
      expect(seg.p1.x).toBe(seg.p2.x);
    }
    expect(layout.vertices.every((v) => !v.isMerge)).toBe(true);
  });

  it("places a fork on a second colour and joins back", () => {
    const commits = [
      makeCommit("main-tip", ["base"], 1),
      makeCommit("feat-tip", ["base"], 2),
      makeCommit("base", [], 3),
    ];
    const layout = computeGitGraphLayout(commits, { headHash: "main-tip" });

    expect(layout.vertices.map((v) => v.x)).toEqual([0, 1, 0]);
    expect(layout.branches).toHaveLength(2);
    expect(layout.branches.map((b) => b.colour)).toEqual([0, 1]);
    expect(present(layout.vertices[0]).isCurrent).toBe(true);
    // Second branch has a transition (lockedFirst records horizontal direction).
    const second = present(layout.branches[1]);
    expect(second.segments.some((s) => s.p1.x !== s.p2.x)).toBe(true);
  });

  it("handles a merge between two already-placed vertices via parent branch", () => {
    // Diamond where the merge's second parent is already on a branch:
    // m merges a (on branch 0) and b (on branch 1).
    const commits = [
      makeCommit("m", ["a", "b"], 0),
      makeCommit("a", ["base"], 1),
      makeCommit("b", ["base"], 2),
      makeCommit("base", [], 3),
    ];
    const layout = computeGitGraphLayout(commits);

    expect(present(layout.vertices[0]).isMerge).toBe(true);
    expect(layout.vertices.map((v) => v.x)).toEqual([0, 0, 1, 0]);
    expect(layout.branches).toHaveLength(2);
    // All segments reference valid vertex rows.
    for (const branch of layout.branches) {
      for (const seg of branch.segments) {
        expect(seg.p1.y).toBeGreaterThanOrEqual(0);
        expect(seg.p2.y).toBeLessThan(commits.length);
      }
    }
    // Main-line branch segments follow the lastPoint.x < curPoint.x rule.
    const main = present(layout.branches[0]);
    for (const seg of main.segments) {
      expect(seg.lockedFirst).toBe(seg.p1.x < seg.p2.x);
    }
  });

  it("repairs parent-before-child input into one continuous branch", () => {
    // a7u2v9w was listed before its child e8b7d3a in the mock: the engine
    // moves it directly before its earliest parent (like the reference,
    // which expects parents later in the list).
    const commits = [
      makeCommit("tip", ["child"], 1),
      makeCommit("child", ["parent"], 2),
      makeCommit("parent", [], 3),
    ]
      .slice()
      .reverse();
    const layout = computeGitGraphLayout(commits);
    expect(layout.vertices.map((v) => v.hash)).toEqual([
      "tip",
      "child",
      "parent",
    ]);
    expect(layout.branches).toHaveLength(1);
  });

  it("marks headHash as current and tolerates unknown parents", () => {
    const commits = [makeCommit("tip", ["missing"], 1)];
    const layout = computeGitGraphLayout(commits, { headHash: "tip" });
    expect(layout.vertices).toHaveLength(1);
    expect(present(layout.vertices[0]).isCurrent).toBe(true);
    expect(layout.branches).toHaveLength(1);
  });
});

describe("filterReachableCommits", () => {
  it("keeps only commits reachable from the given tip", () => {
    const commits = [
      makeCommit("main-tip", ["base"], 1),
      makeCommit("feat-tip", ["fork"], 2),
      makeCommit("fork", ["root"], 3),
      makeCommit("base", ["root"], 4),
      makeCommit("root", [], 5),
    ];

    const reachable = filterReachableCommits(commits, "feat-tip");

    expect(reachable.map((c) => c.hash).sort()).toEqual([
      "feat-tip",
      "fork",
      "root",
    ]);
  });
});
