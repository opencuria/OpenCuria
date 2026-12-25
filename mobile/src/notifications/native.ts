import { AppState, Platform } from "react-native";
import { requireOptionalNativeModule } from "expo";
import * as Device from "expo-device";
import * as Application from "expo-application";
import * as Linking from "expo-linking";
import * as Notifications from "expo-notifications";
import {
  notificationTarget,
  targetFromLink,
  type NotificationTarget,
} from "./target";

let viewedSession: string | null = null;

/** The chat on screen: its notifications are neither shown nor kept. */
export function setViewedNotificationSession(id: string | null): void {
  viewedSession = id;
  if (id && AppState.currentState === "active")
    void dismissNotifications(id).catch(() => undefined);
}

async function dismissNotifications(sessionId: string): Promise<void> {
  const delivered = await Notifications.getPresentedNotificationsAsync();
  await Promise.all(
    delivered
      .map(({ request }) => request)
      .filter(
        ({ content }) =>
          notificationTarget(content.data)?.sessionId === sessionId,
      )
      .map(({ identifier }) =>
        Notifications.dismissNotificationAsync(identifier),
      ),
  );
}

Notifications.setNotificationHandler({
  handleNotification(notification) {
    const target = notificationTarget(notification.request.content.data);
    const active = AppState.currentState === "active";
    const visible = active && target?.sessionId === viewedSession;
    return Promise.resolve({
      shouldShowBanner: !visible,
      shouldShowList: !visible,
      // Who looks at the app sees the banner: no sound and no vibration.
      // Android shows no banner for a silenced alert; there the channel keeps
      // it quiet (`PushMessagingService`). Without a banner it would play the
      // phone's own sound.
      shouldPlaySound: Platform.OS === "android" ? !visible : !active,
      shouldSetBadge: false,
    });
  },
});

/** A default tap on an OpenCuria notification: its target and identifier. */
function tappedNotification(
  value: Notifications.NotificationResponse | null,
): { target: NotificationTarget; identifier: string } | null {
  if (value?.actionIdentifier !== Notifications.DEFAULT_ACTION_IDENTIFIER)
    return null;
  const { content, identifier } = value.notification.request;
  const target = notificationTarget(content.data);
  return target ? { target, identifier } : null;
}

/** The response that launched the app, or null where the module lacks it. */
function launchResponse(): Notifications.NotificationResponse | null {
  try {
    return Notifications.getLastNotificationResponse();
  } catch {
    // Unavailable in this build: there is no saved response to route.
    return null;
  }
}

function clearLaunchResponse(): void {
  try {
    Notifications.clearLastNotificationResponse();
  } catch {
    // Unavailable in this build: there is no saved response to clear.
  }
}

/**
 * Routes notification taps and notification links to one listener: live
 * events, and the tap or link that launched the app unless a live one arrived
 * first. Each delivered notification is routed once.
 */
function routeResponses(
  listener: (target: NotificationTarget) => void,
): () => void {
  let active = true;
  let liveReceived = false;
  const delivered = new Set<string>();
  const route = (target: NotificationTarget, live: boolean) => {
    if (live) liveReceived = true;
    listener(target);
  };
  const response = (
    value: Notifications.NotificationResponse | null,
    live = false,
  ) => {
    const tapped = tappedNotification(value);
    if (!active || !tapped) return;
    const { identifier } = tapped;
    if (live) liveReceived = true;
    if (identifier && delivered.has(identifier)) return;
    if (identifier) delivered.add(identifier);
    route(tapped.target, live);
    clearLaunchResponse();
  };
  const link = (url: string, live = false) => {
    const target = targetFromLink(url);
    if (!active || !target) return;
    // The next listener, for example after a reconnect, must not get it again.
    Linking.clearInitialURL();
    route(target, live);
  };
  const notifications = Notifications.addNotificationResponseReceivedListener(
    (value) => {
      response(value, true);
    },
  );
  const links = Linking.addEventListener("url", ({ url }) => {
    link(url, true);
  });
  const launch = launchResponse();
  const launchLink = Linking.getLinkingURL();
  queueMicrotask(() => {
    if (liveReceived) return;
    response(launch);
    if (launchLink) link(launchLink);
  });
  return () => {
    active = false;
    notifications.remove();
    links.remove();
  };
}

