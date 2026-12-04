import React, { useCallback, useEffect, useMemo } from "react";
import {
  BackHandler,
  Platform,
  Pressable,
  StyleSheet,
  View,
  useWindowDimensions,
} from "react-native";
import { Gesture, GestureDetector } from "react-native-gesture-handler";
import { KeyboardController } from "react-native-keyboard-controller";
import Animated, {
  useAnimatedStyle,
  useSharedValue,
  withSpring,
  type SharedValue,
} from "react-native-reanimated";
import { runOnJS } from "react-native-worklets";
import { useTheme } from "./theme";
import { useLatest } from "./useLatest";

/** Critically damped, so the chat settles without bouncing past its edge. */
const SPRING = {
  stiffness: 1000,
  damping: 500,
  mass: 3,
  overshootClamping: true,
};
/** Horizontal travel before a swipe claims the touch. */
const SWIPE_SLOP = 10;
/** A finger resting this long is a hold (selection, context menu), not a swipe. */
const HOLD_MS = 250;
const FLING_VELOCITY = 500;
/** Part of the chat that stays visible beside the open sidebar. */
const CHAT_PEEK = 72;
const MAX_SIDEBAR_WIDTH = 360;
const CORNER_RADIUS = Platform.OS === "ios" ? 36 : 24;

export interface SlideDrawerProps {
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
  /** Navigation revealed beneath the chat. */
  sidebar: React.ReactNode;
  /** The chat surface that slides aside. */
  children: React.ReactNode;
}

/** The drawer's motion, shared between the JS and UI threads. */
interface DrawerMotion {
  /** 0 closed … 1 open, following the finger while dragging. */
  progress: SharedValue<number>;
  /** Where the drawer settles: 0 or 1. */
  target: SharedValue<number>;
  dragging: SharedValue<boolean>;
  start: SharedValue<{ x: number; y: number; time: number; progress: number }>;
}

interface SwipeTouch {
  dx: number;
  dy: number;
  heldMs: number;
  closed: boolean;
}

/** Whether a touch has become the drawer's swipe, someone else's, or neither yet. */
function swipeDecision({
  dx,
  dy,
  heldMs,
  closed,
}: SwipeTouch): "fail" | "activate" | null {
  "worklet";
  if (Math.abs(dy) > SWIPE_SLOP && Math.abs(dy) > Math.abs(dx)) return "fail";
  if (heldMs > HOLD_MS) return "fail";
  if (closed ? dx < -SWIPE_SLOP : dx > SWIPE_SLOP) return "fail";
  if (Math.abs(dx) > SWIPE_SLOP && Math.abs(dx) > Math.abs(dy) * 1.5)
    return "activate";
  return null;
}

/** A fling settles in its direction; otherwise the nearer state wins. */
function settleTarget(position: number, velocityX: number): number {
  "worklet";
  if (Math.abs(velocityX) > FLING_VELOCITY) return velocityX > 0 ? 1 : 0;
  return position > 0.5 ? 1 : 0;
}

function slideGesture(
  motion: DrawerMotion,
  sidebarWidth: number,
  handlers: { dismissKeyboard: () => void; settle: (open: boolean) => void },
) {
  const { progress, target, dragging, start } = motion;
  return Gesture.Pan()
    .manualActivation(true)
    .onTouchesDown((event, manager) => {
      "worklet";
      const touch = event.allTouches[0];
      if (!touch || event.numberOfTouches > 1) {
        manager.fail();
        return;
      }
      start.set({
        x: touch.absoluteX,
        y: touch.absoluteY,
        time: Date.now(),
        progress: progress.get(),
      });
    })
    .onTouchesMove((event, manager) => {
      "worklet";
      const touch = event.allTouches[0];
      if (!touch || dragging.get()) return;
      const origin = start.get();
      const decision = swipeDecision({
        dx: touch.absoluteX - origin.x,
        dy: touch.absoluteY - origin.y,
        heldMs: Date.now() - origin.time,
        closed: target.get() === 0,
      });
      if (decision === "fail") manager.fail();
      else if (decision === "activate") manager.activate();
    })
    .onTouchesUp((_event, manager) => {
      "worklet";
      if (!dragging.get()) manager.fail();
    })
    .onStart(() => {
      "worklet";
      dragging.set(true);
      runOnJS(handlers.dismissKeyboard)();
    })
    .onUpdate((event) => {
      "worklet";
      const position = start.get().progress + event.translationX / sidebarWidth;
      progress.set(Math.min(1, Math.max(0, position)));
    })
    .onFinalize((event) => {
      "worklet";
      if (!dragging.get()) return;
      dragging.set(false);
      // The final translation also covers moves coalesced after the last update.
      const position = start.get().progress + event.translationX / sidebarWidth;
      const next = settleTarget(position, event.velocityX);
      target.set(next);
      progress.set(
        withSpring(next, {
          ...SPRING,
          velocity: event.velocityX / sidebarWidth,
        }),
      );
      runOnJS(handlers.settle)(next === 1);
    });
}

