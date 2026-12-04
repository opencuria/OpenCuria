import React, { useCallback, useMemo, useState } from "react";
import {
  Platform,
  StyleSheet,
  Text,
  View,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
} from "react-native";
import { Gesture, GestureDetector } from "react-native-gesture-handler";
import Animated, {
  interpolate,
  useAnimatedStyle,
  useSharedValue,
  withTiming,
  type SharedValue,
} from "react-native-reanimated";
import { runOnJS } from "react-native-worklets";
import { ChevronUp } from "lucide-react-native";
import { gestureThresholdHaptic } from "../platform/haptics";
import { useTheme } from "../ui/theme";
import { useLatest } from "../ui/useLatest";

/** Resting this close to the newest message still counts as its end. */
export const END_SLOP = 24;
/**
 * The transcript must rest this long after the reader's last scroll: momentum
 * is over, and a quick series of flicks down to the end never counts as a pull.
 */
const SETTLED_MS = 450;

/**
 * iOS: the scroll view always owns the drag; at the end it rubber-bands past
 * the newest message and the pull reads that overscroll. Points of visible
 * overscroll that open on release (about 80 points of finger travel).
 */
const BOUNCE_OPEN = 44;
/** A quick release opens with less overscroll. */
const BOUNCE_FLICK = 14;
/** UIKit release velocity, points per millisecond. */
const BOUNCE_VELOCITY = 0.5;

/**
 * Android: upward travel (dp) that claims the touch. The ScrollView takes a
 * vertical drag after its 8 dp touch slop, so the pull must claim it first;
 * at the end of the transcript that drag could not scroll anyway.
 */
const CLAIM = 6;
/** Upward travel that opens on release. */
const OPEN_DISTANCE = 72;
/** A quick upward flick opens with less travel. */
const OPEN_VELOCITY = 650;
const FLICK_DISTANCE = 24;
/** A finger resting this long is a hold (selection, context menu), not a pull. */
const HOLD_MS = 300;

const BOUNCES = Platform.OS === "ios";

type ScrollEvent = NativeSyntheticEvent<NativeScrollEvent>;

export interface EndPullState {
  /** The transcript rests at (or within `END_SLOP` of) its newest message. */
  atEnd: SharedValue<boolean>;
  /**
   * `Date.now()` of the latest scroll the reader drove (drag or momentum).
   * Programmatic scrolls, such as following a streaming reply, do not count.
   */
  lastScrollAt: SharedValue<number>;
}

/** Shared values the transcript keeps current for `useEndPull`. */
export function useEndPullState(): EndPullState {
  const atEnd = useSharedValue(true);
  const lastScrollAt = useSharedValue(0);
  return useMemo(() => ({ atEnd, lastScrollAt }), [atEnd, lastScrollAt]);
}

/** Distance between the visible end and the end of the scroll content. */
export function distanceFromEnd(event: ScrollEvent): number {
  const { contentOffset, contentSize, layoutMeasurement, contentInset } =
    event.nativeEvent;
  const end = Math.max(
    -contentInset.top,
    contentSize.height + contentInset.bottom - layoutMeasurement.height,
  );
  return end - contentOffset.y;
}

/** Scroll callbacks the transcript forwards; they also track reader scrolls. */
export interface EndPullScrollHandlers {
  onScroll: (event: ScrollEvent) => void;
  onScrollBeginDrag: (event: ScrollEvent) => void;
  onScrollEndDrag: (event: ScrollEvent) => void;
  onMomentumScrollBegin: () => void;
  onMomentumScrollEnd: () => void;
}

/** The pull's motion and the transcript state it reads, on the UI thread. */
interface PullValues extends EndPullState {
  progress: SharedValue<number>;
  armed: SharedValue<boolean>;
  active: SharedValue<boolean>;
  start: SharedValue<{ x: number; y: number; time: number }>;
}

interface PullHandlers {
  /** Called when the pull crosses its opening point, either way. */
  setReady: (next: boolean) => void;
  /** `shownReady`: the hint already said "Release to open". */
  open: (shownReady: boolean) => void;
}

/** Whether an armed touch became the pull, someone else's gesture, or neither yet. */
function pullDecision(
  dx: number,
  dy: number,
  heldMs: number,
): "fail" | "activate" | null {
  "worklet";
  if (dy > CLAIM || Math.abs(dx) > Math.abs(dy) + 2) return "fail";
  if (heldMs > HOLD_MS && dy > -CLAIM) return "fail";
  if (-dy >= CLAIM && -dy > Math.abs(dx) * 1.2) return "activate";
  return null;
}

