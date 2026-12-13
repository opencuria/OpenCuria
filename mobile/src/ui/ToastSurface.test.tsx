import { Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { ThemeProvider, getTheme } from "./theme";
import { ToastSurface } from "./ToastSurface";

// The app's tests replace the native surfaces; this one tests the real one.
jest.unmock("./ToastSurface");
// Before iOS 26: no liquid glass (GlassSurface.test covers the glass).
jest.mock("expo-glass-effect", () => ({
  isGlassEffectAPIAvailable: () => false,
  GlassView: () => null,
}));

describe("ToastSurface", () => {
  it("raises the toast on an opaque surface in the theme's colors", () => {
    render(
      <ThemeProvider initialMode="dark">
        <ToastSurface>
          <Text>Copied</Text>
        </ToastSurface>
      </ThemeProvider>,
    );
    const theme = getTheme("dark");
    // The host view around the text is the surface.
    let surface = screen.getByText("Copied").parent;
    while (surface && String(surface.type) !== "View") surface = surface.parent;
    expect(surface).toHaveStyle({
      backgroundColor: theme.raised,
      borderColor: theme.border,
      borderRadius: 22,
    });
  });
});
