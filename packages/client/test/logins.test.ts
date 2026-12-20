import { describe, expect, it } from "vitest";
import { createLoginsApi } from "../src/logins";
import {
  clientOptions,
  fetchStub,
  jsonResponse,
  requestJson,
  requestUrl,
} from "./testUtils";

describe("logins API", () => {
  it("lists test logins and fills the desktop browser's active tab", async () => {
    const calls: { url: string; method: string; body: unknown }[] = [];
    const fetch = fetchStub((input, init) => {
      calls.push({
        url: requestUrl(input),
        method: init?.method ?? "GET",
        body: requestJson(init),
      });
      return Promise.resolve(jsonResponse({ files: [] }));
    });
    const { api } = clientOptions().create(fetch);
    const logins = createLoginsApi(() => api);
    const fill = {
      viewer_client_id: "viewer-1",
      origin: "http://localhost:5173",
      test_login: "Admin",
    };

    await logins.workspace("ws-1");
    await logins.preview("k/../x", 5173);
    await logins.desktop("ws-1");
    await logins.fillDesktop("ws-1", fill);

    const base = "https://api.example/api/v1";
    expect(calls).toEqual([
      {
        url: `${base}/workspaces/ws-1/test-logins/`,
        method: "GET",
        body: undefined,
      },
      {
        url: `${base}/previews/k%2F..%2Fx/test-logins/?port=5173`,
        method: "GET",
        body: undefined,
      },
      {
        url: `${base}/workspaces/ws-1/desktop/logins/`,
        method: "GET",
        body: undefined,
      },
      {
        url: `${base}/workspaces/ws-1/desktop/logins/fill/`,
        method: "POST",
        body: fill,
      },
    ]);
  });
});
