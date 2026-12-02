/**
 * Loading layer of `GitController`: the immutable snapshot and its
 * subscribers, repository summaries with lazily loaded details, the
 * remembered selection and silent polling while the panel is visible.
 */

import {
  GIT_AUTO_FETCH_THROTTLE_MS,
  GIT_DETAILS_POLL_MS,
  GIT_POLL_INTERVAL_MS,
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

export function gitErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message || "Unknown error";
  return typeof error === "string" && error ? error : "Unknown error";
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
    let repoDetails = this.snapshot.repoDetails;
    for (const summary of next) {
      const detail = repoDetails[summary.path];
      if (
        detail &&
        (detail.currentBranch !== summary.currentBranch ||
          detail.headHash !== summary.headHash)
      ) {
        repoDetails = {
          ...repoDetails,
          [summary.path]: {
            ...detail,
            currentBranch: summary.currentBranch,
            headHash: summary.headHash,
          },
        };
      }
    }
    const previous = this.snapshot.repos.find(
      (repo) => repo.id === this.snapshot.selectedRepoId,
    );
    const selected =
      next.find((repo) => repo.path === this.selectedRepoPath) ??
      next.find((repo) => repo.id === this.snapshot.selectedRepoId) ??
      (previous
        ? next.find((repo) => repo.path === previous.path)
        : undefined) ??
      next[0];
    const selectedRepoId = selected?.id ?? "";
    if (selected) this.rememberSelection(selected.path);
    const changed = selectedRepoId !== this.snapshot.selectedRepoId;
    this.set({
      repos: next,
      loaded: true,
      repoDetails,
      selectedRepoId,
      ...(changed ? { expandedCommitHash: null } : {}),
    });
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
    this.set({
      repos,
      repoDetails: { ...this.snapshot.repoDetails, [repo.path]: repo },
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
        const repo = this.repo;
        if (repo)
          await this.ensureDetails(repo.path, {
            force: options.force,
            silent: true,
          });
        return ok;
      });
    }
    const gen = this.generation;
    const silent = options.silent === true;
    const holder: { task?: Promise<boolean> } = {};
    const task = (async () => {
      if (!silent) this.set({ loading: true, error: null });
      try {
        const [res] = await Promise.all([
          this.git.repos(this.workspaceId),
          this.loadSelection(),
        ]);
        if (!this.current(gen)) return false;
        this.applySummaries((res.repos ?? []).map(normalizeRepoSummary));
        if (!silent) this.set({ loading: false, error: null });
        const repo = this.repo;
        if (options.withDetails !== false && repo)
          await this.ensureDetails(repo.path, {
            force: options.force ?? silent,
            silent,
          });
        return this.current(gen);
      } catch (error) {
        if (!this.current(gen)) return false;
        const message = gitErrorMessage(error);
        if (!silent || this.snapshot.repos.length === 0)
          this.set({ loading: false, error: message });
        return false;
      } finally {
        if (this.refreshTask === holder.task) this.refreshTask = null;
      }
    })();
    holder.task = task;
    this.refreshTask = task;
    return task;
  }

  /** Load (or reload with `force`) one repo's full details. */
  async ensureDetails(
    repoPath: string,
    options: { force?: boolean; silent?: boolean } = {},
  ): Promise<boolean> {
    if (this.detailsInFlight.has(repoPath)) return false;
    if (!options.force && this.snapshot.repoDetails[repoPath]) return true;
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
      if (!this.current(gen)) return false;
      if (!options.silent && !Object.keys(this.snapshot.repoDetails).length)
        this.set({ error: gitErrorMessage(error) });
      return false;
    } finally {
      this.detailsInFlight.delete(repoPath);
      if (this.current(gen)) {
        const detailsLoading = { ...this.snapshot.detailsLoading };
        delete detailsLoading[repoPath];
        this.set({ detailsLoading });
      }
    }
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
