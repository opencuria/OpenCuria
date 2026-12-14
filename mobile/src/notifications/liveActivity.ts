import { requireOptionalNativeModule } from "expo";
import type { AgentActivitySnapshot } from "@opencuria/client/types/account";
import type { LiveActivity } from "expo-widgets";
import type { LiveActivities, LiveActivityHandle } from "./liveActivity.types";
import { notificationLink } from "./target";

function wrap(
  instance: LiveActivity<AgentActivitySnapshot>,
): LiveActivityHandle {
  return {
    id: instance.getId(),
    // No stale date: the activity shows the last state until the next one.
    update: (snapshot) => instance.update(snapshot),
    end: () => instance.end("immediate", undefined, new Date()),
  };
}

const available = requireOptionalNativeModule("ExpoWidgets") !== null;

export const liveActivities: LiveActivities = {
  available,
  async instances() {
    const { AgentActivity } = await import("./AgentActivity");
    return AgentActivity.getInstances().map(wrap);
  },
  async start(snapshot) {
    const { AgentActivity } = await import("./AgentActivity");
    const row = snapshot.activities[0];
    const url = row
      ? notificationLink({
          ...row,
          organizationId: snapshot.organizationId,
          deviceId: snapshot.deviceId,
        })
      : undefined;
    return wrap(AgentActivity.start(snapshot, url));
  },
  onStartToken(listener) {
    if (!available) return () => undefined;
    let subscription: { remove(): void } | null = null;
    let active = true;
    void import("expo-widgets").then(({ addPushToStartTokenListener }) => {
      if (!active) return;
      subscription = addPushToStartTokenListener(
        ({ activityPushToStartToken }) => {
          if (activityPushToStartToken) listener(activityPushToStartToken);
        },
      );
    });
    return () => {
      active = false;
      subscription?.remove();
    };
  },
};
