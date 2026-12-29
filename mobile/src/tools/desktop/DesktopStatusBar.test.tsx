import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import {
  DesktopStatusBar,
  type DesktopStatusBarProps,
} from "./DesktopStatusBar";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

function renderBar(props: Partial<DesktopStatusBarProps> = {}) {
  const handlers = { onFit: jest.fn(), onSelect: jest.fn() };
  render(
    <ThemeProvider>
      <DesktopStatusBar
        status={{ label: "Connected", tone: "success", busy: false }}
        zoomLevel={1}
        onFit={handlers.onFit}
        control={null}
        menu={{
          actions: [{ id: "stop", title: "Stop desktop" }],
          onSelect: handlers.onSelect,
        }}
        {...props}
      />
    </ThemeProvider>,
  );
  return handlers;
}

describe("DesktopStatusBar", () => {
  it("names the status and offers the desktop options", () => {
    const { onSelect } = renderBar();
    expect(screen.getByTestId("desktop-status")).toHaveTextContent("Connected");
    expect(screen.queryByTestId("desktop-zoom")).toBeNull();
    expect(screen.queryByTestId("desktop-take-control")).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Desktop options" }));
    fireEvent.press(screen.getByRole("button", { name: "Stop desktop" }));
    expect(onSelect).toHaveBeenCalledWith("stop");
  });

  it("shows the zoom only while zoomed and fits on press", () => {
    const { onFit } = renderBar({ zoomLevel: 2.25 });
    const zoom = screen.getByRole("button", {
      name: "Zoom 2.3 times. Fit to screen",
    });
    expect(zoom).toHaveTextContent("2.3×");
    fireEvent.press(zoom);
    expect(onFit).toHaveBeenCalledTimes(1);
  });

  it("offers Take control while an agent drives the desktop", () => {
    const onPress = jest.fn();
    renderBar({ control: { own: false, busy: false, onPress } });
    expect(screen.queryByTestId("desktop-release-control")).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Take control" }));
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("offers Give back control while the user has it", () => {
    const onPress = jest.fn();
    renderBar({ control: { own: true, busy: false, onPress } });
    expect(screen.queryByTestId("desktop-take-control")).toBeNull();
    fireEvent.press(screen.getByTestId("desktop-release-control"));
    expect(screen.getByTestId("desktop-release-control")).toHaveTextContent(
      "Give back control",
    );
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("waits while taking control is in progress", () => {
    const onPress = jest.fn();
    renderBar({
      control: { own: false, busy: true, onPress },
      status: { label: "Connecting…", tone: "warning", busy: true },
    });
    const pill = screen.getByRole("button", { name: "Take control" });
    expect(pill).toBeDisabled();
    fireEvent.press(pill);
    expect(onPress).not.toHaveBeenCalled();
    expect(screen.getByTestId("desktop-status")).toHaveTextContent(
      "Connecting…",
    );
  });
});
