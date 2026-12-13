/**
 * Touch gesture recognition of the desktop panel as pure state machines: the
 * trackpad (here) and the screen (`screenGestures.ts`) feed raw touches in
 * and run the actions that come out. All functions are worklets, so recognition, the native cursor and the
 * zoomed view run on the UI thread without waiting for JavaScript.
 *
 * Every trackpad touch is exactly one thing, decided by time and distance:
 * - tap: lifted quickly inside the slop circle → left click on release;
 * - move: leaving the slop circle → the pointer moves; it never clicks or
 *   grabs afterwards, and inside the circle the pointer stays put;
 * - hold: resting inside the circle → left button down, then drags;
 * - double tap: a touch right after a tap, next to it, presses the left
 *   button at once; lifted quickly it completes a double click, moved or
 *   held it drags.
 * Two fingers tapped together right-click, moved together they scroll.
 */

export interface Touch {
  id: number;
  x: number;
  y: number;
}

/** Thresholds in points and milliseconds. */
export const GESTURE = Object.freeze({
  /** A finger may drift this far and still tap or hold. */
  slop: 6,
  /** Longest touch that still counts as a tap. */
  tapMs: 200,
  /** Resting this long without moving grabs (left button down). */
  holdMs: 550,
  /** A touch this soon after a tap... */
  doubleTapMs: 280,
  /** ...and this close to it is the second touch of a double tap. */
  doubleTapSlop: 40,
  /** Holding a double tap's second touch this long confirms the grab. */
  grabMs: 300,
  /** Two fingers landing this close in time can right-click... */
  twoFingerJoinMs: 150,
  /** ...when both are lifted again within this time. */
  twoFingerTapMs: 320,
  /** A release this soon after the last movement keeps its momentum. */
  flingMs: 60,
  /** Slowest release (points/ms) that still flings the view. */
  flingSpeed: 0.15,
});

export function distance(
  ax: number,
  ay: number,
  bx: number,
  by: number,
): number {
  "worklet";
  return Math.hypot(ax - bx, ay - by);
}

/**
 * Exponentially smoothed rate over ~40 ms, so single jittery samples do not
 * swing pointer acceleration or fling speed.
 */
export function smooth(current: number, delta: number, dt: number): number {
  "worklet";
  if (dt <= 0) return current;
  const alpha = 1 - Math.exp(-dt / 40);
  return current + (delta / dt - current) * alpha;
}

/** The part of a displacement beyond the slop circle (no jump on start). */
export function beyondSlop(dx: number, dy: number): { dx: number; dy: number } {
  "worklet";
  const length = Math.hypot(dx, dy);
  if (length <= GESTURE.slop) return { dx: 0, dy: 0 };
  const share = (length - GESTURE.slop) / length;
  return { dx: dx * share, dy: dy * share };
}

export function find(touches: readonly Touch[], id: number): Touch | null {
  "worklet";
  for (const touch of touches) if (touch.id === id) return touch;
  return null;
}

export function without(
  ids: readonly number[],
  touches: readonly Touch[],
): number[] {
  "worklet";
  return ids.filter((id) => find(touches, id) === null);
}

