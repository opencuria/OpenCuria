import { AppState, Linking } from "react-native";
import * as Application from "expo-application";
import * as Notifications from "expo-notifications";
import { nativeNotifications, setViewedNotificationSession } from "./native";

jest.mock("expo", () => {
  const pushKeys = {
    getKeys: jest.fn(() =>
      Promise.resolve({ publicKey: "public", authSecret: "auth" }),
    ),
    deleteKeys: jest.fn(() => Promise.resolve()),
    setActivityRelay: jest.fn(() => Promise.resolve()),
    clearActivityRelay: jest.fn(() => Promise.resolve()),
  };
  return {
    pushKeys,
    requireOptionalNativeModule: (name: string) =>
      name === "OpenCuriaPush" ? pushKeys : null,
  };
});
jest.mock("expo-device", () => ({ isDevice: true }));
jest.mock("expo-application", () => ({
  applicationId: "com.opencuria.mobile.dev",
  getIosPushNotificationServiceEnvironmentAsync: jest.fn(),
  getIosApplicationReleaseTypeAsync: jest.fn(),
  ApplicationReleaseType: { APP_STORE: 5, DEVELOPMENT: 3, SIMULATOR: 1 },
}));
jest.mock("expo-notifications", () => ({
  setNotificationHandler: jest.fn(),
  setNotificationChannelAsync: jest.fn(),
  getPermissionsAsync: jest.fn(),
  requestPermissionsAsync: jest.fn(),
  getDevicePushTokenAsync: jest.fn(),
  dismissAllNotificationsAsync: jest.fn().mockResolvedValue(undefined),
  unregisterForNotificationsAsync: jest.fn().mockResolvedValue(undefined),
  addNotificationResponseReceivedListener: jest.fn(() => ({
    remove: jest.fn(),
  })),
  addNotificationReceivedListener: jest.fn(() => ({ remove: jest.fn() })),
  addPushTokenListener: jest.fn(() => ({ remove: jest.fn() })),
  getLastNotificationResponse: jest.fn(),
  clearLastNotificationResponse: jest.fn(),
  DEFAULT_ACTION_IDENTIFIER: "default",
  AndroidImportance: { HIGH: 4 },
  IosAuthorizationStatus: { PROVISIONAL: 3 },
}));

function registeredHandler(): Notifications.NotificationHandler {
  const handler = jest.mocked(Notifications.setNotificationHandler).mock
    .calls[0]?.[0];
  if (!handler) throw new Error("native.ts registered no notification handler");
  return handler;
}

const handler = registeredHandler();
const target = {
  deviceId: "11111111-1111-4111-8111-111111111111",
  organizationId: "22222222-2222-4222-8222-222222222222",
  workspaceId: "33333333-3333-4333-8333-333333333333",
  sessionId: "44444444-4444-4444-8444-444444444444",
};

