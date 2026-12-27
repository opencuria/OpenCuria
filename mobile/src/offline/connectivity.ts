import * as Network from "expo-network";
import { inForegroundFor } from "../platform/foreground";

/** Answers that mean the server itself is down behind a reachable proxy. */
const GATEWAY_FAILURES = new Set([502, 503, 504]);

/**
 * Whether a failed request means OpenCuria could not be reached (no answer,
 * a timeout or an unavailable gateway) rather than that it answered.
 */
export function isUnreachable(error: unknown): boolean {
  const status =
    error && typeof error === "object" && "status" in error
      ? (error as { status?: unknown }).status
      : undefined;
  if (typeof status !== "number") return true;
  return status === 0 || GATEWAY_FAILURES.has(status);
}

/** A handover between networks (Wi-Fi to cellular) is not a lost connection. */
const NETWORK_LOSS_GRACE_MS = 2_000;

/** Asks the system; without an answer its last report stands. */
async function isNetworkGone(): Promise<boolean> {
  try {
    const { isConnected } = await Network.getNetworkStateAsync();
    return isConnected === false;
  } catch {
    return true;
  }
}

/**
 * Calls `listener` when the device gets or loses a network connection, as
 * the system reports it; nothing is sent anywhere to find out. A loss is
 * reported once it lasted `NETWORK_LOSS_GRACE_MS` in the foreground and the
 * system still sees no network: Android takes the network from an app in the
 * background and is slow to report that it gave it back.
 */
export function watchNetwork(
  listener: (connected: boolean) => void,
): () => void {
  let latest = 0;
  let cancelLoss: (() => void) | undefined;
  try {
    const subscription = Network.addNetworkStateListener((state) => {
      cancelLoss?.();
      cancelLoss = undefined;
      latest += 1;
      const report = latest;
      if (state.isConnected !== false) {
        listener(true);
        return;
      }
      cancelLoss = inForegroundFor(NETWORK_LOSS_GRACE_MS, () => {
        void isNetworkGone().then((gone) => {
          if (gone && report === latest) listener(false);
        });
      });
    });
    return () => {
      latest += 1;
      cancelLoss?.();
      subscription.remove();
    };
  } catch {
    // Without the native module, reconnecting relies on retries and resumes.
    return () => undefined;
  }
}
