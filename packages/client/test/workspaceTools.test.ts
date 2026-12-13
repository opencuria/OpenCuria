import { describe, expect, it } from "vitest";
import { itemAt } from "@opencuria/chat-core/lists";
import { ApiRequestError } from "../src/api";
import { createGitApi, createTerminalApi } from "../src/workspaceTools";
import {
  MockSocket,
  clientOptions,
  fetchStub,
  fileLinkEntry,
  jsonResponse,
  mockSocketFactory,
  recordingFetch,
  requestJson,
  requestUrl,
  socketAt,
} from "./testUtils";

describe("workspace tools", () => {
  it("calls the git REST contract with encoded paths and typed operations", async () => {
    const urls: string[] = [];
    const bodies: unknown[] = [];
    const fetch = fetchStub((input, init) => {
      urls.push(requestUrl(input));
      if (init?.body) bodies.push(requestJson(init));
      return Promise.resolve(
        jsonResponse({
          ok: true,
          repos: [],
          snapshot: { path: "/workspace/r" },
        }),
      );
    });
    const client = clientOptions().create(fetch);
    const git = createGitApi(() => client.api);

    await git.repos("ws 1");
    await git.repo("ws", "/workspace/my repo");
    await git.history("ws", "/workspace/r", {
      skip: 50,
      branch: "feat/x",
    });
    await git.commitDetails("ws", "/workspace/r", "abc123");
    await git.fileContent("ws", {
      repoPath: "/workspace/r",
      path: "src/a.ts",
      revision: "abc^",
    });
    await git.operation("ws", {
      operation: "stage",
      repo_path: "/workspace/r",
      paths: ["a"],
    });
    await git.commitMessage("ws", "/workspace/r");

    expect(urls).toEqual([
      "https://api.example/api/v1/workspaces/ws%201/git/repos/",
      "https://api.example/api/v1/workspaces/ws/git/repo/?repo_path=%2Fworkspace%2Fmy+repo",
      "https://api.example/api/v1/workspaces/ws/git/history/?repo_path=%2Fworkspace%2Fr&history_limit=50&history_skip=50&branch=feat%2Fx",
      "https://api.example/api/v1/workspaces/ws/git/commits/abc123/?repo_path=%2Fworkspace%2Fr",
      "https://api.example/api/v1/workspaces/ws/git/file-content/?repo_path=%2Fworkspace%2Fr&path=src%2Fa.ts&revision=abc%5E",
      "https://api.example/api/v1/workspaces/ws/git/operation/",
      "https://api.example/api/v1/workspaces/ws/git/commit-message/",
    ]);
    expect(bodies).toEqual([
      { operation: "stage", repo_path: "/workspace/r", paths: ["a"] },
      { repo_path: "/workspace/r" },
    ]);
  });

  it("surfaces a 409 merge conflict with its snapshot payload", async () => {
    const fetch = fetchStub(() =>
      Promise.resolve(
        jsonResponse(
          {
            ok: false,
            code: "conflict",
            detail: "Merge conflict",
            snapshot: { path: "/workspace/r" },
          },
          409,
        ),
      ),
    );
    const client = clientOptions().create(fetch);
    const error = await createGitApi(() => client.api)
      .operation("ws", { operation: "pull", repo_path: "/workspace/r" })
      .catch((cause: unknown) => cause);
    expect(error).toBeInstanceOf(ApiRequestError);
    expect(error).toMatchObject({
      status: 409,
      code: "conflict",
      data: { snapshot: { path: "/workspace/r" } },
    });
  });

  it("starts a terminal over REST and sends input, resize and close on the socket", async () => {
    const sockets: MockSocket[] = [];
    const fetch = fetchStub(() =>
      Promise.resolve(jsonResponse({ task_id: "task-1" })),
    );
    const client = clientOptions().create(fetch, {
      socketFactory: mockSocketFactory(sockets),
    });
    const terminal = createTerminalApi(() => client.api, client.realtime);
    await expect(terminal.start("ws", 100, 30)).resolves.toEqual({
      task_id: "task-1",
    });
    expect(requestJson(fetch.mock.calls[0]?.[1])).toEqual({
      cols: 100,
      rows: 30,
    });

    client.realtime.connect();
    socketAt(sockets, 0).connect();
    terminal.input("ws", "t1", "bHM=");
    terminal.resize("ws", "t1", 90, 20);
    terminal.close("ws", "t1");
    expect(
      socketAt(sockets, 0).emitted.filter((item) =>
        item.event.startsWith("frontend:terminal"),
      ),
    ).toEqual([
      {
        event: "frontend:terminal_input",
        data: { workspace_id: "ws", terminal_id: "t1", data: "bHM=" },
      },
      {
        event: "frontend:terminal_resize",
        data: { workspace_id: "ws", terminal_id: "t1", cols: 90, rows: 20 },
      },
      {
        event: "frontend:terminal_close",
        data: { workspace_id: "ws", terminal_id: "t1" },
      },
    ]);
  });
});

