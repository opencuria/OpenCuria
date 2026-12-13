import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { State } from "react-native-gesture-handler";
import {
  fireGestureHandler,
  getByGestureTestId,
} from "react-native-gesture-handler/jest-utils";
import { ThemeProvider } from "../../ui/theme";
import { prop } from "../../ui/testing.fixtures";
import { SourceView } from "./SourceView";
import { fakeSurface } from "./sourceSurface.fixtures";

let mockPointMode = false;
jest.mock("../../voice/voiceRecording", () => ({
  usePointMode: () => mockPointMode,
}));

const SOURCE =
  "import x from 'y';\n\tconst answer = 42;\nexport default answer;";

function renderSource(props: Partial<Parameters<typeof SourceView>[0]> = {}) {
  render(
    <ThemeProvider>
      <SourceView
        path="/w/answer.ts"
        contents={SOURCE}
        wrap={false}
        {...props}
      />
    </ThemeProvider>,
  );
}

function tap(x: number, y: number) {
  fireGestureHandler(getByGestureTestId("file-source-tap"), [
    { state: State.BEGAN, x, y },
    { state: State.ACTIVE, x, y },
    { state: State.END, x, y },
  ]);
}

type HostElement = ReturnType<typeof screen.getByText>;

/** The measured cell (wrapped mode) around a gutter number. */
function cellOf(number: string): HostElement {
  let node = screen.getByText(number).parent;
  while (node && typeof node.props["onLayout"] !== "function")
    node = node.parent;
  if (!node) throw new Error(`no measured cell around line ${number}`);
  return node;
}

function layOut(cell: HostElement, y: number, height: number) {
  fireEvent(cell, "layout", {
    nativeEvent: { layout: { x: 0, y, width: 300, height } },
  });
}

beforeEach(() => {
  mockPointMode = false;
});

describe("SourceView", () => {
  it("numbers the lines and shows tabs as spaces", () => {
    renderSource();
    expect(screen.getByText("1")).toBeTruthy();
    expect(screen.getByText("3")).toBeTruthy();
    expect(screen.getByText("    const answer = 42;")).toBeTruthy();
    expect(screen.getByTestId("file-source")).toHaveProp(
      "scrollEventThrottle",
      undefined,
    );
  });

  it("lays unwrapped rows out at fixed offsets and measures wrapped ones", () => {
    // FlatList asks for the layouts only on its deferred batch updates, so a
    // test that renders the list does not reliably call getItemLayout.
    renderSource();
    const layout = prop(screen.getByTestId("file-source"), "getItemLayout") as (
      data: unknown,
      index: number,
    ) => unknown;
    expect([layout(null, 0), layout(null, 2)]).toEqual([
      { length: 19, offset: 0, index: 0 },
      { length: 19, offset: 38, index: 2 },
    ]);
    screen.unmount();
    renderSource({ wrap: true });
    expect(prop(screen.getByTestId("file-source"), "getItemLayout")).toBe(
      undefined,
    );
    expect(cellOf("2")).toBeTruthy();
  });

  it("uses the caller's lines and shows an empty line as a space", () => {
    renderSource({ contents: "a\n\nb", lines: ["a", "", "b"], wrap: true });
    expect(screen.getByText("2")).toBeTruthy();
    expect(screen.getAllByText(" ")).toHaveLength(1);
  });

  it("reports the lines on screen to a recording", () => {
    const { surface, view } = fakeSurface();
    renderSource({ surface });
    const list = screen.getByTestId("file-source");
    expect(list).toHaveProp("scrollEventThrottle", 16);
    const report = prop(list, "onViewableItemsChanged") as (info: {
      viewableItems: { index: number | null }[];
    }) => void;
    act(() => {
      report({ viewableItems: [] });
      report({ viewableItems: [{ index: 2 }, { index: null }, { index: 1 }] });
    });
    expect(view.mock.calls).toEqual([[[0, 1, Number.MAX_SAFE_INTEGER, 2]]]);
  });

  it("marks the line and column under a tap in Use mode", () => {
    const { surface, pointer } = fakeSurface();
    renderSource({ surface });
    // Rows are 19 points high below 8 points of padding; the gutter of a
    // three-line file is 21.6 points and glyphs 7.5 points wide.
    tap(40, 30);
    expect(pointer.mock.calls).toEqual([
      [{ event: "down", point: { x: 2, y: 1 }, mode: "use" }],
      [{ event: "up", point: { x: 2, y: 1 }, mode: "use" }],
    ]);
    tap(40, 500);
    expect(pointer).toHaveBeenLastCalledWith({
      event: "up",
      point: null,
      mode: "use",
    });
  });

  it("finds a wrapped line under a tap from its measured cell", () => {
    const { surface, pointer } = fakeSurface();
    renderSource({ contents: "alpha\nbeta\ngamma", wrap: true, surface });
    act(() => {
      layOut(cellOf("1"), 8, 40);
      layOut(cellOf("2"), 48, 19);
    });
    // Wrapped lines have no columns: the column is always 0.
    tap(40, 50);
    expect(pointer).toHaveBeenLastCalledWith({
      event: "up",
      point: { x: 0, y: 1 },
      mode: "use",
    });
    tap(40, 20);
    expect(pointer).toHaveBeenLastCalledWith({
      event: "up",
      point: { x: 0, y: 0 },
      mode: "use",
    });
    // The third line was never measured.
    tap(40, 80);
    expect(pointer).toHaveBeenLastCalledWith({
      event: "up",
      point: null,
      mode: "use",
    });
  });

  it("does not track taps without a recording and points in Point mode", () => {
    renderSource();
    tap(40, 30);
    expect(screen.queryByTestId("file-source-pointer")).toBeNull();
    screen.unmount();
    mockPointMode = true;
    const { surface, pointer } = fakeSurface();
    renderSource({ surface });
    tap(40, 30);
    expect(pointer).not.toHaveBeenCalled();
    expect(screen.getByTestId("file-source-pointer")).toBeTruthy();
  });
});
