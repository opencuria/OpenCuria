/** Feedback on settings actions: busy state, confirmations and failures. */
import { useState } from "react";
import { errorMessage } from "../state/errors";
import { showToast } from "../ui/toast";

/** Tells that an action failed, with the server's reason when it gave one. */
export function showFailure(
  title: string,
  cause: unknown,
  fallback = "Please try again.",
): void {
  showToast({ title, message: errorMessage(cause, fallback), tone: "error" });
}

/** Confirms that an action succeeded. */
export function showSuccess(title: string, message?: string): void {
  showToast({
    title,
    ...(message === undefined ? {} : { message }),
    tone: "success",
  });
}

/** Runs a page's actions; afterwards `reload` refreshes what they changed. */
export interface PageActions {
  /** The key of the action that runs, if any. */
  busy: string | null;
  /** Marks `key` busy while `work` runs. */
  track: (key: string, work: () => Promise<void>) => Promise<void>;
  /** Runs `action`, reloads and confirms with `success`; reports a failure. */
  run: (
    key: string,
    action: () => Promise<unknown>,
    success: string,
  ) => Promise<void>;
}

export function usePageActions(reload: () => Promise<unknown>): PageActions {
  const [busy, setBusy] = useState<string | null>(null);
  const track = async (key: string, work: () => Promise<void>) => {
    setBusy(key);
    try {
      await work();
    } finally {
      setBusy(null);
    }
  };
  const run = (key: string, action: () => Promise<unknown>, success: string) =>
    track(key, async () => {
      try {
        await action();
        await reload();
        showSuccess(success);
      } catch (cause) {
        showFailure("The action failed", cause);
      }
    });
  return { busy, track, run };
}
