import { AccessibilityInfo, Animated, Text } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { finishTimingAnimationsAtOnce } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";
import { dismissToast, showToast } from "./toast";
import { ToastHost } from "./ToastHost";

/** Each icon as a view that names itself and its color. */
jest.mock("lucide-react-native", () => {
  const { View } = require("react-native") as typeof import("react-native");
  return new Proxy(
    {},
    {
      get: (_target, name) =>
        function Icon({ color }: { color: string }) {
          return (
            <View testID={`icon-${String(name)}`} accessibilityHint={color} />
          );
        },
    },
  );
});

function host() {
  return render(
    <ThemeProvider initialMode="light">
      <ToastHost />
    </ThemeProvider>,
  );
}

beforeEach(() => {
  jest.useFakeTimers();
  finishTimingAnimationsAtOnce();
});
afterEach(() => {
  act(() => {
    dismissToast();
  });
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe("ToastHost", () => {
  it("shows a toast, announces it and hides it after its time", () => {
    const announce = jest.spyOn(AccessibilityInfo, "announceForAccessibility");
    host();
    expect(screen.queryByTestId("toast")).toBeNull();
    act(() => {
      showToast({
        title: "Copied",
        message: "Paste it anywhere.",
        tone: "success",
      });
    });
    expect(screen.getByTestId("toast")).toHaveProp(
      "accessibilityLabel",
      "Copied, Paste it anywhere.",
    );
    expect(screen.getByText("Paste it anywhere.")).toBeTruthy();
    expect(screen.getByTestId("icon-CircleCheck")).toHaveProp(
      "accessibilityHint",
      getTheme("light").success,
    );
    expect(announce).toHaveBeenCalledWith("Copied. Paste it anywhere.");
    act(() => {
      jest.advanceTimersByTime(10_000);
    });
    expect(screen.queryByTestId("toast")).toBeNull();
  });

  it.each([
    ["error", "CircleAlert", "danger"],
    ["warning", "TriangleAlert", "warning"],
    ["info", "Info", "mutedText"],
  ] as const)("marks an %s toast with its icon", (tone, icon, color) => {
    host();
    act(() => {
      showToast({ title: "Note", tone });
    });
    expect(screen.getByTestId(`icon-${icon}`)).toHaveProp(
      "accessibilityHint",
      getTheme("light")[color],
    );
    expect(screen.getByTestId("toast")).toHaveProp(
      "accessibilityLabel",
      "Note",
    );
  });

  it("animates out only a toast it showed", () => {
    const timing = jest.mocked(Animated.timing);
    host();
    // A host without a toast starts no animation (and no late state update).
    expect(timing).not.toHaveBeenCalled();
    act(() => {
      showToast({ title: "Copied" });
    });
    act(() => {
      dismissToast();
    });
    expect(timing).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("toast")).toBeNull();
  });

  it("dismisses on the accessibility action", () => {
    host();
    act(() => {
      showToast({ title: "Copied" });
    });
    fireEvent(screen.getByTestId("toast"), "accessibilityAction", {
      nativeEvent: { actionName: "activate" },
    });
    expect(screen.queryByTestId("toast")).toBeNull();
  });

  it("shows only in the host in front", () => {
    render(
      <ThemeProvider>
        <ToastHost />
        <Text>sheet</Text>
        <ToastHost />
      </ThemeProvider>,
    );
    act(() => {
      showToast({ title: "Copied" });
    });
    expect(screen.getAllByTestId("toast")).toHaveLength(1);
  });
});
