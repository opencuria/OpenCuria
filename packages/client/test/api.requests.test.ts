import { afterEach, describe, expect, it, vi } from "vitest";
import {
  apiSession,
  deferred,
  fetchStub,
  jsonResponse,
  refreshCount,
  requestUrl,
} from "./testUtils";

afterEach(() => {
  vi.useRealTimers();
});

/** The init of the fetch call at `index`; fails the test when there is none. */
function initAt(fetch: ReturnType<typeof fetchStub>, index = 0): RequestInit {
  const init = fetch.mock.calls[index]?.[1];
  if (!init) throw new Error(`No fetch call ${String(index)}`);
  return init;
}

describe("API requests", () => {
  it("sends JSON to the API base with the session's bearer and organization", async () => {
    const fetch = fetchStub();
    const { api, session } = apiSession(fetch);
    session.apiBaseUrl = "https://api.example/api/v1///";
    expect(api.baseUrl).toBe("https://api.example/api/v1");

    const login = { email: "ada@example.test", password: "secret" };
    await api.post("/auth/login/", { body: login });

    expect(requestUrl(fetch.mock.calls[0]?.[0] ?? "")).toBe(
      "https://api.example/api/v1/auth/login/",
    );
    const init = initAt(fetch);
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify(login));
    expect(Object.fromEntries(new Headers(init.headers))).toEqual({
      authorization: "Bearer old-access",
      "content-type": "application/json",
      "x-organization-id": "org-a",
    });
  });

  it("sends no bearer or organization header the session lacks", async () => {
    const fetch = fetchStub();
    const { api, session } = apiSession(fetch);
    session.access = null;
    session.refresh = null;
    session.organization = null;

    await api.get("/auth/me/");

    expect(Object.fromEntries(new Headers(initAt(fetch).headers))).toEqual({
      "content-type": "application/json",
    });
  });

  it("refuses paths that are not same-origin absolute paths", async () => {
    const fetch = fetchStub();
    const { api } = apiSession(fetch);
    // Typed callers cannot name such paths; untyped JavaScript still can.
    const untyped = (path: string) => api.get(path as "/skills/");
    for (const path of [
      "skills/",
      "https://attacker.example/steal",
      "//attacker.example/steal",
    ])
      await expect(untyped(path)).rejects.toMatchObject({
        status: 0,
        code: "invalid_path",
        message: "API path must be a same-origin absolute path",
      });
    expect(fetch).not.toHaveBeenCalled();
    await untyped("/skills/?search=lang:ts");
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("uses a call's cookie policy, else the client's, else none", async () => {
    const fetch = fetchStub();
    const sameOrigin = apiSession(fetch, { credentials: "same-origin" }).api;
    const omitting = apiSession(fetch).api;

    await sameOrigin.get("/skills/");
    await sameOrigin.get("/skills/", { credentials: "include" });
    await omitting.get("/skills/");
    await omitting.getWithStatus("/skills/", { credentials: "include" });

    expect(fetch.mock.calls.map(([, init]) => init?.credentials)).toEqual([
      "same-origin",
      "include",
      "omit",
      "include",
    ]);
    expect(initAt(fetch, 3).method).toBe("GET");
  });
});

describe("API verbs", () => {
  it("sends each verb as its HTTP method", async () => {
    const fetch = fetchStub();
    const { api } = apiSession(fetch);
    const at = { workspace_id: "ws-1" };
    await api.get("/workspaces/{workspace_id}/", { path: at });
    await api.patch("/workspaces/{workspace_id}/", {
      path: at,
      body: { name: "renamed" },
    });
    await api.delete("/workspaces/{workspace_id}/", { path: at });
    await api.put("/notifications/devices/{device_id}/activity/", {
      path: { device_id: "device-1" },
      body: { push_handle: "handle" },
    });
    expect(
      fetch.mock.calls.map(([input, init]) => [
        init?.method,
        requestUrl(input).replace("https://api.example/api/v1", ""),
      ]),
    ).toEqual([
      ["GET", "/workspaces/ws-1/"],
      ["PATCH", "/workspaces/ws-1/"],
      ["DELETE", "/workspaces/ws-1/"],
      ["PUT", "/notifications/devices/device-1/activity/"],
    ]);
  });

  it("resolves a 204 answer with no data", async () => {
    const fetch = fetchStub(() =>
      Promise.resolve(new Response(null, { status: 204 })),
    );
    const { api } = apiSession(fetch);

    await expect(
      api.delete("/workspaces/{workspace_id}/", {
        path: { workspace_id: "ws-1" },
      }),
    ).resolves.toBeUndefined();
    await expect(api.getWithStatus("/skills/")).resolves.toStrictEqual({
      ok: true,
      status: 204,
      data: undefined,
    });
  });
});

describe("API request cancellation", () => {
  it("rejects with the caller's reason, or an AbortError without one", async () => {
    const { api } = apiSession(fetchStub(() => new Promise(() => undefined)));
    const left = new AbortController();
    const reason = new Error("left the page");
    const leaving = api.get("/skills/", { signal: left.signal });
    left.abort(reason);
    await expect(leaving).rejects.toBe(reason);

    const stopped = new AbortController();
    const stopping = api.get("/skills/", { signal: stopped.signal });
    stopped.abort("stop");
    await expect(stopping).rejects.toMatchObject({
      name: "AbortError",
      message: "The operation was aborted.",
    });
  });

  it("lets go of the caller's signal once the request settled", async () => {
    const { api } = apiSession(fetchStub());
    const controller = new AbortController();
    const added = vi.spyOn(controller.signal, "addEventListener");
    const removed = vi.spyOn(controller.signal, "removeEventListener");

    await api.get("/skills/", { signal: controller.signal });

    expect(added).toHaveBeenCalledOnce();
    const listener = added.mock.calls[0]?.[1];
    expect(removed).toHaveBeenCalledWith("abort", listener);
  });

  it("starts no refresh for a 401 that arrives after the caller aborted", async () => {
    const answer = deferred<Response>();
    // A native fetch that does not react to the abort.
    const fetch = fetchStub(() => answer.promise);
    const { api, onAuthenticationExpired } = apiSession(fetch);
    const controller = new AbortController();
    const pending = api.get("/skills/", { signal: controller.signal });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });

    answer.resolve(jsonResponse({ detail: "expired" }, 401));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(refreshCount(fetch)).toBe(0);
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });
});

/** `{ ok: true }` after `ms` milliseconds. */
function answerAfter(ms: number): Promise<Response> {
  return new Promise((resolve) => {
    setTimeout(() => {
      resolve(jsonResponse({ ok: true }));
    }, ms);
  });
}

describe("API request deadline", () => {
  it("waits as long as the client's deadline and explains the timeout", async () => {
    vi.useFakeTimers();
    const fetch = fetchStub(() => answerAfter(4_000));
    const { api } = apiSession(fetch, { requestTimeoutMs: 5_000 });

    const answered = api.get("/skills/");
    await vi.advanceTimersByTimeAsync(4_000);
    await expect(answered).resolves.toEqual({ ok: true });

    fetch.mockImplementation(() => new Promise(() => undefined));
    const stalled = api.get("/skills/");
    const rejected = expect(stalled).rejects.toMatchObject({
      status: 0,
      code: "timeout",
      message: "The server request timed out. Check your connection and retry.",
    });
    await vi.advanceTimersByTimeAsync(5_000);
    await rejected;
  });
});
