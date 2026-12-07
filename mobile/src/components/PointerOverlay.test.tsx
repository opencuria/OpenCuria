import { act, render, screen } from "@testing-library/react-native";
import { State } from "react-native-gesture-handler";
import {
  fireGestureHandler,
  getByGestureTestId,
} from "react-native-gesture-handler/jest-utils";
import { statusColor } from "../ui/statusColors";
import { ThemeProvider, getTheme } from "../ui/theme";
import { PointerOverlay, type PointerOverlayEvent } from "./PointerOverlay";

function overlay(onPointer?: PointerOverlayEvent) {
  return render(
    <ThemeProvider initialMode="light">
      <PointerOverlay {...(onPointer ? { onPointer } : {})} testID="pointer" />
    </ThemeProvider>,
  );
}

/** A finger that lands at (10, 20), moves to (30, 40) and lifts there. */
async function point() {
  fireGestureHandler(getByGestureTestId("pointer"), [
    { state: State.BEGAN, x: 10, y: 20 },
    { state: State.ACTIVE, x: 10, y: 20 },
    { state: State.ACTIVE, x: 30, y: 40 },
    { state: State.END, x: 30, y: 40 },
  ]);
  // runOnJS calls reach JavaScript a microtask later.
  await act(() => Promise.resolve());
}

describe("PointerOverlay", () => {
  it("reports where the finger lands, moves and lifts", async () => {
    const onPointer = jest.fn();
    overlay(onPointer);
    await point();
    expect(onPointer.mock.calls).toEqual([
      ["down", 10, 20],
      ["move", 30, 40],
      ["up", 30, 40],
    ]);
  });

  it("reports to the latest handler", async () => {
    const first = jest.fn();
    const second = jest.fn();
    const view = overlay(first);
    view.rerender(
      <ThemeProvider initialMode="light">
        <PointerOverlay onPointer={second} testID="pointer" />
      </ThemeProvider>,
    );
    await point();
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledWith("down", 10, 20);
  });

  it("points without anyone listening", async () => {
    overlay();
    await point();
    expect(screen.getByTestId("pointer")).toBeTruthy();
  });

  it("marks the mode with a red frame, dot and halo", () => {
    overlay();
    const red = statusColor("critical", getTheme("light"));
    const marks = screen.UNSAFE_root.findAll(
      (node) =>
        typeof node.type === "string" && node.props["pointerEvents"] === "none",
    );
    expect(marks).toHaveLength(3);
    expect(marks[0]).toHaveStyle({ borderColor: red, borderWidth: 3 });
    expect(marks[1]).toHaveStyle({ backgroundColor: red, width: 64 });
    expect(marks[2]).toHaveStyle({ backgroundColor: red, width: 18 });
  });
});
