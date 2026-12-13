import { fireEvent, render, screen } from "@testing-library/react-native";
import { Banner, type BannerProps } from "./primitives";
import { ThemeProvider, getTheme } from "./theme";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const light = getTheme("light");
function banner(props: BannerProps) {
  render(
    <ThemeProvider initialMode="light">
      <Banner testID="banner" {...props} />
    </ThemeProvider>,
  );
  return screen.getByTestId("banner");
}

describe("Banner", () => {
  it("announces an error with its title in the danger color", () => {
    const alert = banner({
      tone: "error",
      title: "Upload failed",
      message: "The workspace is offline.",
    });
    expect(alert).toHaveProp("accessibilityRole", "alert");
    expect(alert).toHaveStyle({ backgroundColor: light.dangerSurface });
    expect(screen.getByText("Upload failed")).toHaveStyle({
      color: light.danger,
    });
    expect(screen.getByText("The workspace is offline.")).toBeTruthy();
  });

  it.each([
    ["warning", light.warning],
    ["success", light.success],
    ["neutral", light.text],
  ] as const)("colors a %s title", (tone, color) => {
    const notice = banner({ tone, title: "Note", message: "Text" });
    expect(notice).toHaveStyle({ backgroundColor: light.surfaceMuted });
    expect(screen.getByText("Note")).toHaveStyle({ color });
  });

  it("offers its action and a dismiss button when given", () => {
    const onAction = jest.fn();
    const onDismiss = jest.fn();
    banner({
      message: "Saved offline.",
      actionLabel: "Retry",
      onAction,
      onDismiss,
    });
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    fireEvent.press(screen.getByRole("button", { name: "Dismiss message" }));
    expect(onAction).toHaveBeenCalled();
    expect(onDismiss).toHaveBeenCalled();
  });

  it("shows no action without a handler and no title without one", () => {
    banner({ message: "Saved offline.", actionLabel: "Retry" });
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByText("Note")).toBeNull();
  });
});
