import { afterEach, describe, expect, it, vi } from "vitest";
import { readStaticJson } from "../src/staticFiles";
import { jsonResponse } from "./testUtils";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("static JSON files", () => {
  it("reads the parsed body through the current global fetch", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(() =>
      Promise.resolve(jsonResponse({ apiBaseUrl: "/api" })),
    );
    vi.stubGlobal("fetch", fetch);

    await expect(readStaticJson("/config.json")).resolves.toEqual({
      apiBaseUrl: "/api",
    });
    expect(fetch).toHaveBeenCalledWith("/config.json");
  });

  it("answers null for an error status", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(jsonResponse({ detail: "missing" }, 404))),
    );

    await expect(readStaticJson("/config.json")).resolves.toBeNull();
  });

  it("rejects when the network fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.reject(new TypeError("offline"))),
    );

    await expect(readStaticJson("/config.json")).rejects.toThrow("offline");
  });
});
