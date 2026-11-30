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
export enum Drag {
  None,
  /** Moving, direction not yet known. */
  Undecided,
  Page,
  Pan,
  Dismiss,
}
/** Furthest a picture of `content` points, scaled by `scale`, may move in `view`. */
export function panLimit(content: number, scale: number, view: number): number {
  "worklet";
  return Math.max(0, (content * scale - view) / 2);
}
export function clamp(value: number, min: number, max: number): number {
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
export interface GestureStart {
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

/**
 * The viewer's gesture: pinch and pan (page, pan a zoomed picture or swipe
 * away), double tap to zoom and single tap to toggle the bars.
 */
export function createViewerGesture(
  values: ViewerGestureValues,
  {
    close,
    settlePage,
    tapped,
    toggleChrome,
  }: {
    close: () => void;
    settlePage: (position: number) => void;
    tapped: (x: number, y: number) => void;
    toggleChrome: () => void;
  },
) {
  const {
    contentHeight,
    contentWidth,
    current,
    dismissY,
    drag,
    fade,
    height,
    last,
    offsetX,
    offsetY,
    pageX,
    pinching,
    rebase,
    scale,
    start,
    width,
  } = values;
  const settleZoom = () => {
    "worklet";
    const target = clamp(scale.value, 1, MAX_SCALE);
    const ratio = target / scale.value;
    const limitX = panLimit(contentWidth.value, target, width.value);
    const limitY = panLimit(contentHeight.value, target, height.value);
    scale.value = withTiming(target, FADE);
    offsetX.value = withTiming(
      target === 1 ? 0 : clamp(offsetX.value * ratio, -limitX, limitX),
      FADE,
    );
    offsetY.value = withTiming(
      target === 1 ? 0 : clamp(offsetY.value * ratio, -limitY, limitY),
      FADE,
    );
  };
  const pinch = Gesture.Pinch()
    .onStart((event) => {
      "worklet";
      pinching.value = true;
      rebase.value = true;
      cancelAnimation(scale);
      cancelAnimation(offsetX);
      cancelAnimation(offsetY);
      start.value = {
        ...start.value,
        x: offsetX.value,
        y: offsetY.value,
        scale: scale.value,
        focalX: event.focalX - width.value / 2,
        focalY: event.focalY - height.value / 2,
      };
    })
    .onUpdate((event) => {
      "worklet";
      const origin = start.value;
      const next = clamp(origin.scale * event.scale, 0.5, MAX_SCALE * 1.5);
      const ratio = next / origin.scale;
      // The point first pinched stays beneath the fingers as they move.
      offsetX.value =
        event.focalX - width.value / 2 - (origin.focalX - origin.x) * ratio;
      offsetY.value =
        event.focalY - height.value / 2 - (origin.focalY - origin.y) * ratio;
      scale.value = next;
    })
    .onEnd(() => {
      "worklet";
      settleZoom();
    })
    .onFinalize(() => {
      "worklet";
      pinching.value = false;
    });

  const pan = Gesture.Pan()
    .withTestId("image-preview-pan")
    .minDistance(8)
    .averageTouches(true)
    .onStart((event) => {
      "worklet";
      rebase.value = false;
      if (pinching.value) drag.value = Drag.None;
      else if (scale.value > 1.01) {
        drag.value = Drag.Pan;
        cancelAnimation(offsetX);
        cancelAnimation(offsetY);
      } else drag.value = Drag.Undecided;
      start.value = {
        ...start.value,
        page: pageX.value,
        x: offsetX.value - event.translationX,
        y: offsetY.value - event.translationY,
      };
    })
    .onUpdate((event) => {
      "worklet";
      if (pinching.value) return;
      if (rebase.value) {
        // A pinch moved the picture; continue from where it left it.
        rebase.value = false;
        if (scale.value > 1.01) drag.value = Drag.Pan;
        start.value = {
          ...start.value,
          x: offsetX.value - event.translationX,
          y: offsetY.value - event.translationY,
        };
      }
      if (drag.value === Drag.Undecided) {
        // Android starts without movement; the first move picks the axis.
        const dx = Math.abs(event.translationX);
        const dy = Math.abs(event.translationY);
        if (dx < 2 && dy < 2) return;
        drag.value = dx >= dy ? Drag.Page : Drag.Dismiss;
        // A vertical swipe leaves a settling page alone.
        if (drag.value === Drag.Page) {
          cancelAnimation(pageX);
          start.value = { ...start.value, page: pageX.value };
        }
      }
      if (drag.value === Drag.Page) {
        pageX.value = resist(
          start.value.page + event.translationX,
          -last.value * width.value,
          0,
        );
      } else if (drag.value === Drag.Pan) {
        const limitX = panLimit(contentWidth.value, scale.value, width.value);
        const limitY = panLimit(contentHeight.value, scale.value, height.value);
        offsetX.value = resist(
          start.value.x + event.translationX,
          -limitX,
          limitX,
        );
        offsetY.value = resist(
          start.value.y + event.translationY,
          -limitY,
          limitY,
        );
      } else if (drag.value === Drag.Dismiss) {
        dismissY.value = event.translationY;
      }
    })
    .onEnd((event) => {
      "worklet";
      if (drag.value === Drag.Page) {
        const from = current.value;
        const moved = pageX.value + from * width.value;
        let target = from;
        if (Math.abs(event.velocityX) > FLING_VELOCITY)
          target = event.velocityX < 0 ? from + 1 : from - 1;
        else if (Math.abs(moved) > width.value * PAGE_DISTANCE)
          target = moved < 0 ? from + 1 : from - 1;
        target = clamp(target, 0, last.value);
        pageX.value = withSpring(-target * width.value, {
          ...PAGE_SPRING,
          velocity: event.velocityX,
        });
        if (target !== from) {
          current.value = target;
          runOnJS(settlePage)(target);
        }
      } else if (drag.value === Drag.Pan) {
        const limitX = panLimit(contentWidth.value, scale.value, width.value);
        const limitY = panLimit(contentHeight.value, scale.value, height.value);
        offsetX.value = withDecay({
          velocity: event.velocityX,
          clamp: [-limitX, limitX],
          rubberBandEffect: true,
        });
        offsetY.value = withDecay({
          velocity: event.velocityY,
          clamp: [-limitY, limitY],
          rubberBandEffect: true,
        });
      } else if (drag.value === Drag.Dismiss) {
        const away =
          Math.abs(dismissY.value) > DISMISS_DISTANCE ||
          Math.abs(event.velocityY) > DISMISS_VELOCITY;
        if (away) {
          const direction =
            (Math.abs(event.velocityY) > DISMISS_VELOCITY
              ? event.velocityY
              : dismissY.value) < 0
              ? -1
              : 1;
          fade.value = withTiming(0, FADE);
          dismissY.value = withTiming(direction * height.value, FADE, () =>
            runOnJS(close)(),
          );
        } else {
          dismissY.value = withSpring(0, PAGE_SPRING);
        }
      }
      drag.value = Drag.None;
    });

  const doubleTap = Gesture.Tap()
    .numberOfTaps(2)
    .maxDuration(250)
    .onEnd((event, success) => {
      "worklet";
      if (!success) return;
      if (scale.value > 1.01) {
        scale.value = withTiming(1, FADE);
        offsetX.value = withTiming(0, FADE);
        offsetY.value = withTiming(0, FADE);
        return;
      }
      // Zoom into the tapped point, keeping the picture on screen.
      const focusX = event.x - width.value / 2;
      const focusY = event.y - height.value / 2;
      const limitX = panLimit(
        contentWidth.value,
        DOUBLE_TAP_SCALE,
        width.value,
      );
      const limitY = panLimit(
        contentHeight.value,
        DOUBLE_TAP_SCALE,
        height.value,
      );
      scale.value = withTiming(DOUBLE_TAP_SCALE, FADE);
      offsetX.value = withTiming(
        clamp(focusX * (1 - DOUBLE_TAP_SCALE), -limitX, limitX),
        FADE,
      );
      offsetY.value = withTiming(
        clamp(focusY * (1 - DOUBLE_TAP_SCALE), -limitY, limitY),
        FADE,
      );
    });
  const singleTap = Gesture.Tap()
    .withTestId("image-preview-tap")
    .onEnd((event, success) => {
      "worklet";
      if (!success) return;
      runOnJS(toggleChrome)();
      runOnJS(tapped)(event.x, event.y);
    });

  return Gesture.Race(
    Gesture.Simultaneous(pinch, pan),
    Gesture.Exclusive(doubleTap, singleTap),
  );
}
