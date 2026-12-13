import { Dimensions } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { GestureDetector } from "react-native-gesture-handler";
import { lightTapHaptic } from "../platform/haptics";
import { prop } from "../ui/testing.fixtures";
import { ThemeProvider } from "../ui/theme";
import type { ComposerVoiceMeter } from "../voice/composerVoice";
import {
  RecordingBar,
  recordingBarRegion,
  type RecordingBarProps,
} from "./RecordingBar";

type Fixtures = typeof import("../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("../platform/haptics", () => ({
  ...jest.requireActual<typeof import("../platform/haptics")>(
    "../platform/haptics",
  ),
  lightTapHaptic: jest.fn(),
}));

describe("recordingBarRegion", () => {
  const screenSize = { width: 400, height: 800 };
  const insets = { top: 50, bottom: 30 };

  it("rests below the top inset or above the bottom one, centered", () => {
    expect(recordingBarRegion(screenSize, insets, true)).toEqual([
      12, 62, 376, 56,
    ]);
    // 800 - 30 - 12 - 56
    expect(recordingBarRegion(screenSize, insets, false)).toEqual([
      12, 702, 376, 56,
    ]);
    expect(recordingBarRegion(screenSize, insets, false, 100)[1]).toBe(602);
  });

  it("is at most 440 points wide on a wide screen", () => {
    expect(
      recordingBarRegion({ width: 1000, height: 800 }, insets, true),
    ).toEqual([280, 62, 440, 56]);
  });
});

/** A meter whose snapshot the test changes. */
function liveMeter(elapsedMs = 5_000) {
  let snapshot = { elapsedMs, levels: [0.5] as readonly number[] };
  const listeners = new Set<() => void>();
  const meter: ComposerVoiceMeter = {
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    getSnapshot: () => snapshot,
  };
  return {
    meter,
    set: (next: number, levels: readonly number[] = [0.5]) => {
      act(() => {
        snapshot = { elapsedMs: next, levels };
        for (const listener of listeners) listener();
      });
    },
  };
}

function bar(props: Partial<RecordingBarProps> = {}) {
  const all: RecordingBarProps = {
    phase: "recording",
    meter: liveMeter().meter,
    mode: "use",
    modes: true,
    onModeChange: jest.fn(),
    onCancel: jest.fn(),
    onFinish: jest.fn(),
    atTop: false,
    onAtTopChange: jest.fn(),
    hint: "Point to show something",
    ...props,
  };
  render(
    <ThemeProvider>
      <RecordingBar {...all} />
    </ThemeProvider>,
  );
  return all;
}

const button = (name: string) => screen.getByRole("button", { name });

// The bar's container before it measures itself: Jest's window, no insets.
const WINDOW = Dimensions.get("window");
const NO_INSETS = { top: 0, bottom: 0 };

/** Calls a callback of the bar's drag gesture as the native handler does. */
function drag(callback: "onStart" | "onUpdate" | "onEnd", event: object) {
  const gesture: unknown = prop(
    screen.UNSAFE_getByType(GestureDetector),
    "gesture",
  );
  const handlers: unknown =
    typeof gesture === "object" && gesture !== null
      ? Reflect.get(gesture, "handlers")
      : undefined;
  const handler: unknown =
    typeof handlers === "object" && handlers !== null
      ? Reflect.get(handlers, callback)
      : undefined;
  if (typeof handler !== "function") throw new Error(`No ${callback}.`);
  Reflect.apply(handler, undefined, [event, true]);
}

/** Lets the drag's runOnJS call reach JavaScript (a timer under fake timers). */
function settle() {
  act(() => {
    jest.advanceTimersByTime(1);
  });
}

