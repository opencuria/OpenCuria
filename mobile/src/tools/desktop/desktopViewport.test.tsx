import { renderHook } from "@testing-library/react-native";
import {
  pointerOf,
  setPan,
  useDesktopViewport,
  viewOf,
} from "./desktopViewport";

describe("desktopViewport", () => {
  it("starts unzoomed with the pointer in the middle of the framebuffer", () => {
    const { result } = renderHook(() =>
      useDesktopViewport({ width: 1280, height: 720 }),
    );
    const viewport = result.current;
    expect(viewOf(viewport)).toEqual({
      fb: { width: 1280, height: 720 },
      box: { width: 0, height: 0 },
      zoom: 1,
      pan: { x: 0, y: 0 },
    });
    expect(pointerOf(viewport)).toEqual({ x: 640, y: 360 });
  });

  it("reads and moves the pan of the shared values", () => {
    const { result } = renderHook(() =>
      useDesktopViewport({ width: 800, height: 600 }),
    );
    const viewport = result.current;
    setPan(viewport, { x: 12, y: 34 });
    viewport.zoom.set(2);
    viewport.pointerX.set(5);
    expect(viewOf(viewport)).toMatchObject({ zoom: 2, pan: { x: 12, y: 34 } });
    expect(pointerOf(viewport)).toEqual({ x: 5, y: 300 });
  });
});