/** Released far enough, or quickly enough, to open. */
function opensOnRelease(travel: number, velocityUp: number): boolean {
  "worklet";
  return (
    travel >= OPEN_DISTANCE ||
    (travel >= FLICK_DISTANCE && velocityUp >= OPEN_VELOCITY)
  );
}

/** Android: claim the drag before the ScrollView does. */
function androidPullGesture(
  values: PullValues,
  enabled: boolean,
  handlers: PullHandlers,
) {
  const { progress, armed, active, start, atEnd, lastScrollAt } = values;
  return Gesture.Pan()
    .enabled(enabled && !BOUNCES)
    .manualActivation(true)
    .onTouchesDown((event, manager) => {
      "worklet";
      const touch = event.allTouches[0];
      const now = Date.now();
      const settled = now - lastScrollAt.get() >= SETTLED_MS;
      if (!touch || event.numberOfTouches > 1 || !atEnd.get() || !settled) {
        armed.set(false);
        manager.fail();
        return;
      }
      armed.set(true);
      start.set({ x: touch.absoluteX, y: touch.absoluteY, time: now });
    })
    .onTouchesMove((event, manager) => {
      "worklet";
      const touch = event.allTouches[0];
      if (!touch || !armed.get()) return;
      const origin = start.get();
      const decision = pullDecision(
        touch.absoluteX - origin.x,
        touch.absoluteY - origin.y,
        Date.now() - origin.time,
      );
      if (decision === "fail") manager.fail();
      else if (decision === "activate") manager.activate();
    })
    .onTouchesUp((_event, manager) => {
      "worklet";
      if (!active.get()) manager.fail();
    })
    .onStart(() => {
      "worklet";
      active.set(true);
    })
    .onUpdate((event) => {
      "worklet";
      const next = Math.max(0, -event.translationY) / OPEN_DISTANCE;
      if (progress.get() >= 1 !== next >= 1)
        runOnJS(handlers.setReady)(next >= 1);
      progress.set(next);
    })
    .onEnd((event, success) => {
      "worklet";
      if (success && opensOnRelease(-event.translationY, -event.velocityY))
        runOnJS(handlers.open)(progress.get() >= 1);
    })
    .onFinalize(() => {
      "worklet";
      armed.set(false);
      active.set(false);
      if (progress.get() >= 1) runOnJS(handlers.setReady)(false);
      progress.set(withTiming(0, { duration: 180 }));
    });
}

/** Where the reader's own drag of the transcript stands. */
interface DragState {
  dragging: boolean;
  momentum: boolean;
  armed: boolean;
  /** The pull passed its opening point. */
  ready: boolean;
  startOffset: number;
}

/** Scroll tracking; on iOS also the rubber-band pull. */
function scrollTracking({
  drag,
  values,
  enabled,
  handlers,
}: {
  drag: DragState;
  values: PullValues;
  enabled: boolean;
  handlers: PullHandlers;
}): EndPullScrollHandlers {
  const { progress, atEnd, lastScrollAt } = values;
  const touched = () => {
    lastScrollAt.set(Date.now());
  };
  const showReady = (next: boolean) => {
    if (drag.ready === next) return;
    drag.ready = next;
    handlers.setReady(next);
  };
  const reset = () => {
    drag.armed = false;
    showReady(false);
    progress.set(withTiming(0, { duration: 180 }));
  };
  /** Overscroll past the drag's start at the end; negative scrolls back. */
  const travel = (event: ScrollEvent) =>
    event.nativeEvent.contentOffset.y - drag.startOffset;
  return {
    onScroll: (event) => {
      if (drag.dragging || drag.momentum) touched();
      if (!BOUNCES || !drag.armed || !drag.dragging) return;
      const distance = travel(event);
      if (distance < -END_SLOP) {
        // Scrolled back into the transcript: this drag is reading, not pulling.
        reset();
        return;
      }
      const next = Math.max(0, distance) / BOUNCE_OPEN;
      progress.set(next);
      showReady(next >= 1);
    },
    onScrollBeginDrag: (event) => {
      const settled = Date.now() - lastScrollAt.get() >= SETTLED_MS;
      const fromEnd = distanceFromEnd(event);
      drag.dragging = true;
      drag.momentum = false;
      drag.armed =
        BOUNCES && enabled && settled && (atEnd.get() || fromEnd <= END_SLOP);
      // The drag begins after UIKit's slop and may already overscroll a
      // little; count that, but never trust more than the slop.
      drag.startOffset =
        event.nativeEvent.contentOffset.y -
        Math.min(END_SLOP, Math.max(0, -fromEnd));
      touched();
    },
    onScrollEndDrag: (event) => {
      drag.dragging = false;
      touched();
      if (!drag.armed) return;
      const distance = travel(event);
      const velocity = event.nativeEvent.velocity?.y ?? 0;
      if (
        distance >= BOUNCE_OPEN ||
        (distance >= BOUNCE_FLICK && velocity >= BOUNCE_VELOCITY)
      )
        handlers.open(drag.ready);
      reset();
    },
    onMomentumScrollBegin: () => {
      drag.momentum = true;
      touched();
    },
    onMomentumScrollEnd: () => {
      drag.momentum = false;
      touched();
    },
  };
}

