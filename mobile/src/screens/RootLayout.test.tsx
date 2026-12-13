import type { ReactNode } from "react";
import { act, render, screen } from "@testing-library/react-native";
import * as SecureStore from "expo-secure-store";
import { useColorScheme } from "react-native";
import { RootLayout } from "./RootLayout";

jest.mock("expo-secure-store", () => ({
  getItemAsync: jest.fn(() => Promise.resolve(null)),
  setItemAsync: jest.fn(() => Promise.resolve()),
}));
jest.mock("react-native/Libraries/Utilities/useColorScheme", () => ({
  __esModule: true,
  default: jest.fn(() => "light"),
}));
const mockBars: string[] = [];
jest.mock("expo-status-bar", () => ({
  StatusBar: ({ style }: { style: string }) => {
    mockBars.push(style);
    return null;
  },
}));
/** Providers and the router stand in as named layers around their children. */
jest.mock("expo-router", () => {
  const { Text, View } =
    require("react-native") as typeof import("react-native");
  const Stack = ({ children }: { children: ReactNode }) => (
    <View testID="stack">{children}</View>
  );
  function Screen({ name }: { name: string }) {
    return <Text>{`screen ${name}`}</Text>;
  }
  Stack.Screen = Screen;
  return { Stack };
});
jest.mock("../state/session/SessionContext", () => {
  const { View } = require("react-native") as typeof import("react-native");
  return {
    SessionScope: ({ children }: { children: ReactNode }) => (
      <View testID="session">{children}</View>
    ),
  };
});
jest.mock("../notifications/NotificationContext", () => {
  const { View } = require("react-native") as typeof import("react-native");
  return {
    NotificationProvider: ({ children }: { children: ReactNode }) => (
      <View testID="notifications">{children}</View>
    ),
  };
});
jest.mock("../widgets/AppsWidgetProvider", () => {
  const { View } = require("react-native") as typeof import("react-native");
  return {
    AppsWidgetProvider: ({ children }: { children: ReactNode }) => (
      <View testID="widgets">{children}</View>
    ),
  };
});
jest.mock("../ui/ToastHost", () => {
  const { Text } = require("react-native") as typeof import("react-native");
  return { ToastHost: () => <Text>toasts</Text> };
});

beforeEach(() => {
  mockBars.length = 0;
});

describe("RootLayout", () => {
  it("puts the session, notifications and widget requests around the router", () => {
    render(<RootLayout />);
    const widgets = screen.getByTestId("widgets");
    expect(screen.getByTestId("session")).toContainElement(
      screen.getByTestId("notifications"),
    );
    expect(screen.getByTestId("notifications")).toContainElement(widgets);
    expect(widgets).toContainElement(screen.getByText("screen index"));
    expect(widgets).toContainElement(screen.getByText("toasts"));
  });

  it("draws the status bar to contrast with the appearance", async () => {
    jest.mocked(useColorScheme).mockReturnValue("dark");
    render(<RootLayout />);
    expect(mockBars.at(-1)).toBe("light");
    jest.mocked(useColorScheme).mockReturnValue("light");
    render(<RootLayout />);
    expect(mockBars.at(-1)).toBe("dark");
    // The appearance setting is remembered on the device.
    await act(() => Promise.resolve());
    expect(SecureStore.getItemAsync).toHaveBeenCalled();
  });
});
