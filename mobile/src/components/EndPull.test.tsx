import React from "react";
import { ScrollView } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import {
  EndPullArea,
  EndPullHint,
  useEndPull,
  useEndPullState,
  type EndPullState,
} from "./EndPull";
import { ChatMessages } from "./messages/ChatMessages";
import { ThemeProvider } from "../ui/theme";

type Fixtures = typeof import("../ui/testing.fixtures");

const mockImpact = jest
  .fn<Promise<void>, unknown[]>()
  .mockResolvedValue(undefined);
jest.mock("expo-haptics", () => ({
  impactAsync: (...args: unknown[]) => mockImpact(...args),
  performAndroidHapticsAsync: jest.fn().mockResolvedValue(undefined),
  ImpactFeedbackStyle: { Medium: "medium" },
  AndroidHaptics: { Confirm: "confirm" },
}));
jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconViews(),
);
jest.mock(
  "remend",
  () =>
    jest.requireActual<Fixtures>("../ui/testing.fixtures").remendUnchanged(),
  { virtual: true },
);
jest.mock("react-native-enriched-markdown", () => ({
  EnrichedMarkdownText: () => null,
}));
jest.mock("react-native-safe-area-context", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").noSafeAreaInsets(),
);

/** iOS scroll metrics of a short transcript: its end is offset 0. */
function at(offset: number, velocity = 0) {
  return {
    nativeEvent: {
      contentOffset: { x: 0, y: offset },
      contentSize: { width: 390, height: 500 },
      layoutMeasurement: { width: 390, height: 800 },
      contentInset: { top: 0, left: 0, right: 0, bottom: 0 },
      velocity: { x: 0, y: velocity },
    },
  };
}

function renderTranscript(onPullUpAtEnd = jest.fn()) {
  render(
    <ThemeProvider>
      <ChatMessages
        messages={[]}
        onPullUpAtEnd={onPullUpAtEnd}
        pullUpLabel="Git, Desktop, Terminal & Files"
        testID="transcript"
      />
    </ThemeProvider>,
  );
  return { onPullUpAtEnd, list: screen.getByTestId("transcript") };
}

beforeEach(() => {
  jest.useFakeTimers();
  jest.setSystemTime(new Date("2026-10-31T12:00:00Z"));
  mockImpact.mockClear();
});
afterEach(() => jest.useRealTimers());

it("opens when the rubber band past the end is released, with one haptic tick", () => {
  const { onPullUpAtEnd, list } = renderTranscript();
  fireEvent(list, "scrollBeginDrag", at(4));
  fireEvent.scroll(list, at(30));
  expect(
    screen.queryByText("Release to open", { includeHiddenElements: true }),
  ).toBeNull();
  fireEvent.scroll(list, at(52));
  expect(
    screen.getByText("Release to open", { includeHiddenElements: true }),
  ).toBeTruthy();
  fireEvent(list, "scrollEndDrag", at(52));
  expect(onPullUpAtEnd).toHaveBeenCalledTimes(1);
  expect(mockImpact).toHaveBeenCalledTimes(1);
  expect(mockImpact).toHaveBeenCalledWith("medium");
});

it("ignores a short pull and a drag that started while momentum still moved the list", () => {
  const { onPullUpAtEnd, list } = renderTranscript();
  fireEvent(list, "scrollBeginDrag", at(0));
  fireEvent.scroll(list, at(20));
  fireEvent(list, "scrollEndDrag", at(20));
  expect(onPullUpAtEnd).not.toHaveBeenCalled();

  act(() => {
    jest.advanceTimersByTime(1000);
  });
  fireEvent(list, "momentumScrollBegin", at(0));
  fireEvent.scroll(list, at(0));
  fireEvent(list, "momentumScrollEnd", at(0));
  fireEvent(list, "scrollBeginDrag", at(0));
  fireEvent.scroll(list, at(80));
  fireEvent(list, "scrollEndDrag", at(80));
  expect(onPullUpAtEnd).not.toHaveBeenCalled();
});

it("needs the transcript to rest a moment, so quick repeated flicks never open", () => {
  const { onPullUpAtEnd, list } = renderTranscript();
  fireEvent(list, "scrollBeginDrag", at(0));
  fireEvent.scroll(list, at(10));
  fireEvent(list, "scrollEndDrag", at(10));
  act(() => {
    jest.advanceTimersByTime(300);
  });
  fireEvent(list, "scrollBeginDrag", at(0));
  fireEvent.scroll(list, at(60));
  fireEvent(list, "scrollEndDrag", at(60, 1.5));
  expect(onPullUpAtEnd).not.toHaveBeenCalled();

  act(() => {
    jest.advanceTimersByTime(600);
  });
  fireEvent(list, "scrollBeginDrag", at(0));
  fireEvent.scroll(list, at(60));
  fireEvent(list, "scrollEndDrag", at(60));
  expect(onPullUpAtEnd).toHaveBeenCalledTimes(1);
});

