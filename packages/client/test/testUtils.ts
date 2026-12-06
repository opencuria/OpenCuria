import { expect, vi } from "vitest";
import { isRecord } from "@opencuria/chat-core/records";
import { createClient } from "../src/client";
import type { RealtimeSocket, SocketFactory } from "../src/realtime";

/** Shared fakes for the @opencuria/client tests. */

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** The URL a fetch call was made with. */
export function requestUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  return input instanceof URL ? input.href : input.url;
}

/** The JSON body a fetch call sent, parsed; undefined without a string body. */
export function requestJson(init?: RequestInit): unknown {
  const body = init?.body;
  if (typeof body !== "string") return undefined;
  const value: unknown = JSON.parse(body);
  return value;
}

/** The `paths` a link request asked for. */
export function requestPaths(init?: RequestInit): string[] {
  const body = requestJson(init);
  const paths = isRecord(body) ? body["paths"] : undefined;
  return Array.isArray(paths)
    ? paths.filter((path): path is string => typeof path === "string")
    : [];
}

export function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((yes) => {
    resolve = yes;
  });
  return { promise, resolve };
}

export class MockSocket implements RealtimeSocket {
  connected = false;
  id?: string | undefined;
  active?: boolean;
  handlers = new Map<string, Set<(...args: unknown[]) => void>>();
  emitted: { event: string; data: unknown }[] = [];
  connectCalls = 0;
  /** When set, handshakes fail like a namespace refusal with this message. */
  refusal?: string | undefined;

  on(event: string, callback: (...args: unknown[]) => void): this {
    const callbacks = this.handlers.get(event) ?? new Set();
    callbacks.add(callback);
    this.handlers.set(event, callbacks);
    return this;
  }

  off(event: string, callback?: (...args: unknown[]) => void): this {
    if (!callback) this.handlers.delete(event);
    else this.handlers.get(event)?.delete(callback);
    return this;
  }

  emit(event: string, data?: unknown): this {
    this.emitted.push({ event, data });
    return this;
  }

  connect(): this {
    this.connectCalls += 1;
    if (this.refusal) {
      // Socket.IO destroys a socket whose namespace refused the handshake.
      this.active = false;
      this.trigger("connect_error", new Error(this.refusal));
      return this;
    }
    this.connected = true;
    this.trigger("connect");
    return this;
  }

  disconnect(): this {
    const wasConnected = this.connected;
    this.connected = false;
    if (wasConnected) this.trigger("disconnect", "io client disconnect");
    return this;
  }

  trigger(event: string, ...args: unknown[]): void {
    for (const callback of [...(this.handlers.get(event) ?? [])])
      callback(...args);
  }
}

/** The socket a factory created at `index`; fails the test when there is none. */
export function socketAt(sockets: MockSocket[], index: number): MockSocket {
  const socket = sockets[index];
  if (!socket) throw new Error(`No socket ${String(index)}`);
  return socket;
}

/** The `request_id` of the first `event` a socket emitted. */
export function emittedRequestId(socket: MockSocket, event: string): string {
  const data = socket.emitted.find((item) => item.event === event)?.data;
  const requestId = isRecord(data) ? data["request_id"] : undefined;
  if (typeof requestId !== "string") throw new Error(`No ${event} request`);
  return requestId;
}

/** A fetch stub; answers `{}` unless a handler is given. */
export function fetchStub(
  handler: typeof fetch = () => Promise.resolve(jsonResponse({})),
) {
  return vi.fn<typeof fetch>(handler);
}

/** One request a recording fetch saw, with its JSON body parsed. */
export interface RecordedCall {
  url: string;
  method: string;
  body: unknown;
  organization: string | null;
}

/**
 * A fetch that records every call and answers `{}` (204 for DELETE), or
 * what `respond` returns.
 */
export function recordingFetch(
  respond: (call: RecordedCall) => Response = (call) =>
    call.method === "DELETE"
      ? new Response(null, { status: 204 })
      : jsonResponse({}),
) {
  const calls: RecordedCall[] = [];
  const fetch = fetchStub((input, init) => {
    const call: RecordedCall = {
      url: requestUrl(input),
      method: init?.method ?? "GET",
      body: requestJson(init),
      organization: new Headers(init?.headers).get("X-Organization-Id"),
    };
    calls.push(call);
    return Promise.resolve(respond(call));
  });
  return { fetch, calls };
}

/** A socket factory that records sockets without checking the endpoint. */
export function recordingSocketFactory(sockets: MockSocket[]): SocketFactory {
  return () => {
    const socket = new MockSocket();
    sockets.push(socket);
    return socket;
  };
}

export function mockSocketFactory(
  sockets: MockSocket[],
  seenOptions: unknown[] = [],
): SocketFactory {
  return (uri, options) => {
    expect(uri).toBe("https://api.example/frontend");
    expect(options.path).toBe("/ws/runner");
    seenOptions.push(options);
    const socket = new MockSocket();
    sockets.push(socket);
    return socket;
  };
}

export function clientOptions(overrides: Record<string, unknown> = {}) {
  let access = "old-access";
  let refresh = "old-refresh";
  let organization = "org-a";
  const setTokens = vi.fn(
    (tokens: { access_token: string; refresh_token: string }) => {
      access = tokens.access_token;
      refresh = tokens.refresh_token;
    },
  );
  const onAuthenticationExpired = vi.fn();
  const create = (
    fetch: typeof globalThis.fetch,
    extra: Record<string, unknown> = {},
  ) =>
    createClient({
      apiBaseUrl: "https://api.example/api/v1",
      wsBaseUrl: "https://api.example",
      getAccessToken: () => access,
      getRefreshToken: () => refresh,
      setTokens,
      getOrganizationId: () => organization,
      onAuthenticationExpired,
      fetch,
      ...extra,
      ...overrides,
    });
  return {
    create,
    setOrganization: (value: string | null) => {
      organization = value ?? "";
    },
    access: () => access,
    refresh: () => refresh,
    setTokens,
    onAuthenticationExpired,
  };
}

/** One signed link entry of a `files/links/` or `git/file-link/` answer. */
export function fileLinkEntry(
  path: string,
  extra: Record<string, unknown> = {},
) {
  const name = path.split("/").at(-1) ?? path;
  return {
    path,
    name,
    type: "file",
    size: 1234,
    modified_at: 1700,
    kind: "image",
    mime_type: "image/png",
    content_url: `/workspace-files/content/tok/${name}?v=1234-1700`,
    download_url: `/workspace-files/content/tok/${name}?v=1234-1700&download=1`,
    thumbnail_url: `/workspace-files/thumbnail/tok?v=1234-1700`,
    error: "",
    ...extra,
  };
}

/** A fetch that never answers and rejects when its request is aborted. */
export function hangingFetch() {
  return fetchStub(
    (_input, init) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new Error("aborted"));
        });
      }),
  );
}
