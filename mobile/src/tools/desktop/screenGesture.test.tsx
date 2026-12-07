import { makeMutable } from "react-native-reanimated";
import { driveGesture, testViewport } from "./desktopViewport.fixtures";
import { screenGesture, type ScreenHandlers } from "./screenGesture";
import { screenIdle } from "./screenGestures";

function screen({ interactive = true, zoomable = true } = {}) {
  const viewport = testViewport();
  const parts = { viewport, machine: makeMutable(screenIdle()), interactive };
  const handlers: jest.Mocked<ScreenHandlers> = {
    onTapAt: jest.fn(),
    onZoomChange: jest.fn(),
  };
  const gesture = screenGesture(parts, handlers, zoomable);
  return { gesture, parts, viewport, handlers, touch: driveGesture(gesture) };
}

beforeEach(() => {
  jest.useFakeTimers({ doNotFake: ["queueMicrotask"] });
});
afterEach(() => {
  jest.useRealTimers();
});

describe("screenGesture", () => {
  it("is enabled only while zoomable", () => {
    expect(screen().gesture.config).toMatchObject({ enabled: true });
    expect(screen({ zoomable: false }).gesture.config).toMatchObject({
      enabled: false,
    });
  });

  it("clicks at the framebuffer pixel under a tap", async () => {
    const { touch, handlers } = screen();
    touch.down([1, 50, 100]);
    expect(touch.manager.activate).toHaveBeenCalledTimes(1);
    touch.up([1, 50, 100]);
    await touch.settle();
    // The 500 × 400 box shows the 1000 × 800 framebuffer at half size.
    expect(handlers.onTapAt).toHaveBeenCalledWith(100, 200);
    expect(touch.manager.end).toHaveBeenCalledTimes(1);
  });

  it("does not click while Computer Use drives the desktop", async () => {
    const { touch, handlers } = screen({ interactive: false });
    touch.down([1, 50, 100]);
    touch.up([1, 50, 100]);
    await touch.settle();
    expect(handlers.onTapAt).not.toHaveBeenCalled();
  });

  it("zooms around the pinch, pans the zoomed view and reports the zoom", async () => {
    const { touch, handlers, viewport } = screen();
    touch.down([1, 200, 200], [2, 300, 200]);
    jest.advanceTimersByTime(16);
    touch.move([1, 150, 200], [2, 350, 200]);
    expect(viewport.zoom.get()).toBeCloseTo(2);
    expect(viewport.panX.get()).toBeGreaterThan(0);
    const panned = viewport.panX.get();
    jest.advanceTimersByTime(16);
    touch.move([1, 140, 200], [2, 340, 200]);
    expect(viewport.panX.get()).toBeCloseTo(panned + 10);
    touch.up([1, 140, 200], [2, 340, 200]);
    await touch.settle();
    expect(handlers.onZoomChange).toHaveBeenLastCalledWith(viewport.zoom.get());
    expect(touch.manager.end).toHaveBeenCalledTimes(1);
  });

  it("never zooms beyond the framebuffer's pixels or below the fitted view", () => {
    const { touch, viewport } = screen();
    touch.down([1, 240, 200], [2, 260, 200]);
    touch.move([1, 0, 200], [2, 500, 200]);
    expect(viewport.zoom.get()).toBeLessThanOrEqual(4);
    touch.move([1, 249, 200], [2, 251, 200]);
    expect(viewport.zoom.get()).toBe(1);
  });

  it("snaps an almost fitted view back to the whole screen", async () => {
    const { touch, handlers, viewport } = screen();
    touch.down([1, 200, 200], [2, 300, 200]);
    touch.move([1, 199, 200], [2, 302, 200]);
    expect(viewport.zoom.get()).toBeGreaterThan(1);
    touch.up([1, 199, 200], [2, 302, 200]);
    await touch.settle();
    expect(handlers.onZoomChange).toHaveBeenLastCalledWith(1);
  });

  it("settles a cancelled or externally ended pinch", async () => {
    const { touch, handlers, parts } = screen();
    touch.down([1, 200, 200], [2, 300, 200]);
    touch.cancel();
    await touch.settle();
    expect(handlers.onZoomChange).toHaveBeenCalledTimes(1);
    expect(touch.manager.end).toHaveBeenCalledTimes(1);
    touch.down([1, 200, 200], [2, 300, 200]);
    touch.finalize();
    await touch.settle();
    expect(handlers.onZoomChange).toHaveBeenCalledTimes(2);
    expect(parts.machine.get().phase).toBe("idle");
    touch.finalize();
    await touch.settle();
    expect(handlers.onZoomChange).toHaveBeenCalledTimes(2);
  });
});