/** The two fingers a gesture follows and where they are. */
export interface Fingers {
  /** The fingers the gesture follows (-1: none). */
  first: number;
  second: number;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

/** `state` with its fingers at their positions among `touches`. */
export function withTouches<S extends Fingers>(
  state: S,
  touches: readonly Touch[],
): S {
  "worklet";
  const first = find(touches, state.first);
  const second = find(touches, state.second);
  return {
    ...state,
    x1: first ? first.x : state.x1,
    y1: first ? first.y : state.y1,
    x2: second ? second.x : state.x2,
    y2: second ? second.y : state.y2,
  };
}

/** The touches among `touches` that are not down yet. */
export function newTouches(
  down: readonly number[],
  touches: readonly Touch[],
): Touch[] {
  "worklet";
  return touches.filter((touch) => !down.includes(touch.id));
}

// --- Trackpad ---

type TrackpadPhase =
  /** No finger on the pad. */
  | "idle"
  /** One finger, undecided: tap, hold or move. */
  | "touch"
  /** Second touch of a double tap: left button down, undecided. */
  | "press"
  /** The pointer follows the finger. */
  | "move"
  /** Left button down; the pointer follows the finger. */
  | "drag"
  /** Two fingers, undecided: right-click or scroll. */
  | "twoFingers"
  | "scroll"
  /** Done; waits until every finger has left the pad. */
  | "spent";

export interface TrackpadState extends Fingers {
  phase: TrackpadPhase;
  /** Every finger on the pad. */
  down: number[];
  /** Where the reference point (finger or two-finger midpoint) started... */
  startX: number;
  startY: number;
  /** ...and where it was last applied. */
  lastX: number;
  lastY: number;
  /** Distance between two fingers when they landed. */
  span: number;
  startAt: number;
  lastAt: number;
  /** Smoothed finger speed in points/ms, for pointer acceleration. */
  speed: number;
  /** Two fingers landed together and stayed put: a right-click candidate. */
  together: boolean;
  /** The last tap, for double taps. */
  tapAt: number;
  tapX: number;
  tapY: number;
  /** Bumped by every first touch, so stale wake-ups are ignored. */
  sequence: number;
}

export type TrackpadAction =
  | { type: "move"; dx: number; dy: number; speed: number }
  | { type: "scroll"; dx: number; dy: number }
  | { type: "click"; button: "left" | "right" }
  | { type: "button"; down: boolean }
  | { type: "haptic"; kind: "click" | "grab" };

export interface TrackpadStep {
  state: TrackpadState;
  actions: TrackpadAction[];
  /** Call `trackpadWake` after this many milliseconds (-1: no call). */
  wakeIn: number;
}

export function trackpadIdle(): TrackpadState {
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
    lastX: 0,
    lastY: 0,
    span: 0,
    startAt: 0,
    lastAt: 0,
    speed: 0,
    together: false,
    tapAt: -Infinity,
    tapX: 0,
    tapY: 0,
    sequence: 0,
  };
}

/** Back to idle once no finger is left, else wait for the rest to lift. */
function settled(state: TrackpadState): TrackpadState {
  "worklet";
  if (state.down.length > 0) return { ...state, phase: "spent" };
  return { ...state, phase: "idle", first: -1, second: -1 };
}

/** The first finger: a touch, or the second touch of a double tap. */
function firstTouch(state: TrackpadState, touch: Touch, now: number) {
  "worklet";
  const doubleTap =
    now - state.tapAt <= GESTURE.doubleTapMs &&
    distance(touch.x, touch.y, state.tapX, state.tapY) <= GESTURE.doubleTapSlop;
  const next: TrackpadState = {
    ...state,
    phase: doubleTap ? "press" : "touch",
    first: touch.id,
    second: -1,
    x1: touch.x,
    y1: touch.y,
    startX: touch.x,
    startY: touch.y,
    lastX: touch.x,
    lastY: touch.y,
    startAt: now,
    lastAt: now,
    speed: 0,
    together: false,
    sequence: state.sequence + 1,
  };
  const actions: TrackpadAction[] = doubleTap
    ? [{ type: "button", down: true }]
    : [];
  return {
    state: next,
    actions,
    wakeIn: doubleTap ? GESTURE.grabMs : GESTURE.holdMs,
  };
}

/** A second finger: right-click or scroll, never a hold any more. */
function secondFinger(
  state: TrackpadState,
  touch: Touch,
  now: number,
): TrackpadState {
  "worklet";
  const midX = (state.x1 + touch.x) / 2;
  const midY = (state.y1 + touch.y) / 2;
  return {
    ...state,
    phase: "twoFingers",
    second: touch.id,
    x2: touch.x,
    y2: touch.y,
    startX: midX,
    startY: midY,
    lastX: midX,
    lastY: midY,
    span: distance(state.x1, state.y1, touch.x, touch.y),
    together:
      state.phase === "touch" && now - state.startAt <= GESTURE.twoFingerJoinMs,
  };
}

/** One more finger on the pad; while the button is held it is ignored. */
function addFinger(
  state: TrackpadState,
  touch: Touch,
  now: number,
): TrackpadState {
  "worklet";
  switch (state.phase) {
    case "touch":
    case "move":
      return secondFinger(state, touch, now);
    case "twoFingers":
    case "scroll":
      return { ...state, phase: "spent" };
    default:
      return state;
  }
}

export function trackpadDown(
  previous: TrackpadState,
  touches: readonly Touch[],
  now: number,
): TrackpadStep {
  "worklet";
  let step: TrackpadStep = { state: previous, actions: [], wakeIn: -1 };
  for (const touch of newTouches(previous.down, touches)) {
    const state = { ...step.state, down: [...step.state.down, touch.id] };
    if (state.phase === "idle") {
      const first = firstTouch(state, touch, now);
      step = { ...first, actions: [...step.actions, ...first.actions] };
    } else step = { ...step, state: addFinger(state, touch, now) };
  }
  return step;
}

