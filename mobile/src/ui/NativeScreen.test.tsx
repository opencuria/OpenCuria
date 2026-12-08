import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { useChromeTopInset } from "./chromeInset";
import { NativeScreen, navigationTheme } from "./NativeScreen";
import { first, nativeViews } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the screen; this one renders the native stack.
jest.unmock("./NativeScreen");

function Inset() {
  return <Text testID="inset">{useChromeTopInset()}</Text>;
}

function show(
  props: Partial<React.ComponentProps<typeof NativeScreen>> = {},
  mode: "dark" | "light" = "dark",
) {
  render(
    <ThemeProvider initialMode={mode}>
      <NativeScreen title="Settings" {...props}>
        <Text>Body</Text>
        <Inset />
      </NativeScreen>
    </ThemeProvider>,
  );
  return first(nativeViews({ title: "Settings" }));
}

describe("navigationTheme", () => {
  it("colors navigation from the app palette on the scheme's base", () => {
    const dark = getTheme("dark");
    const result = navigationTheme(dark);
    expect(result.dark).toBe(true);
    expect(result.colors).toMatchObject({
      background: dark.background,
      card: dark.surface,
      text: dark.text,
      primary: dark.primary,
      border: dark.border,
    });
    expect(navigationTheme(getTheme("light")).dark).toBe(false);
  });
});

describe("NativeScreen", () => {
  it("shows an opaque native bar with its title and no back button", () => {
    const dark = getTheme("dark");
    const header = show();
    expect(header.props).toMatchObject({
      backgroundColor: dark.surface,
      color: dark.primary,
      hideShadow: true,
      hideBackButton: true,
      translucent: false,
    });
    expect(screen.getByText("Body")).toBeTruthy();
    expect(screen.getByTestId("inset")).toHaveTextContent("0");
    expect(first(nativeViews({ statusBarStyle: "light" }))).toBeTruthy();
  });

  it("puts the leading and trailing controls into the bar", () => {
    const onDone = jest.fn();
    show({
      left: <Text>Close</Text>,
      right: <Text onPress={onDone}>Done</Text>,
    });
    expect(nativeViews({ type: "left" })[0]).toHaveTextContent("Close");
    expect(nativeViews({ type: "right" })[0]).toHaveTextContent("Done");
    fireEvent.press(screen.getByText("Done"));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("has no bar controls unless given, with dark status bar text in light mode", () => {
    show({}, "light");
    expect(first(nativeViews({ statusBarStyle: "dark" }))).toBeTruthy();
    expect(nativeViews({ type: "left" })).toHaveLength(0);
    expect(nativeViews({ type: "right" })).toHaveLength(0);
  });

  it("draws content beneath a transparent bar and publishes the bar's height", () => {
    const dark = getTheme("dark");
    const header = show({ transparentHeader: true });
    expect(header.props).toMatchObject({
      translucent: true,
      backgroundColor: "transparent",
    });
    expect(
      nativeViews({
        style: expect.objectContaining({
          experimental_backgroundImage: `linear-gradient(to bottom, ${dark.background} 45%, ${dark.background}00 100%)`,
        }),
      }),
    ).toHaveLength(1);
    expect(screen.getByTestId("inset")).not.toHaveTextContent("0");
    expect(first(nativeViews({ statusBarStyle: "light" }))).toBeTruthy();
  });
});
