import { AccessibilityInfo, Animated, Text } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import {
  PromptFlight,
  TranscriptReadyContext,
  armPromptFlight,
} from "./PromptFlight";
import { claimAnchor, type PromptFlightAnchor } from "./promptFlightAnchor";

function isToggle(value: unknown): value is (enabled: boolean) => void {
  return typeof value === "function";
}

// The module listens for the reduce motion setting when it loads; the
// spy is React Native's mock, which kept that call.
const reduceMotionListener: unknown = jest
  .spyOn(AccessibilityInfo, "addEventListener")
  .mock.calls.find(([event]) => Object.is(event, "reduceMotionChanged"))?.[1];

/** A native view whose window position the test reports. */
function hasMeasureInWindow(
  value: unknown,
): value is { measureInWindow: jest.Mock } {
  return (
    typeof value === "object" &&
    value !== null &&
    "measureInWindow" in value &&
    jest.isMockFunction(value.measureInWindow)
  );
}

function rowView() {
  let node = screen.getByTestId("row", { includeHiddenElements: true }).parent;
  while (node && !hasMeasureInWindow(node.instance)) node = node.parent;
  const instance: unknown = node?.instance;
  if (!hasMeasureInWindow(instance)) throw new Error("no measurable row");
  return instance;
}

let parallel: jest.SpyInstance<
  Animated.CompositeAnimation,
  Parameters<typeof Animated.parallel>
>;
let timing: jest.SpyInstance<
  Animated.CompositeAnimation,
  Parameters<typeof Animated.timing>
>;

beforeEach(() => {
  jest.useFakeTimers();
  const animation = { start: jest.fn(), stop: jest.fn(), reset: jest.fn() };
  parallel = jest.spyOn(Animated, "parallel").mockReturnValue(animation);
  timing = jest.spyOn(Animated, "timing").mockReturnValue(animation);
});
afterEach(() => {
  parallel.mockRestore();
  timing.mockRestore();
  jest.useRealTimers();
});

function flight(
  options: { fly?: boolean; ready?: boolean; key?: string } = {},
) {
  const tree = (ready: boolean) => (
    <TranscriptReadyContext.Provider value={ready}>
      <PromptFlight
        fly={options.fly ?? true}
        flightKey={options.key ?? "local-user-1"}
        testID="row"
      >
        <Text>Prompt</Text>
      </PromptFlight>
    </TranscriptReadyContext.Provider>
  );
  const view = render(tree(options.ready ?? true));
  return {
    ...view,
    setReady: (ready: boolean) => {
      view.rerender(tree(ready));
    },
  };
}

const layout = () => {
  fireEvent(
    screen.getByTestId("row", { includeHiddenElements: true }),
    "layout",
    {
      nativeEvent: { layout: { x: 0, y: 0, width: 300, height: 40 } },
    },
  );
};
/** The row while it waits to fly. */
const hidden = () => screen.getByTestId("row", { includeHiddenElements: true });
const nextFrame = () => {
  act(() => {
    // One frame: the next pending timer only (the fallback comes later).
    jest.advanceTimersToNextTimer();
  });
};
/** The composer reports `y`; the row reports `own` when measured. */
function arm(y: number | null): PromptFlightAnchor {
  const anchor: PromptFlightAnchor = (report) => {
    report(y);
  };
  armPromptFlight(anchor);
  return anchor;
}
const rowAt = (own: number) => {
  rowView().measureInWindow.mockImplementation(
    (report: (x: number, y: number) => void) => {
      report(0, own);
    },
  );
};

describe("PromptFlight", () => {
  it("shows a row that does not fly as it is", () => {
    arm(500);
    flight({ fly: false });
    expect(screen.getByText("Prompt")).toBeTruthy();
    expect(screen.getByTestId("row")).not.toHaveProp("onLayout");
    // The armed anchor stays for the prompt that flies.
    expect(claimAnchor("other")).not.toBeNull();
  });

  it("rises from the composer into its place once laid out", () => {
    arm(700);
    flight({ key: "k-rise" });
    expect(hidden()).toHaveStyle({ opacity: 0 });
    rowAt(400);
    layout();
    expect(parallel).not.toHaveBeenCalled();
    nextFrame();
    expect(parallel).toHaveBeenCalledTimes(1);
    const durations = timing.mock.calls.map(([, config]) => config.duration);
    // 300 points: 260 + 300 / 3, between 320 and 560 ms.
    expect(durations).toEqual([90, 360]);
  });

  it("flies far at most for its longest time and near at least its shortest", () => {
    arm(3000);
    flight({ key: "k-far" });
    rowAt(100);
    layout();
    nextFrame();
    expect(timing.mock.calls[1]?.[1].duration).toBe(560);
  });

  it("shows at once when the composer is gone or already there", () => {
    arm(null);
    flight({ key: "k-gone" });
    rowAt(400);
    layout();
    nextFrame();
    expect(parallel).not.toHaveBeenCalled();
    expect(screen.getByTestId("row")).toHaveStyle({ opacity: 1 });
  });

  it("shows without flying when it stands where the composer is", () => {
    arm(400.5);
    flight({ key: "k-same" });
    rowAt(400);
    layout();
    nextFrame();
    expect(parallel).not.toHaveBeenCalled();
    expect(screen.getByTestId("row")).toHaveStyle({ opacity: 1 });
  });

  it("waits a few frames for its place in the list, then just shows", () => {
    arm(700);
    flight({ key: "k-unplaced" });
    rowAt(100_000);
    layout();
    for (let frame = 0; frame < 10; frame += 1) nextFrame();
    expect(hidden()).toHaveStyle({ opacity: 0 });
    nextFrame();
    expect(parallel).not.toHaveBeenCalled();
    expect(screen.getByTestId("row")).toHaveStyle({ opacity: 1 });
  });

  it("waits for the transcript to show its rows", () => {
    arm(700);
    const view = flight({ key: "k-ready", ready: false });
    rowAt(400);
    layout();
    act(() => {
      jest.advanceTimersByTime(100);
    });
    expect(hidden()).toHaveStyle({ opacity: 0 });
    expect(parallel).not.toHaveBeenCalled();
    view.setReady(true);
    nextFrame();
    expect(parallel).toHaveBeenCalledTimes(1);
  });

  it("never leaves a prompt hidden", () => {
    arm(700);
    flight({ key: "k-fallback" });
    act(() => {
      jest.advanceTimersByTime(1199);
    });
    expect(hidden()).toHaveStyle({ opacity: 0 });
    act(() => {
      jest.advanceTimersByTime(1);
    });
    expect(screen.getByTestId("row")).toHaveStyle({ opacity: 1 });
    // Once shown, a late layout does not fly any more.
    rowAt(400);
    layout();
    nextFrame();
    expect(parallel).not.toHaveBeenCalled();
  });

  it("does not arm a flight while motion is reduced", () => {
    if (!isToggle(reduceMotionListener))
      throw new Error("no reduce motion listener");
    reduceMotionListener(true);
    try {
      arm(700);
      flight({ key: "k-reduced" });
      // No flight: the row shows as it is.
      expect(screen.getByTestId("row")).not.toHaveProp("onLayout");
      expect(screen.getByTestId("row")).not.toHaveStyle({ opacity: 0 });
    } finally {
      reduceMotionListener(false);
    }
  });
});