type TrackpadMove = Pick<TrackpadStep, "state" | "actions">;

/** One finger left the slop circle: it moves, or drags a double tap's press. */
function startMoving(state: TrackpadState, now: number): TrackpadMove {
  "worklet";
  const step = beyondSlop(state.x1 - state.startX, state.y1 - state.startY);
  if (step.dx === 0 && step.dy === 0) return { state, actions: [] };
  const press = state.phase === "press";
  const actions: TrackpadAction[] = press
    ? [{ type: "haptic", kind: "grab" }]
    : [];
  actions.push({ type: "move", dx: step.dx, dy: step.dy, speed: 0 });
  return {
    state: {
      ...state,
      phase: press ? "drag" : "move",
      lastX: state.x1,
      lastY: state.y1,
      lastAt: now,
      tapAt: -Infinity,
    },
    actions,
  };
}

/** The pointer follows a moving (or dragging) finger with acceleration. */
function keepMoving(state: TrackpadState, now: number): TrackpadMove {
  "worklet";
  const dx = state.x1 - state.lastX;
  const dy = state.y1 - state.lastY;
  if (dx === 0 && dy === 0) return { state, actions: [] };
  const speed = smooth(state.speed, Math.hypot(dx, dy), now - state.lastAt);
  return {
    state: { ...state, lastX: state.x1, lastY: state.y1, lastAt: now, speed },
    actions: [{ type: "move", dx, dy, speed }],
  };
}

/** Two fingers that moved together start scrolling; pinched, they never tap. */
function twoFingerMove(state: TrackpadState): TrackpadMove {
  "worklet";
  const midX = (state.x1 + state.x2) / 2;
  const midY = (state.y1 + state.y2) / 2;
  const step = beyondSlop(midX - state.startX, midY - state.startY);
  if (step.dx !== 0 || step.dy !== 0)
    return {
      state: {
        ...state,
        phase: "scroll",
        lastX: midX,
        lastY: midY,
        together: false,
      },
      actions: [{ type: "scroll", dx: step.dx, dy: step.dy }],
    };
  const spread = Math.abs(
    distance(state.x1, state.y1, state.x2, state.y2) - state.span,
  );
  // Fingers pinching apart or together: not a tap.
  if (spread > GESTURE.slop * 2)
    return { state: { ...state, together: false }, actions: [] };
  return { state, actions: [] };
}

/** Two fingers scroll by their midpoint's movement. */
function scrollMove(state: TrackpadState): TrackpadMove {
  "worklet";
  const midX = (state.x1 + state.x2) / 2;
  const midY = (state.y1 + state.y2) / 2;
  const dx = midX - state.lastX;
  const dy = midY - state.lastY;
  if (dx === 0 && dy === 0) return { state, actions: [] };
  return {
    state: { ...state, lastX: midX, lastY: midY },
    actions: [{ type: "scroll", dx, dy }],
  };
}

function trackpadMoveBy(state: TrackpadState, now: number): TrackpadMove {
  "worklet";
  switch (state.phase) {
    case "touch":
    case "press":
      return startMoving(state, now);
    case "move":
    case "drag":
      return keepMoving(state, now);
    case "twoFingers":
      return twoFingerMove(state);
    case "scroll":
      return scrollMove(state);
    default:
      return { state, actions: [] };
  }
}

export function trackpadMove(
  previous: TrackpadState,
  touches: readonly Touch[],
  now: number,
): TrackpadStep {
  "worklet";
  return { ...trackpadMoveBy(withTouches(previous, touches), now), wakeIn: -1 };
}

/** What lifting fingers ends; `quick` when the touch was short enough to tap. */
interface Release {
  state: TrackpadState;
  now: number;
  quick: boolean;
}

/** A lifted touch taps (left click) when quick, else it was a rest. */
function releaseTouch({ state, now, quick }: Release): TrackpadMove {
  "worklet";
  if (!quick)
    return { state: settled({ ...state, tapAt: -Infinity }), actions: [] };
  return {
    state: settled({
      ...state,
      tapAt: now,
      tapX: state.startX,
      tapY: state.startY,
    }),
    actions: [
      { type: "click", button: "left" },
      { type: "haptic", kind: "click" },
    ],
  };
}

