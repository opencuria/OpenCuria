/** Repositories, commits and changes in chat-core's model for the Git tests. */
import type {
  GitCommit,
  GitFileChange,
  GitRepo,
} from "@opencuria/chat-core/gitTypes";

export function gitCommit(
  hash: string,
  parents: string[] = [],
  message = `Commit ${hash}`,
): GitCommit {
  return {
    hash,
    message,
    author: "Ada",
    timestamp: "2026-11-03T10:00:00Z",
    parents,
  };
}

export function gitChange(
  path: string,
  overrides: Partial<GitFileChange> = {},
): GitFileChange {
  return {
    path,
    oldPath: null,
    status: "M",
    staged: false,
    stagedKind: null,
    unstaged: "M",
    conflict: null,
    ...overrides,
  };
}

/** A repository on `main` with two commits and a feature branch. */
export function gitRepo(overrides: Partial<GitRepo> = {}): GitRepo {
  return {
    id: "/workspace/app",
    name: "app",
    path: "/workspace/app",
    currentBranch: "main",
    headHash: "c2",
    branches: [
      {
        name: "main",
        tipHash: "c2",
        upstream: "origin/main",
        ahead: 0,
        behind: 0,
      },
      { name: "feature", tipHash: "f1", upstream: null, ahead: 0, behind: 0 },
    ],
    remoteRefs: [{ name: "origin/main", tipHash: "c2" }],
    remotes: ["origin"],
    defaultRemote: "origin",
    upstream: "origin/main",
    ahead: 0,
    behind: 0,
    mergeState: { merging: false, rebasing: false, cherryPicking: false },
    commits: [
      gitCommit("f1", ["c1"]),
      gitCommit("c2", ["c1"]),
      gitCommit("c1"),
    ],
    stashes: [],
    hasMore: false,
    historySkip: 0,
    historyLimit: 100,
    changes: [],
    ...overrides,
  };
}
