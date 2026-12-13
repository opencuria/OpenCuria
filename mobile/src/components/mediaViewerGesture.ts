import { Gesture } from "react-native-gesture-handler";
import {
  cancelAnimation,
  withDecay,
  withSpring,
  withTiming,
  type SharedValue,
} from "react-native-reanimated";
import { runOnJS } from "react-native-worklets";

const MAX_SCALE = 4;
const DOUBLE_TAP_SCALE = 2.5;
const FLING_VELOCITY = 500;
/** Share of the width a slow drag needs to turn the page. */
const PAGE_DISTANCE = 0.25;
const DISMISS_DISTANCE = 100;
const DISMISS_VELOCITY = 800;
/** Critically damped: pages settle without bouncing past their edge. */
const PAGE_SPRING = {
  mass: 1,
  stiffness: 300,
  damping: 35,
  overshootClamping: true,
};
export const FADE = { duration: 180 };
/**
 * What a drag does: nothing (yet), `undecided` while its direction is not
 * known, turn the page, pan a zoomed picture or swipe the viewer away.
 */
export type Drag = "none" | "undecided" | "page" | "pan" | "dismiss";
/** Furthest a picture of `content` points, scaled by `scale`, may move in `view`. */
function panLimit(content: number, scale: number, view: number): number {
  "worklet";
  return Math.max(0, (content * scale - view) / 2);
}
function clamp(value: number, min: number, max: number): number {
  "worklet";
  return Math.min(max, Math.max(min, value));
}
/** Movement past an edge follows the finger at a third of its speed. */
function resist(value: number, min: number, max: number): number {
  "worklet";
  if (value > max) return max + (value - max) / 3;
  if (value < min) return min + (value - min) / 3;
  return value;
}

/** Where a pinch or pan began, read by the gesture's later events. */
interface GestureStart {
  page: number;
  x: number;
  y: number;
  scale: number;
  focalX: number;
  focalY: number;
}

/** UI-thread state the viewer's gesture reads and drives. */
export interface ViewerGestureValues {
  contentHeight: SharedValue<number>;
  contentWidth: SharedValue<number>;
  current: SharedValue<number>;
  dismissY: SharedValue<number>;
  drag: SharedValue<Drag>;
  fade: SharedValue<number>;
  height: SharedValue<number>;
  last: SharedValue<number>;
  offsetX: SharedValue<number>;
  offsetY: SharedValue<number>;
  pageX: SharedValue<number>;
  pinching: SharedValue<boolean>;
  rebase: SharedValue<boolean>;
  scale: SharedValue<number>;
  start: SharedValue<GestureStart>;
  width: SharedValue<number>;
}

interface ViewerHandlers {
  close: () => void;
  settlePage: (position: number) => void;
  tapped: (x: number, y: number) => void;
  toggleChrome: () => void;
}

/** Brings the scale back into its range and the picture back on screen. */
function settleZoom(values: ViewerGestureValues): void {
  "worklet";
  const { scale, offsetX, offsetY, contentWidth, contentHeight } = values;
  const target = clamp(scale.get(), 1, MAX_SCALE);
  const ratio = target / scale.get();
  const limitX = panLimit(contentWidth.get(), target, values.width.get());
  const limitY = panLimit(contentHeight.get(), target, values.height.get());
  scale.set(withTiming(target, FADE));
  offsetX.set(
    withTiming(
      target === 1 ? 0 : clamp(offsetX.get() * ratio, -limitX, limitX),
      FADE,
    ),
  );
  offsetY.set(
    withTiming(
      target === 1 ? 0 : clamp(offsetY.get() * ratio, -limitY, limitY),
      FADE,
    ),
  );
}

function pinchGesture(values: ViewerGestureValues) {
  const { pinching, rebase, scale, offsetX, offsetY, start, width, height } =
    values;
  return Gesture.Pinch()
    .onStart((event) => {
      "worklet";
      pinching.set(true);
      rebase.set(true);
      cancelAnimation(scale);
      cancelAnimation(offsetX);
      cancelAnimation(offsetY);
      start.set({
        ...start.get(),
        x: offsetX.get(),
        y: offsetY.get(),
        scale: scale.get(),
        focalX: event.focalX - width.get() / 2,
        focalY: event.focalY - height.get() / 2,
      });
    })
    .onUpdate((event) => {
      "worklet";
      const origin = start.get();
      const next = clamp(origin.scale * event.scale, 0.5, MAX_SCALE * 1.5);
      const ratio = next / origin.scale;
      // The point first pinched stays beneath the fingers as they move.
      offsetX.set(
        event.focalX - width.get() / 2 - (origin.focalX - origin.x) * ratio,
      );
      offsetY.set(
        event.focalY - height.get() / 2 - (origin.focalY - origin.y) * ratio,
      );
      scale.set(next);
    })
    .onEnd(() => {
      "worklet";
      settleZoom(values);
    })
    .onFinalize(() => {
      "worklet";
      pinching.set(false);
    });
}

