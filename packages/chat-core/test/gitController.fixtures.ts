/** A GitController over a mocked transport, and the wire values it serves. */
import { vi } from "vitest";
import { GitController } from "../src/gitController";
import type { GitControllerPorts, GitTransport } from "../src/gitSnapshot";

/** The repository selection port of a Git controller. */
type GitSelectionStore = GitControllerPorts["selection"];
import type { RawGitRepoSnapshot } from "../src/gitTypes";

/** `/workspace/app` on `main`, one commit ahead, `a.ts` staged. */
export function snapshot(
  patch: Partial<RawGitRepoSnapshot> = {},
): RawGitRepoSnapshot {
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

/** Light summaries of `/workspace/<name>` repositories. */
export function summaries(...names: string[]) {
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

/** An error shaped like the client's ApiError. */
export function apiError(
  status: number,
  message: string,
  code: string,
  data?: unknown,
) {
  return Object.assign(new Error(message), { status, code, data });
}

/** A selection store that keeps the path in memory. */
export function memorySelection(): GitSelectionStore & {
  saved: string | null;
} {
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

/** A controller of workspace `ws` whose transport serves `repo`. */
export function setup(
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
    history: vi.fn<GitTransport["history"]>(),
    commitDetails: vi.fn<GitTransport["commitDetails"]>(),
    operation: vi.fn<GitTransport["operation"]>(() =>
      Promise.resolve({ ok: true, snapshot: repo }),
    ),
    commitMessage: vi.fn<GitTransport["commitMessage"]>(() =>
      Promise.resolve({ message: " Subject " }),
    ),
    fileContent: vi.fn<GitTransport["fileContent"]>(),
    fileLink: vi.fn<GitTransport["fileLink"]>(),
  };
  const notify = vi.fn();
  const controller = new GitController(git, "ws", { notify, selection });
  return { git, notify, controller, selection };
}