/** Lifted quickly, a double tap's press completes a double click. */
function releasePress({ state, now, quick }: Release): TrackpadMove {
  "worklet";
  const actions: TrackpadAction[] = [{ type: "button", down: false }];
  if (quick) actions.push({ type: "haptic", kind: "click" });
  return {
    state: settled({ ...state, tapAt: quick ? now : -Infinity }),
    actions,
  };
}

/** Two fingers tapped together right-click. */
function releaseTwoFingers({ state, now }: Release): TrackpadMove {
  "worklet";
  const tapped =
    state.together && now - state.startAt <= GESTURE.twoFingerTapMs;
  const actions: TrackpadAction[] = tapped
    ? [
        { type: "click", button: "right" },
        { type: "haptic", kind: "click" },
      ]
    : [];
  return { state: settled({ ...state, tapAt: -Infinity }), actions };
}

/** A lifted gesture finger ends the gesture; `button` releases a drag. */
function releaseGesture({ state }: Release, button: boolean): TrackpadMove {
  "worklet";
  const actions: TrackpadAction[] = button
    ? [{ type: "button", down: false }]
    : [];
  return { state: settled({ ...state, tapAt: -Infinity }), actions };
}

/** The gesture's own finger (one of two for two-finger gestures) lifted. */
function gestureFingerUp(
  state: TrackpadState,
  touches: readonly Touch[],
): boolean {
  "worklet";
  const firstUp = find(touches, state.first) !== null;
  if (state.phase === "twoFingers" || state.phase === "scroll")
    return firstUp || find(touches, state.second) !== null;
  return firstUp;
}

function releaseBy(release: Release): TrackpadMove {
  "worklet";
  switch (release.state.phase) {
    case "touch":
      return releaseTouch(release);
    case "press":
      return releasePress(release);
    case "twoFingers":
      return releaseTwoFingers(release);
    case "drag":
      return releaseGesture(release, true);
    case "move":
    case "scroll":
      return releaseGesture(release, false);
    default:
      return { state: release.state, actions: [] };
  }
}

/** Lost track of the gesture's finger: never leave the button down. */
function releaseLost({ state, actions }: TrackpadMove): TrackpadMove {
  "worklet";
  if (state.down.length > 0 || state.phase === "idle")
    return { state, actions };
  const held = state.phase === "press" || state.phase === "drag";
  return {
    state: settled({ ...state, tapAt: -Infinity }),
    actions: held ? [...actions, { type: "button", down: false }] : actions,
  };
}

export function trackpadUp(
  previous: TrackpadState,
  touches: readonly Touch[],
  now: number,
): TrackpadStep {
  "worklet";
  const state: TrackpadState = {
    ...previous,
    down: without(previous.down, touches),
  };
  const step = gestureFingerUp(state, touches)
    ? releaseBy({ state, now, quick: now - state.startAt <= GESTURE.tapMs })
    : { state, actions: [] };
  return { ...releaseLost(step), wakeIn: -1 };
}

/** The touch was taken away (system gesture, view hidden): release. */
export function trackpadCancel(previous: TrackpadState): TrackpadStep {
  "worklet";
  const actions: TrackpadAction[] =
    previous.phase === "press" || previous.phase === "drag"
      ? [{ type: "button", down: false }]
      : [];
  return {
    state: { ...trackpadIdle(), sequence: previous.sequence },
    actions,
    wakeIn: -1,
  };
}

/** A wake-up requested by a step: a resting finger grabs. */
export function trackpadWake(
  previous: TrackpadState,
  sequence: number,
  now: number,
): TrackpadStep {
  "worklet";
  const unchanged = { state: previous, actions: [], wakeIn: -1 };
  if (sequence !== previous.sequence) return unchanged;
  const elapsed = now - previous.startAt;
  if (previous.phase === "touch" && elapsed >= GESTURE.holdMs)
    return {
      state: {
        ...previous,
        phase: "drag",
        lastX: previous.x1,
        lastY: previous.y1,
        lastAt: now,
        tapAt: -Infinity,
      },
      actions: [
        { type: "button", down: true },
        { type: "haptic", kind: "grab" },
      ],
      wakeIn: -1,
    };
  if (previous.phase === "press" && elapsed >= GESTURE.grabMs)
    return {
      state: {
        ...previous,
        phase: "drag",
        lastX: previous.x1,
        lastY: previous.y1,
        lastAt: now,
        tapAt: -Infinity,
      },
      actions: [{ type: "haptic", kind: "grab" }],
      wakeIn: -1,
    };
  return unchanged;
}
