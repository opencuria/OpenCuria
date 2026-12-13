/**
 * Commit layer of `GitController`: lazy commit details (dropped after an
 * operation changes the repository), history paging and both sides of a
 * working-tree or commit diff.
 */

import {
  commitDetailsKey,
  mergeGitHistoryPage,
  normalizeCommitDetails,
} from "./gitModel";
import { GitRepoState, gitErrorMessage } from "./gitRepoState";
import type { GitFileRequest, GitRepo } from "./gitTypes";
import type { WorkspaceFileLink } from "./workspaceFiles";

/** A file side of the selected repository. */
type GitFileSide = Omit<GitFileRequest, "repoPath">;

export abstract class GitCommitHistory extends GitRepoState {
  /** Drop the cached commit details of a repository an operation changed. */
  protected invalidateCommitDetails(repoPath: string): void {
    const prefix = `${repoPath}::`;
    const without = <T>(record: Readonly<Record<string, T>>) =>
      Object.fromEntries(
        Object.entries(record).filter(([key]) => !key.startsWith(prefix)),
      ) as Record<string, T>;
    this.set({
      commitDetails: without(this.snapshot.commitDetails),
      commitDetailsLoading: without(this.snapshot.commitDetailsLoading),
      commitDetailsError: without(this.snapshot.commitDetailsError),
    });
  }

  async toggleCommitDetails(hash: string): Promise<void> {
    if (this.snapshot.expandedCommitHash === hash) {
      this.set({ expandedCommitHash: null });
      return;
    }
    await this.openCommitDetails(hash);
  }

  /** Show one commit's details; they reload after an operation. */
  async openCommitDetails(hash: string): Promise<void> {
    this.set({ expandedCommitHash: hash });
    await this.ensureCommitDetails(hash);
  }

  closeCommitDetails(): void {
    this.set({ expandedCommitHash: null });
  }

  async ensureCommitDetails(hash: string): Promise<void> {
    const repo = this.repo;
    if (!repo) return;
    const key = commitDetailsKey(repo.path, hash);
    if (
      this.snapshot.commitDetails[key] ||
      this.snapshot.commitDetailsLoading[key]
    )
      return;
    const gen = this.generation;
    this.set({
      commitDetailsLoading: {
        ...this.snapshot.commitDetailsLoading,
        [key]: true,
      },
      commitDetailsError: { ...this.snapshot.commitDetailsError, [key]: null },
    });
    try {
      const res = await this.git.commitDetails(
        this.workspaceId,
        repo.path,
        hash,
      );
      if (!this.current(gen)) return;
      this.set({
        commitDetails: {
          ...this.snapshot.commitDetails,
          [key]: normalizeCommitDetails(res.details),
        },
      });
    } catch (error) {
      if (!this.current(gen)) return;
      this.set({
        commitDetailsError: {
          ...this.snapshot.commitDetailsError,
          [key]: gitErrorMessage(error),
        },
      });
    } finally {
      if (this.current(gen))
        this.set({
          commitDetailsLoading: {
            ...this.snapshot.commitDetailsLoading,
            [key]: false,
          },
        });
    }
  }

  /** Loaded details with more history, while nothing else runs. */
  private canLoadMoreHistory(repo: GitRepo | null): repo is GitRepo {
    return (
      repo !== null &&
      repo.hasMore &&
      !this.snapshot.historyLoading &&
      !this.snapshot.busyOperation &&
      this.snapshot.repoDetails[repo.path] !== undefined
    );
  }

  /** Append the next history page (optionally filtered to one branch). */
  async loadMoreHistory(branch?: string): Promise<void> {
    const repo = this.repo;
    if (!this.canLoadMoreHistory(repo)) return;
    const gen = this.generation;
    const pageSize = repo.historyLimit;
    const skip = repo.commits.length;
    this.set({ historyLoading: true });
    try {
      const page = await this.git.history(this.workspaceId, repo.path, {
        limit: pageSize,
        skip,
        ...(branch ? { branch } : {}),
      });
      const current = this.snapshot.repoDetails[repo.path];
      if (!this.current(gen) || !current) return;
      this.set({
        repoDetails: {
          ...this.snapshot.repoDetails,
          [repo.path]: mergeGitHistoryPage(current, page, skip, pageSize),
        },
      });
    } catch (error) {
      if (this.current(gen))
        this.notify(
          "error",
          "Failed to load more history",
          gitErrorMessage(error),
        );
    } finally {
      if (this.current(gen)) this.set({ historyLoading: false });
    }
  }

  // -- diffs --------------------------------------------------------------------

  /** Both sides of a working-tree change (staged: HEAD→index, else index→worktree). */
  workingDiff(
    path: string,
    oldPath: string | null,
    staged: boolean,
  ): Promise<{ original: string; modified: string }> {
    return this.fileSides(
      {
        path: staged ? (oldPath ?? path) : path,
        revision: staged ? "head" : "index",
      },
      { path, revision: staged ? "index" : "worktree" },
    );
  }

  /** Both sides of one file in a commit (parent → commit). */
  commitDiff(
    hash: string,
    path: string,
    oldPath: string,
  ): Promise<{ original: string; modified: string }> {
    return this.fileSides(
      { path: oldPath, revision: `${hash}^` },
      { path, revision: hash },
    );
  }

  /** The contents of two sides of files in the selected repository. */
  private async fileSides(
    original: GitFileSide,
    modified: GitFileSide,
  ): Promise<{ original: string; modified: string }> {
    const repo = this.repo;
    if (!repo) throw new Error("No repository selected");
    const read = (side: GitFileSide) =>
      this.git.fileContent(this.workspaceId, { ...side, repoPath: repo.path });
    const [before, after] = await Promise.all([read(original), read(modified)]);
    return { original: before.content, modified: after.content };
  }

  /**
   * Streaming link to the new side of a change (staged: index, else
   * worktree; with `hash`: that commit), or null when it deletes the file.
   */
  async newFileLink(
    path: string,
    side: { staged: boolean } | { hash: string },
  ): Promise<WorkspaceFileLink | null> {
    const repo = this.repo;
    if (!repo) throw new Error("No repository selected");
    const revision =
      "hash" in side ? side.hash : side.staged ? "index" : "worktree";
    return this.git.fileLink(this.workspaceId, {
      repoPath: repo.path,
      path,
      revision,
    });
  }
}
