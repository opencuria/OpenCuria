import { describe, expect, it, vi } from "vitest";
import { createDesktopApi, desktopViewerTransport } from "../src/desktop";
import {
  clientOptions,
  fetchStub,
  jsonResponse,
  requestJson,
  requestUrl,
} from "./testUtils";

/** The desktop API over a client transport. */
function desktopApi(fetch: typeof globalThis.fetch) {
  const { api } = clientOptions().create(fetch);
  return createDesktopApi(() => api);
}

describe("desktop API", () => {
  it("calls the desktop REST contract with this viewer's intent", async () => {
    const calls: { method: string; url: string; body: unknown }[] = [];
    const fetch = fetchStub((input, init) => {
      calls.push({
        method: init?.method ?? "GET",
        url: requestUrl(input),
        body: init?.body ? requestJson(init) : undefined,
      });
      return Promise.resolve(
        jsonResponse({ task_id: "t", text: "x", active: true }),
      );
    });
    const desktop = desktopApi(fetch);
    const intent = { viewer_client_id: "viewer", intent_revision: 3 };

    await desktop.start("ws 1", intent);
    await desktop.renew("ws", intent);
    await desktop.status("ws", "viewer");
    await desktop.status("ws");
    await desktop.stop("ws", intent);
    await desktop.takeControl("ws", "viewer");
    await desktop.releaseControl("ws", "viewer");
    await desktop.readClipboard("ws");
    await desktop.writeClipboard("ws", "hello");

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
        body: { viewer_client_id: "viewer" },
      },
      {
        method: "POST",
        url: `${base}/ws/desktop/release-control/`,
        body: { viewer_client_id: "viewer" },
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

  it("asks for a single-use viewer ticket", async () => {
    const fetch = fetchStub(() =>
      Promise.resolve(jsonResponse({ ticket: "t:1", expires_in: 60 })),
    );
    await expect(desktopApi(fetch).ticket("ws/1")).resolves.toEqual({
      ticket: "t:1",
      expires_in: 60,
    });
    expect(requestUrl(fetch.mock.calls[0]?.[0] ?? "")).toBe(
      "https://api.example/api/v1/workspaces/ws%2F1/desktop/ticket/",
    );
  });
});

describe("desktopViewerTransport", () => {
  it("forwards the coordinator's calls to the current REST group", async () => {
    const intent = { viewer_client_id: "v", intent_revision: 1 };
    const signal = new AbortController().signal;
    const group = {
      start: vi.fn(() => Promise.resolve({ task_id: "t" })),
      stop: vi.fn(() => Promise.resolve({ task_id: "t" })),
      renew: vi.fn(() =>
        Promise.resolve({
          epoch: "e1",
          revision: 1,
          viewer_lease_state: "held",
        }),
      ),
      status: vi.fn(() => Promise.reject(new Error("offline"))),
    };
    let current = group;
    const transport = desktopViewerTransport(() => current);
    await transport.start("ws", intent, signal);
    await transport.stop("ws", intent);
    await transport.renew("ws", intent, signal);
    await expect(transport.status("ws", "v", signal)).rejects.toThrow(
      "offline",
    );
    expect(group.start).toHaveBeenCalledWith("ws", intent, signal);
    expect(group.stop).toHaveBeenCalledWith("ws", intent);
    expect(group.renew).toHaveBeenCalledWith("ws", intent, signal);
    expect(group.status).toHaveBeenCalledWith("ws", "v", signal);
    // The group is resolved per call: a new client context takes over.
    const next = {
      ...group,
      stop: vi.fn(() => Promise.resolve({ task_id: "n" })),
    };
    current = next;
    await transport.stop("ws", intent);
    expect(next.stop).toHaveBeenCalledOnce();
    expect(group.stop).toHaveBeenCalledOnce();
  });
});
