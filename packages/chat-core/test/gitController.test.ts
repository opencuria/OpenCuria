import { afterEach, describe, expect, it, vi } from "vitest";
import { GitController } from "../src/gitController";
import {
  selectedGitRepo,
  type GitSelectionStore,
  type GitTransport,
} from "../src/gitSnapshot";
import type { RawGitRepoSnapshot } from "../src/gitTypes";

function snapshot(patch: Partial<RawGitRepoSnapshot> = {}): RawGitRepoSnapshot {
  return {
    id: "/workspace/app",
    name: "app",
    path: "/workspace/app",
    current_branch: "main",
    head_hash: "aaa",
    branches: [
      {
        name: "main",
        tip_hash: "aaa",
        upstream: "origin/main",
        ahead: 1,
        behind: 0,
      },
    ],
    remote_refs: [{ name: "origin/main", tip_hash: "000" }],
    remotes: ["origin"],
    default_remote: null,
    upstream: "origin/main",
    ahead: 1,
    behind: 0,
    merge_state: { merging: false, rebasing: false, cherry_picking: false },
    commits: [],
    stashes: [],
    has_more: false,
    history_skip: 0,
    history_limit: 50,
    changes: [
      {
        path: "a.ts",
        old_path: null,
        status: "M",
        staged: true,
        staged_kind: "M",
        unstaged: null,
        conflict: null,
      },
    ],
    ...patch,
  };
}

function summaries(...names: string[]) {
  return {
    ok: true,
    repos: names.map((name) => ({
      id: `/workspace/${name}`,
      name,
      path: `/workspace/${name}`,
      current_branch: "main",
      head_hash: "aaa",
    })),
  };
}

function apiError(
  status: number,
  message: string,
  code: string,
  data?: unknown,
) {
  return Object.assign(new Error(message), { status, code, data });
}

function memorySelection(): GitSelectionStore & { saved: string | null } {
  return {
    saved: null,
    load() {
      return Promise.resolve(this.saved);
    },
    save(path) {
      this.saved = path;
      return Promise.resolve();
    },
  };
}

