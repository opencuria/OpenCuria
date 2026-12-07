import type { ReactNode } from "react";
import { render, screen } from "@testing-library/react-native";
import { APP_COMPANION_COMPONENT, AppCompanionRoot } from "./AppCompanionRoot";
import type { AppCompanionProps } from "./AppCompanionScreen";

const mockScreens: AppCompanionProps[] = [];
jest.mock("./AppCompanionScreen", () => ({
  AppCompanionScreen: (props: AppCompanionProps) => {
    mockScreens.push(props);
    const { Text } = require("react-native") as typeof import("react-native");
    return <Text>companion</Text>;
  },
}));
jest.mock("../state/session/SessionContext", () => {
  const { View } = require("react-native") as typeof import("react-native");
  return {
    SessionScope: ({ children }: { children: ReactNode }) => (
      <View testID="session">{children}</View>
    ),
  };
});
jest.mock("../ui/ToastHost", () => {
  const { Text } = require("react-native") as typeof import("react-native");
  return { ToastHost: () => <Text>toasts</Text> };
});
jest.mock("expo-secure-store", () => ({
  getItemAsync: jest.fn(() => Promise.resolve(null)),
  setItemAsync: jest.fn(() => Promise.resolve()),
}));

describe("AppCompanionRoot", () => {
  it("shows the companion of the open app inside OpenCuria's session", () => {
    const props: AppCompanionProps = {
      appId: "todo",
      appName: "Todo",
      workspaceId: "w1",
    };
    render(<AppCompanionRoot {...props} />);
    expect(screen.getByTestId("session")).toContainElement(
      screen.getByText("companion"),
    );
    expect(screen.getByTestId("session")).toContainElement(
      screen.getByText("toasts"),
    );
    expect(mockScreens.at(-1)).toEqual(props);
  });

  it("is registered under the name the native runtime renders", () => {
    expect(APP_COMPANION_COMPONENT).toBe("OpenCuriaAppCompanion");
  });
});
