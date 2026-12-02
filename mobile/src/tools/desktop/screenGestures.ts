/**
 * Touch recognition of the desktop screen as a pure state machine (worklets):
 * taps, pans and pinches of the remote screen. Shared rules live in
 * `desktopGestures.ts`.
 */

import {
  GESTURE,
  Touch,
  beyondSlop,
  distance,
  find,
  smooth,
  without,
} from "./desktopGestures";

type ScreenPhase =
  /** No finger on the screen. */
  | "idle"
  /** One finger, undecided: tap or pan. */
  | "touch"
  /** One finger pans the zoomed view. */
  | "pan"
  /** Two fingers zoom around their midpoint and pan with it. */
  | "pinch";

export interface ScreenState {
  phase: ScreenPhase;
  down: number[];
  first: number;
  second: number;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  startX: number;
  startY: number;
  startAt: number;
  /** Reference point (finger or midpoint) when last applied. */
  lastX: number;
  lastY: number;
  /** Finger distance when last applied. */
  span: number;
  lastAt: number;
  /** Smoothed velocity of the reference point in points/ms. */
  vx: number;
  vy: number;
}

/** @internal Exported for its tests. */
export type ScreenAction =
  /** Stop running view animations: a finger took over. */
  | { type: "stop" }
  /** A tap at a point of the screen box. */
  | { type: "tap"; x: number; y: number }
  /** The content follows the fingers by this delta. */
  | { type: "pan"; dx: number; dy: number }
  /** Scale the content by this factor around a point of the box. */
  | { type: "zoom"; scale: number; x: number; y: number }
  /** Released while moving: keep panning with this velocity (points/ms). */
  | { type: "fling"; vx: number; vy: number }
  /** The fingers are done changing the view. */
  | { type: "settle" };

export interface ScreenStep {
  state: ScreenState;
  actions: ScreenAction[];
}

export function screenIdle(): ScreenState {
  "worklet";
  return {
    phase: "idle",
    down: [],
    first: -1,
    second: -1,
    x1: 0,
    y1: 0,
    x2: 0,
    y2: 0,
    startX: 0,
    startY: 0,
    startAt: 0,
    lastX: 0,
    lastY: 0,
    span: 0,
    lastAt: 0,
    vx: 0,
    vy: 0,
  };
}

export function screenDown(
  previous: ScreenState,
  touches: readonly Touch[],
  now: number,
): ScreenStep {
  "worklet";
  let state: ScreenState = { ...previous, down: previous.down.slice() };
  const actions: ScreenAction[] = [];
  for (const touch of touches) {
    if (state.down.indexOf(touch.id) !== -1) continue;
    state.down.push(touch.id);
    if (state.phase === "idle") {
      actions.push({ type: "stop" });
      state = {
        ...state,
        phase: "touch",
        first: touch.id,
        second: -1,
        x1: touch.x,
        y1: touch.y,
        startX: touch.x,
        startY: touch.y,
        startAt: now,
        lastX: touch.x,
        lastY: touch.y,
        lastAt: now,
        vx: 0,
        vy: 0,
      };
    } else if (
      (state.phase === "touch" || state.phase === "pan") &&
      state.second === -1 &&
      state.first !== -1
    ) {
      state = {
        ...state,
        phase: "pinch",
        second: touch.id,
        x2: touch.x,
        y2: touch.y,
        lastX: (state.x1 + touch.x) / 2,
        lastY: (state.y1 + touch.y) / 2,
        span: distance(state.x1, state.y1, touch.x, touch.y),
      };
    }
    // More fingers do not change a pinch.
  }
  return { state, actions };
}

