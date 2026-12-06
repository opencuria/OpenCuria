import React, { useCallback, useMemo, useState } from "react";
import {
  StyleSheet,
  Text,
  View,
  type StyleProp,
  type ViewStyle,
} from "react-native";
import { GestureDetector } from "react-native-gesture-handler";
import Animated, {
  useAnimatedStyle,
  useSharedValue,
  type SharedValue,
} from "react-native-reanimated";
import { useTheme } from "../../ui/theme";
import { trackpadIdle } from "./desktopGestures";
import type { DesktopViewport } from "./desktopViewport";
import { trackpadGesture, type TrackpadHandlers } from "./trackpadGesture";

export interface DesktopTrackpadProps extends Omit<
  TrackpadHandlers,
  "onTouch"
> {
  viewport: DesktopViewport;
  enabled: boolean;
  style?: StyleProp<ViewStyle>;
  children?: React.ReactNode;
}

/** The pad's border: idle, touched, or dragging with the button held. */
function usePressedBorder(pressed: SharedValue<number>) {
  const { theme } = useTheme();
  const idle = theme.border;
  const touched = theme.subtleText;
  const dragging = theme.primary;
  return useAnimatedStyle(() => {
    const level = pressed.get();
    return {
      borderColor: level > 1.5 ? dragging : level > 0.05 ? touched : idle,
    };
  }, [idle, touched, dragging]);
}

/** How the pad works, until it is first touched. */
function TrackpadHint(): React.JSX.Element {
  const { theme } = useTheme();
  const text = [styles.hintText, { color: theme.subtleText }];
  return (
    <View style={styles.hint} pointerEvents="none">
      <Text style={text}>
        Tap to click · Two fingers to scroll or right-click
      </Text>
      <Text style={text}>Double-tap and slide to drag</Text>
    </View>
  );
}

/**
 * A laptop trackpad for the remote pointer. One finger moves with
 * acceleration; a quick tap clicks on release, a two-finger tap
 * right-clicks and two fingers scroll. Double tap and slide (or hold still)
 * to drag with the left button held. Recognition is the pure state machine
 * of `desktopGestures`, run on the UI thread (`trackpadGesture`).
 */
export function DesktopTrackpad({
  viewport,
  enabled,
  onMove,
  onClick,
  onButton,
  onScroll,
  style,
  children,
}: DesktopTrackpadProps): React.JSX.Element {
  const { theme } = useTheme();
  const machine = useSharedValue(trackpadIdle());
  const timer = useSharedValue(-1);
  const pressed = useSharedValue(0);
  const [hint, setHint] = useState(true);
  const onTouch = useCallback(() => {
    setHint(false);
  }, []);
  const gesture = useMemo(
    () =>
      trackpadGesture(
        { viewport, machine, timer, pressed },
        { onMove, onClick, onButton, onScroll, onTouch },
        enabled,
      ),
    [
      viewport,
      machine,
      timer,
      pressed,
      onMove,
      onClick,
      onButton,
      onScroll,
      onTouch,
      enabled,
    ],
  );
  const border = usePressedBorder(pressed);

  return (
    <GestureDetector gesture={gesture}>
      <Animated.View
        testID="desktop-trackpad"
        accessibilityLabel="Trackpad"
        accessibilityHint="Move one finger to move the pointer, tap to click"
        style={[
          styles.pad,
          // Floating controls on the pad (keyboard) use surfaceMuted.
          { backgroundColor: theme.surface, opacity: enabled ? 1 : 0.45 },
          border,
          style,
        ]}
      >
        {hint ? <TrackpadHint /> : null}
        {children}
      </Animated.View>
    </GestureDetector>
  );
}

const styles = StyleSheet.create({
  pad: {
    borderRadius: 18,
    borderWidth: StyleSheet.hairlineWidth * 2,
    overflow: "hidden",
  },
  hint: {
    position: "absolute",
    left: 0,
    right: 0,
    top: 0,
    bottom: 0,
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 24,
    gap: 4,
  },
  hintText: { fontSize: 13, textAlign: "center" },
});
