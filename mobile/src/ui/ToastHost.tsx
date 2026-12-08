import React, { useEffect, useMemo, useState } from "react";
import {
  AccessibilityInfo,
  Animated,
  PanResponder,
  Platform,
  type PanResponderInstance,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import {
  CircleAlert,
  CircleCheck,
  Info,
  TriangleAlert,
} from "lucide-react-native";
import { useTheme, type OpenCuriaTheme } from "./theme";
import { armToast, dismissToast, useToastHost, type Toast } from "./toast";
import { ToastSurface } from "./ToastSurface";

/**
 * The toast on screen: the current one, or the last one while it animates
 * away. It animates in only once its card is mounted (a native-driven
 * animation that starts before its view exists never reaches it).
 */
function useToastPresence(toast: Toast | null): {
  shown: Toast | null;
  appearance: Animated.Value;
  drag: Animated.Value;
} {
  const [shown, setShown] = useState<Toast | null>(toast);
  const [appearance] = useState(() => new Animated.Value(0));
  const [drag] = useState(() => new Animated.Value(0));
  if (toast && toast !== shown) setShown(toast);

  useEffect(() => {
    // Only a toast on screen animates away; an empty host has nothing to hide.
    if (toast || !shown) return;
    Animated.timing(appearance, {
      toValue: 0,
      duration: 200,
      useNativeDriver: true,
    }).start(({ finished }) => {
      if (finished) setShown(null);
    });
  }, [appearance, shown, toast]);

  const visible = toast !== null && toast.id === shown?.id;
  useEffect(() => {
    if (!visible) return;
    drag.setValue(0);
    Animated.spring(appearance, {
      toValue: 1,
      speed: 18,
      bounciness: 5,
      useNativeDriver: true,
    }).start();
    armToast(shown.id);
    AccessibilityInfo.announceForAccessibility(
      [shown.title, shown.message].filter(Boolean).join(". "),
    );
  }, [appearance, drag, shown, visible]);

  return { shown, appearance, drag };
}

/** Up follows the finger and dismisses; down resists; a tap dismisses. */
function useToastGestures(
  drag: Animated.Value,
  id: number | undefined,
): PanResponderInstance {
  return useMemo(
    () =>
      PanResponder.create({
        onStartShouldSetPanResponder: () => true,
        onMoveShouldSetPanResponder: (_event, { dx, dy }) =>
          Math.abs(dy) > 4 && Math.abs(dy) > Math.abs(dx),
        onPanResponderMove: (_event, { dy }) => {
          drag.setValue(dy < 0 ? dy : dy * 0.15);
        },
        onPanResponderRelease: (_event, { dx, dy, vy }) => {
          const tap = Math.abs(dx) < 6 && Math.abs(dy) < 6;
          if (tap || dy < -18 || vy < -0.35) dismissToast(id);
          else
            Animated.spring(drag, {
              toValue: 0,
              speed: 20,
              bounciness: 0,
              useNativeDriver: true,
            }).start();
        },
        onPanResponderTerminate: () => {
          drag.setValue(0);
        },
      }),
    [drag, id],
  );
}

/**
 * Slides and scales in from above; the drag moves it on top of that (two
 * translations in a row add up, as one translation by their sum).
 */
function toastMotion(appearance: Animated.Value, drag: Animated.Value) {
  const offset = appearance.interpolate({
    inputRange: [0, 1],
    outputRange: [-28, 0],
  });
  const scale = appearance.interpolate({
    inputRange: [0, 1],
    outputRange: [0.94, 1],
  });
  return {
    opacity: appearance,
    transform: [{ translateY: offset }, { translateY: drag }, { scale }],
  };
}

function ToastContent({ toast }: { toast: Toast }): React.JSX.Element {
  const { theme } = useTheme();
  const { icon: Icon, color } = toneStyle(theme, toast.tone);
  return (
    <ToastSurface>
      <View style={styles.content}>
        <Icon size={18} color={color} strokeWidth={2.25} />
        <View style={styles.text}>
          <Text numberOfLines={2} style={[styles.title, { color: theme.text }]}>
            {toast.title}
          </Text>
          {toast.message ? (
            <Text
              numberOfLines={3}
              style={[styles.message, { color: theme.mutedText }]}
            >
              {toast.message}
            </Text>
          ) : null}
        </View>
      </View>
    </ToastSurface>
  );
}

/**
 * Shows `showToast` feedback at the top of its screen, like a quiet system
 * notification. Mount one per screen or modal sheet; only the one in front
 * shows the toast. Tap or swipe it up to dismiss.
 */
export function ToastHost(): React.JSX.Element | null {
  const insets = useSafeAreaInsets();
  const toast = useToastHost();
  const { shown, appearance, drag } = useToastPresence(toast);
  const gestures = useToastGestures(drag, toast?.id);

  if (!shown) return null;
  return (
    <View pointerEvents="box-none" style={styles.layer}>
      <Animated.View
        {...gestures.panHandlers}
        accessible
        accessibilityRole="alert"
        accessibilityLiveRegion="polite"
        accessibilityLabel={[shown.title, shown.message]
          .filter(Boolean)
          .join(", ")}
        accessibilityHint="Dismisses the message"
        accessibilityActions={[{ name: "activate" }]}
        onAccessibilityAction={() => {
          dismissToast(shown.id);
        }}
        testID="toast"
        style={[
          styles.toast,
          { top: insets.top + (Platform.OS === "ios" ? 4 : 8) },
          toastMotion(appearance, drag),
        ]}
      >
        <ToastContent toast={shown} />
      </Animated.View>
    </View>
  );
}

function toneStyle(theme: OpenCuriaTheme, tone: Toast["tone"]) {
  switch (tone) {
    case "success":
      return { icon: CircleCheck, color: theme.success };
    case "warning":
      return { icon: TriangleAlert, color: theme.warning };
    case "error":
      return { icon: CircleAlert, color: theme.danger };
    default:
      return { icon: Info, color: theme.mutedText };
  }
}

const styles = StyleSheet.create({
  layer: {
    position: "absolute",
    top: 0,
    right: 0,
    bottom: 0,
    left: 0,
    zIndex: 1000,
    elevation: 1000,
  },
  toast: {
    position: "absolute",
    alignSelf: "center",
    maxWidth: 440,
    marginHorizontal: 16,
  },
  content: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    minHeight: 44,
    paddingVertical: 10,
    paddingLeft: 14,
    paddingRight: 18,
  },
  text: { flexShrink: 1, gap: 1 },
  title: { fontSize: 14, lineHeight: 19, fontWeight: "600" },
  message: { fontSize: 13, lineHeight: 17 },
});