export function screenMove(
  previous: ScreenState,
  touches: readonly Touch[],
  now: number,
): ScreenStep {
  "worklet";
  const actions: ScreenAction[] = [];
  const first = find(touches, previous.first);
  const second = find(touches, previous.second);
  let state: ScreenState = {
    ...previous,
    x1: first ? first.x : previous.x1,
    y1: first ? first.y : previous.y1,
    x2: second ? second.x : previous.x2,
    y2: second ? second.y : previous.y2,
  };
  if (state.phase === "touch") {
    const step = beyondSlop(state.x1 - state.startX, state.y1 - state.startY);
    if (step.dx !== 0 || step.dy !== 0) {
      state = {
        ...state,
        phase: "pan",
        lastX: state.x1,
        lastY: state.y1,
        lastAt: now,
      };
      actions.push({ type: "pan", dx: step.dx, dy: step.dy });
    }
  } else if (state.phase === "pan") {
    const dx = state.x1 - state.lastX;
    const dy = state.y1 - state.lastY;
    if (dx !== 0 || dy !== 0) {
      const dt = now - state.lastAt;
      state = {
        ...state,
        lastX: state.x1,
        lastY: state.y1,
        lastAt: now,
        vx: smooth(state.vx, dx, dt),
        vy: smooth(state.vy, dy, dt),
      };
      actions.push({ type: "pan", dx, dy });
    }
  } else if (state.phase === "pinch") {
    const midX = (state.x1 + state.x2) / 2;
    const midY = (state.y1 + state.y2) / 2;
    const span = distance(state.x1, state.y1, state.x2, state.y2);
    const dx = midX - state.lastX;
    const dy = midY - state.lastY;
    if (dx !== 0 || dy !== 0) actions.push({ type: "pan", dx, dy });
    if (span > 0 && state.span > 0 && span !== state.span)
      actions.push({
        type: "zoom",
        scale: span / state.span,
        x: midX,
        y: midY,
      });
    state = { ...state, lastX: midX, lastY: midY, span, lastAt: now };
  }
  return { state, actions };
}

export function screenUp(
  previous: ScreenState,
  touches: readonly Touch[],
  now: number,
): ScreenStep {
  "worklet";
  const actions: ScreenAction[] = [];
  let state: ScreenState = {
    ...previous,
    down: without(previous.down, touches),
  };
  const firstUp = find(touches, state.first) !== null;
  const secondUp = find(touches, state.second) !== null;
  if (state.phase === "touch" && firstUp) {
    if (now - state.startAt <= GESTURE.tapMs)
      actions.push({ type: "tap", x: state.startX, y: state.startY });
    state = { ...state, phase: "idle", first: -1 };
  } else if (state.phase === "pan" && firstUp) {
    const speed = Math.hypot(state.vx, state.vy);
    if (now - state.lastAt <= GESTURE.flingMs && speed >= GESTURE.flingSpeed)
      actions.push({ type: "fling", vx: state.vx, vy: state.vy });
    else actions.push({ type: "settle" });
    state = { ...state, phase: "idle", first: -1 };
  } else if (state.phase === "pinch" && (firstUp || secondUp)) {
    actions.push({ type: "settle" });
    // The remaining finger keeps panning without a jump.
    const rest = firstUp ? state.second : state.first;
    const restX = firstUp ? state.x2 : state.x1;
    const restY = firstUp ? state.y2 : state.y1;
    state =
      firstUp && secondUp
        ? { ...state, phase: "idle", first: -1, second: -1 }
        : {
            ...state,
            phase: "pan",
            first: rest,
            second: -1,
            x1: restX,
            y1: restY,
            lastX: restX,
            lastY: restY,
            lastAt: now,
            vx: 0,
            vy: 0,
          };
  }
  if (state.down.length === 0 && state.phase !== "idle") {
    if (state.phase === "pan" || state.phase === "pinch")
      actions.push({ type: "settle" });
    state = { ...state, phase: "idle", first: -1, second: -1 };
  }
  return { state, actions };
}

export function screenCancel(previous: ScreenState): ScreenStep {
  "worklet";
  return {
    state: screenIdle(),
    actions:
      previous.phase === "pan" || previous.phase === "pinch"
        ? [{ type: "settle" }]
        : [],
  };
}
