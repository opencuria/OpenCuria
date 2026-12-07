import { renderHook } from "@testing-library/react-native";
import { commitBadges, gitListItems, useGitGraph } from "./gitPanelModel";
import { gitChange, gitCommit, gitRepo } from "./gitRepo.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

describe("gitListItems", () => {
  const changes = {
    staged: [gitChange("src/a.ts", { staged: true, stagedKind: "M" })],
    unstaged: [gitChange("src/b.ts"), gitChange("src/c.ts")],
  };

  it("lists staged changes, changes, then the commits", () => {
    const items = gitListItems({
      changes,
      open: { staged: true, unstaged: true },
      commits: [gitCommit("c1")],
      isUnborn: false,
    });
    expect(items.map((item) => item.key)).toEqual([
      "group-staged",
      "s:src/a.ts",
      "group-changes",
      "u:src/b.ts",
      "u:src/c.ts",
      "graph-header",
      "c:c1",
    ]);
    expect(items.at(-1)).toMatchObject({ type: "commit", index: 0 });
  });

  it("folds closed groups and says when a group or the history is empty", () => {
    const items = gitListItems({
      changes: { staged: [], unstaged: changes.unstaged },
      open: { staged: true, unstaged: false },
      commits: [],
      isUnborn: true,
    });
    expect(items).toEqual([
      { type: "changes-group", key: "group-staged", side: "staged" },
      { type: "empty", key: "empty-staged", text: "No staged changes" },
      { type: "changes-group", key: "group-changes", side: "unstaged" },
      { type: "graph-header", key: "graph-header" },
      {
        type: "graph-empty",
        key: "graph-empty",
        text: "No commits yet — commit something to start the history",
      },
    ]);
    expect(
      gitListItems({
        changes: { staged: [], unstaged: [] },
        open: { staged: false, unstaged: true },
        commits: [],
        isUnborn: false,
      }).filter((item) => item.type !== "changes-group"),
    ).toEqual([
      { type: "empty", key: "empty-changes", text: "No changes" },
      { type: "graph-header", key: "graph-header" },
      { type: "graph-empty", key: "graph-empty", text: "No commits to show" },
    ]);
  });
});

describe("useGitGraph", () => {
  it("lays out every commit with badges and a column that fits the lanes", () => {
    const repo = gitRepo();
    const { result } = renderHook(() => useGitGraph(repo, null));
    const graph = result.current;
    expect(graph.activeFilter).toBeNull();
    expect(graph.commits.map((commit) => commit.hash)).toEqual([
      "f1",
      "c2",
      "c1",
    ]);
    expect(graph.rows).toHaveLength(3);
    expect(graph.width).toBeGreaterThan(0);
    expect(graph.refGroups.get("c2")?.[0]).toMatchObject({
      local: { name: "main", current: true },
    });
  });

  it("shows one branch's history when filtered, once that branch exists", () => {
    const repo = gitRepo();
    const filtered = renderHook(() => useGitGraph(repo, "main")).result.current;
    expect(filtered.activeFilter).toBe("main");
    expect(filtered.commits.map((commit) => commit.hash)).toEqual(["c2", "c1"]);
    const unknown = renderHook(() => useGitGraph(repo, "gone")).result.current;
    expect(unknown.activeFilter).toBeNull();
    expect(unknown.commits).toHaveLength(3);
  });

  it("has nothing to draw without a repository", () => {
    const { result } = renderHook(() => useGitGraph(null, "main"));
    expect(result.current).toMatchObject({
      activeFilter: null,
      commits: [],
      rows: [],
    });
    expect(result.current.refGroups.size).toBe(0);
  });
});

describe("commitBadges", () => {
  it("puts a detached HEAD badge before the commit's branches", () => {
    const repo = gitRepo({ currentBranch: null });
    const graph = renderHook(() => useGitGraph(repo, null)).result.current;
    const tip = gitCommit("c2", ["c1"]);
    const badges = commitBadges(graph, tip, "c2");
    expect(badges[0]).toMatchObject({ key: "head:HEAD", isHead: true });
    expect(badges.length).toBeGreaterThan(1);
    expect(commitBadges(graph, tip, null)).toEqual(badges.slice(1));
    expect(commitBadges(graph, gitCommit("zz"), null)).toEqual([]);
  });
});