describe("workspace tool details", () => {
  it("binds a terminal started while connected to this connection", async () => {
    const sockets: MockSocket[] = [];
    const { fetch, calls } = recordingFetch(() =>
      jsonResponse({ task_id: "t" }),
    );
    const client = clientOptions().create(fetch, {
      socketFactory: mockSocketFactory(sockets),
    });
    const terminal = createTerminalApi(() => client.api, client.realtime);
    client.realtime.connect();
    const socket = socketAt(sockets, 0);
    socket.id = "conn-1";
    socket.connect();
    await terminal.start("ws");
    expect(calls[0]?.body).toEqual({ cols: 80, rows: 24, client_id: "conn-1" });
    client.realtime.dispose();
  });

  it("pages history from the start without a branch by default", async () => {
    const { fetch, calls } = recordingFetch(() => jsonResponse({ ok: true }));
    const git = createGitApi(() => clientOptions().create(fetch).api);
    await git.history("ws", "/workspace/r");
    expect(calls[0]?.url).toBe(
      "https://api.example/api/v1/workspaces/ws/git/history/?repo_path=%2Fworkspace%2Fr&history_limit=50&history_skip=0",
    );
  });

  it("refuses a file link answer without an entry", async () => {
    const fetch = fetchStub(() =>
      Promise.resolve(jsonResponse({ files: [], expires_at: NOW })),
    );
    const git = createGitApi(() => clientOptions().create(fetch).api);
    await expect(
      git.fileLink("ws", { repoPath: "/r", path: "a", revision: "head" }),
    ).rejects.toMatchObject({ code: "file_unreadable" });
  });
});

const NOW = 1_800_000_000;

describe("git file links", () => {
  it("signs one file side, keeps its object id and reports missing sides as null", async () => {
    const blob = "b".repeat(40);
    const answers = [
      {
        files: [fileLinkEntry("/workspace/r/logo.png", { object_id: blob })],
        expires_at: NOW,
      },
      {
        files: [
          {
            ...fileLinkEntry("/workspace/r/logo.png"),
            error: "file_not_found",
          },
        ],
        expires_at: NOW,
      },
      {
        files: [
          { ...fileLinkEntry("/workspace/r/x"), error: "unsupported_file" },
        ],
        expires_at: NOW,
      },
    ];
    const fetch = fetchStub(() =>
      Promise.resolve(jsonResponse(answers.shift())),
    );
    const git = createGitApi(() => clientOptions().create(fetch).api);

    const link = await git.fileLink("ws", {
      repoPath: "/workspace/r",
      path: "logo.png",
      revision: "index",
    });
    expect(itemAt(fetch.mock.calls, 0)[0]).toBe(
      "https://api.example/api/v1/workspaces/ws/git/file-link/?repo_path=%2Fworkspace%2Fr&path=logo.png&revision=index",
    );
    expect(link).toMatchObject({
      path: "/workspace/r/logo.png",
      objectId: blob,
      expiresAt: NOW,
      contentUrl:
        "https://api.example/api/v1/workspace-files/content/tok/logo.png?v=1234-1700",
    });
    await expect(
      git.fileLink("ws", {
        repoPath: "/workspace/r",
        path: "logo.png",
        revision: "worktree",
      }),
    ).resolves.toBeNull();
    await expect(
      git.fileLink("ws", {
        repoPath: "/workspace/r",
        path: "x",
        revision: "head",
      }),
    ).rejects.toMatchObject({
      code: "unsupported_file",
    });
  });
});
