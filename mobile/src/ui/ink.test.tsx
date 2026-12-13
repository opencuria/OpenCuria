import type { ReactNode } from "react";
import { DynamicColorIOS } from "react-native";
import { renderHook } from "@testing-library/react-native";
import { AdaptiveInkScope, useInk } from "./ink";
import { ThemeProvider, getTheme } from "./theme";

jest.mock(
  "react-native/Libraries/StyleSheet/PlatformColorValueTypesIOS",
  () => ({
    DynamicColorIOS: jest.fn((tuple: { light: string; dark: string }) => ({
      dynamic: tuple,
    })),
  }),
);

function themed(adaptive: boolean) {
  return function Themed({ children }: { children: ReactNode }) {
    return (
      <ThemeProvider initialMode="dark">
        {adaptive ? <AdaptiveInkScope>{children}</AdaptiveInkScope> : children}
      </ThemeProvider>
    );
  };
}

describe("useInk", () => {
  it("is the theme's ink outside glass", () => {
    const { result } = renderHook(() => useInk(), { wrapper: themed(false) });
    const dark = getTheme("dark");
    expect(result.current.text).toBe(dark.text);
    expect(result.current.scheme).toBe("dark");
  });

  it("follows the glass's light or dark look inside an adaptive scope", () => {
    const { result } = renderHook(() => useInk(), { wrapper: themed(true) });
    const light = getTheme("light");
    const dark = getTheme("dark");
    expect(result.current.scheme).toBeUndefined();
    expect(result.current.text).toEqual(
      DynamicColorIOS({ light: light.text, dark: dark.text }),
    );
    expect(result.current.primary).toEqual(
      DynamicColorIOS({ light: light.primary, dark: dark.primary }),
    );
  });

  it("builds the adaptive colors once", () => {
    const first = renderHook(() => useInk(), { wrapper: themed(true) });
    const second = renderHook(() => useInk(), { wrapper: themed(true) });
    expect(second.result.current).toBe(first.result.current);
  });
});