interface PanMove {
  translationX: number;
  translationY: number;
}

/** A drag starts as a pan of a zoomed picture, or undecided. */
function startDrag(values: ViewerGestureValues, event: PanMove): void {
  "worklet";
  const { drag, scale, offsetX, offsetY, start, pageX } = values;
  values.rebase.set(false);
  if (values.pinching.get()) drag.set("none");
  else if (scale.get() > 1.01) {
    drag.set("pan");
    cancelAnimation(offsetX);
    cancelAnimation(offsetY);
  } else drag.set("undecided");
  start.set({
    ...start.get(),
    page: pageX.get(),
    x: offsetX.get() - event.translationX,
    y: offsetY.get() - event.translationY,
  });
}

/** After a pinch moved the picture, the pan continues from where it left it. */
function rebaseDrag(values: ViewerGestureValues, event: PanMove): void {
  "worklet";
  const { rebase, scale, drag, start, offsetX, offsetY } = values;
  if (!rebase.get()) return;
  rebase.set(false);
  if (scale.get() > 1.01) drag.set("pan");
  start.set({
    ...start.get(),
    x: offsetX.get() - event.translationX,
    y: offsetY.get() - event.translationY,
  });
}

/** Android starts without movement; the first move picks the axis. */
function decideDrag(values: ViewerGestureValues, event: PanMove): void {
  "worklet";
  const { drag, pageX, start } = values;
  if (drag.get() !== "undecided") return;
  const dx = Math.abs(event.translationX);
  const dy = Math.abs(event.translationY);
  if (dx < 2 && dy < 2) return;
  drag.set(dx >= dy ? "page" : "dismiss");
  // A vertical swipe leaves a settling page alone.
  if (drag.get() === "page") {
    cancelAnimation(pageX);
    start.set({ ...start.get(), page: pageX.get() });
  }
}

function moveDrag(values: ViewerGestureValues, event: PanMove): void {
  "worklet";
  const { drag, start, scale, width, height } = values;
  const origin = start.get();
  const mode = drag.get();
  if (mode === "page") {
    values.pageX.set(
      resist(
        origin.page + event.translationX,
        -values.last.get() * width.get(),
        0,
      ),
    );
  } else if (mode === "pan") {
    const limitX = panLimit(
      values.contentWidth.get(),
      scale.get(),
      width.get(),
    );
    const limitY = panLimit(
      values.contentHeight.get(),
      scale.get(),
      height.get(),
    );
    values.offsetX.set(resist(origin.x + event.translationX, -limitX, limitX));
    values.offsetY.set(resist(origin.y + event.translationY, -limitY, limitY));
  } else if (mode === "dismiss") {
    values.dismissY.set(event.translationY);
  }
}

interface PanEnd {
  velocityX: number;
  velocityY: number;
}

/** A fling or a long enough drag turns the page; the pager springs there. */
function endPage(
  values: ViewerGestureValues,
  event: PanEnd,
  settlePage: (position: number) => void,
): void {
  "worklet";
  const { current, pageX, width, last } = values;
  const from = current.get();
  const moved = pageX.get() + from * width.get();
  let target = from;
  if (Math.abs(event.velocityX) > FLING_VELOCITY)
    target = event.velocityX < 0 ? from + 1 : from - 1;
  else if (Math.abs(moved) > width.get() * PAGE_DISTANCE)
    target = moved < 0 ? from + 1 : from - 1;
  target = clamp(target, 0, last.get());
  pageX.set(
    withSpring(-target * width.get(), {
      ...PAGE_SPRING,
      velocity: event.velocityX,
    }),
  );
  if (target !== from) {
    current.set(target);
    runOnJS(settlePage)(target);
  }
}

