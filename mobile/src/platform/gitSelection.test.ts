import { beforeEach, describe, expect, it } from "vitest";
import { NativeGitSelectionStorage } from "./gitSelection";
import { __values } from "./test-mocks/expo-secure-store";

beforeEach(() => {
  __values.clear();
});

describe("NativeGitSelectionStorage", () => {
  it("remembers the last repository path per scope", async () => {
    const storage = new NativeGitSelectionStorage();
    await storage.save("server|org|ws-1", "/workspace/api");
    await storage.save("server|org|ws-2", "/workspace/web");
    expect(await storage.load("server|org|ws-1")).toBe("/workspace/api");
    expect(await storage.load("server|org|ws-2")).toBe("/workspace/web");
    await storage.save("server|org|ws-1", "/workspace/docs");
    expect(await storage.load("server|org|ws-1")).toBe("/workspace/docs");
  });

  it("stores under a digest of the scope, never the workspace names themselves", async () => {
    const storage = new NativeGitSelectionStorage();
    await storage.save(
      "https://curia.example|org|secret-project",
      "/workspace",
    );
    const keys = [...__values.keys()];
    expect(keys).toHaveLength(1);
    expect(keys[0]).toMatch(/^opencuria\.git-selection\.v1\.[0-9a-f]{64}$/);
    expect(keys[0]).not.toContain("secret-project");
  });

  it("has no selection for an unknown scope or an empty saved path", async () => {
    const storage = new NativeGitSelectionStorage();
    expect(await storage.load("server|org|ws-1")).toBeNull();
    await storage.save("server|org|ws-1", "");
    expect(await storage.load("server|org|ws-1")).toBeNull();
  });

  it("answers a load queued after a save with the saved path", async () => {
    const storage = new NativeGitSelectionStorage();
    const save = storage.save("scope", "/workspace/api");
    const load = storage.load("scope");
    await save;
    expect(await load).toBe("/workspace/api");
  });
});
