import { makeMutable } from "react-native-reanimated";
import type { GestureType } from "react-native-gesture-handler";
import { present } from "../platform/expectations.fixtures";
import {
  createViewerGesture,
  type Drag,
  type ViewerGestureValues,
} from "./mediaViewerGesture";

/** A 400 x 800 viewer on page 0 of 3 showing a fitted 400 x 300 picture. */
function viewerValues(): ViewerGestureValues {
  return {
    contentHeight: makeMutable(300),
    contentWidth: makeMutable(400),
    current: makeMutable(0),
    dismissY: makeMutable(0),
    drag: makeMutable<Drag>("none"),
    fade: makeMutable(1),
    height: makeMutable(800),
    last: makeMutable(2),
    offsetX: makeMutable(0),
    offsetY: makeMutable(0),
    pageX: makeMutable(0),
    pinching: makeMutable(false),
    rebase: makeMutable(false),
    scale: makeMutable(1),
    start: makeMutable({ page: 0, x: 0, y: 0, scale: 1, focalX: 0, focalY: 0 }),
    width: makeMutable(400),
  };
}

type Callback = "onStart" | "onUpdate" | "onEnd" | "onFinalize";

/** Calls a callback of a built gesture as the native handler does. */
function fire(
  gesture: GestureType,
  callback: Callback,
  event: object = {},
  success = true,
) {
  const handler: unknown = Reflect.get(gesture.handlers, callback);
  if (typeof handler !== "function") throw new Error(`No ${callback}.`);
  Reflect.apply(handler, undefined, [event, success]);
}

function viewer() {
  const values = viewerValues();
  const handlers = {
    close: jest.fn(),
    settlePage: jest.fn(),
    tapped: jest.fn(),
    toggleChrome: jest.fn(),
  };
  const [pinch, pan, doubleTap, singleTap] = createViewerGesture(
    values,
    handlers,
  ).toGestureArray();
  const gestures = {
    pinch: present(pinch),
    pan: present(pan),
    doubleTap: present(doubleTap),
    singleTap: present(singleTap),
  };
  /** A drag through the given translations, released with `velocity`. */
  const drag = (
    moves: [number, number][],
    velocity: { velocityX?: number; velocityY?: number } = {},
  ) => {
    fire(gestures.pan, "onStart", { translationX: 0, translationY: 0 });
    for (const [translationX, translationY] of moves)
      fire(gestures.pan, "onUpdate", { translationX, translationY });
    fire(gestures.pan, "onEnd", { velocityX: 0, velocityY: 0, ...velocity });
  };
  return { values, handlers, gestures, drag };
}

/** Let the running animations finish. */
function settle() {
  jest.advanceTimersByTime(2_000);
}