function setup(
  repo: RawGitRepoSnapshot = snapshot(),
  selection: GitSelectionStore = memorySelection(),
) {
  const git = {
    repos: vi.fn<GitTransport["repos"]>(() =>
      Promise.resolve(summaries("app")),
    ),
    repo: vi.fn<GitTransport["repo"]>((_workspace, path) =>
      Promise.resolve({ ok: true, snapshot: { ...repo, id: path, path } }),
    ),
    history: vi.fn(),
    commitDetails: vi.fn(),
    operation: vi.fn<GitTransport["operation"]>(() =>
      Promise.resolve({ ok: true, snapshot: repo }),
    ),
    commitMessage: vi.fn<GitTransport["commitMessage"]>(() =>
      Promise.resolve({ message: " Subject " }),
    ),
    fileContent: vi.fn(),
    fileLink: vi.fn(),
  };
  const notify = vi.fn();
  const controller = new GitController(git, "ws", { notify, selection });
  return { git, notify, controller, selection };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("GitController loading", () => {
  it("loads summaries, then the selected repository's details", async () => {
    const { controller, git } = setup();
    await controller.refresh();
    const repo = selectedGitRepo(controller.getSnapshot());
    expect(git.repo).toHaveBeenCalledWith("ws", "/workspace/app");
    expect(repo?.branches[0]).toMatchObject({ name: "main", ahead: 1 });
    expect(repo?.changes).toHaveLength(1);
  });

  it("reports load errors only while no repository is known", async () => {
    const { controller, git } = setup();
    git.repos.mockRejectedValueOnce(new Error("boom"));
    await controller.refresh();
    expect(controller.getSnapshot()).toMatchObject({
      error: "boom",
      loading: false,
    });
    await controller.refresh();
    git.repos.mockRejectedValueOnce(new Error("poll failed"));
    await controller.refresh({ silent: true });
    expect(controller.getSnapshot().error).toBeNull();
  });

  it("drops results that arrive after dispose", async () => {
    const { controller, git } = setup();
    let resolve!: (value: ReturnType<typeof summaries>) => void;
    git.repos.mockReturnValueOnce(new Promise((r) => (resolve = r)));
    const pending = controller.refresh();
    controller.dispose();
    resolve(summaries("app"));
    await expect(pending).resolves.toBe(false);
    expect(controller.getSnapshot().repos).toEqual([]);
  });
});

describe("GitController mutations", () => {
  it("commits staged changes and pushes only after the commit succeeded", async () => {
    const { controller, git, notify } = setup();
    await controller.refresh();
    await expect(controller.commit("  Ship it  ", true)).resolves.toBe(true);
    expect(git.operation).toHaveBeenNthCalledWith(1, "ws", {
      operation: "commit",
      message: "Ship it",
      repo_path: "/workspace/app",
    });
    expect(git.operation).toHaveBeenNthCalledWith(2, "ws", {
      operation: "push",
      remote: "origin",
      repo_path: "/workspace/app",
    });
    expect(notify).toHaveBeenLastCalledWith(
      expect.objectContaining({
        tone: "success",
        title: "Pushed to origin/main",
      }),
    );

    git.operation.mockClear();
    git.operation.mockRejectedValueOnce(
      apiError(400, "Nothing to commit", "error"),
    );
    await expect(controller.commit("Again", true)).resolves.toBe(false);
    expect(git.operation).toHaveBeenCalledTimes(1);
    await expect(controller.commit("   ")).resolves.toBe(false);
    expect(git.operation).toHaveBeenCalledTimes(1);
  });

  it.each([
    [["origin"], "origin"],
    [["upstream"], "upstream"],
    [["upstream", "origin"], "origin"],
  ])(
    "publishes a branch without upstream via %j to %s",
    async (remotes, remote) => {
      const { controller, git, notify } = setup(
        snapshot({
          branches: [
            {
              name: "feat",
              tip_hash: "aaa",
              upstream: null,
              ahead: 0,
              behind: 0,
            },
          ],
          current_branch: "feat",
          remotes,
        }),
      );
      await controller.refresh();
      await expect(controller.push()).resolves.toBe(true);
      expect(git.operation).toHaveBeenCalledWith("ws", {
        operation: "push",
        remote,
        set_upstream: true,
        repo_path: "/workspace/app",
      });
      expect(notify).toHaveBeenLastCalledWith(
        expect.objectContaining({ title: `Published feat to ${remote}` }),
      );
    },
  );

  it("does not push a detached HEAD or an up-to-date branch", async () => {
    const detached = setup(snapshot({ current_branch: null }));
    await detached.controller.refresh();
    await expect(detached.controller.push()).resolves.toBe(false);
    const clean = setup(
      snapshot({
        branches: [
          {
            name: "main",
            tip_hash: "aaa",
            upstream: "origin/main",
            ahead: 0,
            behind: 0,
          },
        ],
      }),
    );
    await clean.controller.refresh();
    await expect(clean.controller.push()).resolves.toBe(true);
    expect(clean.notify).toHaveBeenCalledWith(
      expect.objectContaining({ tone: "info", title: "Everything up to date" }),
    );
    expect(detached.git.operation).not.toHaveBeenCalled();
    expect(clean.git.operation).not.toHaveBeenCalled();
  });

  it("applies the snapshot of a 409 merge conflict, warns and flags it", async () => {
    const { controller, git, notify } = setup();
    await controller.refresh();
    git.operation.mockRejectedValueOnce(
      apiError(409, "Merge conflict in a.ts", "conflict", {
        snapshot: snapshot({
          merge_state: {
            merging: true,
            rebasing: false,
            cherry_picking: false,
          },
        }),
      }),
    );
    await expect(controller.mergeIntoCurrent("feat")).resolves.toBe(false);
    const state = controller.getSnapshot();
    expect(selectedGitRepo(state)?.mergeState.merging).toBe(true);
    expect(state).toMatchObject({ lastConflict: true, busyOperation: null });
    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({ tone: "warning", title: "Merge conflict" }),
    );

    await expect(controller.fetchRemote()).resolves.toBe(true);
    expect(controller.getSnapshot().lastConflict).toBe(false);
  });

  it("serializes concurrent operations in call order", async () => {
    const { controller, git } = setup();
    await controller.refresh();
    const order: string[] = [];
    git.operation.mockImplementation(async (_ws, payload) => {
      await new Promise((resolve) => setTimeout(resolve, 5));
      order.push(payload.operation);
      return { ok: true, snapshot: snapshot() };
    });
    await Promise.all([
      controller.stage("a.ts"),
      controller.unstage("b.ts"),
      controller.pull(),
    ]);
    expect(order).toEqual(["stage", "unstage", "pull"]);
    expect(controller.getSnapshot().busyOperation).toBeNull();
  });

  it("batches bulk path operations and stops at the first failed batch", async () => {
    const changes = Array.from({ length: 300 }, (_, i) => ({
      path: `f${String(i)}.ts`,
      old_path: null,
      status: "M" as const,
      staged: false,
      staged_kind: null,
      unstaged: "M" as const,
      conflict: null,
    }));
    const { controller, git } = setup(snapshot({ changes }));
    await controller.refresh();
    await expect(controller.stageAll()).resolves.toBe(true);
    expect(
      git.operation.mock.calls.map((call) => call[1].paths?.length),
    ).toEqual([256, 44]);

    git.operation.mockClear();
    git.operation.mockRejectedValueOnce(apiError(400, "boom", "git_failed"));
    await expect(
      controller.discardAll(changes.map((c) => c.path)),
    ).resolves.toBe(false);
    expect(git.operation).toHaveBeenCalledTimes(1);
  });

  it("skips fetching silently without remotes, while busy and on failure", async () => {
    const bare = setup(snapshot({ remotes: [] }));
    await bare.controller.refresh();
    await expect(bare.controller.fetchRemote()).resolves.toBe(false);
    expect(bare.git.operation).not.toHaveBeenCalled();

    const { controller, git, notify } = setup();
    await controller.refresh();
    let finish!: () => void;
    git.operation.mockImplementationOnce(
      () =>
        new Promise(
          (resolve) =>
            (finish = () => {
              resolve({ ok: true, snapshot: snapshot() });
            }),
        ),
    );
    const staging = controller.stage("a.ts");
    await vi.waitFor(() => {
      expect(controller.getSnapshot().busyOperation).toBe("stage");
    });
    await expect(controller.fetchRemote()).resolves.toBe(false);
    finish();
    await staging;
    expect(git.operation).toHaveBeenCalledTimes(1);

    git.operation.mockRejectedValueOnce(apiError(500, "fetch failed", "error"));
    await expect(controller.fetchRemote({ silent: true })).resolves.toBe(false);
    expect(notify).not.toHaveBeenCalled();
  });
});

