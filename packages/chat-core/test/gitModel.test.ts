import { describe, expect, it } from "vitest";
import {
  GIT_HISTORY_LIMIT,
  bulkUnstagedGitPaths,
  chunkGitPaths,
  commitDetailsKey,
  conflictSnapshotOf,
  currentGitBranch,
  gitPushRemote,
  gitRefTagsByHash,
  isValidStashSelector,
  keepLoadedGitHistory,
  mergeGitHistoryPage,
  normalizeCommitDetails,
  normalizeRepoSnapshot,
  normalizeRepoSummary,
  remoteBranchLocalName,
  shallowGitRepo,
  stagedGitChanges,
  suggestRemoteAction,
  unstagedGitChanges,
} from "../src/gitModel";
import type {
  GitRepo,
  RawGitChange,
  RawGitRepoSnapshot,
  RawGitStash,
} from "../src/gitTypes";
import { present } from "./testUtils";

function rawRepo(
  overrides: Partial<RawGitRepoSnapshot> = {},
): RawGitRepoSnapshot {
  return {
    id: "",
    name: "",
    path: "/workspace/app",
    has_more: false,
    ...overrides,
  };
}

function change(overrides: Partial<RawGitChange>): RawGitChange {
  return {
    path: "a.txt",
    status: "M",
    staged: false,
    staged_kind: null,
    unstaged: null,
    conflict: null,
    ...overrides,
  };
}

function stash(selector: string): RawGitStash {
  return {
    selector,
    hash: `h-${selector}`,
    committer: "",
    committer_email: "",
    committer_date: "",
  };
}

/** A repo on `main` whose branch has the given tracking state. */
function onBranch(
  tracking: { upstream?: string | null; ahead?: number; behind?: number },
  extra: Partial<RawGitRepoSnapshot> = {},
): GitRepo {
  return normalizeRepoSnapshot(
    rawRepo({
      current_branch: "main",
      branches: [{ name: "main", tip_hash: "c1", ...tracking }],
      ...extra,
    }),
  );
}

