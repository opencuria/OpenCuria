import { render, screen } from "@testing-library/react-native";
import { NavigationTitle } from "./NavigationTitle";
import { ThemeProvider, getTheme } from "./theme";

function title(props: { subtitle?: string; maxWidth?: number }) {
  render(
    <ThemeProvider initialMode="dark">
      <NavigationTitle title="API" testID="title" {...props} />
    </ThemeProvider>,
  );
  return screen.getByTestId("title");
}

describe("NavigationTitle", () => {
  it("reads as one header with its quieter subtitle", () => {
    const header = title({ subtitle: "Running" });
    expect(header).toHaveProp("accessibilityRole", "header");
    expect(header).toHaveProp("accessibilityLabel", "API, Running");
    expect(screen.getByText("Running")).toHaveStyle({
      color: getTheme("dark").mutedText,
    });
    expect(screen.getByText("API")).toHaveStyle({
      color: getTheme("dark").text,
    });
  });

  it("is the page title alone without a subtitle and stays clear of bar items", () => {
    const header = title({ maxWidth: 220 });
    expect(header).toHaveProp("accessibilityLabel", "API");
    expect(header).toHaveStyle({ maxWidth: 220 });
    expect(screen.queryByText("Running")).toBeNull();
  });
});
