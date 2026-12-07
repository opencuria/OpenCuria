import { render, renderHook } from "@testing-library/react-native";
import { View } from "react-native";
import {
  GestureDetector,
  GestureHandlerRootView,
  State,
} from "react-native-gesture-handler";
import {
  fireGestureHandler,
  getByGestureTestId,
} from "react-native-gesture-handler/jest-utils";
import { useRecordingTap, type TapHandler } from "./recordingTap";

function Surface({
  testId,
  onTap,
}: {
  testId: string;
  onTap: TapHandler | null;
}) {
  return (
    <GestureHandlerRootView>
      <GestureDetector gesture={useRecordingTap(testId, onTap)}>
        <View />
      </GestureDetector>
    </GestureHandlerRootView>
  );
}

function tap(testId: string, state: State) {
  fireGestureHandler(getByGestureTestId(testId), [
    { state: State.BEGAN, x: 12, y: 34 },
    { state: State.ACTIVE, x: 12, y: 34 },
    { state, x: 12, y: 34 },
  ]);
}

describe("useRecordingTap", () => {
  it("records a finished tap at its point with the latest handler", () => {
    const first = jest.fn<undefined, [number, number]>();
    const second = jest.fn<undefined, [number, number]>();
    const view = render(<Surface testId="source-tap" onTap={first} />);
    const { handlerTag } = getByGestureTestId("source-tap");
    view.rerender(<Surface testId="source-tap" onTap={second} />);
    expect(getByGestureTestId("source-tap").handlerTag).toBe(handlerTag);
    tap("source-tap", State.END);
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledWith(12, 34);
  });

  it("records nothing for a failed tap or without a recording", () => {
    const onTap = jest.fn<undefined, [number, number]>();
    const view = render(<Surface testId="image-tap" onTap={onTap} />);
    tap("image-tap", State.FAILED);
    expect(onTap).not.toHaveBeenCalled();
    view.rerender(<Surface testId="image-tap" onTap={null} />);
    expect(() => {
      tap("image-tap", State.END);
    }).not.toThrow();
    expect(onTap).not.toHaveBeenCalled();
  });

  it("keeps one gesture while the handler changes", () => {
    const hook = renderHook(
      ({ onTap }: { onTap: TapHandler | null }) => useRecordingTap("t", onTap),
      { initialProps: { onTap: null as TapHandler | null } },
    );
    const gesture = hook.result.current;
    hook.rerender({ onTap: jest.fn() });
    expect(hook.result.current).toBe(gesture);
  });

  it("is a tap that tolerates only a small finger movement", () => {
    render(<Surface testId="t" onTap={null} />);
    const gesture = getByGestureTestId("t");
    expect(gesture.handlerName).toBe("TapGestureHandler");
    expect(gesture.config).toMatchObject({ maxDist: 10 });
  });
});