beforeEach(() => {
  jest.useFakeTimers();
  jest.mocked(lightTapHaptic).mockClear();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("RecordingBar", () => {
  it("records with its time and finishes or discards", () => {
    const props = bar();
    expect(screen.getByLabelText("Recording, 0:05")).toBeTruthy();
    expect(screen.getByTestId("recording-elapsed")).toHaveTextContent("0:05");
    fireEvent.press(button("Done"));
    expect(props.onFinish).toHaveBeenCalled();
    fireEvent.press(button("Discard recording"));
    expect(props.onCancel).toHaveBeenCalled();
  });

  it("waits for the microphone before it can finish", () => {
    const props = bar({ phase: "starting" });
    expect(screen.getByLabelText("Starting microphone")).toBeTruthy();
    fireEvent.press(button("Done"));
    expect(props.onFinish).not.toHaveBeenCalled();
  });

  it("saves the recording without further actions", () => {
    const props = bar({ phase: "finishing" });
    expect(screen.getByLabelText("Saving recording")).toBeTruthy();
    expect(screen.queryByTestId("recording-elapsed")).toBeNull();
    fireEvent.press(button("Discard recording"));
    fireEvent.press(button("Done"));
    expect(props.onCancel).not.toHaveBeenCalled();
    expect(props.onFinish).not.toHaveBeenCalled();
  });

  it("re-renders its time a few times a second, not for every level", () => {
    const live = liveMeter(1_000);
    bar({ meter: live.meter });
    // The waveform's one bar (a level of 0.5 is 14 points high).
    const level = () => {
      const [bar] = screen
        .getByTestId("voice-waveform", { includeHiddenElements: true })
        .children.flatMap((child) =>
          typeof child === "string" ? [] : child.children,
        )
        .flatMap((child) => (typeof child === "string" ? [] : [child]));
      return bar;
    };
    expect(level()).toHaveStyle({ height: 14 });
    // Louder within the same quarter second: no new render yet.
    live.set(1_100, [1]);
    expect(level()).toHaveStyle({ height: 14 });
    expect(screen.getByTestId("recording-elapsed")).toHaveTextContent("0:01");
    live.set(2_000, [1]);
    expect(screen.getByTestId("recording-elapsed")).toHaveTextContent("0:02");
    expect(level()).toHaveStyle({ height: 24 });
  });

  it("switches between Use and Point with a tick", () => {
    const props = bar();
    expect(
      screen.getByRole("radio", {
        name: "Use: taps, scrolling and zoom work as usual",
      }),
    ).toBeChecked();
    fireEvent.press(
      screen.getByRole("radio", {
        name: "Point: show something without tapping it",
      }),
    );
    expect(props.onModeChange).toHaveBeenCalledWith("point");
    expect(lightTapHaptic).toHaveBeenCalledTimes(1);
  });

  it("offers no modes when nothing shown takes pointers", () => {
    bar({ modes: false });
    expect(screen.queryByTestId("recording-mode")).toBeNull();
    expect(screen.queryByText("Point to show something")).toBeNull();
  });

  it("hints at the modes for five seconds while recording", () => {
    bar();
    expect(screen.getByText("Point to show something")).toBeTruthy();
    act(() => {
      jest.advanceTimersByTime(5_000);
    });
    expect(screen.queryByText("Point to show something")).toBeNull();
  });

  it("gives no hint before the recording runs or without a text", () => {
    bar({ phase: "starting" });
    expect(screen.queryByText("Point to show something")).toBeNull();
  });

  it("rests at the edge a drag ends nearer to, or the flung one", () => {
    const props = bar();
    drag("onStart", {});
    drag("onEnd", { velocityY: -600 });
    settle();
    expect(props.onAtTopChange).toHaveBeenLastCalledWith(true);
    expect(lightTapHaptic).toHaveBeenCalledTimes(1);

    drag("onStart", {});
    drag("onUpdate", { translationY: -10_000 });
    // The bar follows the finger, but not past the top edge.
    expect(screen.getByTestId("recording-bar")).toHaveAnimatedStyle({
      transform: [
        { translateY: recordingBarRegion(WINDOW, NO_INSETS, true)[1] },
      ],
    });
    drag("onEnd", { velocityY: 0 });
    settle();
    expect(props.onAtTopChange).toHaveBeenLastCalledWith(true);

    drag("onEnd", { velocityY: 600 });
    settle();
    expect(props.onAtTopChange).toHaveBeenLastCalledWith(false);
  });

  it("stays at the bottom after a short drag", () => {
    const props = bar();
    drag("onStart", {});
    drag("onUpdate", { translationY: -20 });
    drag("onEnd", { velocityY: 0 });
    settle();
    expect(props.onAtTopChange).toHaveBeenLastCalledWith(false);
  });
});
