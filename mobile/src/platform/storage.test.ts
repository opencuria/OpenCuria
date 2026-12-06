import { afterEach, describe, expect, it, vi } from "vitest";
import { NativeSessionStorage, type NativeAuthSession } from "./storage";

afterEach(() => {
  vi.restoreAllMocks();
});

/** A secure store double backed by a map. */
function memoryStore() {
  const values = new Map<string, string>();
  return {
    getItemAsync: vi.fn((key: string) =>
      Promise.resolve(values.get(key) ?? null),
    ),
    setItemAsync: vi.fn((key: string, value: string) => {
      values.set(key, value);
      return Promise.resolve();
    }),
    deleteItemAsync: vi.fn((key: string) => {
      values.delete(key);
      return Promise.resolve();
    }),
  };
}

describe("NativeSessionStorage", () => {
  const session = {
    accessToken: "access",
    refreshToken: "refresh",
    serverUrl: "https://server",
    organizationId: "org",
  };

  it("round-trips one secure session record and clears older queued saves on logout", async () => {
    const store = memoryStore();
    const storage = new NativeSessionStorage(store);
    await storage.save(session);
    expect(await storage.load()).toEqual(session);
    const oldSave = storage.save({ ...session, accessToken: "stale" });
    const logout = storage.clear();
    await Promise.all([oldSave, logout]);
    expect(await storage.load()).toBeNull();
    expect(store.deleteItemAsync).toHaveBeenCalledOnce();
  });

  it("keeps the account id for offline apps and loads sessions saved without it", async () => {
    const storage = new NativeSessionStorage(memoryStore());
    await storage.save({ ...session, userId: 7 });
    expect(await storage.load()).toEqual({ ...session, userId: 7 });
    await storage.save(session);
    expect(await storage.load()).toEqual(session);
    const fromUntypedCaller: NativeAuthSession = { ...session };
    Reflect.set(fromUntypedCaller, "userId", "7");
    await expect(storage.save(fromUntypedCaller)).rejects.toThrow(
      "Invalid native auth session",
    );
  });

  it("refuses empty tokens and loads stored records without their invalid account id", async () => {
    const store = memoryStore();
    const storage = new NativeSessionStorage(store);
    await expect(storage.save({ ...session, accessToken: "" })).rejects.toThrow(
      "Invalid native auth session",
    );
    await store.setItemAsync(
      "opencuria.auth-session.v1",
      JSON.stringify({ ...session, userId: "7", extra: true }),
    );
    expect(await storage.load()).toEqual(session);
    await store.setItemAsync(
      "opencuria.auth-session.v1",
      JSON.stringify({ ...session, serverUrl: 1 }),
    );
    expect(await storage.load()).toBeNull();
  });
});
