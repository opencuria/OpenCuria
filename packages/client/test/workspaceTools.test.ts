import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "../src/api";
import {
  clientOptions,
  jsonResponse,
  MockSocket,
  mockSocketFactory,
} from "./support";

describe("workspace tools", () => {
  it("calls the git REST contract with encoded paths and typed operations", async () => {
    const urls: string[] = [];
    const bodies: unknown[] = [];
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        urls.push(String(input));
        if (init?.body) bodies.push(JSON.parse(String(init.body)));
        return jsonResponse({
          ok: true,
          repos: [],
          snapshot: { path: "/workspace/r" },
        });
      },
    ) as unknown as typeof globalThis.fetch;
    const client = clientOptions().create(fetch);

    await client.git.repos("ws 1");
    await client.git.repo("ws", "/workspace/my repo");
    await client.git.history("ws", "/workspace/r", {
      skip: 50,
      branch: "feat/x",
    });
    await client.git.commitDetails("ws", "/workspace/r", "abc123");
    await client.git.fileContent("ws", {
      repoPath: "/workspace/r",
      path: "src/a.ts",
      revision: "abc^",
    });
    await client.git.operation("ws", {
      operation: "stage",
      repo_path: "/workspace/r",
      paths: ["a"],
    });
    await client.git.commitMessage("ws", "/workspace/r");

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
    const fetch = vi.fn(async () =>
      jsonResponse(
        {
          ok: false,
          code: "conflict",
          detail: "Merge conflict",
          snapshot: { path: "/workspace/r" },
        },
        409,
      ),
    ) as unknown as typeof globalThis.fetch;
    const client = clientOptions().create(fetch);
    const error = await client.git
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
    const fetch = vi.fn(async () =>
      jsonResponse({ task_id: "task-1" }),
    ) as unknown as typeof globalThis.fetch;
    const client = clientOptions().create(fetch, {
      socketFactory: mockSocketFactory(sockets),
    });
    await expect(client.terminal.start("ws", 100, 30)).resolves.toEqual({
      task_id: "task-1",
    });
    expect(JSON.parse(String((fetch as any).mock.calls[0][1].body))).toEqual({
      cols: 100,
      rows: 30,
    });

    client.realtime.connect();
    sockets[0]!.connect();
    client.terminal.input("ws", "t1", "bHM=");
    client.terminal.resize("ws", "t1", 90, 20);
    client.terminal.close("ws", "t1");
    expect(
      sockets[0]!.emitted.filter((item) =>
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

  it("calls the desktop REST contract with this viewer's intent", async () => {
    const calls: { method: string; url: string; body: unknown }[] = [];
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({
          method: init?.method ?? "GET",
          url: String(input),
          body: init?.body ? JSON.parse(String(init.body)) : undefined,
        });
        return jsonResponse({ task_id: "t", text: "x", active: true });
      },
    ) as unknown as typeof globalThis.fetch;
    const client = clientOptions().create(fetch);
    const intent = { viewer_client_id: "viewer", intent_revision: 3 };

    await client.desktop.start("ws 1", intent);
    await client.desktop.renew("ws", intent);
    await client.desktop.status("ws", "viewer");
    await client.desktop.status("ws");
    await client.desktop.stop("ws", intent);
    await client.desktop.takeControl("ws");
    await client.desktop.readClipboard("ws");
    await client.desktop.writeClipboard("ws", "hello");

    const base = "https://api.example/api/v1/workspaces";
    expect(calls).toEqual([
      { method: "POST", url: `${base}/ws%201/desktop/`, body: intent },
      { method: "POST", url: `${base}/ws/desktop/renew/`, body: intent },
      {
        method: "GET",
        url: `${base}/ws/desktop/status/?viewer_client_id=viewer`,
        body: undefined,
      },
      { method: "GET", url: `${base}/ws/desktop/status/`, body: undefined },
      { method: "POST", url: `${base}/ws/desktop/stop/`, body: intent },
      {
        method: "POST",
        url: `${base}/ws/desktop/take-control/`,
        body: undefined,
      },
      {
        method: "POST",
        url: `${base}/ws/desktop/clipboard/read/`,
        body: undefined,
      },
      {
        method: "POST",
        url: `${base}/ws/desktop/clipboard/write/`,
        body: { text: "hello" },
      },
    ]);
  });

  it("opens the KasmVNC viewer with a fresh single-use ticket", async () => {
    const calls: { method: string; url: string }[] = [];
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({ method: init?.method ?? "GET", url: String(input) });
        return jsonResponse({ ticket: "ticket:1", expires_in: 60 });
      },
    ) as unknown as typeof globalThis.fetch;
    const client = clientOptions().create(fetch);

    const url = new URL(
      await client.desktop.viewerUrl("ws-1", "/ws/desktop/ws-1/", {
        viewer_client_id: "viewer",
        intent_revision: 2,
      }),
    );

    expect(calls).toEqual([
      {
        method: "POST",
        url: "https://api.example/api/v1/workspaces/ws-1/desktop/ticket/",
      },
    ]);
    expect(url.origin + url.pathname).toBe(
      "https://api.example/ws/desktop/ws-1/",
    );
    expect(url.searchParams.get("ticket")).toBe("ticket:1");
    expect(url.searchParams.get("resize")).toBe("scale");
    expect(url.searchParams.get("intent_revision")).toBe("2");
    // The access token never appears in the viewer URL.
    expect(url.toString()).not.toContain("old-access");
  });
});
