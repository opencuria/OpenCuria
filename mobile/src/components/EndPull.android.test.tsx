import { ScrollView } from "react-native";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
} from "@testing-library/react-native";
import { gestureThresholdHaptic } from "../platform/haptics";
import { useEndPull, useEndPullState } from "./EndPull";

// Android: the pull is a Pan that claims the drag; the scroll view's
// rubber band (iOS) never arms.
jest.mock("../platform/haptics", () => ({ gestureThresholdHaptic: jest.fn() }));
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const NOW = new Date("2026-12-08T06:00:00Z").getTime();

/** The touch and lifecycle callbacks a built `Gesture.Pan()` stores. */
type Callback =
  | "onTouchesDown"
  | "onTouchesMove"
  | "onTouchesUp"
  | "onStart"
  | "onUpdate"
  | "onEnd"
  | "onFinalize";

function pull(onOpen: (() => void) | null = jest.fn()) {
  const hook = renderHook(() => {
    const state = useEndPullState();
    return { state, ...useEndPull(state, onOpen ?? undefined) };
  });
  const manager = { fail: jest.fn(), activate: jest.fn() };
  const call = (callback: Callback, ...args: unknown[]) => {
    const handler: unknown = Reflect.get(
      hook.result.current.gesture.handlers,
      callback,
    );
    if (typeof handler !== "function") throw new Error(`No ${callback}.`);
    Reflect.apply(handler, undefined, args);
  };
  const touches = (points: [number, number][]) => ({
    numberOfTouches: points.length,
    allTouches: points.map(([absoluteX, absoluteY]) => ({
      absoluteX,
      absoluteY,
    })),
  });
  return {
    hook,
    manager,
    call,
    down: (...points: [number, number][]) => {
      call("onTouchesDown", touches(points), manager);
    },
    move: (x: number, y: number) => {
      call("onTouchesMove", touches([[x, y]]), manager);
    },
    up: () => {
      call("onTouchesUp", touches([]), manager);
    },
    /** The claimed pan follows the finger to `translationY`, then lifts. */
    release: async (
      moves: number[],
      { velocityY = 0, success = true } = {},
    ): Promise<void> => {
      call("onStart", {});
      for (const translationY of moves) call("onUpdate", { translationY });
      call("onEnd", { translationY: moves.at(-1) ?? 0, velocityY }, success);
      call("onFinalize", {}, success);
      await settle();
    },
  };
}

/** Lets the gesture's JavaScript callbacks (microtasks) run. */
async function settle() {
  await act(async () => {
    await Promise.resolve();
  });
}

beforeEach(() => {
  jest.useFakeTimers({ doNotFake: ["queueMicrotask"], now: NOW });
  jest.mocked(gestureThresholdHaptic).mockClear();
});
afterEach(() => jest.useRealTimers());

