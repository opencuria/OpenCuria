import { afterEach, describe, expect, it, vi } from "vitest";
import type { TokenPair } from "../src/types/account";
import {
  apiSession,
  bearerOf,
  deferred,
  fetchStub,
  isRefresh,
  jsonResponse,
  protectedAnswer,
  refreshCount,
  requestUrl,
  tokenAnswer,
} from "./testUtils";

afterEach(() => {
  vi.useRealTimers();
});

/** A server whose refresh endpoint gives `refresh()`, its resources protectedAnswer. */
function server(refresh: () => Response | Promise<Response> = tokenAnswer) {
  return fetchStub((input, init) =>
    Promise.resolve(isRefresh(input) ? refresh() : protectedAnswer(init)),
  );
}

describe("token refresh", () => {
  it.each([
    {},
    { refresh_token: "new-refresh" },
    { access_token: "", refresh_token: "new-refresh" },
    { access_token: "new-access", refresh_token: "" },
    { access_token: 7, refresh_token: "new-refresh" },
    { access_token: "new-access", refresh_token: 7 },
  ])("adopts no token pair from the refresh answer %j", async (answer) => {
    const { api, setTokens, onAuthenticationExpired } = apiSession(
      server(() => jsonResponse(answer)),
    );
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    await expect(api.refreshAccessToken()).resolves.toBe(false);
    expect(setTokens).not.toHaveBeenCalled();
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it("reports a refresh that stored new tokens, and ends a rejected session", async () => {
    let answer = tokenAnswer();
    const fetch = server(() => answer);
    const { api, session, setTokens, onAuthenticationExpired } =
      apiSession(fetch);
    await expect(api.refreshAccessToken()).resolves.toBe(true);
    expect(setTokens).toHaveBeenCalledWith({
      access_token: "new-access",
      refresh_token: "new-refresh",
    });
    await expect(api.get("/skills/")).resolves.toEqual({ ok: true });

    answer = jsonResponse({ detail: "revoked" }, 401);
    await expect(api.refreshAccessToken()).resolves.toBe(false);
    expect(onAuthenticationExpired).toHaveBeenCalledOnce();
    expect(session.access).toBe("new-access");
  });

  it("sends the refresh token as JSON with the client's cookie policy", async () => {
    const fetch = server();
    await apiSession(fetch).api.refreshAccessToken();
    await apiSession(fetch, {
      credentials: "same-origin",
    }).api.refreshAccessToken();
    const refreshes = fetch.mock.calls.filter(([input]) => isRefresh(input));
    expect(requestUrl(refreshes[0]?.[0] ?? "")).toBe(
      "https://api.example/api/v1/auth/refresh/",
    );
    expect(refreshes.map(([, init]) => init?.credentials)).toEqual([
      "omit",
      "same-origin",
    ]);
    const init = refreshes[0]?.[1];
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("Content-Type")).toBe(
      "application/json",
    );
    expect(init?.body).toBe(JSON.stringify({ refresh_token: "old-refresh" }));
  });

  it("does not refresh a session without a refresh token", async () => {
    const fetch = server();
    const { api, session, onAuthenticationExpired } = apiSession(fetch);
    session.refresh = null;
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    expect(refreshCount(fetch)).toBe(0);
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it.each([
    ["an unreachable server", () => Promise.reject(new TypeError("offline"))],
    ["a server error", () => Promise.resolve(tokenAnswer())],
  ])("keeps the session on %s", async (_name, refresh) => {
    const fetch = fetchStub((input, init) => {
      if (!isRefresh(input)) return Promise.resolve(protectedAnswer(init));
      return refresh().then(
        // A 5xx answer never rotates tokens, even with a token pair.
        (response) => new Response(response.body, { status: 503 }),
      );
    });
    const { api, setTokens, onAuthenticationExpired } = apiSession(fetch);
    await expect(api.get("/skills/")).rejects.toMatchObject({
      name: "ApiRequestError",
      status: 401,
    });
    expect(setTokens).not.toHaveBeenCalled();
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it("refreshes a token pair that another tab stored after the old one was rejected", async () => {
    let rejectOld = true;
    const fetch = server(() =>
      rejectOld ? jsonResponse({ detail: "revoked" }, 401) : tokenAnswer(),
    );
    const { api, session } = apiSession(fetch);
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    rejectOld = false;
    session.access = "tab-access";
    session.refresh = "tab-refresh";
    await expect(api.get("/skills/")).resolves.toEqual({ ok: true });
    expect(refreshCount(fetch)).toBe(2);
  });

  it("keeps a rejected refresh for a status request, ending the session on the next request", async () => {
    const fetch = server(() => jsonResponse({ detail: "revoked" }, 401));
    const { api, onAuthenticationExpired } = apiSession(fetch);
    await expect(api.getWithStatus("/skills/")).resolves.toEqual({
      ok: false,
      status: 401,
      data: { detail: "expired" },
    });
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    expect(onAuthenticationExpired).toHaveBeenCalledOnce();
    expect(refreshCount(fetch)).toBe(1);
  });

  it("ignores a refresh answer that arrives after its deadline, also a rejection", async () => {
    vi.useFakeTimers();
    const late = deferred<Response>();
    let first = true;
    // The first refresh does not react to its abort.
    const fetch = server(() => {
      if (!first) return tokenAnswer();
      first = false;
      return late.promise;
    });
    const { api, onAuthenticationExpired } = apiSession(fetch);
    const stalled = api.refreshAccessToken();
    await vi.advanceTimersByTimeAsync(30_000);
    await expect(stalled).resolves.toBe(false);

    late.resolve(jsonResponse({ detail: "revoked" }, 401));
    await vi.advanceTimersByTimeAsync(0);
    await expect(api.refreshAccessToken()).resolves.toBe(true);
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
    expect(refreshCount(fetch)).toBe(2);
  });
});

describe("token refresh and a changing session", () => {
  it("does not send a refresh token that was replaced during the request", async () => {
    const answer = deferred<Response>();
    const fetch = fetchStub((input) =>
      isRefresh(input) ? Promise.resolve(tokenAnswer()) : answer.promise,
    );
    const { api, session, onAuthenticationExpired } = apiSession(fetch);
    const pending = api.get("/skills/");
    session.refresh = "replaced-refresh";
    answer.resolve(jsonResponse({ detail: "expired" }, 401));
    await expect(pending).rejects.toMatchObject({ status: 401 });
    expect(refreshCount(fetch)).toBe(0);
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it.each([
    ["the access token", { access: "tab-access" }],
    ["the refresh token", { refresh: "tab-refresh" }],
  ])(
    "keeps %s stored elsewhere during the refresh",
    async (_name, stored: { access?: string; refresh?: string }) => {
      const answer = deferred<Response>();
      const fetch = server(() => answer.promise);
      const { api, session, setTokens } = apiSession(fetch);
      const refreshed = api.refreshAccessToken();
      Object.assign(session, stored);
      answer.resolve(tokenAnswer());
      await expect(refreshed).resolves.toBe(false);
      expect(setTokens).not.toHaveBeenCalled();
    },
  );

  it.each([
    ["the organization", { organization: "org-b" }],
    ["the API base", { apiBaseUrl: "https://other.example/api/v1" }],
    ["the stored refresh token", { refresh: "other-refresh" }],
  ])(
    "does not count tokens whose storage changed %s",
    async (_name, change: Record<string, string>) => {
      const { api, session, setTokens } = apiSession(server());
      setTokens.mockImplementation(async (tokens: TokenPair) => {
        await Promise.resolve();
        session.access = tokens.access_token;
        session.refresh = tokens.refresh_token;
        Object.assign(session, change);
      });
      await expect(api.refreshAccessToken()).resolves.toBe(false);
      expect(setTokens).toHaveBeenCalledOnce();
    },
  );

  it("does not replay a request that started before a new sign-in", async () => {
    const answer = deferred<Response>();
    const fetch = fetchStub((input, init) => {
      if (isRefresh(input)) return Promise.resolve(tokenAnswer());
      return bearerOf(init) === "Bearer old-access"
        ? answer.promise
        : Promise.resolve(jsonResponse({ ok: true }));
    });
    const { api, session, onAuthenticationExpired } = apiSession(fetch);
    const pending = api.get("/skills/");
    session.access = "signed-in-access";
    session.refresh = "signed-in-refresh";
    api.notifyTokensChanged();
    answer.resolve(jsonResponse({ detail: "expired" }, 401));
    await expect(pending).rejects.toMatchObject({ status: 401 });
    expect(fetch).toHaveBeenCalledOnce();
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it("does not retry a request into a session announced while the tokens were stored", async () => {
    const fetch = server();
    const { api, session, setTokens } = apiSession(fetch);
    setTokens.mockImplementation(async (tokens: TokenPair) => {
      session.access = tokens.access_token;
      session.refresh = tokens.refresh_token;
      api.notifyTokensChanged();
      await Promise.resolve();
    });
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    expect(refreshCount(fetch)).toBe(1);
    expect(fetch).toHaveBeenCalledTimes(2);
  });
  it("refreshes without an organization and finishes after a sign-out", async () => {
    const answer = deferred<Response>();
    const { api, session, setTokens } = apiSession(
      server(() => answer.promise),
    );
    session.organization = null;
    const refreshed = api.refreshAccessToken();
    session.refresh = null;
    answer.resolve(tokenAnswer());

    await expect(refreshed).resolves.toBe(false);
    expect(setTokens).not.toHaveBeenCalled();
  });
});