describe("normalization", () => {
  it("fills what the wire omits and names a repo after its folder", () => {
    const repo = normalizeRepoSnapshot(rawRepo({ path: "/workspace/app/" }));
    expect(repo).toEqual({
      ...shallowGitRepo({
        id: "/workspace/app/",
        name: "app",
        path: "/workspace/app/",
        currentBranch: null,
        headHash: null,
      }),
      hasMore: false,
    });
    expect(normalizeRepoSnapshot(rawRepo({ path: "/" })).name).toBe("/");
    expect(
      normalizeRepoSummary({
        id: "r",
        name: "Named",
        path: "/x",
        head_hash: "h",
      }),
    ).toEqual({
      id: "r",
      name: "Named",
      path: "/x",
      currentBranch: null,
      headHash: "h",
    });
  });

  it("maps changes, commits, stashes and refs to the domain shape", () => {
    const repo = normalizeRepoSnapshot(
      rawRepo({
        current_branch: "main",
        head_hash: "c2",
        branches: [
          { name: "main", tip_hash: "c2", upstream: "origin/main", ahead: 1 },
        ],
        remote_refs: [{ name: "origin/main", tip_hash: "c1" }],
        remotes: ["origin"],
        merge_state: { merging: true, rebasing: false, cherry_picking: true },
        commits: [
          { hash: "c2", author_date: "2026-01-02", parents: ["c1"] },
          {
            hash: "c1",
            timestamp: "t",
            author_date: "2026-01-01",
            author_email: "a@x",
          },
        ],
        stashes: [{ ...stash("stash@{0}"), author_date: "d", base_hash: "c1" }],
        changes: [
          change({
            path: "x",
            status: "Z",
            staged_kind: "Q",
            unstaged: "untracked",
          }),
          change({
            path: "y",
            status: "U",
            conflict: "both modified",
            unstaged: "U",
          }),
          change({
            path: "z",
            status: "R",
            old_path: "w",
            staged: true,
            staged_kind: "R",
            conflict: "",
          }),
        ],
        history_skip: 50,
        history_limit: 25,
      }),
    );
    expect(repo.branches).toEqual([
      {
        name: "main",
        tipHash: "c2",
        upstream: "origin/main",
        ahead: 1,
        behind: 0,
      },
    ]);
    expect(repo.remoteRefs).toEqual([{ name: "origin/main", tipHash: "c1" }]);
    expect(repo.mergeState).toEqual({
      merging: true,
      rebasing: false,
      cherryPicking: true,
    });
    expect(
      repo.commits.map((c) => [c.hash, c.timestamp, c.email, c.parents]),
    ).toEqual([
      ["c2", "2026-01-02", "", ["c1"]],
      ["c1", "t", "a@x", []],
    ]);
    expect(repo.stashes[0]).toMatchObject({
      baseHash: "c1",
      timestamp: "d",
      message: "",
    });
    expect(repo.changes).toEqual([
      {
        path: "x",
        oldPath: null,
        status: "M",
        staged: false,
        stagedKind: null,
        unstaged: "untracked",
        conflict: null,
      },
      {
        path: "y",
        oldPath: null,
        status: "U",
        staged: false,
        stagedKind: null,
        unstaged: "U",
        conflict: "both modified",
      },
      {
        path: "z",
        oldPath: "w",
        status: "R",
        staged: true,
        stagedKind: "R",
        unstaged: null,
        conflict: null,
      },
    ]);
    expect([repo.historySkip, repo.historyLimit]).toEqual([50, 25]);
    expect(normalizeRepoSnapshot(rawRepo()).historyLimit).toBe(
      GIT_HISTORY_LIMIT,
    );
  });

  it("normalizes commit details and their files", () => {
    expect(
      normalizeCommitDetails({
        hash: "c1",
        message: "Fix",
        file_changes: [
          { old_path: "a", new_path: "b", status: "R", additions: 3 },
          { old_path: "c", new_path: "c", status: "?" },
        ],
      }),
    ).toEqual({
      hash: "c1",
      message: "Fix",
      parents: [],
      author: "",
      authorEmail: "",
      authorDate: "",
      committer: "",
      committerEmail: "",
      committerDate: "",
      body: "",
      fileChanges: [
        { oldPath: "a", newPath: "b", status: "R", additions: 3, deletions: 0 },
        { oldPath: "c", newPath: "c", status: "M", additions: 0, deletions: 0 },
      ],
    });
  });

  it("reads a single-repo snapshot from a conflict reply only", () => {
    const snapshot = rawRepo();
    expect(conflictSnapshotOf({ snapshot })).toBe(snapshot);
    expect(conflictSnapshotOf({ snapshot: { repos: [] } })).toBeNull();
    expect(conflictSnapshotOf({ snapshot: { path: 3 } })).toBeNull();
    expect(conflictSnapshotOf(null)).toBeNull();
    expect(conflictSnapshotOf("conflict")).toBeNull();
  });
});

describe("changes", () => {
  const repo = normalizeRepoSnapshot(
    rawRepo({
      changes: [
        change({ path: "both", staged: true, staged_kind: "M", unstaged: "M" }),
        change({ path: "staged", staged: true, staged_kind: "A" }),
        change({
          path: "conflict",
          staged_kind: "U",
          unstaged: "U",
          conflict: "both added",
        }),
        change({ path: "new", unstaged: "untracked" }),
      ],
    }),
  );

  it("lists both sides of a path and never shows a conflict as committable", () => {
    expect(stagedGitChanges(repo).map((c) => c.path)).toEqual([
      "both",
      "staged",
    ]);
    expect(unstagedGitChanges(repo).map((c) => c.path)).toEqual([
      "both",
      "conflict",
      "new",
    ]);
    expect(bulkUnstagedGitPaths(repo)).toEqual(["both", "new"]);
    expect(stagedGitChanges(null)).toEqual([]);
    expect(unstagedGitChanges(null)).toEqual([]);
    expect(bulkUnstagedGitPaths(null)).toEqual([]);
  });

  it("splits bulk paths into batches the backend accepts", () => {
    const paths = Array.from(
      { length: 513 },
      (_, index) => `f${String(index)}`,
    );
    expect(chunkGitPaths(paths).map((batch) => batch.length)).toEqual([
      256, 256, 1,
    ]);
    expect(chunkGitPaths(paths).flat()).toEqual(paths);
    expect(chunkGitPaths([])).toEqual([]);
  });
});

