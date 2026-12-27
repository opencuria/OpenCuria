import { afterEach, describe, expect, it, vi } from "vitest";
import { FileTransferError } from "../src/files";
import type { RealtimeRequestPort } from "../src/realtime";
import { RealtimeFileRequests } from "../src/realtimeFiles";

/** An in-memory request port: records emits and room holds, plays server events. */
class FakePort implements RealtimeRequestPort {
  isConnected = true;
  isAvailable = true;
  emitted: { event: string; payload: unknown }[] = [];
  rooms: string[] = [];
  revived = 0;
  private handlers = new Map<string, (data: unknown) => void>();
  private connectListener: (() => void) | undefined;
  private interruptListener: ((error: FileTransferError) => void) | undefined;

  ensureContext(): void {
    // The context never changes in these tests.
  }

  available(): boolean {
    return this.isAvailable;
  }

  connected(): boolean {
    return this.isConnected;
  }

  revive(): void {
    this.revived += 1;
  }

  emit(event: string, payload: unknown): void {
    this.emitted.push({ event, payload });
  }

  holdWorkspace(workspaceId: string): () => void {
    this.rooms.push(workspaceId);
    return () => {
      this.rooms.splice(this.rooms.indexOf(workspaceId), 1);
    };
  }

  on(event: string, callback: (data: unknown) => void): () => void {
    this.handlers.set(event, callback);
    return () => this.handlers.delete(event);
  }

  onConnect(callback: () => void): () => void {
    this.connectListener = callback;
    return () => undefined;
  }

  onInterrupt(callback: (error: FileTransferError) => void): () => void {
    this.interruptListener = callback;
    return () => undefined;
  }

  /** A server event arrives. */
  serve(event: string, data: unknown): void {
    this.handlers.get(event)?.(data);
  }

  reconnect(): void {
    this.isConnected = true;
    this.connectListener?.();
  }

  interrupt(error: FileTransferError): void {
    this.interruptListener?.(error);
  }

  /** The connection is lost; the transport looks for a new one. */
  disconnect(): void {
    this.isConnected = false;
    this.interrupt(
      new FileTransferError("Socket disconnected", "disconnected"),
    );
  }
}

/** File requests over a fake port whose request ids count up from req-1. */
function setup(timeoutMs?: number) {
  const port = new FakePort();
  let next = 0;
  const files = new RealtimeFileRequests(port, {
    timeoutMs,
    createRequestId: () => `req-${String((next += 1))}`,
  });
  return { port, files };
}

const LISTING = { workspace_id: "ws", request_id: "req-1", path: "/workspace" };

afterEach(() => {
  vi.useRealTimers();
});

