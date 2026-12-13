/**
 * Shared values of a desktop viewport and a driver for the Manual gestures
 * built on it, for the gesture tests under Jest (worklets run as plain
 * JavaScript; `scheduleOnRN` delivers in a microtask).
 */
import { makeMutable } from "react-native-reanimated";
import type { Size } from "./pointerMath";
import type { DesktopViewport } from "./desktopViewport";

/** A viewport showing a framebuffer of `fb` in a box of `box`, unzoomed. */
export function testViewport(
  fb: Size = { width: 1000, height: 800 },
  box: Size = { width: 500, height: 400 },
): DesktopViewport {
  return {
    fb: makeMutable(fb),
    box: makeMutable(box),
    zoom: makeMutable(1),
    panX: makeMutable(0),
    panY: makeMutable(0),
    pointerX: makeMutable(fb.width / 2),
    pointerY: makeMutable(fb.height / 2),
  };
}

type TouchList = { id: number; x: number; y: number }[];

interface TouchEvent {
  changedTouches: TouchList;
  allTouches: TouchList;
}

interface Manager {
  activate: () => void;
  end: () => void;
}

/** The touch callbacks a `Gesture.Manual()` stores. */
interface ManualHandlers {
  onTouchesDown?: (event: TouchEvent, manager: Manager) => void;
  onTouchesMove?: (event: TouchEvent, manager: Manager) => void;
  onTouchesUp?: (event: TouchEvent, manager: Manager) => void;
  onTouchesCancelled?: (event: TouchEvent, manager: Manager) => void;
  onFinalize?: () => void;
}

/** Reads the callbacks of a built gesture. */
function manualHandlers(gesture: object): ManualHandlers {
  const handlers: unknown = Reflect.get(gesture, "handlers");
  if (typeof handlers !== "object" || handlers === null)
    throw new Error("Not a built gesture.");
  return handlers;
}

/**
 * Feeds touches to a Manual gesture like the native handler does; each
 * touch is `[id, x, y]`. `settle()` lets scheduled JavaScript calls run.
 */
export function driveGesture(gesture: object) {
  const handlers = manualHandlers(gesture);
  const manager = { activate: jest.fn(), end: jest.fn() };
  let down: TouchList = [];
  const list = (touches: [number, number, number][]) =>
    touches.map(([id, x, y]) => ({ id, x, y }));
  return {
    manager,
    down(...touches: [number, number, number][]) {
      const changed = list(touches);
      down = [
        ...down.filter((t) => !changed.some((c) => c.id === t.id)),
        ...changed,
      ];
      handlers.onTouchesDown?.(
        { changedTouches: changed, allTouches: down },
        manager,
      );
    },
    move(...touches: [number, number, number][]) {
      const moved = list(touches);
      down = down.map((t) => moved.find((m) => m.id === t.id) ?? t);
      handlers.onTouchesMove?.(
        { changedTouches: moved, allTouches: down },
        manager,
      );
    },
    up(...touches: [number, number, number][]) {
      const lifted = list(touches);
      down = down.filter((t) => !lifted.some((l) => l.id === t.id));
      handlers.onTouchesUp?.(
        { changedTouches: lifted, allTouches: down },
        manager,
      );
    },
    cancel() {
      handlers.onTouchesCancelled?.(
        { changedTouches: down, allTouches: [] },
        manager,
      );
      down = [];
    },
    finalize() {
      handlers.onFinalize?.();
    },
    async settle() {
      await Promise.resolve();
      await Promise.resolve();
    },
  };
}
