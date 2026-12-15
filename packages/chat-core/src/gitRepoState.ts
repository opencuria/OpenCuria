/**
 * Loading layer of `GitController`: the immutable snapshot and its
 * subscribers, repository summaries with lazily loaded details, the
 * remembered selection and silent polling while the panel is visible.
 */

import {
  GIT_AUTO_FETCH_THROTTLE_MS,
  GIT_DETAILS_POLL_MS,
  GIT_POLL_INTERVAL_MS,
  keepLoadedGitHistory,
  normalizeRepoSnapshot,
  normalizeRepoSummary,
} from "./gitModel";
import {
  INITIAL_GIT_SNAPSHOT,
  selectedGitRepo,
  type GitControllerPorts,
  type GitNotice,
  type GitSnapshot,
  type GitTransport,
} from "./gitSnapshot";
import type { GitRepo, GitRepoSummary } from "./gitTypes";
import { isRecord } from "./records";
import { shareEqual } from "./structuralSharing";

/** Commits, changes, refs and repositories compare by their identity. */
function gitItemKey(item: unknown): unknown {
  return isRecord(item)
    ? (item["hash"] ?? item["path"] ?? item["name"])
    : undefined;
}

export function gitErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message || "Unknown error";
  return typeof error === "string" && error ? error : "Unknown error";
}

/** Loaded details follow the branch and HEAD their newer summaries report. */
function detailsAtSummaries(
  details: GitSnapshot["repoDetails"],
  summaries: GitRepoSummary[],
): GitSnapshot["repoDetails"] {
  let next = details;
  for (const summary of summaries) {
    const detail = next[summary.path];
    if (
      !detail ||
      (detail.currentBranch === summary.currentBranch &&
        detail.headHash === summary.headHash)
    )
      continue;
    next = {
      ...next,
      [summary.path]: {
        ...detail,
        currentBranch: summary.currentBranch,
        headHash: summary.headHash,
      },
    };
  }
  return next;
}

export abstract class GitRepoState {
  protected snapshot: GitSnapshot = INITIAL_GIT_SNAPSHOT;
  private readonly listeners = new Set<() => void>();
  private disposed = false;
  private visible = false;
  protected generation = 0;
  private pollGeneration = 0;
  private summaryTimer: ReturnType<typeof setInterval> | null = null;
  private detailsTimer: ReturnType<typeof setInterval> | null = null;
  private refreshTask: Promise<boolean> | null = null;
  private readonly detailsInFlight = new Set<string>();
  private lastAutoFetch: { key: string; at: number } | null = null;
  private selectionTask: Promise<void> | null = null;
  private selectedRepoPath: string | null = null;

  constructor(
    protected readonly git: GitTransport,
    readonly workspaceId: string,
    private readonly ports: GitControllerPorts,
  ) {}

  readonly getSnapshot = (): GitSnapshot => this.snapshot;

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  dispose(): void {
    this.disposed = true;
    this.generation += 1;
    this.stopPolling();
    this.listeners.clear();
  }

  // -- state ------------------------------------------------------------------

  protected set(patch: Partial<GitSnapshot>): void {
    if (this.disposed) return;
    this.snapshot = { ...this.snapshot, ...patch };
    for (const listener of this.listeners) listener();
  }

  protected current(gen: number): boolean {
    return !this.disposed && gen === this.generation;
  }

  get repo(): GitRepo | null {
    return selectedGitRepo(this.snapshot);
  }

  protected notify(
    tone: GitNotice["tone"],
    title: string,
    message?: string,
  ): void {
    if (!this.disposed)
      this.ports.notify({
        tone,
        title,
        ...(message === undefined ? {} : { message }),
      });
  }

  private applySummaries(next: GitRepoSummary[]): void {
    const selected = this.summaryToSelect(next);
    const selectedRepoId = selected?.id ?? "";
    if (selected) this.rememberSelection(selected.path);
    const changed = selectedRepoId !== this.snapshot.selectedRepoId;
    this.set({
      repos: shareEqual(this.snapshot.repos, next, gitItemKey),
      loaded: true,
      repoDetails: detailsAtSummaries(this.snapshot.repoDetails, next),
      selectedRepoId,
      ...(changed ? { expandedCommitHash: null } : {}),
    });
  }