/** The sidebar parallax, the sliding chat card, its corners and its dimming. */
function useDrawerStyles(progress: SharedValue<number>, sidebarWidth: number) {
  const sidebar = useAnimatedStyle(() => ({
    opacity: 0.4 + progress.get() * 0.6,
    transform: [{ translateX: (progress.get() - 1) * sidebarWidth * 0.18 }],
  }));
  const chat = useAnimatedStyle(() => ({
    transform: [{ translateX: progress.get() * sidebarWidth }],
  }));
  const corner = useAnimatedStyle(() => ({
    borderRadius: progress.get() * CORNER_RADIUS,
  }));
  const scrim = useAnimatedStyle(() => ({
    opacity: progress.get(),
    borderRadius: progress.get() * CORNER_RADIUS,
  }));
  return { sidebar, chat, corner, scrim };
}

/** Follows `open` from outside and closes on Android's back button. */
function useDrawerState(
  open: boolean,
  motion: DrawerMotion,
  handlers: { dismissKeyboard: () => void; onClose: () => void },
): void {
  const { progress, target } = motion;
  const { dismissKeyboard } = handlers;
  const latest = useLatest(handlers);
  useEffect(() => {
    const next = open ? 1 : 0;
    if (open) dismissKeyboard();
    // A finished swipe already animates toward the state it reports.
    if (target.get() === next) return;
    target.set(next);
    progress.set(withSpring(next, SPRING));
  }, [open, progress, target, dismissKeyboard]);

  useEffect(() => {
    if (!open || Platform.OS !== "android") return;
    const handler = BackHandler.addEventListener("hardwareBackPress", () => {
      latest().onClose();
      return true;
    });
    return () => {
      handler.remove();
    };
  }, [open, latest]);
}

function dismissKeyboard(): void {
  void KeyboardController.dismiss().catch(() => undefined);
}

/** Dims the chat card beside the open sidebar. */
function Scrim({
  style,
}: {
  style: ReturnType<typeof useDrawerStyles>["scrim"];
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Animated.View
      pointerEvents="none"
      style={[
        styles.fill,
        {
          borderColor: theme.border,
          backgroundColor:
            theme.scheme === "dark"
              ? "rgba(0, 0, 0, 0.45)"
              : "rgba(0, 0, 0, 0.08)",
        },
        styles.scrim,
        style,
      ]}
    />
  );
}

/**
 * Claude-style navigation: the chat slides right as a rounded, dimmed card and
 * reveals the sidebar beneath it. A horizontal swipe anywhere opens or closes
 * it, vertical scrolling and held fingers keep their own gestures, and tapping
 * the visible chat edge closes it again.
 */
export function SlideDrawer({
  open,
  onOpen,
  onClose,
  sidebar,
  children,
}: SlideDrawerProps): React.JSX.Element {
  const { theme } = useTheme();
  const { width } = useWindowDimensions();
  const sidebarWidth = Math.min(width - CHAT_PEEK, MAX_SIDEBAR_WIDTH);
  const progress = useSharedValue(open ? 1 : 0);
  const target = useSharedValue(open ? 1 : 0);
  const dragging = useSharedValue(false);
  const start = useSharedValue({ x: 0, y: 0, time: 0, progress: 0 });
  const motion = useMemo(
    () => ({ progress, target, dragging, start }),
    [progress, target, dragging, start],
  );
  const latest = useLatest({ onOpen, onClose });
  const settle = useCallback(
    (next: boolean) => {
      if (next) latest().onOpen();
      else latest().onClose();
    },
    [latest],
  );
  useDrawerState(open, motion, { dismissKeyboard, onClose });
  const pan = useMemo(
    () => slideGesture(motion, sidebarWidth, { dismissKeyboard, settle }),
    [motion, settle, sidebarWidth],
  );
  const animated = useDrawerStyles(progress, sidebarWidth);

  return (
    <GestureDetector gesture={pan}>
      <View style={[styles.root, { backgroundColor: theme.sidebar }]}>
        <Animated.View
          testID="conversation-drawer"
          pointerEvents={open ? "auto" : "none"}
          accessibilityElementsHidden={!open}
          importantForAccessibility={open ? "auto" : "no-hide-descendants"}
          style={[styles.sidebar, { width: sidebarWidth }, animated.sidebar]}
        >
          {sidebar}
        </Animated.View>
        <Animated.View style={[styles.fill, animated.chat]}>
          <Animated.View
            accessibilityElementsHidden={open}
            importantForAccessibility={open ? "no-hide-descendants" : "auto"}
            style={[
              styles.fill,
              styles.clip,
              { backgroundColor: theme.background },
              animated.corner,
            ]}
          >
            {children}
          </Animated.View>
          <Scrim style={animated.scrim} />
          {open ? (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Close sidebar"
              onPress={onClose}
              style={styles.fill}
              testID="drawer-scrim"
            />
          ) : null}
        </Animated.View>
      </View>
    </GestureDetector>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, overflow: "hidden" },
  fill: { position: "absolute", top: 0, right: 0, bottom: 0, left: 0 },
  sidebar: { position: "absolute", top: 0, bottom: 0, left: 0 },
  clip: { overflow: "hidden" },
  scrim: { borderWidth: StyleSheet.hairlineWidth },
});
