import { requireOptionalNativeModule } from "expo";
import { Platform } from "react-native";
import type { ActivityDestination, LiveActivities } from "./liveActivity.types";

interface StartToken {
  token: string;
}

/** `modules/opencuria-push`; builds before it had one lack these functions. */
interface LiveActivityModule {
  configureActivity(destination: ActivityDestination): Promise<void>;
  /** An `AgentActivitySnapshot` as JSON, the form the server pushes too. */
  showActivity(snapshot: string): Promise<void>;
  stopActivity(deviceId: string): Promise<void>;
  isActivityAllowed(): Promise<boolean>;
  addListener(
    event: "onActivityStartToken",
    listener: (event: StartToken) => void,
  ): { remove(): void };
}

const native =
  requireOptionalNativeModule<Partial<LiveActivityModule>>("OpenCuriaPush");

export const liveActivities: LiveActivities = {
  available: native?.showActivity !== undefined,
  isNotification: Platform.OS === "android",
  startsRemotely:
    Platform.OS === "ios" && Number.parseFloat(Platform.Version) >= 17.2,
  async isAllowed() {
    return (await native?.isActivityAllowed?.()) ?? true;
  },
  async configure(destination) {
    await native?.configureActivity?.(destination);
  },
  async show(snapshot) {
    await native?.showActivity?.(JSON.stringify(snapshot));
  },
  async stop(deviceId) {
    await native?.stopActivity?.(deviceId);
  },
  onStartToken(listener) {
    if (Platform.OS !== "ios") return () => undefined;
    const subscription = native?.addListener?.(
      "onActivityStartToken",
      ({ token }) => {
        listener(token);
      },
    );
    return () => subscription?.remove();
  },
};
