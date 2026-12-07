import { Linking, Platform } from "react-native";
import { fireEvent, screen } from "@testing-library/react-native";
import type { NotificationState } from "../../notifications/controller";
import { mockClient, renderSettingsPage } from "../testUtils";
import { NotificationsPage } from "./NotificationsPage";

const mockReady: NotificationState = {
  ready: true,
  busy: false,
  notifications: false,
  liveActivities: false,
  permissionGranted: true,
  capabilities: null,
  availability: "available",
  error: null,
  target: null,
};

const mockNotifications: {
  state: NotificationState;
  controller: {
    live: { available: boolean };
    proxy: { url: string };
    setEnabled: jest.Mock;
    refresh: jest.Mock;
  } | null;
} = { state: mockReady, controller: null };
jest.mock("../../notifications/NotificationContext", () => ({
  useNotifications: () => mockNotifications,
}));

function show(state: Partial<NotificationState>, liveAvailable = true) {
  mockNotifications.state = { ...mockReady, ...state };
  mockNotifications.controller = {
    live: { available: liveAvailable },
    proxy: { url: "https://push.opencuria.test" },
    setEnabled: jest.fn(() => Promise.resolve()),
    refresh: jest.fn(() => Promise.resolve()),
  };
  renderSettingsPage(<NotificationsPage />, { client: mockClient({}) });
  return mockNotifications.controller;
}
const toggle = (name: string) => screen.getByRole("switch", { name });

describe("NotificationsPage", () => {
  it("turns agent notifications and Live Activities on", () => {
    const controller = show({});
    fireEvent.press(toggle("Agent notifications"));
    fireEvent.press(toggle("Live Activities"));
    expect(controller.setEnabled.mock.calls).toEqual([
      ["notifications", true],
      ["liveActivities", true],
    ]);
  });

  it("offers no Live Activities where they are not available", () => {
    show({}, false);
    expect(
      screen.queryByRole("switch", { name: "Live Activities" }),
    ).toBeNull();
    jest.replaceProperty(Platform, "OS", "android");
    show({});
    expect(
      screen.queryAllByRole("switch", { name: "Live Activities" }),
    ).toHaveLength(0);
    jest.restoreAllMocks();
  });

  it("can only turn off what a server without notifications left on", () => {
    show({ availability: "off", notifications: true });
    expect(toggle("Agent notifications")).not.toBeDisabled();
    expect(toggle("Live Activities")).toBeDisabled();
    expect(
      screen.getByText("This server has turned off mobile notifications."),
    ).toBeTruthy();
  });

  it("waits for the state and for a change in flight", () => {
    show({ ready: false, availability: "off" });
    expect(toggle("Agent notifications")).toBeDisabled();
    expect(
      screen.queryByText("This server has turned off mobile notifications."),
    ).toBeNull();
    show({ busy: true });
    expect(
      screen.getAllByRole("switch", { name: "Agent notifications" }).at(-1),
    ).toBeDisabled();
  });

  it("names a push service that does not match this app", () => {
    show({
      availability: "mismatch",
      capabilities: { proxy_url: "https://push.other.test", server_key: null },
    });
    expect(
      screen.getByText(
        "This server sends notifications through push.other.test, but this app uses push.opencuria.test.",
      ),
    ).toBeTruthy();
  });

  it("opens the system settings when notifications are off there", () => {
    const open = jest.spyOn(Linking, "openSettings").mockResolvedValue();
    show({ notifications: true, permissionGranted: false });
    expect(
      screen.getByText(
        "Notifications are turned off for OpenCuria on this device.",
      ),
    ).toBeTruthy();
    fireEvent.press(
      screen.getByRole("button", { name: "Open notification settings" }),
    );
    expect(open).toHaveBeenCalled();
    jest.restoreAllMocks();
  });

  it("asks nothing of the system settings while notifications are off here", () => {
    show({ notifications: false, permissionGranted: false });
    expect(
      screen.queryByRole("button", { name: "Open notification settings" }),
    ).toBeNull();
  });

  it("shows an error with a retry", () => {
    const controller = show({ error: "Push service unreachable" });
    expect(screen.getByText("Push service unreachable")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    expect(controller.refresh).toHaveBeenCalled();
  });

  it("cannot switch without a controller", () => {
    mockNotifications.state = mockReady;
    mockNotifications.controller = null;
    renderSettingsPage(<NotificationsPage />, { client: mockClient({}) });
    expect(toggle("Agent notifications")).toBeDisabled();
  });
});