/** A zoomed picture glides on and stops at its edges. */
function endPan(values: ViewerGestureValues, event: PanEnd): void {
  "worklet";
  const { scale, width, height } = values;
  const limitX = panLimit(values.contentWidth.get(), scale.get(), width.get());
  const limitY = panLimit(
    values.contentHeight.get(),
    scale.get(),
    height.get(),
  );
  values.offsetX.set(
    withDecay({
      velocity: event.velocityX,
      clamp: [-limitX, limitX],
      rubberBandEffect: true,
    }),
  );
  values.offsetY.set(
    withDecay({
      velocity: event.velocityY,
      clamp: [-limitY, limitY],
      rubberBandEffect: true,
    }),
  );
}

/** Far or fast enough, the picture flies away and the viewer closes. */
function endDismiss(
  values: ViewerGestureValues,
  event: PanEnd,
  close: () => void,
): void {
  "worklet";
  const { dismissY, fade, height } = values;
  const fast = Math.abs(event.velocityY) > DISMISS_VELOCITY;
  if (!fast && Math.abs(dismissY.get()) <= DISMISS_DISTANCE) {
    dismissY.set(withSpring(0, PAGE_SPRING));
    return;
  }
  const direction = (fast ? event.velocityY : dismissY.get()) < 0 ? -1 : 1;
  fade.set(withTiming(0, FADE));
  dismissY.set(
    withTiming(direction * height.get(), FADE, () => {
      runOnJS(close)();
    }),
  );
}

function panGesture(values: ViewerGestureValues, handlers: ViewerHandlers) {
  return Gesture.Pan()
    .withTestId("image-preview-pan")
    .minDistance(8)
    .averageTouches(true)
    .onStart((event) => {
      "worklet";
      startDrag(values, event);
    })
    .onUpdate((event) => {
      "worklet";
      if (values.pinching.get()) return;
      rebaseDrag(values, event);
      decideDrag(values, event);
      moveDrag(values, event);
    })
    .onEnd((event) => {
      "worklet";
      const mode = values.drag.get();
      if (mode === "page") endPage(values, event, handlers.settlePage);
      else if (mode === "pan") endPan(values, event);
      else if (mode === "dismiss") endDismiss(values, event, handlers.close);
      values.drag.set("none");
    });
}

/** Zooms into the tapped point, keeping the picture on screen; or back out. */
function doubleTapGesture(values: ViewerGestureValues) {
  const { scale, offsetX, offsetY, width, height } = values;
  return Gesture.Tap()
    .numberOfTaps(2)
    .maxDuration(250)
    .onEnd((event, success) => {
      "worklet";
      if (!success) return;
      if (scale.get() > 1.01) {
        scale.set(withTiming(1, FADE));
        offsetX.set(withTiming(0, FADE));
        offsetY.set(withTiming(0, FADE));
        return;
      }
      const focusX = event.x - width.get() / 2;
      const focusY = event.y - height.get() / 2;
      const limitX = panLimit(
        values.contentWidth.get(),
        DOUBLE_TAP_SCALE,
        width.get(),
      );
      const limitY = panLimit(
        values.contentHeight.get(),
        DOUBLE_TAP_SCALE,
        height.get(),
      );
      scale.set(withTiming(DOUBLE_TAP_SCALE, FADE));
      offsetX.set(
        withTiming(
          clamp(focusX * (1 - DOUBLE_TAP_SCALE), -limitX, limitX),
          FADE,
        ),
      );
      offsetY.set(
        withTiming(
          clamp(focusY * (1 - DOUBLE_TAP_SCALE), -limitY, limitY),
          FADE,
        ),
      );
    });
}

/**
 * The viewer's gesture: pinch and pan (page, pan a zoomed picture or swipe
 * away), double tap to zoom and single tap to toggle the bars.
 */
export function createViewerGesture(
  values: ViewerGestureValues,
  handlers: ViewerHandlers,
) {
  const singleTap = Gesture.Tap()
    .withTestId("image-preview-tap")
    .onEnd((event, success) => {
      "worklet";
      if (!success) return;
      runOnJS(handlers.toggleChrome)();
      runOnJS(handlers.tapped)(event.x, event.y);
    });
  return Gesture.Race(
    Gesture.Simultaneous(pinchGesture(values), panGesture(values, handlers)),
    Gesture.Exclusive(doubleTapGesture(values), singleTap),
  );
}