describe("GitController history and polling", () => {
  it("polls only while visible, skipping detail reloads while busy", async () => {
    vi.useFakeTimers();
    const { controller, git } = setup();
    controller.setVisible(true);
    await vi.waitFor(() => {
      expect(git.operation).toHaveBeenCalledWith("ws", {
        operation: "fetch",
        repo_path: "/workspace/app",
      });
    });
    git.repos.mockClear();
    git.repo.mockClear();

    await vi.advanceTimersByTimeAsync(4000);
    expect(git.repos).toHaveBeenCalledTimes(1);
    expect(git.repo).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(11_000);
    expect(git.repo).toHaveBeenCalledTimes(1);

    let finish!: () => void;
    git.operation.mockImplementationOnce(
      () =>
        new Promise(
          (resolve) =>
            (finish = () => {
              resolve({ ok: true, snapshot: snapshot() });
            }),
        ),
    );
    const staging = controller.stage("a.ts");
    git.repos.mockClear();
    git.repo.mockClear();
    await vi.advanceTimersByTimeAsync(15_000);
    expect(git.repos).not.toHaveBeenCalled();
    expect(git.repo).not.toHaveBeenCalled();
    finish();
    await staging;

    controller.setVisible(false);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(git.repos).not.toHaveBeenCalled();
  });
});
