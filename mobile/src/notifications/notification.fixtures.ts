import type { Notification } from "expo-notifications";

/** A delivered OpenCuria notification carrying `data`. */
export function notification(
  data: Record<string, unknown>,
  identifier = "",
): Notification {
  return {
    date: 0,
    request: {
      identifier,
      content: {
        title: null,
        subtitle: null,
        body: null,
        data,
        categoryIdentifier: null,
        sound: null,
      },
      trigger: { type: "unknown" },
    },
  };
}
