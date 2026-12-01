import { expect, vi } from "vitest";
import { createClient } from "../src/client";
import type { RealtimeSocket, SocketFactory } from "../src/realtime";

/** Shared fakes for the @opencuria/client tests. */

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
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
  active?: boolean;
  handlers = new Map<string, Set<(...args: any[]) => void>>();
  emitted: Array<{ event: string; data: any }> = [];
  connectCalls = 0;
  /** When set, handshakes fail like a namespace refusal with this message. */
  refusal?: string;

  on(event: string, callback: (...args: any[]) => void): this {
    const callbacks = this.handlers.get(event) ?? new Set();
    callbacks.add(callback);
    this.handlers.set(event, callbacks);
    return this;
  }

  off(event: string, callback?: (...args: any[]) => void): this {
    if (!callback) this.handlers.delete(event);
    else this.handlers.get(event)?.delete(callback);
    return this;
  }

  emit(event: string, data?: any): this {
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

  trigger(event: string, ...args: any[]): void {
    for (const callback of [...(this.handlers.get(event) ?? [])])
      callback(...args);
  }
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
    } as any);
  return {
    create,
    setOrganization: (value: string | null) => {
      organization = value ?? "";
    },
    access: () => access as string,
    refresh: () => refresh as string,
    setTokens,
    onAuthenticationExpired,
  };
}
