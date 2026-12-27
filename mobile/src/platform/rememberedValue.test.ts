import { beforeEach, describe, expect, it } from "vitest";
import { RememberedValue } from "./rememberedValue";
import { __values } from "./test-mocks/expo-secure-store";

beforeEach(() => {
  __values.clear();
});

describe("RememberedValue", () => {
  it("remembers the last value per scope and until it is forgotten", async () => {
    const storage = new RememberedValue("git-selection");
    await storage.save("server|org|ws-1", "/workspace/api");
    await storage.save("server|org|ws-2", "/workspace/web");
    expect(await storage.load("server|org|ws-1")).toBe("/workspace/api");
    expect(await storage.load("server|org|ws-2")).toBe("/workspace/web");
    await storage.save("server|org|ws-1", "/workspace/docs");
    expect(await storage.load("server|org|ws-1")).toBe("/workspace/docs");
    await storage.forget("server|org|ws-1");
    expect(await storage.load("server|org|ws-1")).toBeNull();
    expect(await storage.load("server|org|ws-2")).toBe("/workspace/web");
  });

  it("keeps kinds of values apart", async () => {
    await new RememberedValue("git-selection").save("ws", "/workspace");
    expect(await new RememberedValue("terminal").load("ws")).toBeNull();
  });

  it("stores under a digest of the scope, never the workspace names themselves", async () => {
    const storage = new RememberedValue("git-selection");
    await storage.save(
      "https://curia.example|org|secret-project",
      "/workspace",
    );
    const keys = [...__values.keys()];
    expect(keys).toHaveLength(1);
    expect(keys[0]).toMatch(/^opencuria\.git-selection\.v1\.[0-9a-f]{64}$/);
    expect(keys[0]).not.toContain("secret-project");
  });

  it("has nothing for an unknown scope or an empty saved value", async () => {
    const storage = new RememberedValue("git-selection");
    expect(await storage.load("server|org|ws-1")).toBeNull();
    await storage.save("server|org|ws-1", "");
    expect(await storage.load("server|org|ws-1")).toBeNull();
  });

  it("answers a load queued after a save with the saved value", async () => {
    const storage = new RememberedValue("git-selection");
    const save = storage.save("scope", "/workspace/api");
    const load = storage.load("scope");
    await save;
    expect(await load).toBe("/workspace/api");
  });
});
