import { AppState } from "react-native";
import * as Notifications from "expo-notifications";
import { setViewedNotificationSession } from "./native";
import { notification } from "./notification.fixtures";

jest.mock("expo", () => ({ requireOptionalNativeModule: () => null }));
jest.mock("expo-device", () => ({ isDevice: true }));
jest.mock("expo-application", () => ({ applicationId: "com.opencuria" }));
jest.mock("expo-linking", () => ({}));
jest.mock("expo-notifications", () => ({ setNotificationHandler: jest.fn() }));

const handler = jest.mocked(Notifications.setNotificationHandler).mock
  .calls[0]?.[0];

beforeEach(() => {
  Object.defineProperty(AppState, "currentState", {
    value: "active",
    configurable: true,
  });
});

it("leaves silence to the channel: Android shows no banner for a silenced alert", async () => {
  await expect(
    handler?.handleNotification(notification({})),
  ).resolves.toMatchObject({
    shouldShowBanner: true,
    shouldPlaySound: true,
  });
});

it("plays no sound for the chat on screen, which gets no banner", async () => {
  const target = {
    deviceId: "11111111-1111-4111-8111-111111111111",
    organizationId: "22222222-2222-4222-8222-222222222222",
    workspaceId: "33333333-3333-4333-8333-333333333333",
    sessionId: "44444444-4444-4444-8444-444444444444",
  };
  setViewedNotificationSession(target.sessionId);
  await expect(
    handler?.handleNotification(notification(target)),
  ).resolves.toMatchObject({
    shouldShowBanner: false,
    shouldShowList: false,
    shouldPlaySound: false,
  });
});
