import type { LiveActivities } from "./liveActivity.types";

/** Android has native notifications; Live Activities are an iOS feature. */
export const liveActivities: LiveActivities = {
  available: false,
  instances: async () => [],
  start: async () => {
    throw new Error("Live Activities require iOS.");
  },
};
