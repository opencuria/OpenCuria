import type { LiveActivities } from "./liveActivity.types";

/** Android has native notifications; Live Activities are an iOS feature. */
export const liveActivities: LiveActivities = {
  available: false,
  instances: () => Promise.resolve([]),
  start: () => Promise.reject(new Error("Live Activities require iOS.")),
  onStartToken: () => () => undefined,
};