describe("branches and remotes", () => {
  it("finds the checked-out branch", () => {
    expect(currentGitBranch(onBranch({}))?.name).toBe("main");
    expect(currentGitBranch(onBranch({}, { current_branch: null }))).toBeNull();
    expect(
      currentGitBranch(onBranch({}, { current_branch: "gone" })),
    ).toBeNull();
    expect(currentGitBranch(null)).toBeNull();
  });

  it("suggests publish, sync, push, pull or nothing", () => {
    expect(suggestRemoteAction(onBranch({ upstream: null }), false)).toBe(
      "publish",
    );
    expect(
      suggestRemoteAction(
        onBranch({ upstream: "o/m", ahead: 1, behind: 1 }),
        false,
      ),
    ).toBe("sync");
    expect(
      suggestRemoteAction(onBranch({ upstream: "o/m", ahead: 2 }), false),
    ).toBe("push");
    expect(
      suggestRemoteAction(onBranch({ upstream: "o/m", behind: 3 }), false),
    ).toBe("pull");
    expect(suggestRemoteAction(onBranch({ upstream: "o/m" }), false)).toBe(
      "none",
    );
    // A running mutation or a detached HEAD suggests nothing.
    expect(suggestRemoteAction(onBranch({ upstream: null }), true)).toBe(
      "none",
    );
    expect(
      suggestRemoteAction(onBranch({}, { current_branch: null }), false),
    ).toBe("none");
  });

  it("pushes to the default remote, then origin, then the first remote", () => {
    expect(
      gitPushRemote(
        onBranch(
          {},
          { default_remote: "refs/remotes/upstream/main", remotes: ["origin"] },
        ),
      ),
    ).toBe("upstream");
    expect(
      gitPushRemote(
        onBranch({}, { default_remote: "fork", remotes: ["origin"] }),
      ),
    ).toBe("fork");
    expect(gitPushRemote(onBranch({}, { remotes: ["fork", "origin"] }))).toBe(
      "origin",
    );
    expect(gitPushRemote(onBranch({}, { remotes: ["fork", "mirror"] }))).toBe(
      "fork",
    );
    expect(gitPushRemote(onBranch({}))).toBeUndefined();
  });

  it("derives local branch names and checks stash selectors", () => {
    expect(remoteBranchLocalName("origin/feature/x")).toBe("feature/x");
    expect(remoteBranchLocalName("main")).toBe("main");
    expect(isValidStashSelector(" stash@{12} ")).toBe(true);
    expect(isValidStashSelector("stash@{}")).toBe(false);
    expect(isValidStashSelector("stash@{1234567890}")).toBe(false);
    expect(isValidStashSelector("stash@{0}; rm -rf /")).toBe(false);
  });

  it("tags commits with the branches and remote refs that point at them", () => {
    const repo = onBranch(
      {},
      {
        branches: [
          { name: "main", tip_hash: "c1" },
          { name: "dev", tip_hash: "c1" },
        ],
        remote_refs: [{ name: "origin/main", tip_hash: "c0" }],
      },
    );
    const tags = gitRefTagsByHash(repo);
    expect(tags.get("c1")).toEqual([
      { name: "main", remote: false, current: true },
      { name: "dev", remote: false, current: false },
    ]);
    expect(tags.get("c0")).toEqual([
      { name: "origin/main", remote: true, current: false },
    ]);
    expect(gitRefTagsByHash(null).size).toBe(0);
  });
});

