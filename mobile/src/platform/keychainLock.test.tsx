import { AppState, type AppStateStatus } from "react-native";
import { isKeychainLocked, readWhenUnlocked } from "./keychainLock";

/** expo-secure-store's error for a keychain closed on a locked phone. */
const locked = () =>
  new Error(
    "Calling the 'getValueWithKeyAsync' function has failed\n→ Caused by: User interaction is not allowed.",
  );

const listeners = new Set<(state: AppStateStatus) => void>();
let appState: AppStateStatus = "background";
const original = Object.getOwnPropertyDescriptor(AppState, "currentState");

beforeEach(() => {
  listeners.clear();
  appState = "background";
  Object.defineProperty(AppState, "currentState", {
    configurable: true,
    get: () => appState,
  });
  jest.spyOn(AppState, "addEventListener").mockImplementation((_, listener) => {
    listeners.add(listener);
    return {
      remove: () => {
        listeners.delete(listener);
      },
    };
  });
});

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
  if (original) Object.defineProperty(AppState, "currentState", original);
});

function enter(state: AppStateStatus) {
  appState = state;
  for (const listener of [...listeners]) listener(state);
}

/** Lets pending promise callbacks run. */
const settle = () => new Promise((resolve) => setImmediate(resolve));

describe("isKeychainLocked", () => {
  it("tells a locked keychain from other failures", () => {
    expect(isKeychainLocked(locked())).toBe(true);
    expect(isKeychainLocked(new Error("Keychain full"))).toBe(false);
    expect(isKeychainLocked("User interaction is not allowed.")).toBe(false);
  });
});

describe("readWhenUnlocked", () => {
  it("reads once when the keychain is open", async () => {
    const read = jest.fn(() => Promise.resolve("saved"));
    await expect(readWhenUnlocked(read)).resolves.toBe("saved");
    expect(read).toHaveBeenCalledTimes(1);
    expect(listeners.size).toBe(0);
  });

  it("waits in the background until the app comes to the foreground", async () => {
    const read = jest
      .fn<Promise<string>, []>()
      .mockRejectedValueOnce(locked())
      .mockResolvedValue("saved");
    const result = readWhenUnlocked(read);
    await settle();
    expect(read).toHaveBeenCalledTimes(1);
    enter("inactive");
    await settle();
    expect(read).toHaveBeenCalledTimes(1);
    enter("active");
    await expect(result).resolves.toBe("saved");
    expect(read).toHaveBeenCalledTimes(2);
    expect(listeners.size).toBe(0);
  });

  it("reads again shortly when the keychain is still locked in the foreground", async () => {
    appState = "active";
    jest.useFakeTimers();
    const read = jest
      .fn<Promise<string>, []>()
      .mockRejectedValueOnce(locked())
      .mockResolvedValue("saved");
    const result = readWhenUnlocked(read);
    await jest.advanceTimersByTimeAsync(249);
    expect(read).toHaveBeenCalledTimes(1);
    await jest.advanceTimersByTimeAsync(1);
    await expect(result).resolves.toBe("saved");
  });

  it("retries a few times in the foreground, then reports the locked keychain", async () => {
    appState = "active";
    jest.useFakeTimers();
    const error = locked();
    const read = jest.fn<Promise<string>, []>(() => Promise.reject(error));
    const result = readWhenUnlocked(read);
    const outcome = expect(result).rejects.toBe(error);
    await jest.advanceTimersByTimeAsync(3_750);
    await outcome;
    expect(read).toHaveBeenCalledTimes(5);
  });

  it("reports other errors right away", async () => {
    const error = new Error("Keychain full");
    const read = jest.fn<Promise<string>, []>(() => Promise.reject(error));
    await expect(readWhenUnlocked(read)).rejects.toBe(error);
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("stops waiting when aborted", async () => {
    const stop = new AbortController();
    const read = jest.fn<Promise<string>, []>(() => Promise.reject(locked()));
    const result = readWhenUnlocked(read, stop.signal);
    await settle();
    expect(listeners.size).toBe(1);
    stop.abort();
    await expect(result).rejects.toThrow("Stopped waiting for the keychain.");
    expect(listeners.size).toBe(0);
    enter("active");
    await settle();
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("does not wait once aborted", async () => {
    const stop = new AbortController();
    const error = locked();
    const read = jest.fn<Promise<string>, []>(() => {
      stop.abort();
      return Promise.reject(error);
    });
    await expect(readWhenUnlocked(read, stop.signal)).rejects.toBe(error);
    expect(listeners.size).toBe(0);
  });
});