describe("useEndPull", () => {
  function Harness({
    onOpen,
    state,
  }: {
    onOpen: (() => void) | undefined;
    state: { current: EndPullState | null };
  }): React.JSX.Element {
    const pullState = useEndPullState();
    state.current = pullState;
    const pull = useEndPull(pullState, onOpen);
    return (
      <>
        <EndPullArea gesture={pull.gesture}>
          <ScrollView testID="list" {...pull.scroll} />
        </EndPullArea>
        <EndPullHint
          progress={pull.progress}
          ready={pull.ready}
          label="Tools"
          bottom={0}
        />
      </>
    );
  }

  function pullArea(onOpen: (() => void) | undefined) {
    const state: { current: EndPullState | null } = { current: null };
    render(
      <ThemeProvider>
        <Harness onOpen={onOpen} state={state} />
      </ThemeProvider>,
    );
    const hint = () =>
      screen.getByText(/Tools|Release to open/, {
        includeHiddenElements: true,
      });
    return { onOpen, state, list: screen.getByTestId("list"), hint };
  }

  it("opens on a quick flick with less overscroll and still ticks once", () => {
    const { onOpen, list, hint } = pullArea(jest.fn());
    fireEvent(list, "scrollBeginDrag", at(0));
    fireEvent.scroll(list, at(16));
    expect(hint()).toHaveTextContent("Tools");
    fireEvent(list, "scrollEndDrag", at(16, 0.6));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(mockImpact).toHaveBeenCalledTimes(1);
  });

  it("ticks once while the pull stays past its opening point", () => {
    const { onOpen, list } = pullArea(jest.fn());
    fireEvent(list, "scrollBeginDrag", at(0));
    fireEvent.scroll(list, at(50));
    fireEvent.scroll(list, at(58));
    fireEvent.scroll(list, at(66));
    fireEvent(list, "scrollEndDrag", at(66));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(mockImpact).toHaveBeenCalledTimes(1);
  });

  it("does not arm while momentum still moves the transcript", () => {
    const { onOpen, list } = pullArea(jest.fn());
    fireEvent(list, "momentumScrollBegin", at(-400));
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    // Still gliding when the finger lands at the end.
    fireEvent.scroll(list, at(0));
    fireEvent(list, "scrollBeginDrag", at(0));
    fireEvent.scroll(list, at(60));
    fireEvent(list, "scrollEndDrag", at(60));
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("drops a pull that scrolls back into the transcript", () => {
    const { onOpen, list, hint } = pullArea(jest.fn());
    fireEvent(list, "scrollBeginDrag", at(0));
    fireEvent.scroll(list, at(50));
    expect(hint()).toHaveTextContent("Release to open");
    fireEvent.scroll(list, at(-30));
    expect(hint()).toHaveTextContent("Tools");
    fireEvent.scroll(list, at(60));
    fireEvent(list, "scrollEndDrag", at(60));
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("arms only at the end of the transcript", () => {
    const { onOpen, list, state } = pullArea(jest.fn());
    state.current?.atEnd.set(false);
    // 30 points above the end: reading, not pulling.
    fireEvent(list, "scrollBeginDrag", at(-30));
    fireEvent.scroll(list, at(50));
    fireEvent(list, "scrollEndDrag", at(50));
    expect(onOpen).not.toHaveBeenCalled();

    act(() => {
      jest.advanceTimersByTime(1000);
    });
    // Within the slop of the end counts as the end.
    fireEvent(list, "scrollBeginDrag", at(-20));
    fireEvent.scroll(list, at(30));
    fireEvent(list, "scrollEndDrag", at(30));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("counts an overscroll the drag began with only up to the slop", () => {
    const { onOpen, list } = pullArea(jest.fn());
    // UIKit reports the drag 40 points past the end; 24 of them count.
    fireEvent(list, "scrollBeginDrag", at(40));
    fireEvent(list, "scrollEndDrag", at(59));
    expect(onOpen).not.toHaveBeenCalled();
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    fireEvent(list, "scrollBeginDrag", at(40));
    fireEvent(list, "scrollEndDrag", at(60));
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("never arms without something to open", () => {
    const { list, hint } = pullArea(undefined);
    fireEvent(list, "scrollBeginDrag", at(0));
    fireEvent.scroll(list, at(80));
    expect(hint()).toHaveTextContent("Tools");
    fireEvent(list, "scrollEndDrag", at(80));
    expect(mockImpact).not.toHaveBeenCalled();
  });
});
