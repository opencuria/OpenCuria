/**
 * A repository snapshot as the runner sends it, a Git client double and a
 * controller over it, shared by the Git panel tests.
 */
import { GitController } from "@opencuria/chat-core/gitController";
import type { GitNotice } from "@opencuria/chat-core/gitSnapshot";
import type {
  RawGitChange,
  RawGitRepoSnapshot,
} from "@opencuria/chat-core/gitTypes";
import { buildWorkspaceFileLink } from "@opencuria/chat-core/workspaceFiles.fixtures";
import type { GitClient } from "./gitController";

export const staged: RawGitChange = {
  path: "src/a.ts",
  old_path: null,
  status: "M",
  staged: true,
  staged_kind: "M",
  unstaged: null,
  conflict: null,
};
export const modified: RawGitChange = {
  ...staged,
  path: "src/b.ts",
  staged: false,
  staged_kind: null,
  unstaged: "M",
};

export function snapshot(
  patch: Partial<RawGitRepoSnapshot> = {},
): RawGitRepoSnapshot {
  return {
    id: "/workspace/app",
    name: "app",
    path: "/workspace/app",
    current_branch: "main",
    head_hash: "aaaaaaaa11",
    branches: [
      {
        name: "main",
        tip_hash: "aaaaaaaa11",
        upstream: "origin/main",
        ahead: 2,
        behind: 0,
      },
    ],
    remote_refs: [{ name: "origin/main", tip_hash: "000" }],
    remotes: ["origin"],
    default_remote: null,
    upstream: "origin/main",
    ahead: 2,
    behind: 0,
    merge_state: { merging: false, rebasing: false, cherry_picking: false },
    commits: [
      {
        hash: "aaaaaaaa11",
        message: "Add the commit sheet",
        body: "",
        author: "Ada",
        author_email: "ada@example.com",
        timestamp: "2026-10-31T10:00:00Z",
        author_date: "2026-10-31T10:00:00Z",
        committer: "Ada",
        committer_email: "ada@example.com",
        committer_date: "2026-10-31T10:00:00Z",
        parents: [],
      },
    ],
    stashes: [],
    has_more: false,
    history_skip: 0,
    history_limit: 50,
    changes: [staged],
    ...patch,
  };
}

export function fakeClient(repo: RawGitRepoSnapshot = snapshot()) {
  const git = {
    repos: jest.fn(() =>
      Promise.resolve({
        ok: true,
        repos: [
          {
            id: repo.id,
            name: repo.name,
            path: repo.path,
            current_branch: repo.current_branch ?? null,
            head_hash: repo.head_hash ?? null,
          },
        ],
      }),
    ),
    repo: jest.fn(() => Promise.resolve({ ok: true, snapshot: repo })),
    history: jest.fn(),
    commitDetails: jest.fn(() =>
      Promise.resolve({
        ok: true,
        repo_path: repo.path,
        details: {
          hash: "aaaaaaaa11",
          message: "Add the commit sheet",
          body: "",
          author: "Ada",
          author_email: "ada@example.com",
          author_date: "2026-10-31T10:00:00Z",
          committer: "Ada",
          committer_email: "ada@example.com",
          committer_date: "2026-10-31T10:00:00Z",
          parents: [],
          file_changes: [
            {
              old_path: "src/a.ts",
              new_path: "src/a.ts",
              status: "M",
              additions: 3,
              deletions: 1,
            },
          ],
        },
      }),
    ),
    operation: jest.fn(() => Promise.resolve({ ok: true, snapshot: repo })),
    commitMessage: jest.fn(() => Promise.resolve({ message: "Subject" })),
    fileContent: jest.fn(() =>
      Promise.resolve({
        ok: true,
        content: "export const a = 1;\n",
        revision: "rev",
        exists: true,
      }),
    ),
    fileLink: jest.fn(() =>
      Promise.resolve(
        buildWorkspaceFileLink({
          path: "/workspace/app/assets/logo.png",
          kind: "image",
          mimeType: "image/png",
          size: 2048,
          objectId: "b".repeat(40),
        }),
      ),
    ),
  };
  const api = {
    getContext: () => ({
      baseUrl: "https://server.test/api/v1",
      organizationId: "org",
      accessToken: null,
      refreshToken: null,
      generation: 0,
    }),
  };
  const client: GitClient = { api, git };
  return { client, git };
}

/**
 * A fresh Git controller of workspace `ws` over `client`, sending its notices
 * to `notify` and keeping the selected repository in memory.
 */
export function gitController(
  client: GitClient,
  notify: (notice: GitNotice) => void = jest.fn(),
): GitController {
  let selected: string | null = null;
  return new GitController(client.git, "ws", {
    notify,
    selection: {
      load: () => Promise.resolve(selected),
      save: (path) => {
        selected = path;
        return Promise.resolve();
      },
    },
  });
}
