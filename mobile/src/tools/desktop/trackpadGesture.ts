import { Gesture } from "react-native-gesture-handler";
import { withTiming, type SharedValue } from "react-native-reanimated";
import { scheduleOnRN } from "react-native-worklets";
import { gestureThresholdHaptic, lightTapHaptic } from "../../platform/haptics";
import {
  trackpadCancel,
  trackpadDown,
  trackpadMove,
  trackpadUp,
  trackpadWake,
  type TrackpadAction,
  type TrackpadState,
  type TrackpadStep,
} from "./desktopGestures";
import {
  pointerOf,
  setPan,
  viewOf,
  type DesktopViewport,
} from "./desktopViewport";
import { followPointer, movePointer } from "./pointerMath";

export type MouseButton = "left" | "right";

/** What the trackpad reports to JavaScript. */
export interface TrackpadHandlers {
  /** The pointer moved to this framebuffer pixel. */
  onMove: (x: number, y: number) => void;
  onClick: (button: MouseButton) => void;
  /** Press or release the left button (double tap or hold, then drag). */
  onButton: (down: boolean) => void;
  /** Scroll by pixel deltas (natural direction, like iOS). */
  onScroll: (deltaX: number, deltaY: number) => void;
  /** A finger touched the idle pad. */
  onTouch: () => void;
}

/** The shared values the trackpad gesture runs on (UI thread). */
export interface TrackpadParts {
  viewport: DesktopViewport;
  machine: SharedValue<TrackpadState>;
  /** The pending wake-up timer (-1: none). */
  timer: SharedValue<number>;
  /** 0 idle, 1 touched, 2 left button held. */
  pressed: SharedValue<number>;
}

interface Trackpad extends TrackpadParts {
  handlers: TrackpadHandlers;
}

const SCROLL_GAIN = 2.2;

function now(): number {
  "worklet";
  return performance.now();
}

/** The native cursor follows a finger stroke; a zoomed view follows it. */
function moveBy(
  { viewport, handlers }: Trackpad,
  action: Extract<TrackpadAction, { type: "move" }>,
): void {
  "worklet";
  const view = viewOf(viewport);
  const next = movePointer(
    pointerOf(viewport),
    { delta: { x: action.dx, y: action.dy }, speed: action.speed },
    view,
  );
  viewport.pointerX.set(next.x);
  viewport.pointerY.set(next.y);
  setPan(viewport, followPointer(next, view));
  scheduleOnRN(handlers.onMove, next.x, next.y);
}

function applyAction(pad: Trackpad, action: TrackpadAction): void {
  "worklet";
  const { handlers } = pad;
  switch (action.type) {
    case "move":
      moveBy(pad, action);
      break;
    case "scroll":
      scheduleOnRN(
        handlers.onScroll,
        -action.dx * SCROLL_GAIN,
        -action.dy * SCROLL_GAIN,
      );
      break;
    case "click":
      scheduleOnRN(handlers.onClick, action.button);
      break;
    case "button":
      scheduleOnRN(handlers.onButton, action.down);
      break;
    case "haptic":
      scheduleOnRN(
        action.kind === "grab" ? gestureThresholdHaptic : lightTapHaptic,
      );
      break;
  }
}

/** The pad's border shows touched (1) and dragging (2). */
function pressedLevel(phase: TrackpadState["phase"]): number {
  "worklet";
  if (phase === "press" || phase === "drag") return 2;
  return phase === "idle" ? 0 : 1;
}

function apply(pad: Trackpad, step: TrackpadStep): void {
  "worklet";
  const before = pad.machine.get().phase;
  pad.machine.set(step.state);
  for (const action of step.actions) applyAction(pad, action);
  const phase = step.state.phase;
  if (phase === before) return;
  if (before === "idle") scheduleOnRN(pad.handlers.onTouch);
  const target = pressedLevel(phase);
  pad.pressed.set(withTiming(target, { duration: target ? 100 : 180 }));
}

/** Applies a step and schedules the wake-up it asks for. */
function run(pad: Trackpad, step: TrackpadStep): void {
  "worklet";
  apply(pad, step);
  if (step.wakeIn < 0) return;
  const pending = pad.timer.get();
  if (pending >= 0) clearTimeout(pending);
  const sequence = step.state.sequence;
  pad.timer.set(
    setTimeout(() => {
      pad.timer.set(-1);
      apply(pad, trackpadWake(pad.machine.get(), sequence, now()));
    }, step.wakeIn),
  );
}

/**
 * The trackpad's touch handling on the UI thread: raw touches go through the
 * `desktopGestures` state machine and its actions move the native cursor or
 * reach JavaScript.
 */
export function trackpadGesture(
  parts: TrackpadParts,
  handlers: TrackpadHandlers,
  enabled: boolean,
) {
  const pad: Trackpad = { ...parts, handlers };
  return Gesture.Manual()
    .enabled(enabled)
    .onTouchesDown((event, manager) => {
      "worklet";
      manager.activate();
      run(pad, trackpadDown(pad.machine.get(), event.changedTouches, now()));
    })
    .onTouchesMove((event) => {
      "worklet";
      run(pad, trackpadMove(pad.machine.get(), event.allTouches, now()));
    })
    .onTouchesUp((event, manager) => {
      "worklet";
      run(pad, trackpadUp(pad.machine.get(), event.changedTouches, now()));
      if (pad.machine.get().down.length === 0) manager.end();
    })
    .onTouchesCancelled((_event, manager) => {
      "worklet";
      run(pad, trackpadCancel(pad.machine.get()));
      manager.end();
    })
    .onFinalize(() => {
      "worklet";
      // Ended from outside (disabled, view hidden): never keep a button down.
      if (pad.machine.get().phase !== "idle")
        run(pad, trackpadCancel(pad.machine.get()));
    });
}
