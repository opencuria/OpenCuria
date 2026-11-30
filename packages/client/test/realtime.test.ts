import { describe, expect, it, vi } from "vitest";
import { FileTransferError } from "../src/files";
import type { SocketFactory } from "../src/realtime";
import type { FileFindResultEvent } from "../src/types/workspaces";
import {
  clientOptions,
  jsonResponse,
  MockSocket,
  mockSocketFactory,
} from "./support";

describe("realtime and file transfers", () => {
  it("does not double bind listeners on repeated connect and reconnects after auth refusal", async () => {
    const sockets: MockSocket[] = [];
    let refreshCalls = 0;
    const fetch = vi.fn(async () =>
      jsonResponse({
        access_token: "new-access",
        refresh_token: "new-refresh",
      }),
    ) as typeof globalThis.fetch;
    const client = clientOptions().create(fetch, {
      socketFactory: mockSocketFactory(sockets),
      fetch,
    });
    let count = 0;
    let queuedSteer = "";
    client.realtime.on("harness.part_updated", () => {
      count += 1;
    });
    client.realtime.on("harness.steer_queue", (event) => {
      queuedSteer = event.steers[0]?.content ?? "";
    });
    client.realtime.connect();
    client.realtime.connect();
    expect(sockets).toHaveLength(1);
    const socket = sockets[0];
    socket.connect();
    socket.trigger("harness.part_updated", {});
    socket.trigger("harness.steer_queue", {
      workspace_id: "ws-1",
      session_id: "session-1",
      steers: [{ id: "steer-1", content: "Use pnpm", created_at: "now" }],
    });
    expect(count).toBe(1);
    expect(queuedSteer).toBe("Use pnpm");
    // Replace the instance's refresh implementation with a deterministic successful refresh.
    const realtime = client.realtime as any;
    realtime.options.refreshAccessToken = async () => {
      refreshCalls += 1;
      return true;
    };
    socket.active = false;
    socket.trigger("connect_error", new Error("Invalid or expired token"));
    await vi.waitFor(() => expect(refreshCalls).toBe(1));
    expect(socket.connected).toBe(true);
    expect(sockets).toHaveLength(1);
    socket.trigger("harness.part_updated", {});
    expect(count).toBe(2);
    client.realtime.dispose();
  });

  it("keeps retrying a refused handshake with backoff while the token refresh cannot get through", async () => {
    vi.useFakeTimers();
    try {
      const sockets: MockSocket[] = [];
      const client = clientOptions().create(vi.fn() as any, {
        socketFactory: mockSocketFactory(sockets),
      });
      const refresh = vi.fn(async () => false);
      (client.realtime as any).options.refreshAccessToken = refresh;
      client.realtime.connect();
      const socket = sockets[0];
      socket.refusal = "Invalid or expired token";
      socket.connect();
      await vi.advanceTimersByTimeAsync(999);
      expect(refresh).toHaveBeenCalledTimes(1);
      expect(socket.connectCalls).toBe(1);
      await vi.advanceTimersByTimeAsync(1);
      expect(socket.connectCalls).toBe(2);
      expect(refresh).toHaveBeenCalledTimes(2);

      // The server is back: the next attempt (after 2 s) gets through.
      socket.refusal = undefined;
      refresh.mockResolvedValue(true);
      await vi.advanceTimersByTimeAsync(1_999);
      expect(socket.connected).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      expect(client.realtime.status).toBe("connected");
      expect(sockets).toHaveLength(1);
      client.realtime.dispose();
    } finally {
      vi.useRealTimers();
    }
  });

  it("revives a socket Socket.IO stopped retrying when files are requested", async () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(vi.fn() as any, {
      socketFactory: mockSocketFactory(sockets),
      createFileRequestId: () => "revived",
    });
    client.realtime.connect();
    const socket = sockets[0];
    socket.connect();
    socket.disconnect();
    socket.active = false;

    const list = client.files.listFiles("ws-1", "/workspace");
    expect(socket.connectCalls).toBe(2);
    expect(socket.emitted.map(({ event }) => event)).toEqual([
      "frontend:subscribe_workspace",
      "frontend:files_list",
    ]);
    socket.trigger("files:list_result", {
      workspace_id: "ws-1",
      request_id: "revived",
      path: "/workspace",
      entries: [],
    });
    await expect(list).resolves.toMatchObject({ entries: [] });
    client.realtime.dispose();
  });

  it("holds file requests until a reconnecting transport is back, then joins and sends", async () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(vi.fn() as any, {
      socketFactory: mockSocketFactory(sockets),
      createFileRequestId: () => "held",
    });
    client.realtime.connect();
    const socket = sockets[0];
    socket.active = true; // Socket.IO's own reconnect loop is running.

    const list = client.files.listFiles("ws-1", "/workspace");
    expect(socket.emitted).toEqual([]);
    socket.connect();
    expect(socket.emitted).toEqual([
      { event: "frontend:subscribe_workspace", data: { workspace_id: "ws-1" } },
      {
        event: "frontend:files_list",
        data: { workspace_id: "ws-1", request_id: "held", path: "/workspace" },
      },
    ]);
    socket.trigger("files:list_result", {
      workspace_id: "ws-1",
      request_id: "held",
      path: "/workspace",
      entries: [],
    });
    await expect(list).resolves.toMatchObject({ entries: [] });
    client.realtime.dispose();
  });

  it("clears old workspace subscriptions on org/token context reset", () => {
    const sockets: MockSocket[] = [];
    let organization = "org-a";
    const client = clientOptions().create(
      vi.fn(async () => jsonResponse({})) as any,
      {
        socketFactory: (
          _uri: string,
          _options: Parameters<SocketFactory>[1],
        ) => {
          const socket = new MockSocket();
          sockets.push(socket);
          return socket;
        },
        getOrganizationId: () => organization,
      } as any,
    );
    client.realtime.connect();
    sockets[0].connect();
    client.realtime.subscribeWorkspace("private-workspace");
    organization = "org-b";
    client.realtime.connect();
    expect(sockets).toHaveLength(2);
    sockets[1].connect();
    expect(
      sockets[1].emitted.filter(
        ({ event }) => event === "frontend:subscribe_workspace",
      ),
    ).toHaveLength(0);
    client.realtime.dispose();
  });

  it("does not resume an old org workspace room when an old release handle fires", () => {
    const sockets: MockSocket[] = [];
    let organization = "org-a";
    const client = clientOptions().create(
      vi.fn(async () => jsonResponse({})) as any,
      {
        socketFactory: (
          _uri: string,
          _options: Parameters<SocketFactory>[1],
        ) => {
          const socket = new MockSocket();
          sockets.push(socket);
          return socket;
        },
        getOrganizationId: () => organization,
      } as any,
    );
    client.realtime.connect();
    sockets[0].connect();
    const releaseOldOrg =
      client.realtime.subscribeWorkspace("private-workspace");
    organization = "org-b";
    client.realtime.connect();
    sockets[1].connect();
    releaseOldOrg();
    expect(
      sockets[1].emitted.filter(
        ({ event }) => event === "frontend:subscribe_workspace",
      ),
    ).toHaveLength(0);
    client.realtime.dispose();
  });

  it("retains logical event and room subscriptions across ordinary reconnects", () => {
    const sockets: MockSocket[] = [];
    const seenOptions: any[] = [];
    const fetch = vi.fn(async () =>
      jsonResponse({}),
    ) as typeof globalThis.fetch;
    const client = clientOptions().create(fetch, {
      socketFactory: mockSocketFactory(sockets, seenOptions),
    });
    let eventCount = 0;
    let reconnectCount = 0;
    client.realtime.on("harness.part_updated", () => {
      eventCount += 1;
    });
    client.realtime.onReconnect(() => {
      reconnectCount += 1;
    });
    const release = client.realtime.subscribeWorkspace("ws-1");
    const releaseSecond = client.realtime.subscribeWorkspace("ws-1");
    client.realtime.connect();
    const socket = sockets[0];
    socket.connect();
    socket.trigger("harness.part_updated", { workspace_id: "ws-1" });
    socket.disconnect();
    socket.connect();
    socket.trigger("harness.part_updated", { workspace_id: "ws-1" });
    expect(eventCount).toBe(2);
    expect(reconnectCount).toBe(1);
    expect(
      socket.emitted.filter(
        (item) => item.event === "frontend:subscribe_workspace",
      ),
    ).toHaveLength(2);
    expect(client.realtime.isConnected).toBe(true);
    expect(client.realtime.status).toBe("connected");
    seenOptions[0].auth((data: Record<string, string>) =>
      expect(data.token).toBe("old-access"),
    );
    release();
    expect(socket.emitted.at(-1)?.event).toBe("frontend:subscribe_workspace");
    release();
    releaseSecond();
    expect(socket.emitted.at(-1)).toEqual({
      event: "frontend:unsubscribe_workspace",
      data: { workspace_id: "ws-1" },
    });
    client.realtime.dispose();
  });

  it("normalizes the actual runner find DTO object entries to trusted full workspace paths", async () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(
      vi.fn(async () => jsonResponse({})) as any,
      {
        socketFactory: mockSocketFactory(sockets),
        createFileRequestId: () => "find-dto",
      },
    );
    client.realtime.connect();
    const socket = sockets[0];
    socket.connect();
    const find = client.files.findFiles("ws-1", "hello.py");
    const request = socket.emitted.find(
      ({ event }) => event === "frontend:files_find",
    )!.data;
    const actualRunnerPayload: FileFindResultEvent = {
      workspace_id: "ws-1",
      request_id: request.request_id,
      query: "hello.py",
      paths: [
        { name: "hello.py", path: "/workspace/src/hello.py" },
        { name: "escape", path: "/tmp/private" },
        { name: "traversal", path: "/workspace/../../secret" },
        { name: "missing-path" } as any,
      ],
      truncated: false,
    };
    socket.trigger("files:find_result", actualRunnerPayload);
    await expect(find).resolves.toMatchObject({
      paths: ["/workspace/src/hello.py"],
    });
    client.realtime.dispose();
  });

  it("fails pending file requests and leaves their room when the organization changes", async () => {
    const sockets: MockSocket[] = [];
    let organization = "org-a";
    const client = clientOptions().create(
      vi.fn() as any,
      {
        socketFactory: mockSocketFactory(sockets),
        getOrganizationId: () => organization,
      } as any,
    );
    client.realtime.connect();
    sockets[0].connect();
    const list = client.files.listFiles("ws-1", "/workspace");

    organization = "org-b";
    client.realtime.connect();

    await expect(list).rejects.toMatchObject({ code: "context_changed" });
    sockets[1].connect();
    expect(sockets[1].emitted).toEqual([]);
    client.realtime.dispose();
  });

  it("rejects mismatched workspace/path results and ignores late results", async () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(
      vi.fn(async () => jsonResponse({})) as any,
      {
        socketFactory: mockSocketFactory(sockets),
        createFileRequestId: () => "req-1",
      },
    );
    client.realtime.connect();
    const socket = sockets[0];
    socket.connect();
    const list = client.files.listFiles("ws-1", "/workspace/src");
    const requestId = socket.emitted.find(
      (item) => item.event === "frontend:files_list",
    )!.data.request_id;
    socket.trigger("files:list_result", {
      workspace_id: "ws-2",
      request_id: requestId,
      path: "/workspace/src",
      entries: [],
    });
    await expect(list).rejects.toBeInstanceOf(FileTransferError);
    socket.trigger("files:list_result", {
      workspace_id: "ws-1",
      request_id: requestId,
      path: "/workspace/src",
      entries: [],
    });
    client.realtime.dispose();
  });
});

describe("reverse-proxy server prefixes", () => {
  it("keeps the frontend namespace at the origin and prefixes the Engine.IO transport path", () => {
    const socket = new MockSocket();
    const factory = vi.fn(() => socket);
    const client = clientOptions().create(vi.fn(), {
      wsBaseUrl: "https://api.example/curia",
      socketFactory: factory,
    });
    client.realtime.connect();
    expect(factory).toHaveBeenCalledWith(
      "https://api.example/frontend",
      expect.objectContaining({ path: "/curia/ws/runner" }),
    );
    client.realtime.dispose();
  });
});