  /**
   * The remembered repo, else the selected one (by id, then by path after a
   * rename), else the first.
   */
  private summaryToSelect(next: GitRepoSummary[]): GitRepoSummary | undefined {
    const { repos, selectedRepoId } = this.snapshot;
    const previous = repos.find((repo) => repo.id === selectedRepoId);
    return (
      next.find((repo) => repo.path === this.selectedRepoPath) ??
      next.find((repo) => repo.id === selectedRepoId) ??
      next.find((repo) => repo.path === previous?.path) ??
      next[0]
    );
  }

  private loadSelection(): Promise<void> {
    return (this.selectionTask ??= this.ports.selection
      .load()
      .then((path) => {
        this.selectedRepoPath = path;
      })
      .catch(() => {
        // Preferences are optional; Git must work when storage is unavailable.
      }));
  }

  private rememberSelection(path: string): void {
    if (this.selectedRepoPath === path) return;
    this.selectedRepoPath = path;
    void this.ports.selection.save(path).catch(() => {
      // Keep the selection in memory if the store cannot write.
    });
  }

  protected applyRepoSnapshot(repo: GitRepo): void {
    const summary: GitRepoSummary = {
      id: repo.id,
      name: repo.name,
      path: repo.path,
      currentBranch: repo.currentBranch,
      headHash: repo.headHash,
    };
    const index = this.snapshot.repos.findIndex(
      (item) => item.path === repo.path || item.id === repo.id,
    );
    const repos = [...this.snapshot.repos];
    if (index === -1) repos.push(summary);
    else repos[index] = summary;
    // Polls mostly return what is shown: keep it, so nothing re-renders.
    const previous = this.snapshot.repoDetails[repo.path];
    const details = previous
      ? shareEqual(previous, keepLoadedGitHistory(previous, repo), gitItemKey)
      : repo;
    this.set({
      repos: shareEqual(this.snapshot.repos, repos, gitItemKey),
      repoDetails:
        details === previous
          ? this.snapshot.repoDetails
          : { ...this.snapshot.repoDetails, [repo.path]: details },
      selectedRepoId: this.snapshot.selectedRepoId || repo.id,
    });
  }

  // -- lifecycle --------------------------------------------------------------

  /**
   * The panel became visible or hidden. Visible: load summaries, then the
   * selected repo's details, fetch silently (throttled) and poll. Hidden:
   * stop polling; late poll results are dropped.
   */
  setVisible(visible: boolean): void {
    if (this.visible === visible) return;
    this.visible = visible;
    if (!visible) {
      this.stopPolling();
      return;
    }
    void this.activate();
  }

  private async activate(): Promise<void> {
    const gen = this.generation;
    await this.refresh({ silent: this.snapshot.repos.length > 0 });
    if (!this.current(gen) || !this.visible) return;
    this.autoFetch();
    this.startPolling();
  }

  private autoFetch(): void {
    const repo = this.repo;
    if (!repo || !this.visible || this.snapshot.busyOperation) return;
    const key = repo.path;
    const now = Date.now();
    if (
      this.lastAutoFetch?.key === key &&
      now - this.lastAutoFetch.at < GIT_AUTO_FETCH_THROTTLE_MS
    )
      return;
    this.lastAutoFetch = { key, at: now };
    void this.fetchRemote({ silent: true });
  }

  /** Summaries, then the selected repo's details (unless `withDetails` is false). */
  refresh(
    options: { silent?: boolean; withDetails?: boolean; force?: boolean } = {},
  ): Promise<boolean> {
    if (this.refreshTask) {
      // A silent summaries poll may be in flight; still load details after it.
      if (options.withDetails === false) return this.refreshTask;
      return this.refreshTask.then(async (ok) => {
        await this.loadSelectedDetails(options.force === true, true);
        return ok;
      });
    }
    const holder: { task?: Promise<boolean> } = {};
    const task = this.loadSummaries(options).finally(() => {
      if (this.refreshTask === holder.task) this.refreshTask = null;
    });
    holder.task = task;
    this.refreshTask = task;
    return task;
  }