describe("history pages", () => {
  const current = onBranch(
    {},
    {
      commits: [{ hash: "c3" }, { hash: "c2" }],
      stashes: [stash("stash@{0}")],
      has_more: true,
    },
  );

  it("appends unseen commits and keeps stashes after the first page", () => {
    const next = mergeGitHistoryPage(
      current,
      {
        ok: true,
        repo_path: current.path,
        commits: [{ hash: "c2" }, { hash: "c1" }, { hash: "c1" }],
        stashes: [stash("stash@{9}")],
        has_more: false,
      },
      2,
      2,
    );
    expect(next.commits.map((c) => c.hash)).toEqual(["c3", "c2", "c1"]);
    expect(next.stashes.map((s) => s.selector)).toEqual(["stash@{0}"]);
    expect([next.hasMore, next.historySkip, next.historyLimit]).toEqual([
      false,
      2,
      2,
    ]);
    expect(next.branches).toBe(current.branches);
  });

  it("replaces stashes from a first page and takes the server's paging", () => {
    const next = mergeGitHistoryPage(
      current,
      {
        ok: true,
        repo_path: current.path,
        stashes: [stash("stash@{1}")],
        has_more: true,
        history_skip: 7,
        history_limit: 9,
      },
      0,
      50,
    );
    expect(next.commits).toEqual(current.commits);
    expect(present(next.stashes[0]).selector).toBe("stash@{1}");
    expect([next.historySkip, next.historyLimit]).toEqual([7, 9]);
    // A first page without stashes keeps the known ones.
    const kept = mergeGitHistoryPage(
      current,
      { ok: true, repo_path: "", has_more: false },
      0,
      50,
    );
    expect(kept.stashes).toBe(current.stashes);
  });

  it("keeps the loaded pages while a reloaded first page is unchanged", () => {
    const loaded = mergeGitHistoryPage(
      current,
      {
        ok: true,
        repo_path: current.path,
        commits: [{ hash: "c1" }],
        has_more: false,
        history_skip: 2,
        history_limit: 2,
      },
      2,
      2,
    );
    const reloaded = onBranch(
      {},
      { commits: [{ hash: "c3" }, { hash: "c2" }] },
    );
    const kept = keepLoadedGitHistory(loaded, reloaded);
    expect(kept.commits.map((c) => c.hash)).toEqual(["c3", "c2", "c1"]);
    expect(kept.commits[0]).toBe(reloaded.commits[0]);
    expect([kept.hasMore, kept.historySkip, kept.historyLimit]).toEqual([
      false,
      2,
      2,
    ]);
    expect(kept.changes).toBe(reloaded.changes);
  });

  it.for([
    ["a new commit", [{ hash: "c4" }, { hash: "c3" }]],
    ["a rewritten history", [{ hash: "c3" }, { hash: "cx" }]],
    ["an empty history", []],
  ] as const)("starts over from the reloaded page after %s", ([, commits]) => {
    const loaded = onBranch(
      {},
      { commits: [{ hash: "c3" }, { hash: "c2" }, { hash: "c1" }] },
    );
    const reloaded = onBranch({}, { commits: [...commits] });
    expect(keepLoadedGitHistory(loaded, reloaded)).toBe(reloaded);
  });

  it("takes a reloaded page that is as long as the loaded history", () => {
    const reloaded = onBranch(
      {},
      { commits: [{ hash: "c3" }, { hash: "c2" }] },
    );
    expect(keepLoadedGitHistory(current, reloaded)).toBe(reloaded);
  });

  it("keys commit details per repository", () => {
    expect(commitDetailsKey("/a", "c1")).toBe("/a::c1");
    expect(commitDetailsKey("/a", "c1")).not.toBe(commitDetailsKey("/b", "c1"));
  });
});
