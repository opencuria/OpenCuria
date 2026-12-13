import { useSharedValue, type SharedValue } from "react-native-reanimated";
import type { Point, Size, ViewState } from "./pointerMath";

/** Shared values describing what the screen shows; owned by the panel. */
export interface DesktopViewport {
  fb: SharedValue<Size>;
  box: SharedValue<Size>;
  /** Visual zoom (≥ 1); the page is scaled natively, never re-laid out. */
  zoom: SharedValue<number>;
  panX: SharedValue<number>;
  panY: SharedValue<number>;
  pointerX: SharedValue<number>;
  pointerY: SharedValue<number>;
}

export function useDesktopViewport(initialFb: Size): DesktopViewport {
  return {
    fb: useSharedValue(initialFb),
    box: useSharedValue({ width: 0, height: 0 }),
    zoom: useSharedValue(1),
    panX: useSharedValue(0),
    panY: useSharedValue(0),
    pointerX: useSharedValue(initialFb.width / 2),
    pointerY: useSharedValue(initialFb.height / 2),
  };
}

/** What the viewport shows right now (UI thread). */
export function viewOf(viewport: DesktopViewport): ViewState {
  "worklet";
  return {
    fb: viewport.fb.get(),
    box: viewport.box.get(),
    zoom: viewport.zoom.get(),
    pan: { x: viewport.panX.get(), y: viewport.panY.get() },
  };
}

/** The native cursor's framebuffer pixel (UI thread). */
export function pointerOf(viewport: DesktopViewport): Point {
  "worklet";
  return { x: viewport.pointerX.get(), y: viewport.pointerY.get() };
}

/** Moves the view's pan (UI thread). */
export function setPan(viewport: DesktopViewport, pan: Point): void {
  "worklet";
  viewport.panX.set(pan.x);
  viewport.panY.set(pan.y);
}
