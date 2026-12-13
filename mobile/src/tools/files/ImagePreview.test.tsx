import { ScrollView } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { State } from "react-native-gesture-handler";
import {
  fireGestureHandler,
  getByGestureTestId,
} from "react-native-gesture-handler/jest-utils";
import { SvgXml } from "react-native-svg";
import { ThemeProvider } from "../../ui/theme";
import { actAsync, prop } from "../../ui/testing.fixtures";
import { ImagePreview, SvgPreview } from "./ImagePreview";
import { fakeSurface } from "./sourceSurface.fixtures";

let mockPointMode = false;
let mockSize: { width: number; height: number } | null = null;
jest.mock("../../components/useImageSize", () => ({
  useImageSize: () => mockSize,
}));
jest.mock("../../voice/voiceRecording", () => ({
  usePointMode: () => mockPointMode,
}));
jest.mock("expo-image", () =>
  jest
    .requireActual<
      typeof import("../../ui/testing.fixtures")
    >("../../ui/testing.fixtures")
    .expoImage(),
);

/** Lays the viewport and the image out like the native views do. */
function layout() {
  const scroll = screen.UNSAFE_getByType(ScrollView);
  fireEvent(scroll, "layout", {
    nativeEvent: { layout: { x: 0, y: 0, width: 320, height: 480 } },
  });
  fireEvent(screen.getByLabelText("photo.png"), "layout", {
    nativeEvent: { layout: { x: 0, y: 0, width: 320, height: 480 } },
  });
}

async function renderImage(
  props: Partial<Parameters<typeof ImagePreview>[0]> = {},
) {
  render(
    <ThemeProvider>
      <ImagePreview uri="file:///photo.png" name="photo.png" {...props} />
    </ThemeProvider>,
  );
  await actAsync(() => undefined);
}

beforeEach(() => {
  mockPointMode = false;
  mockSize = { width: 320, height: 240 };
});

describe("ImagePreview", () => {
  it("reports the picture's own pixel size once known", async () => {
    mockSize = null;
    const onSize = jest.fn();
    await renderImage({ onSize });
    expect(onSize).not.toHaveBeenCalled();
    mockSize = { width: 320, height: 240 };
    screen.rerender(
      <ThemeProvider>
        <ImagePreview
          uri="file:///photo.png"
          name="photo.png"
          onSize={onSize}
        />
      </ThemeProvider>,
    );
    expect(onSize).toHaveBeenCalledWith({ width: 320, height: 240 });
  });

  it("reports the visible part and the pixel under a tap to a recording", async () => {
    const { surface, view, pointer } = fakeSurface();
    await renderImage({ surface });
    layout();
    // A 320 × 240 picture contained in a 320 × 480 box: centered, 120 above,
    // and wholly visible (a view without a region).
    expect(view).toHaveBeenLastCalledWith(undefined);
    act(() => {
      fireGestureHandler(getByGestureTestId("file-image-tap"), [
        { state: State.BEGAN, x: 160, y: 240 },
        { state: State.ACTIVE, x: 160, y: 240 },
        { state: State.END, x: 160, y: 240 },
      ]);
    });
    expect(pointer.mock.calls).toEqual([
      [{ event: "down", point: { x: 160, y: 120 }, mode: "use" }],
      [{ event: "up", point: { x: 160, y: 120 }, mode: "use" }],
    ]);
  });

  it("follows the zoom and points with the laser in Point mode", async () => {
    mockPointMode = true;
    const { surface, view } = fakeSurface();
    await renderImage({ surface });
    layout();
    const onScroll = prop(screen.UNSAFE_getByType(ScrollView), "onScroll") as (
      event: object,
    ) => void;
    act(() => {
      onScroll({
        nativeEvent: { contentOffset: { x: 320, y: 480 }, zoomScale: 2 },
      });
    });
    expect(view).toHaveBeenLastCalledWith([160, 120, 160, 120]);
    expect(screen.getByTestId("file-image-pointer")).toBeTruthy();
  });
});

describe("SvgPreview", () => {
  it("draws the markup and points to Source when it is invalid", () => {
    render(
      <ThemeProvider>
        <SvgPreview xml="<svg/>" />
      </ThemeProvider>,
    );
    const drawing = screen.UNSAFE_getByType(SvgXml);
    expect(drawing.props).toMatchObject({ xml: "<svg/>" });
    act(() => {
      (drawing.props as { onError: () => void }).onError();
    });
    expect(
      screen.getByText("This SVG can’t be previewed. Use Source."),
    ).toBeTruthy();
  });
});
