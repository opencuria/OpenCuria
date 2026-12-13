import { act, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { DesktopTrackpad } from "./DesktopTrackpad";
import { testViewport } from "./desktopViewport.fixtures";
import { trackpadGesture, type TrackpadHandlers } from "./trackpadGesture";

jest.mock("./trackpadGesture", () => ({
  trackpadGesture: jest.fn(() =>
    jest
      .requireActual<
        typeof import("react-native-gesture-handler")
      >("react-native-gesture-handler")
      .Gesture.Manual(),
  ),
}));

const built = jest.mocked(trackpadGesture);

function renderPad(enabled = true) {
  const handlers = {
    onMove: jest.fn(),
    onClick: jest.fn(),
    onButton: jest.fn(),
    onScroll: jest.fn(),
  };
  render(
    <ThemeProvider>
      <DesktopTrackpad
        viewport={testViewport()}
        enabled={enabled}
        {...handlers}
      />
    </ThemeProvider>,
  );
  return handlers;
}

/** The handlers the pad gave its gesture last. */
function gestureHandlers(): TrackpadHandlers {
  const call = built.mock.calls.at(-1);
  if (!call) throw new Error("No gesture was built.");
  return call[1];
}

beforeEach(() => {
  built.mockClear();
});

describe("DesktopTrackpad", () => {
  it("drives the gesture with the pad's handlers and hides the hint once touched", () => {
    const handlers = renderPad();
    expect(built.mock.calls.at(-1)?.[2]).toBe(true);
    expect(screen.getByText("Double-tap and slide to drag")).toBeTruthy();
    const passed = gestureHandlers();
    passed.onClick("right");
    passed.onMove(3, 4);
    expect(handlers.onClick).toHaveBeenCalledWith("right");
    expect(handlers.onMove).toHaveBeenCalledWith(3, 4);
    act(() => {
      passed.onTouch();
    });
    expect(screen.queryByText("Double-tap and slide to drag")).toBeNull();
  });

  it("dims a disabled pad and disables its gesture", () => {
    renderPad(false);
    expect(built.mock.calls.at(-1)?.[2]).toBe(false);
    expect(screen.getByTestId("desktop-trackpad")).toHaveStyle({
      opacity: 0.45,
    });
  });
});
