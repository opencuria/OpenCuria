import { describe, expect, it } from "vitest";
import type { GitCommitHistory } from "../src/gitCommitHistory";
import { commitDetailsKey } from "../src/gitModel";
import { selectedGitRepo } from "../src/gitSnapshot";
import type {
  RawGitCommitDetailsResponse,
  RawGitFileContent,
  RawGitHistoryResponse,
} from "../src/gitTypes";
import { setup, snapshot } from "./gitController.fixtures";

const KEY = commitDetailsKey("/workspace/app", "c1");

function details(hash = "c1"): RawGitCommitDetailsResponse {
  return {
    ok: true,
    repo_path: "/workspace/app",
    details: { hash, message: `Commit ${hash}` },
  };
}

function page(hashes: string[], hasMore: boolean): RawGitHistoryResponse {
  return {
    ok: true,
    repo_path: "/workspace/app",
    commits: hashes.map((hash) => ({ hash })),
    has_more: hasMore,
  };
}

function content(text: string): RawGitFileContent {
  return { ok: true, content: text, revision: "r", exists: true };
}

/** The controller's history layer with the app repository and its details loaded. */
async function loaded(...args: Parameters<typeof setup>) {
  const harness = setup(...args);
  await harness.controller.refresh();
  const history: GitCommitHistory = harness.controller;
  return { ...harness, history };
}

describe("commit details", () => {
  it("loads a commit's details once and toggles them", async () => {
    const { history, git } = await loaded();
    git.commitDetails.mockResolvedValue(details());
    await history.toggleCommitDetails("c1");
    expect(history.getSnapshot()).toMatchObject({
      expandedCommitHash: "c1",
      commitDetailsLoading: { [KEY]: false },
      commitDetailsError: { [KEY]: null },
    });
    expect(history.getSnapshot().commitDetails[KEY]?.message).toBe("Commit c1");
    await history.toggleCommitDetails("c1");
    expect(history.getSnapshot().expandedCommitHash).toBeNull();
    await history.openCommitDetails("c1");
    expect(git.commitDetails).toHaveBeenCalledTimes(1);
    expect(git.commitDetails).toHaveBeenCalledWith(
      "ws",
      "/workspace/app",
      "c1",
    );
    history.closeCommitDetails();
    expect(history.getSnapshot().expandedCommitHash).toBeNull();
  });

  it("keeps the error of a failed load and retries on the next open", async () => {
    const { history, git } = await loaded();
    git.commitDetails.mockRejectedValueOnce(new Error("gone"));
    await history.openCommitDetails("c1");
    expect(history.getSnapshot().commitDetailsError[KEY]).toBe("gone");
    expect(history.getSnapshot().commitDetails[KEY]).toBeUndefined();
    git.commitDetails.mockResolvedValueOnce(details());
    await history.ensureCommitDetails("c1");
    expect(history.getSnapshot().commitDetailsError[KEY]).toBeNull();
    expect(history.getSnapshot().commitDetails[KEY]).toBeDefined();
  });

  it("drops the details of a repository an operation changed", async () => {
    const { history, controller, git } = await loaded();
    git.commitDetails.mockResolvedValue(details());
    await history.ensureCommitDetails("c1");
    await controller.stage("a.ts");
    expect(history.getSnapshot().commitDetails).toEqual({});
    await history.ensureCommitDetails("c1");
    expect(git.commitDetails).toHaveBeenCalledTimes(2);
  });

  it("ignores details that arrive after dispose and needs a repository", async () => {
    const { history, git } = await loaded();
    let answer!: (value: RawGitCommitDetailsResponse) => void;
    git.commitDetails.mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const pending = history.ensureCommitDetails("c1");
    history.dispose();
    answer(details());
    await pending;
    expect(history.getSnapshot().commitDetails).toEqual({});

    const empty = setup();
    await empty.controller.ensureCommitDetails("c1");
    expect(empty.git.commitDetails).not.toHaveBeenCalled();
  });
});

