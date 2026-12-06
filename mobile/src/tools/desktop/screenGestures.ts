/**
 * Touch recognition of the desktop screen as a pure state machine (worklets):
 * taps, pans and pinches of the remote screen. Shared rules live in
 * `desktopGestures.ts`.
 */

import {
  GESTURE,
  beyondSlop,
  distance,
  find,
  newTouches,
  smooth,
  withTouches,
  without,
  type Fingers,
  type Touch,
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

export interface ScreenState extends Fingers {
  phase: ScreenPhase;
  down: number[];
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

/** The first finger: stop running animations, tap or pan undecided. */
function firstTouch(
  state: ScreenState,
  touch: Touch,
  now: number,
): ScreenState {
  "worklet";
  return {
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
}

/** A second finger turns a touch or pan into a pinch. */
function canPinch(state: ScreenState): boolean {
  "worklet";
  return (
    (state.phase === "touch" || state.phase === "pan") &&
    state.second === -1 &&
    state.first !== -1
  );
}

function startPinch(state: ScreenState, touch: Touch): ScreenState {
  "worklet";
  return {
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

export function screenDown(
  previous: ScreenState,
  touches: readonly Touch[],
  now: number,
): ScreenStep {
  "worklet";
  let state = previous;
  const actions: ScreenAction[] = [];
  for (const touch of newTouches(previous.down, touches)) {
    state = { ...state, down: [...state.down, touch.id] };
    if (state.phase === "idle") {
      actions.push({ type: "stop" });
      state = firstTouch(state, touch, now);
    } else if (canPinch(state)) state = startPinch(state, touch);
    // More fingers do not change a pinch.
  }
  return { state, actions };
}

/** One finger left the slop circle: the view pans with it. */
function startPan(state: ScreenState, now: number): ScreenStep {
  "worklet";
  const step = beyondSlop(state.x1 - state.startX, state.y1 - state.startY);
  if (step.dx === 0 && step.dy === 0) return { state, actions: [] };
  return {
    state: {
      ...state,
      phase: "pan",
      lastX: state.x1,
      lastY: state.y1,
      lastAt: now,
    },
    actions: [{ type: "pan", dx: step.dx, dy: step.dy }],
  };
}

/** The view follows a panning finger; its velocity is kept for a fling. */
function keepPanning(state: ScreenState, now: number): ScreenStep {
  "worklet";
  const dx = state.x1 - state.lastX;
  const dy = state.y1 - state.lastY;
  if (dx === 0 && dy === 0) return { state, actions: [] };
  const dt = now - state.lastAt;
  return {
    state: {
      ...state,
      lastX: state.x1,
      lastY: state.y1,
      lastAt: now,
      vx: smooth(state.vx, dx, dt),
      vy: smooth(state.vy, dy, dt),
    },
    actions: [{ type: "pan", dx, dy }],
  };
}

/** Two fingers pan with their midpoint and zoom by their spread. */
function pinchMove(state: ScreenState, now: number): ScreenStep {
  "worklet";
  const midX = (state.x1 + state.x2) / 2;
  const midY = (state.y1 + state.y2) / 2;
  const span = distance(state.x1, state.y1, state.x2, state.y2);
  const dx = midX - state.lastX;
  const dy = midY - state.lastY;
  const actions: ScreenAction[] = [];
  if (dx !== 0 || dy !== 0) actions.push({ type: "pan", dx, dy });
  if (span > 0 && state.span > 0 && span !== state.span)
    actions.push({ type: "zoom", scale: span / state.span, x: midX, y: midY });
  return {
    state: { ...state, lastX: midX, lastY: midY, span, lastAt: now },
    actions,
  };
}

export function screenMove(
  previous: ScreenState,
  touches: readonly Touch[],
  now: number,
): ScreenStep {
  "worklet";
  const state = withTouches(previous, touches);
  switch (state.phase) {
    case "touch":
      return startPan(state, now);
    case "pan":
      return keepPanning(state, now);
    case "pinch":
      return pinchMove(state, now);
    default:
      return { state, actions: [] };
  }
}

/** A lifted touch taps when it was short. */
function releaseTouch(state: ScreenState, now: number): ScreenStep {
  "worklet";
  const actions: ScreenAction[] =
    now - state.startAt <= GESTURE.tapMs
      ? [{ type: "tap", x: state.startX, y: state.startY }]
      : [];
  return { state: { ...state, phase: "idle", first: -1 }, actions };
}

/** A pan released while moving keeps its momentum, else it settles. */
function releasePan(state: ScreenState, now: number): ScreenStep {
  "worklet";
  const speed = Math.hypot(state.vx, state.vy);
  const fling =
    now - state.lastAt <= GESTURE.flingMs && speed >= GESTURE.flingSpeed;
  return {
    state: { ...state, phase: "idle", first: -1 },
    actions: [
      fling
        ? { type: "fling", vx: state.vx, vy: state.vy }
        : { type: "settle" },
    ],
  };
}

/** A pinch settles; the remaining finger keeps panning without a jump. */
function releasePinch(
  state: ScreenState,
  lifted: { first: boolean; second: boolean },
  now: number,
): ScreenStep {
  "worklet";
  const actions: ScreenAction[] = [{ type: "settle" }];
  if (lifted.first && lifted.second)
    return {
      state: { ...state, phase: "idle", first: -1, second: -1 },
      actions,
    };
  const restX = lifted.first ? state.x2 : state.x1;
  const restY = lifted.first ? state.y2 : state.y1;
  return {
    state: {
      ...state,
      phase: "pan",
      first: lifted.first ? state.second : state.first,
      second: -1,
      x1: restX,
      y1: restY,
      lastX: restX,
      lastY: restY,
      lastAt: now,
      vx: 0,
      vy: 0,
    },
    actions,
  };
}

function releaseBy(
  state: ScreenState,
  touches: readonly Touch[],
  now: number,
): ScreenStep {
  "worklet";
  const lifted = {
    first: find(touches, state.first) !== null,
    second: find(touches, state.second) !== null,
  };
  if (state.phase === "touch" && lifted.first) return releaseTouch(state, now);
  if (state.phase === "pan" && lifted.first) return releasePan(state, now);
  if (state.phase === "pinch" && (lifted.first || lifted.second))
    return releasePinch(state, lifted, now);
  return { state, actions: [] };
}

export function screenUp(
  previous: ScreenState,
  touches: readonly Touch[],
  now: number,
): ScreenStep {
  "worklet";
  const step = releaseBy(
    { ...previous, down: without(previous.down, touches) },
    touches,
    now,
  );
  const { state } = step;
  if (state.down.length === 0 && state.phase !== "idle") {
    const moving = state.phase === "pan" || state.phase === "pinch";
    return {
      state: { ...state, phase: "idle", first: -1, second: -1 },
      actions: moving ? [...step.actions, { type: "settle" }] : step.actions,
    };
  }
  return step;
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
