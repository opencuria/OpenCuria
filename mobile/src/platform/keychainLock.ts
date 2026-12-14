import { AppState } from "react-native";

/**
 * expo-secure-store's message for errSecInteractionNotAllowed: iOS keeps the
 * keychain closed while the phone is locked (items readable only when
 * unlocked) or until its first unlock after a restart. It happens when iOS
 * launches or prewarms the app in the background on a locked phone.
 */
const LOCKED_KEYCHAIN = "User interaction is not allowed";

/** In the foreground a still-locked keychain is read again after these delays. */
const FOREGROUND_RETRY_MS = [250, 500, 1_000, 2_000];

/** Whether `error` says the keychain is locked, not that its item is broken. */
export function isKeychainLocked(error: unknown): boolean {
  return error instanceof Error && error.message.includes(LOCKED_KEYCHAIN);
}

/**
 * `read`, repeated while the keychain is locked: in the background once the
 * app comes to the foreground (the phone is unlocked then), in the foreground
 * a few more times. Other errors, and a keychain that stays locked in the
 * foreground, reject; so does `signal` while waiting.
 */
export async function readWhenUnlocked<T>(
  read: () => Promise<T>,
  signal?: AbortSignal,
): Promise<T> {
  let retries = 0;
  for (;;) {
    try {
      return await read();
    } catch (cause) {
      if (!isKeychainLocked(cause) || signal?.aborted) throw cause;
      if (AppState.currentState !== "active") {
        await foreground(signal);
        continue;
      }
      const delay = FOREGROUND_RETRY_MS[retries];
      if (delay === undefined) throw cause;
      retries += 1;
      await sleep(delay, signal);
    }
  }
}

/**
 * Resolves once the app is in the foreground; rejects when `signal` aborts.
 * React Native sets `AppState.currentState` in the event that calls this
 * listener, so no change slips in after the caller checked it.
 */
function foreground(signal?: AbortSignal): Promise<void> {
  return waitFor(signal, (done) => {
    const subscription = AppState.addEventListener("change", (state) => {
      if (state === "active") done();
    });
    return () => {
      subscription.remove();
    };
  });
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return waitFor(signal, (done) => {
    const timer = setTimeout(done, ms);
    return () => {
      clearTimeout(timer);
    };
  });
}

/**
 * A promise that `start` resolves later by calling `done`; the cleanup it
 * returns runs once, also when `signal` aborts and the promise rejects.
 */
function waitFor(
  signal: AbortSignal | undefined,
  start: (done: () => void) => () => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const settle = (outcome: () => void) => {
      cleanup();
      signal?.removeEventListener("abort", aborted);
      outcome();
    };
    const aborted = () => {
      settle(() => {
        reject(new Error("Stopped waiting for the keychain."));
      });
    };
    const cleanup = start(() => {
      settle(resolve);
    });
    signal?.addEventListener("abort", aborted);
  });
}
