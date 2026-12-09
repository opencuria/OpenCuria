import { Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { ThemeProvider, getTheme } from "./theme";
import { ToastSurface } from "./ToastSurface";

// The app's tests replace the native surfaces; this one tests the real one.
jest.unmock("./ToastSurface");

describe("ToastSurface (Android)", () => {
  it("raises the toast on a Material surface in the theme's color", () => {
    render(
      <ThemeProvider initialMode="dark">
        <ToastSurface>
          <Text>Copied</Text>
        </ToastSurface>
      </ThemeProvider>,
    );
    // The host view around the text is the surface.
    let surface = screen.getByText("Copied").parent;
    while (surface && String(surface.type) !== "View") surface = surface.parent;
    expect(surface).toHaveStyle({
      backgroundColor: getTheme("dark").raised,
      borderRadius: 22,
      elevation: 4,
    });
  });
});
