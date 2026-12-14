import { AppState, Linking, Platform } from "react-native";
import { requireOptionalNativeModule } from "expo";
import * as Device from "expo-device";
import * as Application from "expo-application";
import * as Notifications from "expo-notifications";
import {
  notificationTarget,
  targetFromLink,
  type NotificationTarget,
} from "./target";

let viewedSession: string | null = null;
export function setViewedNotificationSession(id: string | null): void {
  viewedSession = id;
}

Notifications.setNotificationHandler({
  handleNotification(notification) {
    const target = notificationTarget(notification.request.content.data);
    const visible =
      AppState.currentState === "active" && target?.sessionId === viewedSession;
    return Promise.resolve({
      shouldShowBanner: !visible,
      shouldShowList: !visible,
      shouldPlaySound: !visible,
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
    if (active && target) route(target, live);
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
  queueMicrotask(() => {
    if (!liveReceived) response(launch);
  });
  void Linking.getInitialURL()
    .then((url) => {
      if (url && !liveReceived) link(url);
    })
    .catch(() => undefined);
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
  /**
   * iOS: the key the app's native code reports the shown Live Activity to the
   * server with, derived from the private key.
   */
  activityKey?: string;
}

/**
 * Where the app's native code reports the Live Activity it shows: the
 * activity's token goes to the push proxy, its handle to the server. It does
 * so in the background too, where no session exists (iOS).
 */
export interface ActivityRelay {
  deviceId: string;
  apiBaseUrl: string;
  proxyUrl: string;
  serverKey: string;
  environment: "sandbox" | "production";
}

/**
 * Keys live in the shared keychain (iOS: app group, read by the notification
 * service and Live Activity extensions) or the Android Keystore; the private
 * key never reaches JavaScript.
 */
interface OpenCuriaPushModule {
  getKeys(id: string): Promise<PushKeys>;
  deleteKeys(id: string): Promise<void>;
  /** iOS only. */
  setActivityRelay?(relay: ActivityRelay): Promise<void>;
  clearActivityRelay?(): Promise<void>;
}

const pushKeys =
  requireOptionalNativeModule<OpenCuriaPushModule>("OpenCuriaPush");

export interface NativeNotifications {
  platform: "ios" | "android";
  appId: string;
  environment(): Promise<"sandbox" | "production">;
  available: boolean;
  isActive(): boolean;
  permission(request: boolean): Promise<boolean>;
  token(): Promise<string>;
  /** This installation's decryption keys for one account; created once. */
  keys(id: string): Promise<PushKeys>;
  deleteKeys(id: string): Promise<void>;
  /** Report the shown Live Activity to this server (iOS); null stops it. */
  relayActivities(relay: ActivityRelay | null): Promise<void>;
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
  isActive: () => AppState.currentState === "active",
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
    return (
      status.granted ||
      status.ios?.status === Notifications.IosAuthorizationStatus.PROVISIONAL
    );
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
  async relayActivities(relay) {
    if (relay) await pushKeys?.setActivityRelay?.(relay);
    else await pushKeys?.clearActivityRelay?.();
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
