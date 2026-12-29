import { afterEach, describe, expect, it, vi } from "vitest";
import { AFTER_FIRST_UNLOCK_THIS_DEVICE_ONLY } from "expo-secure-store";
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

const KEY = "opencuria.auth-session.v2";
const PREVIOUS_KEY = "opencuria.auth-session.v1";
/** Readable on a locked phone after its first unlock; never on another device. */
const OPTIONS = { keychainAccessible: AFTER_FIRST_UNLOCK_THIS_DEVICE_ONLY };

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
    // An older version's record goes too.
    expect(store.deleteItemAsync.mock.calls).toEqual([[KEY], [PREVIOUS_KEY]]);
    // The signed-out session never reaches the keychain, not even briefly.
    expect(store.setItemAsync).toHaveBeenCalledOnce();
    expect(store.setItemAsync).toHaveBeenCalledWith(
      KEY,
      JSON.stringify(session),
      OPTIONS,
    );
  });

  // LEGACY(first-app-records)
  it("moves an older version's record to the key readable after the first unlock", async () => {
    const store = memoryStore();
    await store.setItemAsync(PREVIOUS_KEY, JSON.stringify(session));
    store.setItemAsync.mockClear();
    const storage = new NativeSessionStorage(store);
    expect(await storage.load()).toEqual(session);
    expect(store.setItemAsync).toHaveBeenCalledWith(
      KEY,
      JSON.stringify(session),
      OPTIONS,
    );
    expect(store.deleteItemAsync).toHaveBeenCalledWith(PREVIOUS_KEY);
    expect(await storage.load()).toEqual(session);
    expect(store.getItemAsync).not.toHaveBeenLastCalledWith(PREVIOUS_KEY);
  });

  // LEGACY(first-app-records)
  it("keeps the older record and the sign-in when moving it fails", async () => {
    const store = memoryStore();
    await store.setItemAsync(PREVIOUS_KEY, JSON.stringify(session));
    store.setItemAsync.mockRejectedValueOnce(new Error("Keychain full"));
    const storage = new NativeSessionStorage(store);
    expect(await storage.load()).toEqual(session);
    expect(store.deleteItemAsync).not.toHaveBeenCalled();
    // The next start moves it.
    expect(await storage.load()).toEqual(session);
    expect(store.deleteItemAsync).toHaveBeenCalledWith(PREVIOUS_KEY);
  });

  it("lets a locked keychain's error through, so the caller can wait for it", async () => {
    const store = memoryStore();
    const locked = new Error("User interaction is not allowed.");
    store.getItemAsync.mockRejectedValueOnce(locked);
    await expect(new NativeSessionStorage(store).load()).rejects.toBe(locked);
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
