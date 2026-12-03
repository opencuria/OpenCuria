/**
 * Git state of one workspace, shared by the webapp Git store and the native
 * Git panel: light summaries plus lazy details, silent polling while the
 * panel is visible, serialized typed mutations (409 conflict snapshots are
 * applied) and lazy commit details.
 *
 * Snapshots are immutable (`gitSnapshot.ts`). Adapters observe them through
 * `subscribe` and `getSnapshot` (Vue `shallowRef`, React
 * `useSyncExternalStore`). Loading lives in `GitRepoState`, commit details,
 * history and diffs in `GitCommitHistory`; this layer runs the mutations.
 */

import {
  bulkUnstagedGitPaths,
  chunkGitPaths,
  conflictSnapshotOf,
  currentGitBranch,
  gitPushRemote,
  isValidStashSelector,
  normalizeRepoSnapshot,
  remoteBranchLocalName,
  stagedGitChanges,
} from "./gitModel";
import { GitCommitHistory } from "./gitCommitHistory";
import { gitErrorMessage } from "./gitRepoState";
import { selectedGitRepo } from "./gitSnapshot";
import { nonEmpty } from "./text";
import type { GitOperationRequest, GitRepo } from "./gitTypes";

interface OperationFeedback {
  successTitle?: string | undefined;
  successMessage?: string | undefined;
  errorTitle?: string | undefined;
}

/** One queued mutation: what it sends and how it reports. */
interface OperationRun {
  label: string;
  repoPath: string;
  payload: Omit<GitOperationRequest, "repo_path">;
  generation: number;
  feedback: OperationFeedback;
  silent: boolean;
}

/** Snapshot carried by an HTTP 409 merge conflict, else null. */
function mergeConflictSnapshot(error: unknown) {
  if (typeof error !== "object" || error === null) return null;
  const isConflict =
    "status" in error &&
    error.status === 409 &&
    "code" in error &&
    error.code === "conflict";
  return isConflict
    ? conflictSnapshotOf("data" in error ? error.data : undefined)
    : null;
}

export class GitController extends GitCommitHistory {
  private opQueue: Promise<void> = Promise.resolve();

  /**
   * Run one typed mutation against the selected repo: serialized, with busy
   * state, snapshot application (including 409 conflict snapshots) and a
   * notice. Never throws; true on success.
   */
  private runOperation(
    label: string,
    build: (repo: GitRepo) => Omit<GitOperationRequest, "repo_path">,
    feedback: OperationFeedback = {},
    options: { silent?: boolean } = {},
  ): Promise<boolean> {
    const repo = this.repo;
    if (!repo) {
      if (!options.silent) this.notify("error", "No repository selected");
      return Promise.resolve(false);
    }
    const run: OperationRun = {
      label,
      repoPath: repo.path,
      payload: build(repo),
      generation: this.generation,
      feedback,
      silent: options.silent ?? false,
    };
    const task = this.opQueue.then(() => this.execute(run));
    this.opQueue = task.then(
      () => undefined,
      () => undefined,
    );
    return task;
  }

  private async execute(run: OperationRun): Promise<boolean> {
    if (!this.current(run.generation)) return false;
    this.set({ busyOperation: run.label, lastConflict: false });
    try {
      const res = await this.git.operation(this.workspaceId, {
        ...run.payload,
        repo_path: run.repoPath,
      });
      if (!this.current(run.generation)) return false;
      this.operationSucceeded(run, normalizeRepoSnapshot(res.snapshot));
      return true;
    } catch (error) {
      if (this.current(run.generation)) this.operationFailed(run, error);
      return false;
    } finally {
      if (this.current(run.generation)) this.set({ busyOperation: null });
    }
  }

  private operationSucceeded(run: OperationRun, repo: GitRepo): void {
    this.applyRepoSnapshot(repo);
    this.invalidateCommitDetails(run.repoPath);
    if (this.snapshot.expandedCommitHash)
      void this.ensureCommitDetails(this.snapshot.expandedCommitHash);
    const { successTitle, successMessage } = run.feedback;
    if (successTitle && !run.silent)
      this.notify("success", successTitle, successMessage);
  }

  /** A 409 conflict applies its snapshot; other failures only report. */
  private operationFailed(run: OperationRun, error: unknown): void {
    const snapshot = mergeConflictSnapshot(error);
    if (snapshot) {
      this.applyRepoSnapshot(normalizeRepoSnapshot(snapshot));
      this.invalidateCommitDetails(run.repoPath);
      this.set({ lastConflict: true });
    }
    if (run.silent) return;
    if (snapshot)
      this.notify("warning", "Merge conflict", gitErrorMessage(error));
    else
      this.notify(
        "error",
        run.feedback.errorTitle ?? "Git operation failed",
        gitErrorMessage(error),
      );
  }

  /** Batched path mutation; stops at the first failed batch. */
  private async runPathsOperation(
    operation: "stage" | "unstage" | "discard",
    paths: string[],
    feedback: OperationFeedback,
  ): Promise<boolean> {
    const batches = chunkGitPaths(paths);
    for (const [index, batch] of batches.entries()) {
      const last = index === batches.length - 1;
      const ok = await this.runOperation(
        operation,
        () => ({ operation, paths: batch }),
        last ? feedback : { errorTitle: feedback.errorTitle },
      );
      if (!ok) return false;
    }
    return true;
  }

