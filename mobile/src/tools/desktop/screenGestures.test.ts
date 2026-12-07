import { describe, expect, it } from "vitest";
import { nth } from "../../platform/expectations.fixtures";
import { GESTURE } from "./desktopGestures";
import {
  screenCancel,
  screenDown,
  screenIdle,
  screenMove,
  screenUp,
  type ScreenAction,
  type ScreenState,
} from "./screenGestures";

/** Drives the screen machine. */
function screen() {
  let state: ScreenState = screenIdle();
  let actions: ScreenAction[] = [];
  const record = (step: { state: ScreenState; actions: ScreenAction[] }) => {
    state = step.state;
    actions.push(...step.actions);
  };
  const touches = (list: [number, number, number][]) =>
    list.map(([id, x, y]) => ({ id, x, y }));
  return {
    down: (now: number, ...list: [number, number, number][]) => {
      record(screenDown(state, touches(list), now));
    },
    move: (now: number, ...list: [number, number, number][]) => {
      record(screenMove(state, touches(list), now));
    },
    up: (now: number, ...list: [number, number, number][]) => {
      record(screenUp(state, touches(list), now));
    },
    take() {
      const taken = actions;
      actions = [];
      return taken;
    },
    cancel() {
      record(screenCancel(state));
    },
    get phase() {
      return state.phase;
    },
  };
}

describe("screen gestures", () => {
  it("taps where the finger landed", () => {
    const view = screen();
    view.down(0, [1, 50, 60]);
    view.move(30, [1, 52, 61]);
    view.up(80, [1, 52, 61]);
    expect(view.take()).toEqual([
      { type: "stop" },
      { type: "tap", x: 50, y: 60 },
    ]);
  });

  it("pans with one finger without tapping", () => {
    const view = screen();
    view.down(0, [1, 50, 60]);
    view.move(20, [1, 70, 60]);
    view.move(40, [1, 80, 60]);
    view.up(300, [1, 80, 60]);
    const taken = view.take();
    expect(taken.filter((action) => action.type === "tap")).toEqual([]);
    const panned = taken.reduce(
      (sum, action) => (action.type === "pan" ? sum + action.dx : sum),
      0,
    );
    expect(panned).toBeCloseTo(30 - GESTURE.slop);
    expect(taken.at(-1)).toEqual({ type: "settle" });
  });

  it("zooms in and back out around the pinch midpoint", () => {
    const view = screen();
    view.down(0, [1, 100, 100]);
    view.down(10, [2, 200, 100]);
    view.move(30, [1, 50, 100], [2, 250, 100]);
    view.move(60, [1, 100, 100], [2, 200, 100]);
    const zooms = view
      .take()
      .flatMap((action) => (action.type === "zoom" ? [action.scale] : []));
    const [zoomIn, zoomOut] = [nth(zooms, 0), nth(zooms, 1)];
    expect(zoomIn).toBeCloseTo(2);
    expect(zoomOut).toBeCloseTo(0.5);
    expect(zoomIn * zoomOut).toBeCloseTo(1);
  });

  it("does not tap after a long touch that stayed put", () => {
    const view = screen();
    view.down(0, [1, 50, 60]);
    view.up(GESTURE.tapMs + 1, [1, 50, 60]);
    expect(view.take()).toEqual([{ type: "stop" }]);
    expect(view.phase).toBe("idle");
  });

  it("flings a pan released while moving fast", () => {
    const view = screen();
    view.down(0, [1, 0, 0]);
    view.move(10, [1, 20, 0]);
    view.move(20, [1, 40, 0]);
    view.move(30, [1, 60, 0]);
    view.up(40, [1, 60, 0]);
    const last = view.take().at(-1);
    expect(last).toMatchObject({ type: "fling" });
    expect(last?.type === "fling" && last.vx).toBeGreaterThan(
      GESTURE.flingSpeed,
    );
  });

  it("keeps panning with the finger left after a pinch, without a jump", () => {
    const view = screen();
    view.down(0, [1, 100, 100]);
    view.down(5, [2, 200, 100]);
    view.move(20, [1, 100, 100], [2, 220, 100]);
    view.take();
    view.up(30, [1, 100, 100]);
    expect(view.take()).toEqual([{ type: "settle" }]);
    expect(view.phase).toBe("pan");
    view.move(40, [2, 230, 100]);
    expect(view.take()).toEqual([{ type: "pan", dx: 10, dy: 0 }]);
    view.up(500, [2, 230, 100]);
    expect(view.take()).toEqual([{ type: "settle" }]);
    expect(view.phase).toBe("idle");
  });

  it("ignores a third finger and settles a cancelled pinch", () => {
    const view = screen();
    view.down(0, [1, 100, 100], [2, 200, 100]);
    view.down(10, [3, 300, 300]);
    expect(view.phase).toBe("pinch");
    view.move(20, [3, 400, 400]);
    expect(view.take()).toEqual([{ type: "stop" }]);
    view.cancel();
    expect(view.take()).toEqual([{ type: "settle" }]);
    expect(view.phase).toBe("idle");
    view.cancel();
    expect(view.take()).toEqual([]);
  });
});
