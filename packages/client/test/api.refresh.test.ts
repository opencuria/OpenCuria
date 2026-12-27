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

/** Send a message, which unlike a read goes out once unless it asks for more. */
function send(
  api: ReturnType<typeof apiSession>["api"],
  repeat = false,
): Promise<unknown> {
  return api.post("/harness/sessions/{session_id}/message", {
    path: { session_id: "s-1" },
    body: {
      prompt: "Go",
      client_message_id: "11111111-1111-4111-8111-111111111111",
    },
    repeat,
  });
}

/** What a request ends with once its repeats, on fake timers, are over. */
async function outcomeOf(request: Promise<unknown>): Promise<unknown> {
  const settled = request.catch((error: unknown) => error);
  await vi.runAllTimersAsync();
  return settled;
}

/** A server whose refresh endpoint gives `refresh()`, its resources protectedAnswer. */
function server(refresh: () => Response | Promise<Response> = tokenAnswer) {
  return fetchStub((input, init) =>
    Promise.resolve(isRefresh(input) ? refresh() : protectedAnswer(init)),
  );
}

describe("token refresh", () => {
  it.each([
    null,
    {},
    { refresh_token: "new-refresh" },
    { access_token: "", refresh_token: "new-refresh" },
    { access_token: "new-access", refresh_token: "" },
    { access_token: 7, refresh_token: "new-refresh" },
    { access_token: "new-access", refresh_token: 7 },
  ])("adopts no token pair from the refresh answer %j", async (answer) => {
    vi.useFakeTimers();
    const { api, setTokens, onAuthenticationExpired } = apiSession(
      server(() => jsonResponse(answer)),
    );
    expect(await outcomeOf(api.get("/skills/"))).toMatchObject({ status: 503 });
    await expect(api.refreshAccessToken()).resolves.toBe(false);
    expect(setTokens).not.toHaveBeenCalled();
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it.each([
    "/auth/login/",
    "/auth/login/?lang=en",
    "/auth/refresh/",
    "/auth/sso/callback/",
  ])("takes a 401 from %s for wrong credentials", async (path) => {
    const fetch = fetchStub(() =>
      Promise.resolve(jsonResponse({ detail: "wrong" }, 401)),
    );
    const { api, onAuthenticationExpired } = apiSession(fetch);
    await expect(
      api.post(path as "/auth/login/", {
        body: { email: "ada@example.test", password: "wrong" },
      }),
    ).rejects.toMatchObject({ status: 401 });
    expect(fetch).toHaveBeenCalledOnce();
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
    await expect(api.refreshAccessToken()).resolves.toBe(false);
    expect(refreshCount(fetch)).toBe(0);
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it("repeats a request also when the renewed access token is the old one", async () => {
    // Two tokens that are signed within one second are the same.
    const fetch = fetchStub((input) =>
      Promise.resolve(
        isRefresh(input)
          ? jsonResponse({ access_token: "old-access", refresh_token: "new" })
          : fetch.mock.calls.length === 1
            ? jsonResponse({ detail: "expired" }, 401)
            : jsonResponse({ ok: true }),
      ),
    );
    const { api, onAuthenticationExpired } = apiSession(fetch);
    await expect(send(api)).resolves.toEqual({ ok: true });
    expect(refreshCount(fetch)).toBe(1);
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it.each([undefined, 429, 500, 502])(
    "neither ends the session nor calls it over on the refresh answer %s",
    async (status) => {
      vi.useFakeTimers();
      const { api, setTokens, onAuthenticationExpired } = apiSession(
        server(() => {
          if (!status) throw new TypeError("offline");
          // Such an answer never rotates tokens, even with a token pair.
          return new Response(tokenAnswer().body, { status });
        }),
      );
      expect(await outcomeOf(api.get("/skills/"))).toMatchObject(
        status
          ? {
              status: 503,
              message: "The server could not confirm your sign-in. Try again.",
            }
          : { name: "TypeError", message: "offline" },
      );
      expect(setTokens).not.toHaveBeenCalled();
      expect(onAuthenticationExpired).not.toHaveBeenCalled();
    },
  );

  it("delivers a message whose token expired while the server restarts", async () => {
    vi.useFakeTimers();
    let away = true;
    const fetch = server(() =>
      away ? new Response("Bad gateway", { status: 502 }) : tokenAnswer(),
    );
    setTimeout(() => {
      away = false;
    }, 20_000);
    const { api } = apiSession(fetch);
    expect(await outcomeOf(send(api, true))).toEqual({ ok: true });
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

  it("ends the session of a rejected refresh that is asked for again", async () => {
    const fetch = server(() => jsonResponse({ detail: "revoked" }, 401));
    const { api, onAuthenticationExpired } = apiSession(fetch);
    await api.getWithStatus("/skills/");
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
    await expect(api.refreshAccessToken()).resolves.toBe(false);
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
    const pending = send(api);
    session.refresh = "replaced-refresh";
    answer.resolve(jsonResponse({ detail: "expired" }, 401));
    await expect(pending).rejects.toMatchObject({ status: 503 });
    expect(refreshCount(fetch)).toBe(0);
    expect(onAuthenticationExpired).not.toHaveBeenCalled();
  });

  it.each([
    ["while it was under way", 0],
    ["while this one renewed the token as well", 1],
  ])(
    "uses the token that another tab stored for a request, %s",
    async (_name, refreshes) => {
      const answer = deferred<Response>();
      const fetch = fetchStub((input, init) => {
        const isFirst = fetch.mock.calls.length === 1;
        return isRefresh(input) || (isFirst && !refreshes)
          ? answer.promise
          : Promise.resolve(protectedAnswer(init));
      });
      const { api, session, setTokens } = apiSession(fetch);
      const pending = send(api);
      await vi.waitFor(() => {
        expect(fetch).toHaveBeenCalledTimes(1 + refreshes);
      });
      session.access = "new-access";
      session.refresh = "tab-refresh";
      answer.resolve(
        refreshes ? tokenAnswer() : jsonResponse({ detail: "expired" }, 401),
      );
      await expect(pending).resolves.toEqual({ ok: true });
      expect(refreshCount(fetch)).toBe(refreshes);
      // The pair of the other tab stays: it belongs to the same session.
      expect(setTokens).not.toHaveBeenCalled();
    },
  );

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
    await expect(pending).rejects.toMatchObject({ status: 503 });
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
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 503 });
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