  private async loadSummaries(options: {
    silent?: boolean;
    withDetails?: boolean;
    force?: boolean;
  }): Promise<boolean> {
    const gen = this.generation;
    const silent = options.silent === true;
    if (!silent) this.set({ loading: true, error: null });
    try {
      const [res] = await Promise.all([
        this.git.repos(this.workspaceId),
        this.loadSelection(),
      ]);
      if (!this.current(gen)) return false;
      this.applySummaries(res.repos.map(normalizeRepoSummary));
      if (!silent) this.set({ loading: false, error: null });
      if (options.withDetails !== false)
        await this.loadSelectedDetails(options.force ?? silent, silent);
      return this.current(gen);
    } catch (error) {
      if (!this.current(gen)) return false;
      if (!silent || this.snapshot.repos.length === 0)
        this.set({ loading: false, error: gitErrorMessage(error) });
      return false;
    }
  }

  private async loadSelectedDetails(
    force: boolean,
    silent: boolean,
  ): Promise<void> {
    const repo = this.repo;
    if (repo) await this.ensureDetails(repo.path, { force, silent });
  }

  /** Load (or reload with `force`) one repo's full details. */
  async ensureDetails(
    repoPath: string,
    options: { force?: boolean; silent?: boolean } = {},
  ): Promise<boolean> {
    if (this.detailsInFlight.has(repoPath)) return false;
    if (!options.force && this.snapshot.repoDetails[repoPath]) return true;
    return this.loadDetails(repoPath, options.silent === true);
  }

  private async loadDetails(
    repoPath: string,
    silent: boolean,
  ): Promise<boolean> {
    const gen = this.generation;
    this.detailsInFlight.add(repoPath);
    this.set({
      detailsLoading: { ...this.snapshot.detailsLoading, [repoPath]: true },
    });
    try {
      const res = await this.git.repo(this.workspaceId, repoPath);
      if (!this.current(gen)) return false;
      this.applyRepoSnapshot(normalizeRepoSnapshot(res.snapshot));
      return true;
    } catch (error) {
      // Report only while nothing is shown yet.
      const shown = Object.keys(this.snapshot.repoDetails).length > 0;
      if (this.current(gen) && !silent && !shown)
        this.set({ error: gitErrorMessage(error) });
      return false;
    } finally {
      this.detailsInFlight.delete(repoPath);
      if (this.current(gen)) this.detailsLoaded(repoPath);
    }
  }

  private detailsLoaded(repoPath: string): void {
    this.set({
      detailsLoading: Object.fromEntries(
        Object.entries(this.snapshot.detailsLoading).filter(
          ([path]) => path !== repoPath,
        ),
      ),
    });
  }

  private startPolling(): void {
    if (this.summaryTimer || this.detailsTimer) return;
    const poll = ++this.pollGeneration;
    this.summaryTimer = setInterval(() => {
      if (poll !== this.pollGeneration || this.snapshot.busyOperation) return;
      void this.refresh({ silent: true, withDetails: false });
    }, GIT_POLL_INTERVAL_MS);
    this.detailsTimer = setInterval(() => {
      const repo = this.repo;
      if (poll !== this.pollGeneration || this.snapshot.busyOperation || !repo)
        return;
      // Reload loaded details; load them if an earlier request was lost.
      void this.ensureDetails(repo.path, {
        force: Boolean(this.snapshot.repoDetails[repo.path]),
        silent: true,
      });
    }, GIT_DETAILS_POLL_MS);
  }

  private stopPolling(): void {
    this.pollGeneration += 1;
    if (this.summaryTimer) clearInterval(this.summaryTimer);
    if (this.detailsTimer) clearInterval(this.detailsTimer);
    this.summaryTimer = null;
    this.detailsTimer = null;
  }

  /** Explicit Fetch + Refresh from the panel (errors are reported). */
  async fetchAndRefresh(): Promise<void> {
    if (this.repo) {
      this.lastAutoFetch = { key: this.repo.path, at: Date.now() };
      await this.fetchRemote();
    }
    await this.refresh({ silent: true, force: true });
  }

  selectRepo(id: string): void {
    if (this.disposed) return;
    const summary = this.snapshot.repos.find((repo) => repo.id === id);
    if (!summary || id === this.snapshot.selectedRepoId) return;
    this.rememberSelection(summary.path);
    this.set({ selectedRepoId: id, expandedCommitHash: null });
    const gen = this.generation;
    void this.ensureDetails(summary.path).then((ok) => {
      if (ok && this.current(gen)) void this.fetchRemote({ silent: true });
    });
  }

  /** Fetch the selected repository silently or with notices. */
  abstract fetchRemote(options?: { silent?: boolean }): Promise<boolean>;
}