/** A delivered OpenCuria notification carrying `data`. */
function notification(
  data: Record<string, unknown>,
  identifier = "",
): Notifications.Notification {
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

/** A default tap on that notification. */
function tap(identifier = ""): Notifications.NotificationResponse {
  return {
    actionIdentifier: "default",
    notification: notification(target, identifier),
  };
}

/** The listener native.ts registered for live notification taps. */
function liveTapListener(): (
  value: Notifications.NotificationResponse,
) => void {
  const listener = jest.mocked(
    Notifications.addNotificationResponseReceivedListener,
  ).mock.calls[0]?.[0];
  if (!listener) throw new Error("no live tap listener registered");
  return listener;
}

/** Lets queued microtasks (the launch response) run. */
async function settle(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
}

beforeEach(() => {
  jest.clearAllMocks();
  setViewedNotificationSession(null);
  jest
    .mocked(Application.getIosPushNotificationServiceEnvironmentAsync)
    .mockResolvedValue("development");
  jest
    .mocked(Application.getIosApplicationReleaseTypeAsync)
    .mockResolvedValue(Application.ApplicationReleaseType.DEVELOPMENT);
  jest.spyOn(Linking, "getInitialURL").mockResolvedValue(null);
  jest.mocked(Notifications.getLastNotificationResponse).mockReturnValue(null);
  Object.defineProperty(AppState, "currentState", {
    value: "active",
    writable: true,
    configurable: true,
  });
});
afterEach(() => jest.restoreAllMocks());

it("uses the native application identity and signing environment", async () => {
  expect(nativeNotifications.appId).toBe("com.opencuria.mobile.dev");
  expect(await nativeNotifications.environment()).toBe("sandbox");
  jest
    .mocked(Application.getIosPushNotificationServiceEnvironmentAsync)
    .mockResolvedValue("production");
  expect(await nativeNotifications.environment()).toBe("production");
  jest
    .mocked(Application.getIosPushNotificationServiceEnvironmentAsync)
    .mockResolvedValue(null);
  jest
    .mocked(Application.getIosApplicationReleaseTypeAsync)
    .mockResolvedValue(Application.ApplicationReleaseType.APP_STORE);
  expect(await nativeNotifications.environment()).toBe("production");
  jest
    .mocked(Application.getIosApplicationReleaseTypeAsync)
    .mockResolvedValue(Application.ApplicationReleaseType.SIMULATOR);
  await expect(nativeNotifications.environment()).rejects.toThrow(
    /provisioned/,
  );
});

it("suppresses alerts only for the conversation visible in the foreground", async () => {
  const alert = notification(target);
  setViewedNotificationSession(target.sessionId);
  expect(await handler.handleNotification(alert)).toMatchObject({
    shouldShowBanner: false,
    shouldPlaySound: false,
  });
  setViewedNotificationSession(null);
  expect(await handler.handleNotification(alert)).toMatchObject({
    shouldShowBanner: true,
  });
});

it("consumes a cold-start response once and clears the native saved response", async () => {
  jest.mocked(Notifications.getLastNotificationResponse).mockReturnValue(tap());
  const listener = jest.fn();
  const dispose = nativeNotifications.onResponse(listener);
  await settle();
  expect(listener).toHaveBeenCalledWith(target);
  expect(Notifications.clearLastNotificationResponse).toHaveBeenCalledTimes(1);
  dispose();
});

it("does not replay a cold-start response when the live listener reports the same alert", async () => {
  const value = tap("same");
  jest.mocked(Notifications.getLastNotificationResponse).mockReturnValue(value);
  const listener = jest.fn();
  const dispose = nativeNotifications.onResponse(listener);
  await settle();
  liveTapListener()(value);
  expect(listener).toHaveBeenCalledTimes(1);
  dispose();
});

it("ignores callbacks after the notification scope is disposed", async () => {
  jest
    .mocked(Notifications.getLastNotificationResponse)
    .mockReturnValue(tap("old"));
  jest
    .spyOn(Linking, "getInitialURL")
    .mockResolvedValue(
      "opencuria:///?" + new URLSearchParams(target).toString(),
    );
  const listener = jest.fn();
  const dispose = nativeNotifications.onResponse(listener);
  dispose();
  await settle();
  liveTapListener()(tap("live"));
  expect(listener).not.toHaveBeenCalled();
});

it("routes a launch link when no notification launched the app", async () => {
  jest
    .spyOn(Linking, "getInitialURL")
    .mockResolvedValue(
      "opencuria:///?" + new URLSearchParams(target).toString(),
    );
  const listener = jest.fn();
  const dispose = nativeNotifications.onResponse(listener);
  await settle();
  expect(listener).toHaveBeenCalledWith(target);
  dispose();
});

it("reads the native token and explains a failed registration plainly", async () => {
  jest
    .mocked(Notifications.getDevicePushTokenAsync)
    .mockResolvedValueOnce({ type: "android", data: "fcm-token" });
  await expect(nativeNotifications.token()).resolves.toBe("fcm-token");
  jest
    .mocked(Notifications.getDevicePushTokenAsync)
    .mockRejectedValueOnce(
      new Error("Unable to get Firebase Messaging instance. Did you configure"),
    );
  await expect(nativeNotifications.token()).rejects.toThrow(
    /^This device could not register for push notifications\.$/,
  );
  jest
    .mocked(Notifications.getDevicePushTokenAsync)
    .mockResolvedValueOnce({ type: "android", data: " " });
  await expect(nativeNotifications.token()).rejects.toThrow(
    /could not register/,
  );
});

it("keeps the decryption keys in the push module", async () => {
  const { pushKeys } = jest.requireMock<{
    pushKeys: { getKeys: jest.Mock; deleteKeys: jest.Mock };
  }>("expo");
  const id = "11111111-1111-4111-8111-111111111111";
  await expect(nativeNotifications.keys(id)).resolves.toEqual({
    publicKey: "public",
    authSecret: "auth",
  });
  await nativeNotifications.deleteKeys(id);
  expect(pushKeys.getKeys).toHaveBeenCalledWith(id);
  expect(pushKeys.deleteKeys).toHaveBeenCalledWith(id);
});

it("hands the Live Activity relay to the push module, or stops it", async () => {
  const { pushKeys } = jest.requireMock<{
    pushKeys: { setActivityRelay: jest.Mock; clearActivityRelay: jest.Mock };
  }>("expo");
  const relay = {
    deviceId: "11111111-1111-4111-8111-111111111111",
    apiBaseUrl: "https://curia.example/api/v1",
    proxyUrl: "https://push.example.test",
    serverKey: "server-key",
    environment: "production" as const,
  };
  await nativeNotifications.relayActivities(relay);
  await nativeNotifications.relayActivities(null);
  expect(pushKeys.setActivityRelay).toHaveBeenCalledWith(relay);
  expect(pushKeys.clearActivityRelay).toHaveBeenCalledTimes(1);
});

it("clears delivered alerts and invalidates the native token on sign-out", async () => {
  await nativeNotifications.reset();
  expect(Notifications.dismissAllNotificationsAsync).toHaveBeenCalledTimes(1);
  expect(Notifications.unregisterForNotificationsAsync).toHaveBeenCalledTimes(
    1,
  );
});