  stage(path: string): Promise<boolean> {
    return this.runOperation(
      "stage",
      () => ({ operation: "stage", paths: [path] }),
      { errorTitle: "Stage failed" },
    );
  }

  unstage(path: string): Promise<boolean> {
    return this.runOperation(
      "unstage",
      () => ({ operation: "unstage", paths: [path] }),
      { errorTitle: "Unstage failed" },
    );
  }

  stageAll(): Promise<boolean> {
    return this.runPathsOperation("stage", bulkUnstagedGitPaths(this.repo), {
      errorTitle: "Stage all failed",
    });
  }

  unstageAll(): Promise<boolean> {
    return this.runPathsOperation(
      "unstage",
      stagedGitChanges(this.repo).map((change) => change.path),
      { errorTitle: "Unstage all failed" },
    );
  }

  discard(path: string): Promise<boolean> {
    return this.runOperation(
      "discard",
      () => ({ operation: "discard", paths: [path] }),
      {
        successTitle: "Discarded changes",
        successMessage: path,
        errorTitle: "Discard failed",
      },
    );
  }

  /** Discard the confirmed paths (untracked files are deleted). */
  discardAll(paths: string[]): Promise<boolean> {
    return this.runPathsOperation("discard", paths, {
      successTitle: "Discarded changes",
      successMessage:
        paths.length === 1 ? paths[0] : `${String(paths.length)} files`,
      errorTitle: "Discard all failed",
    });
  }

  /** Small-model subject for staged (else all) changes; null on failure. */
  async generateCommitMessage(): Promise<string | null> {
    const repo = this.repo;
    if (!repo || this.snapshot.generatingCommitMessage) return null;
    const gen = this.generation;
    this.set({ generatingCommitMessage: true });
    try {
      const res = await this.git.commitMessage(this.workspaceId, repo.path);
      // Read the selection again: it can change while the request runs.
      const selected = selectedGitRepo(this.snapshot);
      if (!this.current(gen) || selected?.path !== repo.path) return null;
      return res.message.trim() || null;
    } catch (error) {
      if (this.current(gen))
        this.notify(
          "error",
          "Failed to generate commit message",
          gitErrorMessage(error),
        );
      return null;
    } finally {
      if (this.current(gen)) this.set({ generatingCommitMessage: false });
    }
  }

  /**
   * Commit staged changes (or conclude a merge); with `andPush` the push runs
   * after a commit.
   */
  async commit(message: string, andPush = false): Promise<boolean> {
    const repo = this.repo;
    const trimmed = message.trim();
    if (
      !repo ||
      !trimmed ||
      (!stagedGitChanges(repo).length && !repo.mergeState.merging)
    )
      return false;
    const ok = await this.runOperation(
      "commit",
      () => ({ operation: "commit", message: trimmed }),
      {
        successTitle: `Committed on ${repo.currentBranch ?? "detached HEAD"}`,
        errorTitle: "Commit failed",
      },
    );
    return ok && andPush ? this.push() : ok;
  }

  push(): Promise<boolean> {
    const repo = this.repo;
    const branch = currentGitBranch(repo);
    if (!repo || !branch) {
      this.notify("error", "Cannot push while HEAD is detached");
      return Promise.resolve(false);
    }
    // A branch without upstream reports ahead 0 but still needs a publish.
    if (branch.ahead === 0 && branch.upstream) {
      this.notify("info", "Everything up to date");
      return Promise.resolve(true);
    }
    const remote = gitPushRemote(repo);
    if (!branch.upstream)
      return this.runOperation(
        "push",
        () => ({
          operation: "push",
          ...(remote ? { remote } : {}),
          set_upstream: true,
        }),
        {
          successTitle: `Published ${branch.name} to ${remote ?? "origin"}`,
          errorTitle: "Push failed",
        },
      );
    return this.runOperation(
      "push",
      () => ({ operation: "push", ...(remote ? { remote } : {}) }),
      {
        successTitle: `Pushed to ${remote ?? "origin"}/${branch.name}`,
        errorTitle: "Push failed",
      },
    );
  }

  fetchRemote(options: { silent?: boolean } = {}): Promise<boolean> {
    const repo = this.repo;
    if (!repo || this.snapshot.busyOperation || repo.remotes.length === 0)
      return Promise.resolve(false);
    return this.runOperation(
      "fetch",
      () => ({ operation: "fetch" }),
      { errorTitle: "Fetch failed" },
      options,
    );
  }

  pull(): Promise<boolean> {
    return this.runOperation("pull", () => ({ operation: "pull" }), {
      successTitle: "Pulled latest changes",
      errorTitle: "Pull failed",
    });
  }

  sync(): Promise<boolean> {
    return this.runOperation("sync", () => ({ operation: "sync" }), {
      successTitle: "Synced with remote",
      errorTitle: "Sync failed",
    });
  }