describe("RealtimeFileRequests", () => {
  it("lists a directory while holding the workspace room", async () => {
    const { port, files } = setup();
    const listing = files.listFiles("ws", "");
    expect(port.emitted).toEqual([
      {
        event: "frontend:files_list",
        payload: {
          workspace_id: "ws",
          request_id: "req-1",
          path: "/workspace",
        },
      },
    ]);
    expect(port.rooms).toEqual(["ws"]);
    expect(port.revived).toBe(1);
    port.serve("files:list_result", { ...LISTING, entries: [] });
    await expect(listing).resolves.toEqual({ ...LISTING, entries: [] });
    expect(port.rooms).toEqual([]);
  });

  it("returns only safe absolute paths from a search", async () => {
    const { port, files } = setup();
    const search = files.findFiles("ws", "main", 5);
    expect(port.emitted[0]?.payload).toEqual({
      workspace_id: "ws",
      request_id: "req-1",
      query: "main",
      limit: 5,
    });
    port.serve("files:find_result", {
      workspace_id: "ws",
      request_id: "req-1",
      query: "main",
      truncated: false,
      paths: [
        { path: "/workspace/src/main.py", name: "main.py" },
        { path: "/workspace", name: "workspace" },
        { path: "/workspace/../etc/passwd", name: "passwd" },
        { path: "/workspace/./x", name: "x" },
        { path: "/workspacex/y", name: "y" },
        { path: "/workspace/a\\b", name: "b" },
        { path: "/workspace/a\nb", name: "b" },
        { name: "only-a-name.py" },
        "/workspace/raw-string",
      ],
    });
    await expect(search).resolves.toMatchObject({
      paths: ["/workspace/src/main.py", "/workspace"],
    });
  });

  it("rejects failed, mismatched and malformed replies", async () => {
    const { port, files } = setup();
    const failed = files.listFiles("ws", "/workspace");
    port.serve("files:list_result", {
      ...LISTING,
      error: "No such directory",
      code: "not_found",
    });
    await expect(failed).rejects.toMatchObject({
      message: "No such directory",
      code: "not_found",
    });

    const foreign = files.listFiles("ws", "/workspace");
    port.serve("files:list_result", {
      ...LISTING,
      request_id: "req-2",
      path: "/workspace/other",
      entries: [],
    });
    await expect(foreign).rejects.toMatchObject({ code: "correlation_error" });

    const malformed = files.listFiles("ws", "/workspace");
    port.serve("files:list_result", {
      ...LISTING,
      request_id: "req-3",
      entries: "nope",
    });
    await expect(malformed).rejects.toBeInstanceOf(FileTransferError);

    const odd = files.listFiles("ws", "/workspace");
    port.serve("files:list_result", {
      ...LISTING,
      request_id: "req-4",
      error: { why: 1 },
    });
    await expect(odd).rejects.toMatchObject({
      message: '{"why":1}',
      code: "file_transfer_error",
    });
    expect(port.rooms).toEqual([]);
  });

  it("ignores replies it cannot correlate", async () => {
    const { port, files } = setup();
    const listing = files.listFiles("ws", "/workspace");
    port.serve("files:list_result", null);
    port.serve("files:list_result", { request_id: 7 });
    port.serve("files:list_result", {
      ...LISTING,
      request_id: "unknown",
      entries: [],
    });
    // A find reply for a list request is not its answer.
    port.serve("files:find_result", { ...LISTING, paths: [] });
    port.serve("files:list_result", { ...LISTING, entries: [] });
    await expect(listing).resolves.toMatchObject({ entries: [] });
  });

  it("refuses requests without a transport, aborted or with a reused id", async () => {
    const { port, files } = setup();
    port.isAvailable = false;
    await expect(files.listFiles("ws", "/workspace")).rejects.toMatchObject({
      code: "disconnected",
    });
    port.isAvailable = true;
    const controller = new AbortController();
    controller.abort();
    await expect(
      files.listFiles("ws", "/workspace", controller.signal),
    ).rejects.toMatchObject({ code: "cancelled" });

    const same = new RealtimeFileRequests(port, {
      createRequestId: () => "dup",
    });
    void same.listFiles("ws", "/workspace").catch(() => undefined);
    await expect(same.listFiles("ws", "/workspace")).rejects.toMatchObject({
      code: "duplicate_request_id",
    });
    expect(port.emitted).toHaveLength(1);
  });

  it("cancels on abort and fails every request when the context ends", async () => {
    const { port, files } = setup();
    const controller = new AbortController();
    const aborted = files.listFiles("ws", "/workspace", controller.signal);
    const other = files.findFiles("ws", "x");
    controller.abort();
    await expect(aborted).rejects.toMatchObject({ code: "cancelled" });
    port.interrupt(
      new FileTransferError("Request context changed", "context_changed"),
    );
    await expect(other).rejects.toMatchObject({ code: "context_changed" });
    expect(port.rooms).toEqual([]);
  });

  it("asks again on the next connection when one is lost", async () => {
    vi.useFakeTimers();
    const { port, files } = setup(20_000);
    const listing = files.listFiles("ws", "/workspace");
    await vi.advanceTimersByTimeAsync(15_000);
    port.disconnect();
    // A connection that breaks again changes nothing.
    port.disconnect();
    await vi.advanceTimersByTimeAsync(9_000);
    port.reconnect();
    expect(port.emitted).toHaveLength(2);
    expect(port.emitted[1]).toEqual(port.emitted[0]);
    // The answer has its whole time again.
    await vi.advanceTimersByTimeAsync(19_000);
    port.serve("files:list_result", { ...LISTING, entries: [] });
    await expect(listing).resolves.toMatchObject({ entries: [] });
    expect(port.rooms).toEqual([]);
  });

  it("gives up when no connection follows a lost one", async () => {
    vi.useFakeTimers();
    const { port, files } = setup(20_000);
    const lost = files
      .listFiles("ws", "/workspace")
      .catch((error: unknown) => error);
    port.disconnect();
    await vi.advanceTimersByTimeAsync(10_000);
    await expect(lost).resolves.toMatchObject({ code: "disconnected" });

    // Nobody looks for a connection any more.
    port.isConnected = true;
    const abandoned = files.listFiles("ws", "/workspace");
    port.isAvailable = false;
    port.disconnect();
    await expect(abandoned).rejects.toMatchObject({ code: "disconnected" });
  });

  it("holds requests while reconnecting and times out without a reply", async () => {
    vi.useFakeTimers();
    const { port, files } = setup(20_000);
    port.isConnected = false;
    const held = files.listFiles("ws", "/workspace");
    expect(port.emitted).toEqual([]);
    port.reconnect();
    expect(port.emitted).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(19_999);
    port.serve("files:list_result", { ...LISTING, entries: [] });
    await expect(held).resolves.toMatchObject({ path: "/workspace" });

    port.isConnected = false;
    const lost = files
      .listFiles("ws", "/workspace")
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(10_000);
    await expect(lost).resolves.toMatchObject({ code: "disconnected" });

    port.isConnected = true;
    const silent = files
      .listFiles("ws", "/workspace")
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(20_000);
    await expect(silent).resolves.toMatchObject({ code: "timeout" });
    expect(port.rooms).toEqual([]);
  });
});
