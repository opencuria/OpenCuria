import { afterEach, describe, expect, it, vi } from "vitest";
import { itemAt } from "@opencuria/chat-core/lists";
import { createAppsApi } from "../src/apps";
import {
  clientOptions,
  fetchStub,
  hangingFetch,
  jsonResponse,
  recordingFetch,
  requestUrl,
} from "./testUtils";

/** The apps API over a client transport whose server origin is `wsBaseUrl`. */
function appsApi(
  fetch: typeof globalThis.fetch,
  wsBaseUrl = "https://api.example",
) {
  const { api } = clientOptions().create(fetch);
  return createAppsApi(() => api, wsBaseUrl);
}

afterEach(() => {
  vi.useRealTimers();
});

describe("apps", () => {
  it("lists apps, reads manifests and signs file downloads with the session", async () => {
    const fetch = fetchStub((input) =>
      Promise.resolve(
        requestUrl(input).includes("/manifest/")
          ? jsonResponse({ app_id: "app 1", platform: "ios" })
          : jsonResponse([]),
      ),
    );
    const apps = appsApi(fetch);

    await apps.list();
    await apps.manifest("app 1", "v/1", "ios");
    const request = apps.fileRequest("app 1", "v/1", "abc");

    expect(fetch.mock.calls[0]?.[0]).toBe("https://api.example/api/v1/apps/");
    expect(fetch.mock.calls[1]?.[0]).toBe(
      "https://api.example/api/v1/apps/app%201/versions/v%2F1/manifest/?platform=ios",
    );
    expect(request).toEqual({
      url: "https://api.example/api/v1/apps/app%201/versions/v%2F1/files/abc/",
      headers: {
        Authorization: "Bearer old-access",
        "X-Organization-Id": "org-a",
      },
    });
  });

  it("opens a gateway session on the server origin", async () => {
    const fetch = fetchStub(() =>
      Promise.resolve(
        jsonResponse({
          path: "/ws/app-backends/app-1",
          token: "app-token",
          expires_at: "2026-11-07T12:00:00Z",
          domain: "opencuria.local",
        }),
      ),
    );
    const session = await appsApi(fetch, "wss://api.example/").gatewaySession(
      "app 1",
    );

    const [url, init] = itemAt(fetch.mock.calls, 0);
    expect(requestUrl(url)).toBe(
      "https://api.example/api/v1/apps/app%201/gateway-session/",
    );
    expect(init?.method).toBe("POST");
    expect(session).toEqual({
      url: "https://api.example/ws/app-backends/app-1",
      token: "app-token",
      expires_at: "2026-11-07T12:00:00Z",
      domain: "opencuria.local",
    });
  });
});

describe("apps lifecycle", () => {
  it("reads and deletes one app with an encoded id", async () => {
    const { fetch, calls } = recordingFetch();
    const apps = appsApi(fetch);
    await apps.get("app/1");
    await apps.delete("app/1");
    expect(calls.map(({ url, method }) => [url, method])).toEqual([
      ["https://api.example/api/v1/apps/app%2F1/", "GET"],
      ["https://api.example/api/v1/apps/app%2F1/", "DELETE"],
    ]);
  });

  it("maps a plain WebSocket origin to HTTP for gateway sessions", async () => {
    const fetch = fetchStub(() =>
      Promise.resolve(
        jsonResponse({
          path: "/ws/app-backends/a",
          token: "t",
          expires_at: "",
          domain: "d",
        }),
      ),
    );
    const session = await appsApi(
      fetch,
      "ws://lan.example:8000//",
    ).gatewaySession("a");
    expect(session.url).toBe("http://lan.example:8000/ws/app-backends/a");
  });

  it("gives up on a gateway session after five seconds", async () => {
    vi.useFakeTimers();
    const fetch = hangingFetch();
    const session = appsApi(fetch)
      .gatewaySession("a")
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(4_999);
    expect(fetch.mock.calls[0]?.[1]?.signal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    await expect(session).resolves.toMatchObject({ code: "timeout" });
  });

  it("signs file requests with the session current at the call", () => {
    const options = clientOptions();
    const { api } = options.create(fetchStub());
    const apps = createAppsApi(() => api, "https://api.example");
    options.setOrganization(null);
    expect(apps.fileRequest("a", "v", "sha/1").headers).toEqual({
      Authorization: "Bearer old-access",
    });
    expect(apps.fileRequest("a", "v", "sha/1").url).toBe(
      "https://api.example/api/v1/apps/a/versions/v/files/sha%2F1/",
    );
  });
});
