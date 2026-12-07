import { makeMutable } from "react-native-reanimated";
import { gestureThresholdHaptic, lightTapHaptic } from "../../platform/haptics";
import { GESTURE, trackpadIdle } from "./desktopGestures";
import { driveGesture, testViewport } from "./desktopViewport.fixtures";
import { trackpadGesture, type TrackpadHandlers } from "./trackpadGesture";

jest.mock("../../platform/haptics", () => ({
  gestureThresholdHaptic: jest.fn(),
  lightTapHaptic: jest.fn(),
}));

function pad(enabled = true) {
  const viewport = testViewport();
  const parts = {
    viewport,
    machine: makeMutable(trackpadIdle()),
    timer: makeMutable(-1),
    pressed: makeMutable(0),
  };
  const handlers: jest.Mocked<TrackpadHandlers> = {
    onMove: jest.fn(),
    onClick: jest.fn(),
    onButton: jest.fn(),
    onScroll: jest.fn(),
    onTouch: jest.fn(),
  };
  const gesture = trackpadGesture(parts, handlers, enabled);
  return { gesture, parts, viewport, handlers, touch: driveGesture(gesture) };
}

beforeEach(() => {
  jest.useFakeTimers({ doNotFake: ["queueMicrotask"] });
  jest.clearAllMocks();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("trackpadGesture", () => {
  it("is enabled only when asked", () => {
    expect(pad().gesture.config).toMatchObject({ enabled: true });
    expect(pad(false).gesture.config).toMatchObject({ enabled: false });
  });

  it("reports the first touch and clicks on a quick tap", async () => {
    const { touch, handlers, parts } = pad();
    touch.down([1, 100, 100]);
    expect(touch.manager.activate).toHaveBeenCalledTimes(1);
    jest.advanceTimersByTime(50);
    touch.up([1, 100, 100]);
    await touch.settle();
    expect(handlers.onTouch).toHaveBeenCalledTimes(1);
    expect(handlers.onClick).toHaveBeenCalledWith("left");
    expect(lightTapHaptic).toHaveBeenCalledTimes(1);
    expect(gestureThresholdHaptic).not.toHaveBeenCalled();
    expect(touch.manager.end).toHaveBeenCalledTimes(1);
    expect(parts.machine.get().phase).toBe("idle");
  });

  it("moves the native cursor with the finger and reports where it went", async () => {
    const { touch, handlers, viewport } = pad();
    touch.down([1, 100, 100]);
    jest.advanceTimersByTime(16);
    touch.move([1, 140, 100]);
    jest.advanceTimersByTime(16);
    touch.move([1, 180, 100]);
    await touch.settle();
    expect(viewport.pointerX.get()).toBeGreaterThan(500);
    expect(viewport.pointerY.get()).toBe(400);
    expect(handlers.onMove).toHaveBeenLastCalledWith(
      viewport.pointerX.get(),
      400,
    );
    expect(handlers.onClick).not.toHaveBeenCalled();
  });

  it("grabs after a hold, with a haptic, and releases on cancel", async () => {
    const { touch, handlers, parts } = pad();
    touch.down([1, 100, 100]);
    expect(parts.timer.get()).not.toBe(-1);
    jest.advanceTimersByTime(GESTURE.holdMs);
    await touch.settle();
    expect(handlers.onButton).toHaveBeenCalledWith(true);
    expect(gestureThresholdHaptic).toHaveBeenCalledTimes(1);
    expect(parts.timer.get()).toBe(-1);
    touch.cancel();
    await touch.settle();
    expect(handlers.onButton).toHaveBeenLastCalledWith(false);
    expect(touch.manager.end).toHaveBeenCalledTimes(1);
    expect(parts.machine.get().phase).toBe("idle");
  });

  it("scrolls in the natural direction with two fingers", async () => {
    const { touch, handlers } = pad();
    touch.down([1, 100, 100]);
    touch.down([2, 140, 100]);
    jest.advanceTimersByTime(16);
    touch.move([1, 100, 130], [2, 140, 130]);
    jest.advanceTimersByTime(16);
    touch.move([1, 100, 160], [2, 140, 160]);
    await touch.settle();
    const [deltaX, deltaY] = handlers.onScroll.mock.calls.at(-1) ?? [];
    expect(deltaX).toBe(-0);
    expect(deltaY).toBeLessThan(0);
    expect(handlers.onMove).not.toHaveBeenCalled();
  });

  it("right-clicks with a two-finger tap", async () => {
    const { touch, handlers } = pad();
    touch.down([1, 100, 100]);
    touch.down([2, 140, 100]);
    jest.advanceTimersByTime(50);
    touch.up([1, 100, 100]);
    expect(touch.manager.end).not.toHaveBeenCalled();
    touch.up([2, 140, 100]);
    await touch.settle();
    expect(handlers.onClick).toHaveBeenCalledWith("right");
  });

  it("never keeps a button down when ended from outside", async () => {
    const { touch, handlers, parts } = pad();
    touch.finalize();
    await touch.settle();
    expect(handlers.onButton).not.toHaveBeenCalled();
    touch.down([1, 100, 100]);
    jest.advanceTimersByTime(GESTURE.holdMs);
    touch.finalize();
    await touch.settle();
    expect(handlers.onButton.mock.calls).toEqual([[true], [false]]);
    expect(parts.machine.get().phase).toBe("idle");
  });
});