describe("history", () => {
  it("appends the next page from the loaded commit count", async () => {
    const { history, git } = await loaded(
      snapshot({ commits: [{ hash: "c3" }], has_more: true, history_limit: 2 }),
    );
    git.history.mockResolvedValueOnce(page(["c2", "c1"], false));
    await history.loadMoreHistory("main");
    expect(git.history).toHaveBeenCalledWith("ws", "/workspace/app", {
      limit: 2,
      skip: 1,
      branch: "main",
    });
    const repo = selectedGitRepo(history.getSnapshot());
    expect(repo?.commits.map((commit) => commit.hash)).toEqual([
      "c3",
      "c2",
      "c1",
    ]);
    expect(repo?.hasMore).toBe(false);
    expect(history.getSnapshot().historyLoading).toBe(false);
    // Nothing more to load.
    await history.loadMoreHistory();
    expect(git.history).toHaveBeenCalledTimes(1);
  });

  it("loads one page at a time and reports a failed page", async () => {
    const { history, git, notify } = await loaded(snapshot({ has_more: true }));
    let answer!: (value: RawGitHistoryResponse) => void;
    git.history.mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const first = history.loadMoreHistory();
    await history.loadMoreHistory();
    expect(git.history).toHaveBeenCalledTimes(1);
    expect(history.getSnapshot().historyLoading).toBe(true);
    answer(page(["c9"], true));
    await first;

    git.history.mockRejectedValueOnce(new Error("timeout"));
    await history.loadMoreHistory();
    expect(notify).toHaveBeenCalledWith({
      tone: "error",
      title: "Failed to load more history",
      message: "timeout",
    });
    expect(history.getSnapshot().historyLoading).toBe(false);
    // Without the branch filter the request carries no branch.
    expect(git.history.mock.calls[1]?.[2]).toEqual({ limit: 50, skip: 1 });
  });

  it("waits for details before paging", async () => {
    const { controller, git } = setup(snapshot({ has_more: true }));
    git.repo.mockRejectedValueOnce(new Error("details failed"));
    await controller.refresh();
    await controller.loadMoreHistory();
    expect(git.history).not.toHaveBeenCalled();
  });
});

describe("diffs and file links", () => {
  it("reads both sides of staged, unstaged and commit changes", async () => {
    const { history, git } = await loaded();
    git.fileContent.mockImplementation((_ws, file) =>
      Promise.resolve(content(`${file.revision} side`)),
    );
    await expect(history.workingDiff("b.ts", "a.ts", true)).resolves.toEqual({
      original: "head side",
      modified: "index side",
    });
    expect(git.fileContent).toHaveBeenNthCalledWith(1, "ws", {
      path: "a.ts",
      revision: "head",
      repoPath: "/workspace/app",
    });
    await history.workingDiff("b.ts", null, false);
    expect(git.fileContent.mock.calls.slice(2).map((call) => call[1])).toEqual([
      { path: "b.ts", revision: "index", repoPath: "/workspace/app" },
      { path: "b.ts", revision: "worktree", repoPath: "/workspace/app" },
    ]);
    await expect(history.commitDiff("c1", "new.ts", "old.ts")).resolves.toEqual(
      { original: "c1^ side", modified: "c1 side" },
    );
    expect(git.fileContent.mock.calls[4]?.[1]).toMatchObject({
      path: "old.ts",
      revision: "c1^",
    });
  });

  it("links the new side of a change by revision", async () => {
    const { history, git } = await loaded();
    git.fileLink.mockResolvedValue(null);
    await expect(
      history.newFileLink("a.ts", { staged: true }),
    ).resolves.toBeNull();
    await history.newFileLink("a.ts", { staged: false });
    await history.newFileLink("a.ts", { hash: "c1" });
    expect(git.fileLink.mock.calls.map((call) => call[1].revision)).toEqual([
      "index",
      "worktree",
      "c1",
    ]);
  });

  it("refuses diffs and links without a selected repository", async () => {
    const { controller, git } = setup();
    git.repos.mockResolvedValue({ ok: true, repos: [] });
    await controller.refresh();
    await expect(controller.workingDiff("a", null, true)).rejects.toThrow(
      "No repository selected",
    );
    await expect(controller.newFileLink("a", { hash: "c" })).rejects.toThrow(
      "No repository selected",
    );
    expect(git.fileContent).not.toHaveBeenCalled();
    expect(git.fileLink).not.toHaveBeenCalled();
  });
});
