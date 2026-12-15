import { afterEach, describe, expect, it, vi } from "vitest";
import { gitErrorMessage } from "../src/gitRepoState";
import { selectedGitRepo, type GitControllerPorts } from "../src/gitSnapshot";
import {
  memorySelection,
  setup,
  snapshot,
  summaries,
} from "./gitController.fixtures";

afterEach(() => {
  vi.useRealTimers();
});

describe("gitErrorMessage", () => {
  it("reads errors and strings, else says it does not know", () => {
    expect(gitErrorMessage(new Error("boom"))).toBe("boom");
    expect(gitErrorMessage(new Error(""))).toBe("Unknown error");
    expect(gitErrorMessage("plain")).toBe("plain");
    expect(gitErrorMessage("")).toBe("Unknown error");
    expect(gitErrorMessage({ message: "not an Error" })).toBe("Unknown error");
  });
});

describe("GitRepoState", () => {
  it("publishes every change to subscribers until they leave or dispose", async () => {
    const { controller } = setup();
    const seen: boolean[] = [];
    const leave = controller.subscribe(() => {
      seen.push(controller.getSnapshot().loading);
    });
    await controller.refresh();
    expect(seen[0]).toBe(true);
    expect(controller.getSnapshot()).toMatchObject({
      loading: false,
      loaded: true,
      selectedRepoId: "/workspace/app",
    });
    const count = seen.length;
    leave();
    await controller.refresh();
    expect(seen).toHaveLength(count);
  });

  it("selects the remembered repository and remembers a new choice", async () => {
    const selection = memorySelection();
    selection.saved = "/workspace/api";
    const { controller, git } = setup(snapshot(), selection);
    git.repos.mockResolvedValue(summaries("app", "api"));
    await controller.refresh();
    expect(controller.getSnapshot().selectedRepoId).toBe("/workspace/api");
    expect(git.repo).toHaveBeenCalledWith("ws", "/workspace/api");

    controller.selectRepo("/workspace/app");
    expect(selection.saved).toBe("/workspace/app");
    expect(controller.getSnapshot().selectedRepoId).toBe("/workspace/app");
    await vi.waitFor(() => {
      expect(git.repo).toHaveBeenCalledWith("ws", "/workspace/app");
    });
    // Unknown or already selected ids change nothing.
    controller.selectRepo("/workspace/none");
    controller.selectRepo("/workspace/app");
    expect(controller.getSnapshot().selectedRepoId).toBe("/workspace/app");
  });

  it("works when the selection store fails", async () => {
    const broken: GitControllerPorts["selection"] = {
      load: () => Promise.reject(new Error("no storage")),
      save: () => Promise.reject(new Error("read-only")),
    };
    const { controller, git } = setup(snapshot(), broken);
    git.repos.mockResolvedValue(summaries("app", "api"));
    await controller.refresh();
    expect(controller.getSnapshot().selectedRepoId).toBe("/workspace/app");
    controller.selectRepo("/workspace/api");
    expect(controller.getSnapshot().selectedRepoId).toBe("/workspace/api");
  });

  it("follows a renamed repository by path and falls back to the first", async () => {
    const { controller, git } = setup();
    git.repos.mockResolvedValue(summaries("app", "api"));
    await controller.refresh();
    controller.selectRepo("/workspace/api");
    git.repos.mockResolvedValue({
      ok: true,
      repos: [
        { id: "app-id", name: "app", path: "/workspace/app" },
        { id: "api-id", name: "api", path: "/workspace/api" },
      ],
    });
    await controller.refresh({ withDetails: false });
    expect(controller.getSnapshot().selectedRepoId).toBe("api-id");
    git.repos.mockResolvedValue(summaries("other"));
    await controller.refresh({ withDetails: false });
    expect(controller.getSnapshot().selectedRepoId).toBe("/workspace/other");
  });

  it("keeps a repository loaded before any summary when its id changes", async () => {
    const { controller, git } = setup();
    await controller.ensureDetails("/workspace/app");
    expect(controller.getSnapshot().selectedRepoId).toBe("/workspace/app");
    git.repos.mockResolvedValue({
      ok: true,
      repos: [
        { id: "api-id", name: "api", path: "/workspace/api" },
        { id: "app-id", name: "app", path: "/workspace/app" },
      ],
    });
    await controller.refresh({ withDetails: false });
    expect(controller.getSnapshot().selectedRepoId).toBe("app-id");
  });

  it("moves loaded details to the branch and HEAD newer summaries report", async () => {
    const { controller, git } = setup();
    await controller.refresh();
    git.repos.mockResolvedValue({
      ok: true,
      repos: [
        {
          id: "/workspace/app",
          name: "app",
          path: "/workspace/app",
          current_branch: "dev",
          head_hash: "bbb",
        },
      ],
    });
    await controller.refresh({ silent: true, withDetails: false });
    const repo = selectedGitRepo(controller.getSnapshot());
    expect(repo).toMatchObject({ currentBranch: "dev", headHash: "bbb" });
    expect(repo?.changes).toHaveLength(1);
  });

  it("keeps unchanged polled details and the history loaded beyond them", async () => {
    const { controller, git } = setup(
      snapshot({ commits: [{ hash: "c2" }], has_more: true }),
    );
    await controller.refresh();
    git.history.mockResolvedValue({
      ok: true,
      repo_path: "/workspace/app",
      commits: [{ hash: "c1" }],
      has_more: false,
    });
    await controller.loadMoreHistory();
    const before = controller.getSnapshot();
    const shown = selectedGitRepo(before);

    await controller.refresh({ silent: true, force: true });
    const after = controller.getSnapshot();
    expect(selectedGitRepo(after)).toBe(shown);
    expect(after.repos).toBe(before.repos);
    expect(after.repoDetails).toBe(before.repoDetails);

    // A changed file replaces what changed and keeps the rest.
    git.repo.mockResolvedValueOnce({
      ok: true,
      snapshot: snapshot({
        commits: [{ hash: "c2" }],
        has_more: true,
        changes: [],
      }),
    });
    await controller.refresh({ silent: true, force: true });
    const changed = selectedGitRepo(controller.getSnapshot());
    expect(changed?.changes).toEqual([]);
    expect(changed?.commits.map((commit) => commit.hash)).toEqual(["c2", "c1"]);
    expect(changed?.commits).toBe(shown?.commits);
    expect(changed?.branches).toBe(shown?.branches);
  });

  it("shares a running refresh and loads details only once", async () => {
    const { controller, git } = setup();
    const first = controller.refresh();
    const second = controller.refresh({ withDetails: false });
    const third = controller.refresh();
    await Promise.all([first, second, third]);
    expect(git.repos).toHaveBeenCalledTimes(1);
    expect(git.repo).toHaveBeenCalledTimes(1);
    expect(await controller.ensureDetails("/workspace/app")).toBe(true);
    expect(git.repo).toHaveBeenCalledTimes(1);
    expect(
      await controller.ensureDetails("/workspace/app", { force: true }),
    ).toBe(true);
    expect(git.repo).toHaveBeenCalledTimes(2);
  });

  it("reports a failed details load only while nothing is shown", async () => {
    const { controller, git } = setup();
    git.repo.mockRejectedValueOnce(new Error("details failed"));
    await controller.refresh();
    expect(controller.getSnapshot()).toMatchObject({
      error: "details failed",
      detailsLoading: {},
    });
    await controller.refresh();
    git.repo.mockRejectedValueOnce(new Error("later failure"));
    await controller.refresh({ force: true });
    expect(controller.getSnapshot().error).toBeNull();
  });

  it("adds a repository an operation reports and keeps the selection", async () => {
    const { controller, git } = setup();
    await controller.refresh();
    git.operation.mockResolvedValueOnce({
      ok: true,
      snapshot: snapshot({ id: "/workspace/new", path: "/workspace/new" }),
    });
    await controller.stage("a.ts");
    const { repos, selectedRepoId, repoDetails } = controller.getSnapshot();
    expect(repos.map((repo) => repo.path)).toEqual([
      "/workspace/app",
      "/workspace/new",
    ]);
    expect(selectedRepoId).toBe("/workspace/app");
    expect(repoDetails["/workspace/new"]?.name).toBe("app");
  });

  it("throttles the automatic fetch when the panel shows again", async () => {
    vi.useFakeTimers();
    const { controller, git } = setup();
    const fetches = () =>
      git.operation.mock.calls.filter(
        ([, payload]) => payload.operation === "fetch",
      ).length;
    controller.setVisible(true);
    await vi.waitFor(() => {
      expect(fetches()).toBe(1);
    });
    controller.setVisible(false);
    controller.setVisible(true);
    await vi.advanceTimersByTimeAsync(100);
    expect(fetches()).toBe(1);
    controller.setVisible(false);
    await vi.advanceTimersByTimeAsync(10_000);
    controller.setVisible(true);
    await vi.waitFor(() => {
      expect(fetches()).toBe(2);
    });
    controller.dispose();
  });

  it("fetches and refreshes on request, reporting fetch errors", async () => {
    const { controller, git, notify } = setup();
    await controller.refresh();
    git.repo.mockClear();
    git.operation.mockRejectedValueOnce(new Error("offline"));
    await controller.fetchAndRefresh();
    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({ tone: "error", message: "offline" }),
    );
    // The refresh after the failed fetch still reloads the details.
    expect(git.repo).toHaveBeenCalledTimes(1);
  });
});