describe("useEndPull on Android", () => {
  it("lets the pull gesture claim touches only when something opens", () => {
    expect(pull().hook.result.current.gesture.config.enabled).toBe(true);
    expect(pull(null).hook.result.current.gesture.config.enabled).toBe(false);
  });

  it("claims an upward drag from a transcript resting at its end", () => {
    const { down, move, manager } = pull();
    down([100, 500]);
    expect(manager.fail).not.toHaveBeenCalled();
    move(101, 495);
    expect(manager.activate).not.toHaveBeenCalled();
    // Six points up, clearly more than sideways, claim it.
    move(102, 494);
    expect(manager.activate).toHaveBeenCalledTimes(1);
  });

  it("hands on touches that land away from the end, with two fingers or right after a scroll", () => {
    const away = pull();
    act(() => {
      away.hook.result.current.state.atEnd.set(false);
    });
    away.down([100, 500]);
    expect(away.manager.fail).toHaveBeenCalledTimes(1);

    const twoFingers = pull();
    twoFingers.down([100, 500], [200, 500]);
    expect(twoFingers.manager.fail).toHaveBeenCalledTimes(1);

    const scrolled = pull();
    act(() => {
      scrolled.hook.result.current.state.lastScrollAt.set(NOW - 300);
    });
    scrolled.down([100, 500]);
    expect(scrolled.manager.fail).toHaveBeenCalledTimes(1);
    scrolled.move(100, 400);
    expect(scrolled.manager.activate).not.toHaveBeenCalled();
  });

  it("hands on downward and sideways drags and holds", () => {
    const downward = pull();
    downward.down([100, 500]);
    downward.move(100, 507);
    expect(downward.manager.fail).toHaveBeenCalledTimes(1);

    const sideways = pull();
    sideways.down([100, 500]);
    sideways.move(110, 495);
    expect(sideways.manager.fail).toHaveBeenCalledTimes(1);

    const hold = pull();
    hold.down([100, 500]);
    jest.advanceTimersByTime(301);
    hold.move(100, 498);
    expect(hold.manager.fail).toHaveBeenCalledTimes(1);
  });

  it("fails a touch that lifts before the pull was claimed", () => {
    const { down, up, manager } = pull();
    down([100, 500]);
    up();
    expect(manager.fail).toHaveBeenCalledTimes(1);
  });

  it("shows ready past the opening point with one tick and opens on release", async () => {
    const onOpen = jest.fn();
    const { hook, down, release } = pull(onOpen);
    down([100, 500]);
    await act(async () => {
      await release([-40, -80, -90]);
    });
    expect(gestureThresholdHaptic).toHaveBeenCalledTimes(1);
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(hook.result.current.ready).toBe(false);
  });

  it("is ready while past the opening point and not after turning back", async () => {
    const { hook, down, call } = pull();
    down([100, 500]);
    call("onStart", {});
    call("onUpdate", { translationY: -75 });
    await settle();
    expect(hook.result.current.ready).toBe(true);
    expect(hook.result.current.progress.get()).toBeCloseTo(75 / 72);
    call("onUpdate", { translationY: -36 });
    await settle();
    expect(hook.result.current.ready).toBe(false);
    expect(hook.result.current.progress.get()).toBeCloseTo(0.5);
  });

  it("opens a quick upward flick with less travel, ticking once", async () => {
    const onOpen = jest.fn();
    const { down, release } = pull(onOpen);
    down([100, 500]);
    await release([-30], { velocityY: -700 });
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(gestureThresholdHaptic).toHaveBeenCalledTimes(1);
  });

  it("does not open a short or slow pull, nor a cancelled one", async () => {
    const onOpen = jest.fn();
    const short = pull(onOpen);
    short.down([100, 500]);
    await short.release([-30], { velocityY: -200 });
    const flickTooShort = pull(onOpen);
    flickTooShort.down([100, 500]);
    await flickTooShort.release([-20], { velocityY: -900 });
    const cancelled = pull(onOpen);
    cancelled.down([100, 500]);
    await cancelled.release([-90], { success: false });
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("never arms the iOS rubber band from scrolling", () => {
    const onOpen = jest.fn();
    function Transcript() {
      const state = useEndPullState();
      const { scroll } = useEndPull(state, onOpen);
      return <ScrollView testID="transcript" {...scroll} />;
    }
    render(<Transcript />);
    const list = screen.getByTestId("transcript");
    const at = (y: number, velocity = 0) => ({
      nativeEvent: {
        contentOffset: { x: 0, y },
        contentSize: { width: 390, height: 500 },
        layoutMeasurement: { width: 390, height: 800 },
        contentInset: { top: 0, left: 0, right: 0, bottom: 0 },
        velocity: { x: 0, y: velocity },
      },
    });
    fireEvent(list, "scrollBeginDrag", at(0));
    fireEvent.scroll(list, at(60));
    fireEvent(list, "scrollEndDrag", at(60, 2));
    expect(onOpen).not.toHaveBeenCalled();
    expect(gestureThresholdHaptic).not.toHaveBeenCalled();
  });
});
