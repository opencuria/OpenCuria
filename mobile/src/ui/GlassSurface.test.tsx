import { Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { GLASS_AVAILABLE, GlassSurface } from "./GlassSurface";
import { useInk } from "./ink";
import { ThemeProvider } from "./theme";

// iOS 26: liquid glass is available (ToastSurface.test covers earlier versions).
jest.mock("expo-glass-effect", () => {
  const { View } = require("react-native") as typeof import("react-native");
  return {
    isGlassEffectAPIAvailable: () => true,
    GlassView: (props: Record<string, unknown>) => (
      <View testID="glass" {...props} />
    ),
  };
});

describe("GlassSurface", () => {
  it("draws liquid glass in the theme's scheme where it is available", () => {
    expect(GLASS_AVAILABLE).toBe(true);
    render(
      <ThemeProvider initialMode="dark">
        <GlassSurface
          interactive
          glassStyle={{ borderRadius: 22 }}
          opaqueStyle={{ borderRadius: 4 }}
        >
          <Text>Saved</Text>
        </GlassSurface>
      </ThemeProvider>,
    );
    const surface = screen.getByTestId("glass");
    expect(surface).toHaveProp("colorScheme", "dark");
    expect(surface).toHaveProp("isInteractive", true);
    expect(surface).toHaveProp("glassEffectStyle", "regular");
    expect(surface).toHaveProp("style", { borderRadius: 22 });
    expect(screen.getByText("Saved")).toBeTruthy();
  });

  it("is not interactive unless asked", () => {
    render(
      <ThemeProvider>
        <GlassSurface glassStyle={{}} opaqueStyle={{}} />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("glass")).toHaveProp("isInteractive", false);
  });

  it("gives its content adaptive ink on request", () => {
    const seen: unknown[] = [];
    function Probe() {
      seen.push(useInk().scheme);
      return null;
    }
    render(
      <ThemeProvider initialMode="light">
        <GlassSurface adaptiveInk glassStyle={{}} opaqueStyle={{}}>
          <Probe />
        </GlassSurface>
        <GlassSurface glassStyle={{}} opaqueStyle={{}}>
          <Probe />
        </GlassSurface>
      </ThemeProvider>,
    );
    // Adaptive ink lets native hosts follow the glass instead of forcing a scheme.
    expect(seen).toEqual([undefined, "light"]);
  });
});
