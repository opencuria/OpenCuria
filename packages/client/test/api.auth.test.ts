import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClient, ApiRequestError } from "../src/api";
import { clientOptions, deferred, jsonResponse, requestUrl } from "./testUtils";

describe("API authentication and errors", () => {
  it("refreshes only once for concurrent 401s and retries each request with fresh bearer token", async () => {
    const tokenReady = deferred<Response>();
    let refreshCalls = 0;
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url.endsWith("/auth/refresh/")) {
          refreshCalls += 1;
          return tokenReady.promise;
        }
        return new Headers(init?.headers).get("Authorization") ===
          "Bearer new-access"
          ? jsonResponse({ ok: true })
          : jsonResponse({ detail: "expired", code: "token_expired" }, 401);
      },
    ) as typeof globalThis.fetch;
    const setup = clientOptions();
    const client = setup.create(fetch);
    const one = client.api.get("/workspaces/");
    const two = client.api.get("/skills/");
    await Promise.resolve();
    await Promise.resolve();
    tokenReady.resolve(
      jsonResponse({
        access_token: "new-access",
        refresh_token: "new-refresh",
      }),
    );
    await expect(Promise.all([one, two])).resolves.toEqual([
      { ok: true },
      { ok: true },
    ]);
    expect(refreshCalls).toBe(1);
    expect(setup.setTokens).toHaveBeenCalledTimes(1);
    expect(
      vi
        .mocked(fetch)
        .mock.calls.find(([url]) =>
          requestUrl(url).endsWith("/auth/refresh/"),
        )?.[1],
    ).toMatchObject({
      credentials: "omit",
      method: "POST",
      body: JSON.stringify({ refresh_token: "old-refresh" }),
    });
  });

  it("does not log out on refresh network or server failure, only authoritative rejection", async () => {
    const setup = clientOptions();
    let refreshStatus = 503;
    const fetch = vi.fn((input: RequestInfo | URL) => {
      if (requestUrl(input).endsWith("/auth/refresh/"))
        return Promise.resolve(
          jsonResponse({ detail: "temporarily unavailable" }, refreshStatus),
        );
      return Promise.resolve(jsonResponse({ detail: "expired" }, 401));
    }) as typeof globalThis.fetch;
    const client = setup.create(fetch);
    await expect(
      client.api.delete("/harness/sessions/{session_id}", {
        path: { session_id: "s-1" },
      }),
    ).rejects.toMatchObject({ status: 503 });
    expect(setup.onAuthenticationExpired).not.toHaveBeenCalled();
    refreshStatus = 403;
    await expect(client.api.get("/workspaces/")).rejects.toMatchObject({
      status: 401,
    });
    expect(setup.onAuthenticationExpired).toHaveBeenCalledOnce();
  });

  it("surfaces explicit backend errors and preserves raw payload/status", async () => {
    const error = new ApiRequestError(409, "Conflict", "conflict", {
      detail: "Conflict",
      marker: 2,
    });
    expect(error).toMatchObject({
      name: "ApiRequestError",
      status: 409,
      code: "conflict",
      data: { marker: 2 },
    });
    const setup = clientOptions();
    const client = setup.create(
      vi.fn(() =>
        Promise.resolve(
          jsonResponse({ detail: "conflict", code: "conflict" }, 409),
        ),
      ),
    );
    await expect(client.api.get("/runners/")).rejects.toMatchObject({
      name: "ApiRequestError",
      status: 409,
      code: "conflict",
      message: "conflict",
      data: { code: "conflict" },
    });
  });

  it("does not refresh auth endpoints and expires auth once after refresh failure", async () => {
    let refreshCalls = 0;
    const refreshGate = deferred<Response>();
    const fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (requestUrl(input).endsWith("/auth/refresh/")) {
        refreshCalls += 1;
        return refreshGate.promise;
      }
      return jsonResponse({ detail: "unauthorized" }, 401);
    }) as typeof globalThis.fetch;
    const setup = clientOptions();
    const client = setup.create(fetch);
    await expect(
      client.auth.login("bad@example.test", "bad"),
    ).rejects.toMatchObject({ status: 401 });
    expect(refreshCalls).toBe(0);
    const workspaceRequest = client.api.get("/workspaces/");
    const skillsRequest = client.api.get("/skills/");
    await Promise.resolve();
    await Promise.resolve();
    refreshGate.resolve(jsonResponse({ detail: "bad refresh" }, 401));
    await expect(
      Promise.all([workspaceRequest, skillsRequest]),
    ).rejects.toMatchObject({ status: 401 });
    expect(refreshCalls).toBe(1);
    expect(setup.onAuthenticationExpired).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["/auth/me/", (api: ApiClient) => api.get("/auth/me/")],
    ["/auth/sessions/", (api: ApiClient) => api.get("/auth/sessions/")],
    ["/auth/logout/", (api: ApiClient) => api.post("/auth/logout/")],
  ])(
    "refreshes an expired token for the own account's endpoint %s",
    async (_path, call) => {
      let refreshCalls = 0;
      const seen: string[] = [];
      const answer = (input: RequestInfo | URL, init?: RequestInit) => {
        if (requestUrl(input).endsWith("/auth/refresh/")) {
          refreshCalls += 1;
          return jsonResponse({
            access_token: "fresh-access",
            refresh_token: "fresh-refresh",
          });
        }
        const authorization =
          new Headers(init?.headers).get("Authorization") ?? "";
        seen.push(authorization);
        return authorization === "Bearer fresh-access"
          ? new Response(null, { status: 204 })
          : jsonResponse({ detail: "expired" }, 401);
      };
      const fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
        Promise.resolve(answer(input, init)),
      ) as typeof globalThis.fetch;
      const setup = clientOptions();
      const client = setup.create(fetch);

      await call(client.api);

      expect(refreshCalls).toBe(1);
      expect(seen.at(-1)).toBe("Bearer fresh-access");
      expect(setup.onAuthenticationExpired).not.toHaveBeenCalled();
    },
  );

  it("does not let a stale successful refresh write tokens after the organization changes", async () => {
    const gate = deferred<Response>();
    const started = deferred<null>();
    const fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (requestUrl(input).endsWith("/auth/refresh/")) {
        started.resolve(null);
        return gate.promise;
      }
      return jsonResponse({ detail: "expired" }, 401);
    }) as typeof globalThis.fetch;
    const setup = clientOptions();
    const client = setup.create(fetch);
    const request = client.api.get("/workspaces/");
    await started.promise;
    setup.setOrganization("org-new");
    gate.resolve(
      jsonResponse({
        access_token: "stale-access",
        refresh_token: "stale-refresh",
      }),
    );
    await expect(request).rejects.toBeInstanceOf(ApiRequestError);
    expect(setup.setTokens).not.toHaveBeenCalled();
    expect(setup.access()).toBe("old-access");
  });

  it("retries a late old-token 401 with the already-refreshed token without refreshing again", async () => {
    const delayed = deferred<Response>();
    let oldRequestCount = 0;
    let refreshCalls = 0;
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url.endsWith("/auth/refresh/")) {
          refreshCalls += 1;
          return jsonResponse({
            access_token: "new-access",
            refresh_token: "new-refresh",
          });
        }
        if (url.endsWith("/runners/")) {
          oldRequestCount += 1;
          return oldRequestCount === 1
            ? delayed.promise
            : jsonResponse({ ok: true });
        }
        return new Headers(init?.headers).get("Authorization") ===
          "Bearer new-access"
          ? jsonResponse({ ok: true })
          : jsonResponse({ detail: "expired" }, 401);
      },
    ) as typeof globalThis.fetch;
    const setup = clientOptions();
    const client = setup.create(fetch);
    const late401 = client.api.get("/runners/");
    await Promise.resolve();
    await Promise.resolve();
    await expect(client.api.get("/workspaces/")).resolves.toEqual({
      ok: true,
    });
    delayed.resolve(jsonResponse({ detail: "old token expired" }, 401));
    await expect(late401).resolves.toEqual({ ok: true });
    expect(refreshCalls).toBe(1);
    expect(setup.onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it("does not let an old refresh overwrite a changed organization context", async () => {
    const gate = deferred<Response>();
    const refreshStarted = deferred<null>();
    let refreshCalls = 0;
    const fetch = vi.fn(async (input: RequestInfo | URL) => {
      if (requestUrl(input).endsWith("/auth/refresh/")) {
        refreshCalls += 1;
        refreshStarted.resolve(null);
        return gate.promise;
      }
      return jsonResponse({ detail: "expired" }, 401);
    }) as typeof globalThis.fetch;
    const setup = clientOptions();
    const client = setup.create(fetch);
    const request = client.api.get("/workspaces/");
    await refreshStarted.promise;
    setup.setOrganization("org-b");
    gate.resolve(
      jsonResponse({
        access_token: "wrong-org-token",
        refresh_token: "wrong-org-refresh",
      }),
    );
    await expect(request).rejects.toBeInstanceOf(ApiRequestError);
    expect(refreshCalls).toBe(1);
    expect(setup.setTokens).not.toHaveBeenCalled();
    expect(setup.onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it("rejects absolute and protocol-relative paths before attaching auth", async () => {
    const fetch = vi.fn(() =>
      Promise.resolve(jsonResponse({})),
    ) as typeof globalThis.fetch;
    const client = clientOptions().create(fetch);
    // Typed callers cannot name such paths; untyped JavaScript still can.
    const untyped = (path: string) => client.api.get(path as "/workspaces/");
    await expect(
      untyped("https://attacker.example/steal"),
    ).rejects.toMatchObject({ code: "invalid_path" });
    await expect(untyped("//attacker.example/steal")).rejects.toMatchObject({
      code: "invalid_path",
    });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("retries a 401 once and does not refresh again after a failed retry", async () => {
    let calls = 0;
    const fetch = vi.fn((input: RequestInfo | URL) => {
      calls += 1;
      if (requestUrl(input).endsWith("/auth/refresh/"))
        return Promise.resolve(
          jsonResponse({ detail: "invalid refresh" }, 401),
        );
      return Promise.resolve(jsonResponse({ detail: "still expired" }, 401));
    }) as typeof globalThis.fetch;
    const setup = clientOptions();
    const client = setup.create(fetch);
    await expect(client.api.get("/workspaces/")).rejects.toMatchObject({
      status: 401,
    });
    expect(calls).toBe(2);
    expect(setup.onAuthenticationExpired).toHaveBeenCalledTimes(1);
  });
});

/** A 200 response whose body never arrives. */
function stalledBody(): Response {
  const response = jsonResponse({});
  vi.spyOn(response, "json").mockReturnValue(new Promise(() => undefined));
  return response;
}

describe("REST request deadlines", () => {
  afterEach(() => vi.useRealTimers());

  it.each(["headers", "body"])(
    "bounds a stalled response's %s and allows a fresh retry",
    async (phase) => {
      vi.useFakeTimers();
      const stalled = deferred<Response>();
      const fetch = vi
        .fn<typeof globalThis.fetch>()
        .mockImplementationOnce(() =>
          phase === "headers"
            ? stalled.promise
            : Promise.resolve(stalledBody()),
        )
        .mockResolvedValue(jsonResponse([]));
      const setup = clientOptions();
      const client = setup.create(fetch);
      const pending = client.harness.timeline("session");
      const rejected = expect(pending).rejects.toMatchObject({
        name: "ApiRequestError",
        code: "timeout",
      });
      const signal = fetch.mock.calls[0]?.[1]?.signal;
      await vi.advanceTimersByTimeAsync(30_000);
      expect(signal?.aborted).toBe(true);
      await rejected;
      expect(setup.onAuthenticationExpired).not.toHaveBeenCalled();
      await expect(client.harness.timeline("session")).resolves.toEqual([]);
      expect(vi.getTimerCount()).toBe(0);
    },
  );

  it.each(["headers", "body"])(
    "releases stalled refresh %s without expiring auth or accepting late tokens",
    async (phase) => {
      vi.useFakeTimers();
      const stalled = deferred<Response>();
      const stalledBody = deferred<{
        access_token: string;
        refresh_token: string;
      }>();
      const started = deferred<null>();
      let refreshCalls = 0;
      const fetch = vi.fn(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          if (requestUrl(input).endsWith("/auth/refresh/")) {
            refreshCalls += 1;
            started.resolve(null);
            return refreshCalls === 1
              ? phase === "headers"
                ? stalled.promise
                : ({
                    ok: true,
                    status: 200,
                    json: () => stalledBody.promise,
                  } as Response)
              : jsonResponse({
                  access_token: "new-access",
                  refresh_token: "new-refresh",
                });
          }
          return new Headers(init?.headers).get("Authorization") ===
            "Bearer new-access"
            ? jsonResponse([])
            : jsonResponse({ detail: "expired" }, 401);
        },
      );
      const setup = clientOptions();
      const client = setup.create(fetch);
      const pending = client.workspaces.list();
      const rejected = expect(pending).rejects.toMatchObject({
        code: "timeout",
      });
      await started.promise;
      const reconnectRefresh = client.api.refreshAccessToken();
      await vi.advanceTimersByTimeAsync(30_000);
      await rejected;
      await expect(reconnectRefresh).resolves.toBe(false);
      expect(setup.onAuthenticationExpired).not.toHaveBeenCalled();

      stalled.resolve(
        jsonResponse({
          access_token: "late-access",
          refresh_token: "late-refresh",
        }),
      );
      stalledBody.resolve({
        access_token: "late-access",
        refresh_token: "late-refresh",
      });
      await vi.advanceTimersByTimeAsync(0);
      expect(setup.setTokens).not.toHaveBeenCalled();
      await expect(client.workspaces.list()).resolves.toEqual([]);
      expect(setup.setTokens).toHaveBeenCalledOnce();
      expect(refreshCalls).toBe(2);
      expect(vi.getTimerCount()).toBe(0);
    },
  );

  it("cancels one request during shared refresh while another request still recovers", async () => {
    vi.useFakeTimers();
    const tokens = deferred<Response>();
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (requestUrl(input).endsWith("/auth/refresh/")) return tokens.promise;
        return new Headers(init?.headers).get("Authorization") ===
          "Bearer new-access"
          ? jsonResponse([])
          : jsonResponse({ detail: "expired" }, 401);
      },
    );
    const setup = clientOptions();
    const client = setup.create(fetch);
    const controller = new AbortController();
    const cancelled = client.workspaces.list(undefined, controller.signal);
    const rejected = expect(cancelled).rejects.toMatchObject({
      name: "AbortError",
    });
    const current = client.skills.list();
    await vi.advanceTimersByTimeAsync(0);
    controller.abort();
    await rejected;
    tokens.resolve(
      jsonResponse({
        access_token: "new-access",
        refresh_token: "new-refresh",
      }),
    );
    await expect(current).resolves.toEqual([]);
    expect(
      fetch.mock.calls.filter(([url]) =>
        requestUrl(url).endsWith("/auth/refresh/"),
      ),
    ).toHaveLength(1);
    expect(
      fetch.mock.calls.filter(([url]) =>
        requestUrl(url).endsWith("/workspaces/"),
      ),
    ).toHaveLength(1);
    expect(setup.onAuthenticationExpired).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each([true, false])(
    "honors caller cancellation (already aborted: %s)",
    async (alreadyAborted) => {
      vi.useFakeTimers();
      const fetch = vi.fn<typeof globalThis.fetch>(
        () => new Promise(() => undefined),
      );
      const client = clientOptions().create(fetch);
      const controller = new AbortController();
      if (alreadyAborted) controller.abort();
      const pending = client.workspaces.list(undefined, controller.signal);
      const rejected = expect(pending).rejects.toMatchObject({
        name: "AbortError",
      });
      if (!alreadyAborted) controller.abort();
      await rejected;
      if (alreadyAborted) expect(fetch).not.toHaveBeenCalled();
      else expect(fetch.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
    },
  );
});

describe("default transport", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("resolves the global fetch per request, after the client exists", async () => {
    const client = new ApiClient({
      apiBaseUrl: "https://a.example/api/v1",
      getAccessToken: () => "access",
      getRefreshToken: () => "refresh",
      setTokens: () => undefined,
      getOrganizationId: () => null,
      onAuthenticationExpired: () => undefined,
    });
    const fetch = vi.fn<typeof globalThis.fetch>(() =>
      Promise.resolve(jsonResponse({ ok: true })),
    );
    vi.stubGlobal("fetch", fetch);

    await expect(client.get("/workspaces/")).resolves.toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledOnce();
  });
});
