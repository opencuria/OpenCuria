import * as SecureStore from "expo-secure-store";
import { SerialQueue } from "./serialQueue";

/**
 * Readable after the first unlock and never restored onto another device:
 * iOS launches or prewarms the app in the background on a locked phone, and
 * a session readable only while unlocked then looked signed out.
 */
const AUTH_SESSION_KEY = "opencuria.auth-session.v2";
const AUTH_SESSION_OPTIONS: SecureStore.SecureStoreOptions = {
  keychainAccessible: SecureStore.AFTER_FIRST_UNLOCK_THIS_DEVICE_ONLY,
};
/**
 * LEGACY(first-app-records): older versions' record, readable only while unlocked. A keychain update
 * keeps an item's accessibility, so it moves to the new key when read.
 */
const PREVIOUS_AUTH_SESSION_KEY = "opencuria.auth-session.v1";

/** Only authentication session metadata; never persist passwords or login forms. */
export interface NativeAuthSession {
  accessToken: string;
  refreshToken: string;
  serverUrl: string;
  organizationId: string | null;
  /** Account of the session; installed apps open with it while offline. */
  userId?: number;
}

export interface SecureStoreAdapter {
  getItemAsync(key: string): Promise<string | null>;
  setItemAsync(
    key: string,
    value: string,
    options?: SecureStore.SecureStoreOptions,
  ): Promise<void>;
  deleteItemAsync(key: string): Promise<void>;
}

/**
 * Minimal serialized secure session storage. Logout invalidates older queued
 * saves and reads; native SecureStore errors intentionally propagate, except
 * when moving an older version's record (it stays readable where it is).
 */
export class NativeSessionStorage {
  private readonly queue = new SerialQueue();
  private generation = 0;

  constructor(private readonly store: SecureStoreAdapter = SecureStore) {}

  async load(): Promise<NativeAuthSession | null> {
    const generation = this.generation;
    return this.queue.run(async () => {
      const raw = await this.readRecord();
      if (generation !== this.generation || raw === null) return null;
      let parsed: unknown;
      try {
        parsed = JSON.parse(raw);
      } catch {
        return null;
      }
      return isStoredSession(parsed) ? sessionRecord(parsed) : null;
    });
  }

  async save(session: NativeAuthSession): Promise<void> {
    const generation = this.generation;
    // Snapshot the caller's record before it enters the serialized queue.
    const serialized = JSON.stringify(validateSession(session));
    await this.queue.run(async () => {
      if (generation !== this.generation) return;
      await this.store.setItemAsync(
        AUTH_SESSION_KEY,
        serialized,
        AUTH_SESSION_OPTIONS,
      );
    });
  }

  async clear(): Promise<void> {
    // Increment synchronously so a queued write is skipped. A native write
    // already in flight is followed by deletion in this serialized queue.
    this.generation += 1;
    await this.queue.run(async () => {
      await this.store.deleteItemAsync(AUTH_SESSION_KEY);
      await this.store.deleteItemAsync(PREVIOUS_AUTH_SESSION_KEY);
    });
  }

  /** LEGACY(first-app-records): the stored record; an older version's moves to the current key. */
  private async readRecord(): Promise<string | null> {
    const raw = await this.store.getItemAsync(AUTH_SESSION_KEY);
    if (raw !== null) return raw;
    const previous = await this.store.getItemAsync(PREVIOUS_AUTH_SESSION_KEY);
    if (previous === null) return null;
    try {
      // Written before the old one is removed: a crash keeps the sign-in.
      await this.store.setItemAsync(
        AUTH_SESSION_KEY,
        previous,
        AUTH_SESSION_OPTIONS,
      );
      await this.store.deleteItemAsync(PREVIOUS_AUTH_SESSION_KEY);
    } catch {
      /* The old record still holds the sign-in; the next start moves it. */
    }
    return previous;
  }
}

function validateSession(value: NativeAuthSession): NativeAuthSession {
  const valid =
    isStoredSession(value) &&
    value.accessToken !== "" &&
    value.refreshToken !== "" &&
    value.serverUrl !== "" &&
    (value.userId === undefined || Number.isInteger(value.userId));
  if (!valid) throw new TypeError("Invalid native auth session.");
  return sessionRecord(value);
}

/** A stored record with the session's fields; `userId` is checked on copy. */
type StoredSession = Omit<NativeAuthSession, "userId"> & { userId?: unknown };

function isStoredSession(value: unknown): value is StoredSession {
  if (typeof value !== "object" || value === null) return false;
  const field = (key: keyof NativeAuthSession): unknown =>
    Reflect.get(value, key);
  const organizationId = field("organizationId");
  return (
    typeof field("accessToken") === "string" &&
    typeof field("refreshToken") === "string" &&
    typeof field("serverUrl") === "string" &&
    (typeof organizationId === "string" || organizationId === null)
  );
}

/** Only the session's own fields; a `userId` that is no integer is left out. */
function sessionRecord(value: StoredSession): NativeAuthSession {
  const { userId } = value;
  return {
    accessToken: value.accessToken,
    refreshToken: value.refreshToken,
    serverUrl: value.serverUrl,
    organizationId: value.organizationId,
    ...(typeof userId === "number" && Number.isInteger(userId)
      ? { userId }
      : {}),
  };
}
