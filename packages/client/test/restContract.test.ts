import { describe, expect, it } from "vitest";
import { apiUrl } from "../src/restContract";

describe("apiUrl", () => {
  it("fills path parameters percent-encoded", () => {
    expect(
      apiUrl("/workspaces/{workspace_id}/git/commits/{commit_hash}/", {
        path: { workspace_id: "ws/1 a", commit_hash: "abc?#" },
      }),
    ).toBe("/workspaces/ws%2F1%20a/git/commits/abc%3F%23/");
    expect(apiUrl("/users/{user_id}/", { path: { user_id: 7 } })).toBe(
      "/users/7/",
    );
    expect(apiUrl("/plain/")).toBe("/plain/");
  });

  it("refuses a missing path parameter", () => {
    expect(() =>
      apiUrl("/workspaces/{workspace_id}/", { path: { other: "x" } }),
    ).toThrow(
      'Missing path parameter "workspace_id" for /workspaces/{workspace_id}/',
    );
    expect(() => apiUrl("/workspaces/{workspace_id}/")).toThrow(TypeError);
  });

  it("appends defined query values form-encoded, lists repeated", () => {
    expect(
      apiUrl("/files/", {
        query: {
          path: "/workspace/a b",
          limit: 10,
          hidden: false,
          kinds: ["file", "dir"],
          skipped: undefined,
          empty: null,
        },
      }),
    ).toBe(
      "/files/?path=%2Fworkspace%2Fa+b&limit=10&hidden=false&kinds=file&kinds=dir",
    );
    expect(apiUrl("/files/", { query: { skipped: undefined } })).toBe(
      "/files/",
    );
    expect(apiUrl("/files/", { query: { kinds: [] } })).toBe("/files/");
  });
});