beforeEach(() => {
  jest.useFakeTimers();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("viewer gesture: taps", () => {
  it("zooms into a double-tapped point within the picture's edges, and back out", () => {
    const { values, gestures } = viewer();
    fire(gestures.doubleTap, "onEnd", { x: 300, y: 500 });
    settle();
    expect(values.scale.get()).toBe(2.5);
    // (300 - 200) * (1 - 2.5); the picture may move up to (400 * 2.5 - 400) / 2.
    expect(values.offsetX.get()).toBe(-150);
    // (500 - 400) * -1.5 = -150, limited to (300 * 2.5 - 800) / 2 < 0, i.e. 0.
    expect(values.offsetY.get()).toBe(0);

    fire(gestures.doubleTap, "onEnd", { x: 10, y: 10 });
    settle();
    expect(values.scale.get()).toBe(1);
    expect(values.offsetX.get()).toBe(0);
  });

  it("stops at the edge when the tapped point lies far out", () => {
    const { values, gestures } = viewer();
    fire(gestures.doubleTap, "onEnd", { x: 0, y: 400 });
    settle();
    expect(values.offsetX.get()).toBe(300);
  });

  it("keeps a narrow picture's edges on screen when zooming in", () => {
    const { values, gestures } = viewer();
    values.contentWidth.set(200);
    fire(gestures.doubleTap, "onEnd", { x: 0, y: 400 });
    settle();
    // -200 * -1.5 = 300, limited to (200 * 2.5 - 400) / 2.
    expect(values.offsetX.get()).toBe(50);
  });

  it("ignores a double tap that failed", () => {
    const { values, gestures } = viewer();
    fire(gestures.doubleTap, "onEnd", { x: 300, y: 500 }, false);
    settle();
    expect(values.scale.get()).toBe(1);
  });

  it("toggles the bars and reports the spot of a single tap", () => {
    const { handlers, gestures } = viewer();
    fire(gestures.singleTap, "onEnd", { x: 12, y: 34 });
    settle();
    expect(handlers.toggleChrome).toHaveBeenCalledTimes(1);
    expect(handlers.tapped).toHaveBeenCalledWith(12, 34);
    fire(gestures.singleTap, "onEnd", { x: 12, y: 34 }, false);
    settle();
    expect(handlers.toggleChrome).toHaveBeenCalledTimes(1);
  });
});

describe("viewer gesture: pages", () => {
  it("turns the page after a drag over a quarter of the width", () => {
    const { values, handlers, drag } = viewer();
    drag([[-150, 10]]);
    expect(values.current.get()).toBe(1);
    settle();
    expect(values.pageX.get()).toBe(-400);
    expect(handlers.settlePage).toHaveBeenCalledWith(1);
    expect(values.drag.get()).toBe("none");
  });

  it("springs back after a short slow drag", () => {
    const { values, handlers, drag } = viewer();
    drag([[-50, 0]]);
    settle();
    expect(values.pageX.get()).toBeCloseTo(0);
    expect(handlers.settlePage).not.toHaveBeenCalled();
  });

  it("turns the page on a fling, either way", () => {
    const { values, handlers, drag } = viewer();
    drag([[-20, 0]], { velocityX: -600 });
    settle();
    expect(values.pageX.get()).toBe(-400);
    drag([[20, 0]], { velocityX: 600 });
    settle();
    expect(values.pageX.get()).toBeCloseTo(0);
    expect(handlers.settlePage.mock.calls).toEqual([[1], [0]]);
  });

  it("resists past the first page and stays there", () => {
    const { values, handlers, gestures } = viewer();
    fire(gestures.pan, "onStart", { translationX: 0, translationY: 0 });
    fire(gestures.pan, "onUpdate", { translationX: 300, translationY: 0 });
    // A third of the movement past the edge at 0.
    expect(values.pageX.get()).toBe(100);
    fire(gestures.pan, "onEnd", { velocityX: 900, velocityY: 0 });
    settle();
    expect(values.pageX.get()).toBeCloseTo(0);
    expect(handlers.settlePage).not.toHaveBeenCalled();
  });

  it("catches a settling page where the finger takes it", () => {
    const { values, gestures, drag } = viewer();
    drag([[-150, 0]]);
    jest.advanceTimersByTime(30);
    fire(gestures.pan, "onStart", { translationX: 0, translationY: 0 });
    // The spring keeps moving until the direction is clear.
    jest.advanceTimersByTime(30);
    const caught = values.pageX.get();
    fire(gestures.pan, "onUpdate", { translationX: -10, translationY: 0 });
    expect(values.pageX.get()).toBeCloseTo(caught - 10);
  });

  it("waits for a clear direction before deciding", () => {
    const { values, gestures } = viewer();
    fire(gestures.pan, "onStart", { translationX: 0, translationY: 0 });
    fire(gestures.pan, "onUpdate", { translationX: 1, translationY: 1 });
    expect(values.drag.get()).toBe("undecided");
    fire(gestures.pan, "onUpdate", { translationX: 60, translationY: 0 });
    expect(values.drag.get()).toBe("page");
    expect(values.pageX.get()).toBe(20);
  });
});

describe("viewer gesture: swiping the viewer away", () => {
  it("closes after a long vertical drag, fading the picture out", () => {
    const { values, handlers, drag } = viewer();
    drag([[0, 150]]);
    expect(values.drag.get()).toBe("none");
    settle();
    expect(values.fade.get()).toBe(0);
    expect(values.dismissY.get()).toBe(800);
    expect(handlers.close).toHaveBeenCalledTimes(1);
  });

  it("flies off upwards on a fast swipe up", () => {
    const { values, handlers, drag } = viewer();
    drag([[0, -30]], { velocityY: -1_000 });
    settle();
    expect(values.dismissY.get()).toBe(-800);
    expect(handlers.close).toHaveBeenCalledTimes(1);
  });

  it("springs back after a short slow vertical drag", () => {
    const { values, handlers, drag } = viewer();
    drag([[0, 50]]);
    settle();
    expect(values.dismissY.get()).toBe(0);
    expect(values.fade.get()).toBe(1);
    expect(handlers.close).not.toHaveBeenCalled();
  });
});

describe("viewer gesture: zoomed pictures", () => {
  it("pans a zoomed picture, resisting past its edges, and glides within them", () => {
    const { values, drag, gestures } = viewer();
    values.scale.set(2);
    fire(gestures.pan, "onStart", { translationX: 0, translationY: 0 });
    expect(values.drag.get()).toBe("pan");
    // The edge lies at (400 * 2 - 400) / 2 = 200; past it a third of the move.
    fire(gestures.pan, "onUpdate", { translationX: 500, translationY: 0 });
    expect(values.offsetX.get()).toBe(300);
    fire(gestures.pan, "onEnd", { velocityX: 2_000, velocityY: 0 });
    settle();
    expect(values.offsetX.get()).toBeLessThanOrEqual(200);
    expect(values.pageX.get()).toBeCloseTo(0);
    drag([[-50, 0]]);
    expect(values.current.get()).toBe(0);
  });

  it("zooms with a pinch around the fingers and settles within the scale range", () => {
    const { values, gestures } = viewer();
    fire(gestures.pinch, "onStart", { focalX: 200, focalY: 400 });
    expect(values.pinching.get()).toBe(true);
    fire(gestures.pinch, "onUpdate", { scale: 2, focalX: 200, focalY: 400 });
    expect(values.scale.get()).toBe(2);
    expect(values.offsetX.get()).toBe(0);
    fire(gestures.pinch, "onUpdate", { scale: 10, focalX: 260, focalY: 400 });
    expect(values.scale.get()).toBe(6);
    expect(values.offsetX.get()).toBe(60);
    fire(gestures.pinch, "onEnd");
    fire(gestures.pinch, "onFinalize");
    settle();
    expect(values.pinching.get()).toBe(false);
    expect(values.scale.get()).toBe(4);
    // 60 * 4 / 6 = 40, within the edge (400 * 4 - 400) / 2.
    expect(values.offsetX.get()).toBe(40);
  });

  it("returns to the fitted picture after pinching below it", () => {
    const { values, gestures } = viewer();
    fire(gestures.pinch, "onStart", { focalX: 100, focalY: 100 });
    fire(gestures.pinch, "onUpdate", { scale: 0.6, focalX: 120, focalY: 100 });
    fire(gestures.pinch, "onEnd");
    settle();
    expect(values.scale.get()).toBe(1);
    expect(values.offsetX.get()).toBe(0);
    expect(values.offsetY.get()).toBe(0);
  });

  it("ignores pan moves while two fingers pinch", () => {
    const { values, gestures } = viewer();
    fire(gestures.pinch, "onStart", { focalX: 200, focalY: 400 });
    fire(gestures.pan, "onStart", { translationX: 0, translationY: 0 });
    expect(values.drag.get()).toBe("none");
    fire(gestures.pan, "onUpdate", { translationX: -300, translationY: 0 });
    expect(values.pageX.get()).toBeCloseTo(0);
  });

  it("does not pan a zoomed picture while a second finger pinches it", () => {
    const { values, gestures } = viewer();
    values.scale.set(2);
    fire(gestures.pan, "onStart", { translationX: 0, translationY: 0 });
    fire(gestures.pinch, "onStart", { focalX: 200, focalY: 400 });
    fire(gestures.pan, "onUpdate", { translationX: 10, translationY: 0 });
    fire(gestures.pan, "onUpdate", { translationX: 40, translationY: 0 });
    expect(values.offsetX.get()).toBe(0);
  });

  it("continues a pan from where a pinch left the picture", () => {
    const { values, gestures } = viewer();
    fire(gestures.pan, "onStart", { translationX: 0, translationY: 0 });
    fire(gestures.pinch, "onStart", { focalX: 200, focalY: 400 });
    fire(gestures.pinch, "onUpdate", { scale: 2, focalX: 230, focalY: 400 });
    fire(gestures.pinch, "onFinalize");
    expect(values.offsetX.get()).toBe(30);
    fire(gestures.pan, "onUpdate", { translationX: 10, translationY: 0 });
    expect(values.drag.get()).toBe("pan");
    fire(gestures.pan, "onUpdate", { translationX: 30, translationY: 0 });
    expect(values.offsetX.get()).toBe(50);
  });
});
