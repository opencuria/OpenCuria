import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FileTransferError } from "../src/files";
import type { SocketFactory } from "../src/realtime";
import {
  clientOptions,
  emittedRequestId,
  fetchStub,
  jsonResponse,
  MockSocket,
  mockSocketFactory,
  recordingSocketFactory,
  settled,
  socketAt,
} from "./testUtils";

/** A client whose organization the test switches, with the sockets it opened. */
function orgSwitchingClient() {
  const sockets: MockSocket[] = [];
  let organization = "org-a";
  const client = clientOptions().create(fetchStub(), {
    socketFactory: recordingSocketFactory(sockets),
    getOrganizationId: () => organization,
  });
  return {
    client,
    sockets,
    setOrganization: (value: string) => {
      organization = value;
    },
  };
}

describe("realtime and file transfers", () => {
  it("does not double bind listeners on repeated connect and reconnects after auth refusal", async () => {
    const sockets: MockSocket[] = [];
    let refreshCalls = 0;
    const fetch = fetchStub(() =>
      Promise.resolve(
        jsonResponse({
          access_token: "new-access",
          refresh_token: "new-refresh",
        }),
      ),
    );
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
    const socket = socketAt(sockets, 0);
    socket.connect();
    socket.trigger("harness.part_updated", {});
    socket.trigger("harness.steer_queue", {
      workspace_id: "ws-1",
      session_id: "session-1",
      steers: [{ id: "steer-1", content: "Use pnpm", created_at: "now" }],
    });
    expect(count).toBe(1);
    expect(queuedSteer).toBe("Use pnpm");
    // A deterministic successful refresh of the client's shared session.
    vi.spyOn(client.api, "refreshAccessToken").mockImplementation(() => {
      refreshCalls += 1;
      return Promise.resolve(true);
    });
    socket.active = false;
    socket.trigger("connect_error", new Error("Invalid or expired token"));
    await vi.waitFor(() => {
      expect(refreshCalls).toBe(1);
    });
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
      const client = clientOptions().create(fetchStub(), {
        socketFactory: mockSocketFactory(sockets),
      });
      const refresh = vi
        .spyOn(client.api, "refreshAccessToken")
        .mockResolvedValue(false);
      client.realtime.connect();
      const socket = socketAt(sockets, 0);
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

  it("tries again and catches up although the server gives no reason or refuses the new token", async () => {
    vi.useFakeTimers();
    try {
      const sockets: MockSocket[] = [];
      const client = clientOptions().create(fetchStub(), {
        socketFactory: mockSocketFactory(sockets),
      });
      const refresh = vi
        .spyOn(client.api, "refreshAccessToken")
        .mockResolvedValue(true);
      const caughtUp = vi.fn();
      client.realtime.onReconnect(caughtUp);
      client.realtime.connect();
      const socket = socketAt(sockets, 0);
      socket.refusal = "Connection refused by server";
      socket.connect();
      // The renewed token is tried at once, then no more often than without one.
      await vi.advanceTimersByTimeAsync(0);
      expect(socket.connectCalls).toBe(2);
      await vi.advanceTimersByTimeAsync(1_999);
      expect(socket.connectCalls).toBe(2);
      await vi.advanceTimersByTimeAsync(1);
      expect(socket.connectCalls).toBe(3);
      await vi.advanceTimersByTimeAsync(60_000);
      expect(socket.connectCalls).toBeLessThan(12);
      expect(refresh).toHaveBeenCalledTimes(socket.connectCalls);

      // What happened since the page was read is missing, even if this is the
      // first connection.
      socket.refusal = undefined;
      await vi.advanceTimersByTimeAsync(10_000);
      expect(client.realtime.status).toBe("connected");
      expect(caughtUp).toHaveBeenCalledTimes(1);
      client.realtime.dispose();
    } finally {
      vi.useRealTimers();
    }
  });

  it("tries a token at once that could only be renewed later", async () => {
    vi.useFakeTimers();
    try {
      const sockets: MockSocket[] = [];
      const client = clientOptions().create(fetchStub(), {
        socketFactory: mockSocketFactory(sockets),
      });
      vi.spyOn(client.api, "refreshAccessToken")
        .mockResolvedValueOnce(false)
        .mockResolvedValue(true);
      client.realtime.connect();
      const socket = socketAt(sockets, 0);
      socket.refusal = "Unauthorized";
      socket.connect();
      await vi.advanceTimersByTimeAsync(999);
      expect(socket.connectCalls).toBe(1);
      // Refused once more with the old token, then tried with the new one.
      await vi.advanceTimersByTimeAsync(1);
      expect(socket.connectCalls).toBe(3);
      client.realtime.dispose();
    } finally {
      vi.useRealTimers();
    }
  });

  it("leaves a transport that Socket.IO tries again to Socket.IO", async () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(fetchStub(), {
      socketFactory: mockSocketFactory(sockets),
    });
    const refresh = vi.spyOn(client.api, "refreshAccessToken");
    client.realtime.connect();
    const socket = socketAt(sockets, 0);
    socket.active = true;
    socket.trigger("connect_error", new Error("xhr poll error"));
    await Promise.resolve();
    expect(refresh).not.toHaveBeenCalled();
    expect(socket.connectCalls).toBe(0);
    client.realtime.dispose();
  });

  it("reconnects after the server ended the connection, as when the login session changed", () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(fetchStub(), {
      socketFactory: mockSocketFactory(sockets),
    });
    client.realtime.connect();
    const socket = socketAt(sockets, 0);
    socket.connect();

    // Socket.IO itself never reconnects after a server disconnect.
    socket.connected = false;
    socket.active = false;
    socket.trigger("disconnect", "io server disconnect");
    expect(socket.connectCalls).toBe(2);
    expect(client.realtime.status).toBe("connected");

    // Network drops are Socket.IO's own business.
    socket.connected = false;
    socket.active = true;
    socket.trigger("disconnect", "transport close");
    expect(socket.connectCalls).toBe(2);
    client.realtime.dispose();
  });

  it("comes back at a moment of its own after the server announced a restart", async () => {
    vi.useFakeTimers();
    const random = vi.spyOn(Math, "random").mockReturnValue(0.5);
    try {
      const sockets: MockSocket[] = [];
      const client = clientOptions().create(fetchStub(), {
        socketFactory: mockSocketFactory(sockets),
      });
      client.realtime.connect();
      const socket = socketAt(sockets, 0);
      socket.connect();

      const serverEnds = () => {
        socket.connected = false;
        socket.active = false;
        socket.trigger("disconnect", "io server disconnect");
      };
      socket.trigger("server:restarting", {});
      expect(socket.connectCalls).toBe(1);
      serverEnds();
      await vi.advanceTimersByTimeAsync(849);
      expect(socket.connectCalls).toBe(1);
      await vi.advanceTimersByTimeAsync(1);
      expect(socket.connectCalls).toBe(2);
      expect(client.realtime.status).toBe("connected");

      // The announcement was about one connection only.
      serverEnds();
      expect(socket.connectCalls).toBe(3);
      client.realtime.dispose();
    } finally {
      random.mockRestore();
      vi.useRealTimers();
    }
  });

  it("revives a socket Socket.IO stopped retrying when files are requested", async () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(fetchStub(), {
      socketFactory: mockSocketFactory(sockets),
      createFileRequestId: () => "revived",
    });
    client.realtime.connect();
    const socket = socketAt(sockets, 0);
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
    const client = clientOptions().create(fetchStub(), {
      socketFactory: mockSocketFactory(sockets),
      createFileRequestId: () => "held",
    });
    client.realtime.connect();
    const socket = socketAt(sockets, 0);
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
    const { client, sockets, setOrganization } = orgSwitchingClient();
    client.realtime.connect();
    socketAt(sockets, 0).connect();
    client.realtime.subscribeWorkspace("private-workspace");
    setOrganization("org-b");
    client.realtime.connect();
    expect(sockets).toHaveLength(2);
    socketAt(sockets, 1).connect();
    expect(
      socketAt(sockets, 1).emitted.filter(
        ({ event }) => event === "frontend:subscribe_workspace",
      ),
    ).toHaveLength(0);
    client.realtime.dispose();
  });

  it("does not resume an old org workspace room when an old release handle fires", () => {
    const { client, sockets, setOrganization } = orgSwitchingClient();
    client.realtime.connect();
    socketAt(sockets, 0).connect();
    const releaseOldOrg =
      client.realtime.subscribeWorkspace("private-workspace");
    setOrganization("org-b");
    client.realtime.connect();
    socketAt(sockets, 1).connect();
    releaseOldOrg();
    expect(
      socketAt(sockets, 1).emitted.filter(
        ({ event }) => event === "frontend:subscribe_workspace",
      ),
    ).toHaveLength(0);
    client.realtime.dispose();
  });

  it.each([
    ["at once", [], 0],
    ["after the server was away", ["xhr poll error", "timeout"], 1],
  ])(
    "asks a client that connected %s to catch up only if it was late",
    async (_when, failures, catchUps) => {
      const sockets: MockSocket[] = [];
      const client = clientOptions().create(fetchStub(), {
        socketFactory: mockSocketFactory(sockets),
      });
      const caughtUp = vi.fn();
      client.realtime.onReconnect(caughtUp);
      client.realtime.connect();
      const socket = socketAt(sockets, 0);
      for (const failure of failures)
        socket.trigger("connect_error", new Error(failure));
      socket.connect();
      await settled();
      expect(caughtUp).toHaveBeenCalledTimes(catchUps);
      client.realtime.dispose();
    },
  );

  describe("a reconnect of a client that follows a workspace", () => {
    function reconnected() {
      const sockets: MockSocket[] = [];
      const client = clientOptions().create(fetchStub(), {
        socketFactory: mockSocketFactory(sockets),
      });
      const caughtUp = vi.fn();
      client.realtime.onReconnect(caughtUp);
      client.realtime.subscribeWorkspace("ws-1");
      client.realtime.subscribeWorkspace("ws-2");
      client.realtime.connect();
      const socket = socketAt(sockets, 0);
      socket.connect();
      socket.disconnect();
      const answers: (() => void)[] = (socket.unanswered = []);
      socket.connect();
      return { client, socket, caughtUp, answers };
    }

    beforeEach(() => {
      vi.useFakeTimers();
    });
    afterEach(() => {
      vi.useRealTimers();
    });

    it("catches up once the server has joined it to every room", async () => {
      const { client, caughtUp, answers } = reconnected();
      expect(answers).toHaveLength(2);
      answers[0]?.();
      await settled();
      // What ends now is neither in an earlier load nor an event it gets.
      expect(caughtUp).not.toHaveBeenCalled();
      answers[1]?.();
      await settled();
      expect(caughtUp).toHaveBeenCalledOnce();
      vi.advanceTimersByTime(60_000);
      expect(caughtUp).toHaveBeenCalledOnce();
      client.realtime.dispose();
    });

    it("does not wait for a slow server, and catches up again with its rooms", async () => {
      const { client, caughtUp, answers } = reconnected();
      vi.advanceTimersByTime(4_999);
      expect(caughtUp).not.toHaveBeenCalled();
      vi.advanceTimersByTime(1);
      expect(caughtUp).toHaveBeenCalledOnce();
      for (const answer of answers) answer();
      await settled();
      expect(caughtUp).toHaveBeenCalledTimes(2);
      client.realtime.dispose();
    });

    it("catches up with nothing when the connection is gone again", async () => {
      const { client, socket, caughtUp, answers } = reconnected();
      socket.disconnect();
      for (const answer of answers) answer();
      await settled();
      vi.advanceTimersByTime(60_000);
      expect(caughtUp).not.toHaveBeenCalled();
      socket.unanswered = undefined;
      socket.connect();
      await settled();
      expect(caughtUp).toHaveBeenCalledOnce();
      client.realtime.dispose();
      vi.advanceTimersByTime(60_000);
      expect(caughtUp).toHaveBeenCalledOnce();
    });
  });

  it("retains logical event and room subscriptions across ordinary reconnects", async () => {
    const sockets: MockSocket[] = [];
    const seenOptions: Parameters<SocketFactory>[1][] = [];
    const client = clientOptions().create(fetchStub(), {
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
    const socket = socketAt(sockets, 0);
    socket.connect();
    socket.trigger("harness.part_updated", { workspace_id: "ws-1" });
    socket.disconnect();
    socket.connect();
    socket.trigger("harness.part_updated", { workspace_id: "ws-1" });
    expect(eventCount).toBe(2);
    await settled();
    expect(reconnectCount).toBe(1);
    expect(
      socket.emitted.filter(
        (item) => item.event === "frontend:subscribe_workspace",
      ),
    ).toHaveLength(2);
    expect(client.realtime.isConnected).toBe(true);
    expect(client.realtime.status).toBe("connected");
    seenOptions[0]?.auth((data) => {
      expect(data["token"]).toBe("old-access");
    });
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

  it("asks again for the events of a held workspace whose sharing changed", () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(fetchStub(), {
      socketFactory: mockSocketFactory(sockets),
    });
    client.realtime.subscribeWorkspace("shared");
    client.realtime.connect();
    const socket = socketAt(sockets, 0);
    socket.connect();
    const joins = () =>
      socket.emitted.filter(
        (item) => item.event === "frontend:subscribe_workspace",
      );
    expect(joins()).toHaveLength(1);

    socket.trigger("workspace:sharing_changed", {
      workspace_id: "shared",
      sharing: "use",
    });
    socket.trigger("workspace:sharing_changed", {
      workspace_id: "not-held",
      sharing: "use",
    });
    socket.trigger("workspace:sharing_changed", null);

    expect(joins()).toEqual([
      {
        event: "frontend:subscribe_workspace",
        data: { workspace_id: "shared" },
      },
      {
        event: "frontend:subscribe_workspace",
        data: { workspace_id: "shared" },
      },
    ]);
    client.realtime.dispose();
  });

  it("normalizes the actual runner find DTO object entries to trusted full workspace paths", async () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(fetchStub(), {
      socketFactory: mockSocketFactory(sockets),
      createFileRequestId: () => "find-dto",
    });
    client.realtime.connect();
    const socket = socketAt(sockets, 0);
    socket.connect();
    const find = client.files.findFiles("ws-1", "hello.py");
    const actualRunnerPayload = {
      workspace_id: "ws-1",
      request_id: emittedRequestId(socket, "frontend:files_find"),
      query: "hello.py",
      paths: [
        { name: "hello.py", path: "/workspace/src/hello.py" },
        { name: "escape", path: "/tmp/private" },
        { name: "traversal", path: "/workspace/../../secret" },
        { name: "missing-path" },
        null,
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
    const client = clientOptions().create(fetchStub(), {
      socketFactory: mockSocketFactory(sockets),
      getOrganizationId: () => organization,
    });
    client.realtime.connect();
    socketAt(sockets, 0).connect();
    const list = client.files.listFiles("ws-1", "/workspace");

    organization = "org-b";
    client.realtime.connect();

    await expect(list).rejects.toMatchObject({ code: "context_changed" });
    socketAt(sockets, 1).connect();
    expect(socketAt(sockets, 1).emitted).toEqual([]);
    client.realtime.dispose();
  });

  it("rejects mismatched workspace/path results and ignores late results", async () => {
    const sockets: MockSocket[] = [];
    const client = clientOptions().create(fetchStub(), {
      socketFactory: mockSocketFactory(sockets),
      createFileRequestId: () => "req-1",
    });
    client.realtime.connect();
    const socket = socketAt(sockets, 0);
    socket.connect();
    const list = client.files.listFiles("ws-1", "/workspace/src");
    const requestId = emittedRequestId(socket, "frontend:files_list");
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
    const client = clientOptions().create(fetchStub(), {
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
