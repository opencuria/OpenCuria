import { getTheme } from "../../ui/theme";
import { buildGhosttyThemeConfig, terminalThemeFor } from "./terminalTheme";

describe("terminalThemeFor", () => {
  it("draws light text on a near-black canvas in the dark scheme", () => {
    const app = getTheme("dark");
    const theme = terminalThemeFor(app);
    expect(theme).toMatchObject({
      background: "#0a0a0a",
      foreground: "#d4d4d8",
      cursorBackground: "#0a0a0a",
      mutedForeground: app.mutedText,
      border: app.border,
      cursorForeground: app.primary,
    });
    expect(theme.palette).toHaveLength(16);
    expect(theme.palette[15]).toBe("#ffffff");
  });

  it("draws dark text on a near-white canvas in the light scheme", () => {
    const theme = terminalThemeFor(getTheme("light"));
    expect(theme).toMatchObject({
      background: "#fcfcfc",
      foreground: "#1F1F21",
      cursorBackground: "#fcfcfc",
    });
    expect(theme.palette).toHaveLength(16);
    expect(theme.palette[0]).toBe("#1F1F21");
  });
});

describe("buildGhosttyThemeConfig", () => {
  it("writes the colors and every palette entry by index, one per line", () => {
    const config = buildGhosttyThemeConfig({
      background: "#000000",
      foreground: "#eeeeee",
      mutedForeground: "#888888",
      border: "#333333",
      cursorForeground: "#ff0000",
      cursorBackground: "#000000",
      palette: ["#111111", "#222222"],
    });
    expect(config).toBe(
      [
        "background = #000000",
        "foreground = #eeeeee",
        "cursor-color = #ff0000",
        "cursor-text = #000000",
        "palette = 0=#111111",
        "palette = 1=#222222",
        "",
      ].join("\n"),
    );
  });
});