/**
 * Pull up past the newest message to open something above the chat. A pull
 * only arms when the finger lands while the transcript already rests at its
 * end and no scroll of the reader is still moving: scrolling down to the end,
 * momentum and reversing direction never open it. Following a streaming
 * reply does not count as scrolling. Horizontal swipes (sidebar) and holds
 * keep their own gestures. Crossing the opening point ticks once (haptics).
 */
export function useEndPull(
  state: EndPullState,
  onOpen: (() => void) | undefined,
): {
  gesture: ReturnType<typeof Gesture.Pan>;
  progress: SharedValue<number>;
  ready: boolean;
  scroll: EndPullScrollHandlers;
} {
  const progress = useSharedValue(0);
  const armed = useSharedValue(false);
  const active = useSharedValue(false);
  const start = useSharedValue({ x: 0, y: 0, time: 0 });
  const [ready, setReadyState] = useState(false);
  const latestOpen = useLatest(onOpen);
  const enabled = Boolean(onOpen);
  const { atEnd, lastScrollAt } = state;
  const values = useMemo(
    () => ({ progress, armed, active, start, atEnd, lastScrollAt }),
    [progress, armed, active, start, atEnd, lastScrollAt],
  );

  const setReady = useCallback((next: boolean) => {
    setReadyState(next);
    if (next) gestureThresholdHaptic();
  }, []);
  /** Opens; a quick flick that never showed "Release to open" still ticks. */
  const open = useCallback(
    (shownReady: boolean) => {
      if (!shownReady) gestureThresholdHaptic();
      latestOpen()?.();
    },
    [latestOpen],
  );
  const gesture = useMemo(
    () => androidPullGesture(values, enabled, { setReady, open }),
    [values, enabled, setReady, open],
  );
  const [drag] = useState<DragState>(() => ({
    dragging: false,
    momentum: false,
    armed: false,
    ready: false,
    startOffset: 0,
  }));
  const scroll = useMemo(
    () =>
      scrollTracking({ drag, values, enabled, handlers: { setReady, open } }),
    [drag, values, enabled, setReady, open],
  );

  return { gesture, progress, ready, scroll };
}

/** Wraps the transcript so a pull past its end can open the tools sheet. */
export function EndPullArea({
  gesture,
  children,
}: {
  gesture: ReturnType<typeof Gesture.Pan>;
  children: React.ReactElement;
}): React.JSX.Element {
  return <GestureDetector gesture={gesture}>{children}</GestureDetector>;
}

/** Quiet hint that follows the pull, above the composer. */
export function EndPullHint({
  progress,
  ready,
  label,
  bottom,
}: {
  progress: SharedValue<number>;
  ready: boolean;
  label: string;
  bottom: number;
}): React.JSX.Element {
  const { theme } = useTheme();
  const style = useAnimatedStyle(() => {
    const value = Math.min(progress.value, 1.25);
    return {
      opacity: interpolate(value, [0, 0.25, 1], [0, 0.7, 1], "clamp"),
      transform: [
        { translateY: interpolate(value, [0, 1.25], [12, -10], "clamp") },
        { scale: interpolate(value, [0, 1, 1.1], [0.9, 1, 1.04], "clamp") },
      ],
    };
  });
  return (
    <Animated.View
      pointerEvents="none"
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      style={[styles.hint, { bottom }, style]}
    >
      <View
        style={[
          styles.capsule,
          {
            backgroundColor: theme.surfaceMuted,
            borderColor: theme.border,
          },
        ]}
      >
        <ChevronUp size={15} color={theme.mutedText} />
        <Text style={[styles.label, { color: theme.text }]}>
          {ready ? "Release to open" : label}
        </Text>
      </View>
    </Animated.View>
  );
}

const styles = StyleSheet.create({
  hint: { position: "absolute", left: 0, right: 0, alignItems: "center" },
  capsule: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
    ...(Platform.OS === "android" ? { elevation: 2 } : {}),
  },
  label: { fontSize: 13, fontWeight: "600" },
});
