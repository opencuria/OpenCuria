import { Linking } from "react-native";
import { fireEvent, screen } from "@testing-library/react-native";
import type { NotificationState } from "../../notifications/controller";
import type { LiveActivities } from "../../notifications/liveActivity.types";
import { mockClient, renderSettingsPage } from "../testUtils";
import { NotificationsPage } from "./NotificationsPage";

const mockReady: NotificationState = {
  ready: true,
  busy: false,
  notifications: false,
  liveActivities: false,
  liveActivityStarts: false,
  permission: "granted",
  capabilities: null,
  availability: "available",
  error: null,
  target: null,
};

const mockNotifications: {
  state: NotificationState;
  controller: {
    live: Pick<
      LiveActivities,
      "available" | "isNotification" | "startsRemotely"
    >;
    proxy: { url: string };
    setEnabled: jest.Mock;
    refresh: jest.Mock;
  } | null;
} = { state: mockReady, controller: null };
jest.mock("../../notifications/NotificationContext", () => ({
  useNotifications: () => mockNotifications,
}));

const iosLive = {
  available: true,
  isNotification: false,
  startsRemotely: true,
};

function show(state: Partial<NotificationState>, live = iosLive) {
  mockNotifications.state = { ...mockReady, ...state };
  mockNotifications.controller = {
    live,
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

  it("offers starts while the app is closed once Live Activities are on", () => {
    const name = "Start while the app is closed";
    show({});
    expect(screen.queryByRole("switch", { name })).toBeNull();
    const controller = show({ liveActivities: true });
    fireEvent.press(toggle(name));
    expect(controller.setEnabled).toHaveBeenCalledWith(
      "liveActivityStarts",
      true,
    );
  });

  it("offers no such starts where the server cannot do them", () => {
    show({ liveActivities: true }, { ...iosLive, startsRemotely: false });
    expect(screen.queryAllByRole("switch")).toHaveLength(2);
  });

  it("offers no Live Activities where they are not available", () => {
    show({}, { ...iosLive, available: false });
    expect(screen.queryAllByRole("switch")).toHaveLength(1);
  });

  it("calls them live updates where they are a notification", () => {
    const controller = show(
      { liveActivities: true },
      { available: true, isNotification: true, startsRemotely: false },
    );
    fireEvent.press(toggle("Live updates"));
    expect(controller.setEnabled).toHaveBeenCalledWith("liveActivities", false);
    expect(screen.queryAllByRole("switch")).toHaveLength(2);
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
    show({ notifications: true, permission: "denied" });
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

  it("asks for the permission this installation was never given", () => {
    // Switched on before OpenCuria was installed again.
    const name = "Allow notifications";
    const ios = show({ notifications: true, permission: "askable" });
    fireEvent.press(screen.getByRole("button", { name }));
    expect(ios.setEnabled).toHaveBeenCalledWith("notifications", true);
    expect(
      screen.queryByRole("button", { name: "Open notification settings" }),
    ).toBeNull();
    screen.unmount();
    const android = show(
      { liveActivities: true, permission: "askable" },
      { available: true, isNotification: true, startsRemotely: false },
    );
    fireEvent.press(screen.getByRole("button", { name }));
    expect(android.setEnabled).toHaveBeenCalledWith("liveActivities", true);
  });

  it("asks nothing of the system settings while notifications are off here", () => {
    // An iOS Live Activity needs no notification permission.
    show({
      notifications: false,
      liveActivities: true,
      permission: "denied",
    });
    expect(
      screen.queryByRole("button", { name: "Open notification settings" }),
    ).toBeNull();
  });

  it("opens the system settings when live updates are notifications", () => {
    show(
      { liveActivities: true, permission: "denied" },
      { available: true, isNotification: true, startsRemotely: false },
    );
    expect(
      screen.getByRole("button", { name: "Open notification settings" }),
    ).toBeTruthy();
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