/** RFC 8291 receiver key and auth secret, both unpadded base64url. */
export interface PushKeys {
  publicKey: string;
  authSecret: string;
  /** iOS: a second pair that only the Live Activity's pushes are sealed for. */
  activityPublicKey?: string;
  activityAuthSecret?: string;
  /**
   * iOS: the key the app's native code reports the shown Live Activity to the
   * server with, derived from the private key.
   */
  activityKey?: string;
}

/**
 * Keys live in the app group (iOS: the keychain for the notification service
 * extension, a file for the Live Activity) or the Android Keystore; the private
 * keys never reach JavaScript.
 */
interface OpenCuriaPushModule {
  getKeys(id: string): Promise<PushKeys>;
  deleteKeys(id: string): Promise<void>;
}

const pushKeys =
  requireOptionalNativeModule<OpenCuriaPushModule>("OpenCuriaPush");

/** Whether the system shows notifications, and if not, whether it would ask. */
export type NotificationPermission = "granted" | "askable" | "denied";

export interface NativeNotifications {
  platform: "ios" | "android";
  appId: string;
  environment(): Promise<"sandbox" | "production">;
  available: boolean;
  permission(request: boolean): Promise<NotificationPermission>;
  token(): Promise<string>;
  /** This installation's decryption keys for one account; created once. */
  keys(id: string): Promise<PushKeys>;
  deleteKeys(id: string): Promise<void>;
  reset(): Promise<void>;
  onToken(listener: (token: string) => void): () => void;
  onResponse(listener: (target: NotificationTarget) => void): () => void;
  onActivity(listener: () => void): () => void;
}

/** Native tokens only ever go to the push proxy, which returns opaque handles. */
export const nativeNotifications: NativeNotifications = {
  platform: Platform.OS === "ios" ? "ios" : "android",
  appId: Application.applicationId ?? "",
  async environment() {
    if (Platform.OS !== "ios") return "production";
    const environment =
      await Application.getIosPushNotificationServiceEnvironmentAsync();
    if (environment === "development") return "sandbox";
    if (environment === "production") return "production";
    // App Store builds do not contain an embedded provisioning profile.
    if (
      (await Application.getIosApplicationReleaseTypeAsync()) ===
      Application.ApplicationReleaseType.APP_STORE
    )
      return "production";
    throw new Error("Push notifications require a provisioned iOS build.");
  },
  available:
    Platform.OS === "android" || (Platform.OS === "ios" && Device.isDevice),
  async permission(request) {
    if (Platform.OS === "android") {
      await Notifications.setNotificationChannelAsync("agent-activity", {
        name: "Agent activity",
        importance: Notifications.AndroidImportance.HIGH,
        description: "Agent completions, errors, approvals and questions",
      });
    }
    let status = await Notifications.getPermissionsAsync();
    if (request && !status.granted && status.canAskAgain) {
      status = await Notifications.requestPermissionsAsync({
        ios: { allowAlert: true, allowSound: true, allowBadge: false },
      });
    }
    const isGranted =
      status.granted ||
      status.ios?.status === Notifications.IosAuthorizationStatus.PROVISIONAL;
    if (isGranted) return "granted";
    return status.canAskAgain ? "askable" : "denied";
  },
  async token() {
    // Raw failures name Firebase setup steps (e.g. Android builds without
    // google-services.json); the settings page shows this message instead.
    const failure = "This device could not register for push notifications.";
    const value = await Notifications.getDevicePushTokenAsync().catch(
      (cause: unknown) => {
        throw new Error(failure, { cause });
      },
    );
    if (typeof value.data !== "string" || !value.data.trim())
      throw new Error(failure);
    return value.data;
  },
  async keys(id) {
    if (!pushKeys)
      throw new Error(
        "This build cannot decrypt notifications. Update OpenCuria.",
      );
    return pushKeys.getKeys(id);
  },
  async deleteKeys(id) {
    await pushKeys?.deleteKeys(id);
  },
  async reset() {
    await Promise.allSettled([
      Notifications.dismissAllNotificationsAsync(),
      Notifications.unregisterForNotificationsAsync(),
    ]);
  },
  onToken(listener) {
    const subscription = Notifications.addPushTokenListener((token) => {
      if (typeof token.data === "string" && token.data) listener(token.data);
    });
    return () => {
      subscription.remove();
    };
  },
  onResponse: routeResponses,
  onActivity(listener) {
    const foreground = AppState.addEventListener("change", (state) => {
      if (state === "active") listener();
    });
    const notifications =
      Notifications.addNotificationReceivedListener(listener);
    return () => {
      foreground.remove();
      notifications.remove();
    };
  },
};
