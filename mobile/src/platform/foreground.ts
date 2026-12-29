import { AppState } from "react-native";

/**
 * Whether the app left the foreground since the watch began. The system
 * suspends an app in the background and cuts its connections, so a request
 * that failed meanwhile tells nothing about the server.
 */
export interface ForegroundWatch {
  wasAway: () => boolean;
  /** Settles once the app is in the foreground. */
  returned: () => Promise<void>;
  stop: () => void;
}

export function watchForeground(): ForegroundWatch {
  let away = AppState.currentState === "background";
  const waiting = new Set<() => void>();
  const subscription = AppState.addEventListener("change", (state) => {
    if (state === "background") away = true;
    if (state !== "active") return;
    for (const settle of waiting) settle();
    waiting.clear();
  });
  return {
    wasAway: () => away,
    returned: () =>
      AppState.currentState === "active"
        ? Promise.resolve()
        : new Promise((settle) => waiting.add(settle)),
    stop: () => {
      subscription.remove();
    },
  };
}

/**
 * Runs `task` once the app was in the foreground for `ms` in one go. The
 * system holds timers and cuts connections in the background, so what lasted
 * that long only there says nothing. Returns the function that cancels it.
 */
export function inForegroundFor(ms: number, task: () => void): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const start = () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      if (AppState.currentState !== "active") return;
      cancel();
      task();
    }, ms);
  };
  const subscription = AppState.addEventListener("change", (state) => {
    if (state === "active") start();
  });
  const cancel = () => {
    if (timer) clearTimeout(timer);
    subscription.remove();
  };
  start();
  return cancel;
}
