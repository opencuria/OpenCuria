import React, { useMemo } from "react";
import { StyleSheet, View } from "react-native";
import { Gesture, GestureDetector } from "react-native-gesture-handler";
import Animated, {
  FadeIn,
  FadeOut,
  useAnimatedStyle,
  useSharedValue,
  withDelay,
  withTiming,
  type SharedValue,
} from "react-native-reanimated";
import { runOnJS } from "react-native-worklets";
import { statusColor } from "../ui/statusColors";
import { useTheme } from "../ui/theme";
import { useLatest } from "../ui/useLatest";

const DOT = 18;
const HALO = 64;
/** The dot lingers briefly after the finger lifts, so it can be seen. */
const LINGER_MS = 700;

/** A finger in pointer mode, in points of the overlay. */
export type PointerOverlayEvent = (
  event: "down" | "move" | "up",
  x: number,
  y: number,
) => void;

/** Where the laser dot is and how visible. */
interface Laser {
  x: SharedValue<number>;
  y: SharedValue<number>;
  opacity: SharedValue<number>;
  scale: SharedValue<number>;
}

/** Follows the finger with the dot and reports where it is. */
function laserGesture({
  laser,
  testID,
  report,
}: {
  laser: Laser;
  testID: string;
  report: PointerOverlayEvent | undefined;
}) {
  const { x, y, opacity, scale } = laser;
  return Gesture.Pan()
    .withTestId(testID)
    .minDistance(0)
    .maxPointers(1)
    .shouldCancelWhenOutside(false)
    .onBegin((event) => {
      "worklet";
      x.set(event.x);
      y.set(event.y);
      opacity.set(withTiming(1, { duration: 80 }));
      scale.set(withTiming(1, { duration: 140 }));
      if (report) runOnJS(report)("down", event.x, event.y);
    })
    .onUpdate((event) => {
      "worklet";
      x.set(event.x);
      y.set(event.y);
      if (report) runOnJS(report)("move", event.x, event.y);
    })
    .onFinalize((event) => {
      "worklet";
      if (report) runOnJS(report)("up", event.x, event.y);
      opacity.set(withDelay(LINGER_MS, withTiming(0, { duration: 260 })));
      scale.set(withDelay(LINGER_MS, withTiming(0.6, { duration: 260 })));
    });
}

function useLaserStyles({ x, y, opacity, scale }: Laser) {
  const halo = useAnimatedStyle(() => ({
    opacity: opacity.get() * 0.28,
    transform: [
      { translateX: x.get() - HALO / 2 },
      { translateY: y.get() - HALO / 2 },
      { scale: scale.get() },
    ],
  }));
  const dot = useAnimatedStyle(() => ({
    opacity: opacity.get(),
    transform: [
      { translateX: x.get() - DOT / 2 },
      { translateY: y.get() - DOT / 2 },
    ],
  }));
  return { halo, dot };
}

/**
 * Pointer mode over what is shown: touches never reach it; a laser dot
 * follows the finger instead, like the webapp's pointing cursor, and a red
 * frame marks the mode. Over an app the native layer records where the
 * finger was and what is under it; over pictures and files `onPointer`
 * reports it.
 */
export function PointerOverlay({
  onPointer,
  testID = "pointer-overlay",
}: {
  onPointer?: PointerOverlayEvent;
  testID?: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  const red = statusColor("critical", theme);
  const x = useSharedValue(-HALO);
  const y = useSharedValue(-HALO);
  const opacity = useSharedValue(0);
  const scale = useSharedValue(0.6);
  const laser = useMemo(
    () => ({ x, y, opacity, scale }),
    [x, y, opacity, scale],
  );
  const latestPointer = useLatest(onPointer);
  const reports = Boolean(onPointer);
  const gesture = useMemo(
    () =>
      laserGesture({
        laser,
        testID,
        report: reports
          ? (event, px, py) => latestPointer()?.(event, px, py)
          : undefined,
      }),
    [laser, latestPointer, reports, testID],
  );
  const { halo, dot } = useLaserStyles(laser);
  return (
    <Animated.View
      entering={FadeIn.duration(160)}
      exiting={FadeOut.duration(160)}
      style={StyleSheet.absoluteFill}
      testID={testID}
    >
      <GestureDetector gesture={gesture}>
        <View style={StyleSheet.absoluteFill} collapsable={false}>
          <View
            pointerEvents="none"
            style={[styles.frame, { borderColor: red }]}
          />
          <Animated.View
            pointerEvents="none"
            style={[styles.halo, { backgroundColor: red }, halo]}
          />
          <Animated.View
            pointerEvents="none"
            style={[styles.dot, { backgroundColor: red }, dot]}
          />
        </View>
      </GestureDetector>
    </Animated.View>
  );
}

const styles = StyleSheet.create({
  frame: {
    position: "absolute",
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    borderWidth: 3,
    opacity: 0.55,
  },
  halo: {
    position: "absolute",
    width: HALO,
    height: HALO,
    borderRadius: HALO / 2,
  },
  dot: {
    position: "absolute",
    width: DOT,
    height: DOT,
    borderRadius: DOT / 2,
    borderWidth: 2,
    borderColor: "#fff",
  },
});
