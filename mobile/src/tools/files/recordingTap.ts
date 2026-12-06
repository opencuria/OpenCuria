import { useMemo } from "react";
import { Gesture } from "react-native-gesture-handler";
import { useLatest } from "../../ui/useLatest";

/** Where a tap landed in the view, in points. */
export type TapHandler = (x: number, y: number) => void;

/**
 * One stable tap gesture for a recording's Use mode: it calls the latest
 * `onTap` (null records nothing), so the view keeps one structure whether or
 * not a recording runs.
 */
export function useRecordingTap(testId: string, onTap: TapHandler | null) {
  const latest = useLatest(onTap);
  return useMemo(
    () =>
      Gesture.Tap()
        .withTestId(testId)
        .maxDistance(10)
        .runOnJS(true)
        .onEnd((event, success) => {
          if (success) latest()?.(event.x, event.y);
        }),
    [testId, latest],
  );
}
