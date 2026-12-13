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

const KEY = "opencuria.auth-session.v1";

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
    // The signed-out session never reaches the keychain, not even briefly.
    expect(store.setItemAsync).toHaveBeenCalledOnce();
  });

  it("loads nothing for a read that a logout overtook", async () => {
    const store = memoryStore();
    const storage = new NativeSessionStorage(store);
    await storage.save(session);
    const read = storage.load();
    const logout = storage.clear();
    await expect(read).resolves.toBeNull();
    await logout;
  });

  it("keeps an organization-less session", async () => {
    const storage = new NativeSessionStorage(memoryStore());
    const personal = { ...session, organizationId: null };
    await storage.save(personal);
    expect(await storage.load()).toEqual(personal);
  });

  it.each([{ refreshToken: "" }, { serverUrl: "" }])(
    "refuses to save a session with %j",
    async (change) => {
      const storage = new NativeSessionStorage(memoryStore());
      await expect(storage.save({ ...session, ...change })).rejects.toThrow(
        "Invalid native auth session",
      );
    },
  );

  it.each([
    "null",
    '"access"',
    "7",
    "not json",
    JSON.stringify({ ...session, accessToken: 7 }),
    JSON.stringify({ ...session, refreshToken: 7 }),
    JSON.stringify({ ...session, serverUrl: 7 }),
    JSON.stringify({ ...session, organizationId: 7 }),
    JSON.stringify({ ...session, organizationId: undefined }),
  ])("loads no session from the stored %s", async (stored) => {
    const store = memoryStore();
    await store.setItemAsync(KEY, stored);
    await expect(new NativeSessionStorage(store).load()).resolves.toBeNull();
  });

  it("loads a stored session without an account id that is no integer", async () => {
    const store = memoryStore();
    await store.setItemAsync(KEY, JSON.stringify({ ...session, userId: 7.5 }));
    await expect(new NativeSessionStorage(store).load()).resolves.toEqual(
      session,
    );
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
      KEY,
      JSON.stringify({ ...session, userId: "7", extra: true }),
    );
    expect(await storage.load()).toEqual(session);
    await store.setItemAsync(KEY, JSON.stringify({ ...session, serverUrl: 1 }));
    expect(await storage.load()).toBeNull();
  });
});
