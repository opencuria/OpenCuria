import { Gesture } from "react-native-gesture-handler";
import {
  cancelAnimation,
  withDecay,
  withTiming,
  type SharedValue,
} from "react-native-reanimated";
import { scheduleOnRN } from "react-native-worklets";
import { setPan, viewOf, type DesktopViewport } from "./desktopViewport";
import {
  clamp,
  clampPan,
  maxZoomFor,
  screenToFramebuffer,
  zoomAround,
} from "./pointerMath";
import {
  screenCancel,
  screenDown,
  screenMove,
  screenUp,
  type ScreenAction,
  type ScreenState,
  type ScreenStep,
} from "./screenGestures";

/** What the screen gesture reports to JavaScript. */
export interface ScreenHandlers {
  /** A tap on the screen: click at this framebuffer pixel. */
  onTapAt: (x: number, y: number) => void;
  /** The zoom after the fingers left the screen. */
  onZoomChange: (zoom: number) => void;
}

/** The shared values the screen gesture runs on and whether taps click. */
export interface ScreenParts {
  viewport: DesktopViewport;
  machine: SharedValue<ScreenState>;
  /** Taps click; off while Computer Use drives the desktop. */
  interactive: boolean;
}

interface Screen extends ScreenParts {
  handlers: ScreenHandlers;
}

/** Below this zoom a released pinch snaps back to the fitted view. */
const SNAP_ZOOM = 1.05;

function now(): number {
  "worklet";
  return performance.now();
}

function stopAnimations({ viewport }: Screen): void {
  "worklet";
  cancelAnimation(viewport.zoom);
  cancelAnimation(viewport.panX);
  cancelAnimation(viewport.panY);
}

function panBy({ viewport }: Screen, dx: number, dy: number): void {
  "worklet";
  const { box, zoom, pan } = viewOf(viewport);
  setPan(viewport, clampPan({ x: pan.x - dx, y: pan.y - dy }, box, zoom));
}

function zoomBy(
  { viewport }: Screen,
  action: Extract<ScreenAction, { type: "zoom" }>,
): void {
  "worklet";
  const view = viewOf(viewport);
  const next = clamp(
    view.zoom * action.scale,
    1,
    maxZoomFor(view.fb, view.box),
  );
  const pan = zoomAround(view, next, { x: action.x, y: action.y });
  viewport.zoom.set(next);
  setPan(viewport, pan);
}

function tapAt(screen: Screen, x: number, y: number): void {
  "worklet";
  if (!screen.interactive) return;
  const at = screenToFramebuffer({ x, y }, viewOf(screen.viewport));
  scheduleOnRN(screen.handlers.onTapAt, at.x, at.y);
}

/** Released while moving: the zoomed view keeps panning and slows down. */
function fling(screen: Screen, vx: number, vy: number): void {
  "worklet";
  const { viewport } = screen;
  const { box, zoom } = viewOf(viewport);
  const maxX = Math.max(0, box.width * zoom - box.width);
  const maxY = Math.max(0, box.height * zoom - box.height);
  // Velocities are finger movement in points/ms; the pan runs opposite.
  viewport.panX.set(withDecay({ velocity: -vx * 1000, clamp: [0, maxX] }));
  viewport.panY.set(withDecay({ velocity: -vy * 1000, clamp: [0, maxY] }));
  scheduleOnRN(screen.handlers.onZoomChange, zoom);
}

/** The fingers are done: an almost fitted view snaps back to the whole screen. */
function settle(screen: Screen): void {
  "worklet";
  const { viewport } = screen;
  const zoom = viewport.zoom.get();
  if (zoom >= SNAP_ZOOM) {
    scheduleOnRN(screen.handlers.onZoomChange, zoom);
    return;
  }
  const timing = { duration: 180 };
  viewport.zoom.set(withTiming(1, timing));
  viewport.panX.set(withTiming(0, timing));
  viewport.panY.set(withTiming(0, timing));
  scheduleOnRN(screen.handlers.onZoomChange, 1);
}

function applyAction(screen: Screen, action: ScreenAction): void {
  "worklet";
  switch (action.type) {
    case "stop":
      stopAnimations(screen);
      break;
    case "pan":
      panBy(screen, action.dx, action.dy);
      break;
    case "zoom":
      zoomBy(screen, action);
      break;
    case "tap":
      tapAt(screen, action.x, action.y);
      break;
    case "fling":
      fling(screen, action.vx, action.vy);
      break;
    case "settle":
      settle(screen);
      break;
  }
}

function run(screen: Screen, step: ScreenStep): void {
  "worklet";
  screen.machine.set(step.state);
  for (const action of step.actions) applyAction(screen, action);
}

/**
 * The screen's touch handling on the UI thread: taps click, one finger pans
 * a zoomed view (with momentum), two fingers zoom around their midpoint.
 */
export function screenGesture(
  parts: ScreenParts,
  handlers: ScreenHandlers,
  zoomable: boolean,
) {
  const screen: Screen = { ...parts, handlers };
  return Gesture.Manual()
    .enabled(zoomable)
    .onTouchesDown((event, manager) => {
      "worklet";
      manager.activate();
      run(
        screen,
        screenDown(screen.machine.get(), event.changedTouches, now()),
      );
    })
    .onTouchesMove((event) => {
      "worklet";
      run(screen, screenMove(screen.machine.get(), event.allTouches, now()));
    })
    .onTouchesUp((event, manager) => {
      "worklet";
      run(screen, screenUp(screen.machine.get(), event.changedTouches, now()));
      if (screen.machine.get().down.length === 0) manager.end();
    })
    .onTouchesCancelled((_event, manager) => {
      "worklet";
      run(screen, screenCancel(screen.machine.get()));
      manager.end();
    })
    .onFinalize(() => {
      "worklet";
      if (screen.machine.get().phase !== "idle")
        run(screen, screenCancel(screen.machine.get()));
    });
}
