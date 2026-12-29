import { describe, expect, it } from "vitest";
import { createPreviewsApi } from "../src/previews";
import {
  clientOptions,
  fetchStub,
  jsonResponse,
  requestJson,
  requestUrl,
} from "./testUtils";

describe("previews API", () => {
  it("opens a process's preview and asks for single-use entry URLs", async () => {
    const calls: { url: string; body: unknown }[] = [];
    const fetch = fetchStub((input, init) => {
      calls.push({ url: requestUrl(input), body: requestJson(init) });
      return Promise.resolve(jsonResponse({ key: "k", url: "u" }));
    });
    const { api } = clientOptions().create(fetch);
    const previews = createPreviewsApi(() => api);

    await previews.open("ws-1", "web");
    await previews.entry("k/../x", "/todos");
    await previews.entry("k");

    const base = "https://api.example/api/v1/previews";
    expect(calls).toEqual([
      { url: `${base}/`, body: { workspace_id: "ws-1", process: "web" } },
      { url: `${base}/k%2F..%2Fx/entry/`, body: { path: "/todos" } },
      { url: `${base}/k/entry/`, body: { path: "/" } },
    ]);
  });
});