  checkoutBranch(name: string): Promise<boolean> {
    return this.runOperation(
      "checkout_branch",
      () => ({ operation: "checkout_branch", branch: name }),
      { successTitle: `Checked out ${name}`, errorTitle: "Checkout failed" },
    );
  }

  checkoutCommit(hash: string): Promise<boolean> {
    return this.runOperation(
      "checkout_commit",
      () => ({ operation: "checkout_commit", commit: hash }),
      {
        successTitle: "Detached HEAD",
        successMessage: `Checked out commit ${hash.slice(0, 8)}`,
        errorTitle: "Checkout failed",
      },
    );
  }

  /** Track a remote branch locally; `localName` defaults to the branch name. */
  checkoutRemoteBranch(
    remoteRef: string,
    localName?: string,
  ): Promise<boolean> {
    const local = localName?.trim();
    return this.runOperation(
      "checkout_remote_branch",
      () => ({
        operation: "checkout_remote_branch",
        remote_ref: remoteRef,
        ...(local ? { local_name: local } : {}),
      }),
      {
        successTitle: `Checked out ${nonEmpty(local) ?? remoteBranchLocalName(remoteRef)}`,
        errorTitle: "Checkout failed",
      },
    );
  }

  createBranch(
    name: string,
    fromHash: string,
    checkout: boolean,
  ): Promise<boolean> {
    const trimmed = name.trim();
    if (!trimmed) return Promise.resolve(false);
    return this.runOperation(
      "create_branch",
      () => ({
        operation: "create_branch",
        branch: trimmed,
        ...(fromHash ? { start_point: fromHash } : {}),
        checkout,
      }),
      {
        successTitle: checkout
          ? `Checked out ${trimmed}`
          : `Created branch ${trimmed}`,
        errorTitle: "Create branch failed",
      },
    );
  }

  renameBranch(oldName: string, newName: string): Promise<boolean> {
    const trimmed = newName.trim();
    if (!trimmed) return Promise.resolve(false);
    if (trimmed === oldName) return Promise.resolve(true);
    return this.runOperation(
      "rename_branch",
      () => ({
        operation: "rename_branch",
        new_branch: trimmed,
        ...(oldName ? { old_branch: oldName } : {}),
      }),
      {
        successTitle: `Renamed branch to ${trimmed}`,
        errorTitle: "Rename branch failed",
      },
    );
  }

  deleteBranch(name: string): Promise<boolean> {
    if (name === this.repo?.currentBranch) return Promise.resolve(false);
    return this.runOperation(
      "delete_branch",
      () => ({ operation: "delete_branch", branch: name }),
      {
        successTitle: `Deleted branch ${name}`,
        errorTitle: "Delete branch failed",
      },
    );
  }

  mergeIntoCurrent(branch: string): Promise<boolean> {
    return this.runOperation(
      "merge_into_current",
      (repo) => ({
        operation: "merge_into_current",
        branch,
        ...(repo.currentBranch
          ? { message: `Merge branch '${branch}' into ${repo.currentBranch}` }
          : {}),
      }),
      { successTitle: "Merged successfully", errorTitle: "Merge failed" },
    );
  }

  mergeCurrentInto(target: string): Promise<boolean> {
    return this.runOperation(
      "merge_current_into",
      (repo) => ({
        operation: "merge_current_into",
        target,
        ...(repo.currentBranch
          ? { message: `Merge branch '${repo.currentBranch}' into ${target}` }
          : {}),
      }),
      { successTitle: "Merged successfully", errorTitle: "Merge failed" },
    );
  }

  mergeAbort(): Promise<boolean> {
    return this.runOperation(
      "merge_abort",
      () => ({ operation: "merge_abort" }),
      { successTitle: "Merge aborted", errorTitle: "Abort merge failed" },
    );
  }

  private stashOperation(
    operation: "stash_apply" | "stash_pop" | "stash_drop",
    selector: string,
    done: string,
    failed: string,
  ): Promise<boolean> {
    const stash = selector.trim();
    if (!isValidStashSelector(stash)) return Promise.resolve(false);
    return this.runOperation(operation, () => ({ operation, stash }), {
      successTitle: `${done} ${stash}`,
      errorTitle: failed,
    });
  }

  applyStash(selector: string): Promise<boolean> {
    return this.stashOperation(
      "stash_apply",
      selector,
      "Applied",
      "Apply stash failed",
    );
  }

  popStash(selector: string): Promise<boolean> {
    return this.stashOperation(
      "stash_pop",
      selector,
      "Popped",
      "Pop stash failed",
    );
  }

  dropStash(selector: string): Promise<boolean> {
    return this.stashOperation(
      "stash_drop",
      selector,
      "Dropped",
      "Drop stash failed",
    );
  }

  createBranchFromStash(selector: string, branch: string): Promise<boolean> {
    const stash = selector.trim();
    const name = branch.trim();
    if (!isValidStashSelector(stash) || !name) return Promise.resolve(false);
    return this.runOperation(
      "create_branch_from_stash",
      () => ({ operation: "stash_branch", stash, branch: name }),
      {
        successTitle: `Created branch ${name} from ${stash}`,
        errorTitle: "Create branch from stash failed",
      },
    );
  }
}
