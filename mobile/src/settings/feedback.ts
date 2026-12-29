/** Feedback on settings actions: busy state, confirmations and failures. */
import { useState } from "react";
import { errorMessage } from "@opencuria/client/failures";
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

/**
 * A switch that saves by itself: it shows the wanted value until the server
 * answered, then what is stored.
 */
export function useSavedSwitch(save: (value: boolean) => Promise<unknown>) {
  const [wanted, setWanted] = useState<boolean | null>(null);
  const change = async (value: boolean) => {
    setWanted(value);
    try {
      await save(value);
    } catch (cause) {
      showFailure("Setting not saved", cause);
    } finally {
      setWanted(null);
    }
  };
  return (stored: boolean) => ({
    value: wanted ?? stored,
    disabled: wanted !== null,
    onChange: (value: boolean) => void change(value),
  });
}
