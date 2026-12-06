import React, { useCallback, useEffect, useMemo, useRef } from "react";
import {
  Platform,
  Pressable,
  StyleSheet,
  View,
  useWindowDimensions,
} from "react-native";
import {
  Gesture,
  GestureDetector,
  type PanGesture,
} from "react-native-gesture-handler";
import Animated, {
  Easing,
  interpolate,
  useAnimatedStyle,
  useDerivedValue,
  useSharedValue,
  withSpring,
  withTiming,
  type SharedValue,
} from "react-native-reanimated";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { runOnJS } from "react-native-worklets";
import { HiddenBottomContext } from "../../ui/chromeInset";
import { useTheme } from "../../ui/theme";
import { useLatest } from "../../ui/useLatest";

export type SheetDetent = "half" | "full";

/** Critically damped, so the sheet settles without bouncing past its detent. */
const SPRING = {
  stiffness: 520,
  damping: 52,
  mass: 1,
  overshootClamping: true,
};
/**
 * Carries a sheet dragged away on at the finger's speed. Slightly bouncy, so
 * it reaches the screen's edge in about a quarter second, where clamping ends
 * it.
 */
const LEAVE_SPRING = {
  stiffness: 320,
  damping: 30,
  mass: 1,
  overshootClamping: true,
};
const OPEN_MS = 320;
const CLOSE_MS = 240;
/** Share of the screen the sheet takes at half height. */
const HALF_SHARE = 0.6;
const MIN_HALF = 360;
/** Drag distance and speed that move the sheet to the next detent. */
const DETENT_DISTANCE = 64;
const DETENT_VELOCITY = 600;
const DISMISS_DISTANCE = 120;
const DISMISS_VELOCITY = 1100;
const CORNER_RADIUS = Platform.OS === "ios" ? 28 : 24;
/** Gap above the sheet at full height, below the status bar. */
const TOP_GAP = 8;
/** Strip above the navigation bar that holds the grabber. */
const GRABBER_STRIP = Platform.OS === "ios" ? 12 : 16;
/**
 * Sheet surface below the screen's edge. Pulled past full height, the sheet
 * gives a little (never into the status bar) and shows no gap beneath.
 */
const BOTTOM_BLEED = TOP_GAP * 2;
/** Vertical travel before a drag on the header moves the sheet. */
const DRAG_SLOP = 6;

/** @internal Exported for its tests. */
export interface SheetGeometry {
  full: number;
  half: number;
}

/**
 * Heights of the sheet at its two detents for a screen.
 * @internal Exported for its tests.
 */
export function sheetGeometry(
  windowHeight: number,
  topInset: number,
): SheetGeometry {
  const full = Math.max(0, windowHeight - topInset - TOP_GAP);
  const half = Math.round(
    Math.min(full, Math.max(MIN_HALF, windowHeight * HALF_SHARE)),
  );
  return { full, half };
}

/**
 * How far the sheet's content, always laid out at full height, reaches below
 * the screen at `offset` (0 at full height). Between half and full height it
 * is the offset itself, so the composer docked to the content's bottom stays
 * on the screen's edge. Below half height the composer leaves with the sheet.
 * @internal Exported for its tests.
 */
export function sheetHiddenBottom(
  offset: number,
  geometry: SheetGeometry,
): number {
  "worklet";
  return Math.min(offset, geometry.full - geometry.half);
}

/**
 * Where a drag that began at `start` and was released at `offset` with
 * `velocity` (points per second, down positive) takes the sheet. A short drag
 * or flick moves it one detent; from full height a flick only reaches half
 * height, unless the sheet was already pulled below it.
 * @internal Exported for its tests.
 */
export function sheetReleaseTarget(
  start: number,
  offset: number,
  velocity: number,
  geometry: SheetGeometry,
): SheetDetent | "dismiss" {
  "worklet";
  const restHalf = geometry.full - geometry.half;
  const fromFull = start < restHalf / 2;
  if (
    offset > restHalf + DISMISS_DISTANCE ||
    (velocity > DISMISS_VELOCITY && (!fromFull || offset > restHalf))
  )
    return "dismiss";
  if (fromFull)
    return velocity > DETENT_VELOCITY || offset > DETENT_DISTANCE
      ? "half"
      : "full";
  return velocity < -DETENT_VELOCITY || offset < restHalf - DETENT_DISTANCE
    ? "full"
    : "half";
}

export interface CompanionSheetProps {
  /** Shown, or slid away below the screen. */
  open: boolean;
  detent: SheetDetent;
  onDetentChange: (detent: SheetDetent) => void;
  /** The user dragged the sheet away or tapped beside it. */
  onDismiss: () => void;
  /** The sheet finished sliding away. */
  onHidden: () => void;
  /**
   * Height of the content's navigation bar below the grabber; the grabber
   * and the bar drag the sheet, everything below scrolls.
   */
  barHeight: number;
  children: React.ReactNode;
  testID?: string;
}

/** Reports of the sheet to the screen and what the motion remembers. */
function useSheetReports({
  onDetentChange,
  onDismiss,
  onHidden,
}: Pick<CompanionSheetProps, "onDetentChange" | "onDismiss" | "onHidden">) {
  const latest = useLatest({ onDetentChange, onDismiss, onHidden });
  /** The sheet rests below the screen: before its first opening, or hidden. */
  const awayRef = useRef(true);
  /** A drag already carries the sheet away; closing must not restart it. */
  const draggedAwayRef = useRef(false);
  const hiddenNow = useCallback(() => {
    awayRef.current = true;
    latest().onHidden();
  }, [latest]);
  const dismissByDrag = useCallback(() => {
    draggedAwayRef.current = true;
    latest().onDismiss();
  }, [latest]);
  const changeDetent = useCallback(
    (next: SheetDetent) => {
      latest().onDetentChange(next);
    },
    [latest],
  );
  return { awayRef, draggedAwayRef, hiddenNow, dismissByDrag, changeDetent };
}

type SheetReports = ReturnType<typeof useSheetReports>;

/** The sheet's offset and where it can rest. */
interface SheetTrack {
  offset: SharedValue<number>;
  geometry: SheetGeometry;
  /** Offset of the half detent. */
  restHalf: number;
  /** Offset below the screen. */
  hidden: number;
}

/**
 * Opening slides in from below and closing slides away and reports it; a
 * new rest while open (a detent the screen chose, a rotated screen) springs.
 */
function useOpenMotion(
  open: boolean,
  rest: number,
  { offset, hidden }: SheetTrack,
  { awayRef, draggedAwayRef, hiddenNow }: SheetReports,
): void {
  const shown = useRef({ open: false, rest });
  useEffect(() => {
    const previous = shown.current;
    shown.current = { open, rest };
    if (open && !previous.open) {
      draggedAwayRef.current = false;
      if (awayRef.current) offset.set(hidden);
      awayRef.current = false;
      offset.set(
        withTiming(rest, {
          duration: OPEN_MS,
          easing: Easing.out(Easing.cubic),
        }),
      );
    } else if (open && rest !== previous.rest) {
      // After a drag this joins the release spring and keeps its speed.
      offset.set(withSpring(rest, SPRING));
    } else if (!open && previous.open && !draggedAwayRef.current) {
      offset.set(
        withTiming(
          hidden,
          { duration: CLOSE_MS, easing: Easing.in(Easing.cubic) },
          (finished) => {
            if (finished) runOnJS(hiddenNow)();
          },
        ),
      );
    }
  }, [open, rest, offset, hidden, awayRef, draggedAwayRef, hiddenNow]);
}

/**
 * Only touches that start in the top `dragZone` (the grabber and the
 * navigation bar) may drag; their buttons keep their taps, sideways moves go
 * to the content.
 */
function withDragZone(
  gesture: PanGesture,
  dragZone: number,
  touchStart: SharedValue<{ x: number; y: number }>,
): PanGesture {
  return gesture
    .manualActivation(true)
    .onTouchesDown((event, manager) => {
      "worklet";
      const touch = event.allTouches[0];
      if (!touch || event.numberOfTouches > 1 || touch.y > dragZone) {
        manager.fail();
        return;
      }
      touchStart.set({ x: touch.absoluteX, y: touch.absoluteY });
    })
    .onTouchesMove((event, manager) => {
      "worklet";
      const touch = event.allTouches[0];
      if (!touch) return;
      const dx = Math.abs(touch.absoluteX - touchStart.get().x);
      const dy = Math.abs(touch.absoluteY - touchStart.get().y);
      if (dx > DRAG_SLOP * 2 && dx > dy) manager.fail();
      else if (dy > DRAG_SLOP) manager.activate();
    });
}

/** The drag moves the sheet; the release picks a detent or dismisses. */
function withSheetDrag(
  gesture: PanGesture,
  track: SheetTrack & { start: SharedValue<number> },
  reports: Pick<SheetReports, "hiddenNow" | "dismissByDrag" | "changeDetent">,
): PanGesture {
  const { offset, start, geometry, hidden, restHalf } = track;
  const { hiddenNow, dismissByDrag, changeDetent } = reports;
  return gesture
    .onStart(() => {
      "worklet";
      start.set(offset.get());
    })
    .onUpdate((event) => {
      "worklet";
      const next = start.get() + event.translationY;
      // A little give above full height, none past the screen's bottom.
      offset.set(
        next < 0 ? Math.max(-TOP_GAP, next / 4) : Math.min(next, hidden),
      );
    })
    .onEnd((event) => {
      "worklet";
      // The sheet keeps the finger's speed on its way, like UIKit's
      // sheets, instead of stopping and starting over.
      const velocity = event.velocityY;
      const target = sheetReleaseTarget(
        start.get(),
        offset.get(),
        velocity,
        geometry,
      );
      if (target === "dismiss") {
        // Leaves right away on the UI thread; the screen only learns it.
        offset.set(
          withSpring(hidden, { ...LEAVE_SPRING, velocity }, (finished) => {
            if (finished) runOnJS(hiddenNow)();
          }),
        );
        runOnJS(dismissByDrag)();
        return;
      }
      offset.set(
        withSpring(target === "full" ? 0 : restHalf, { ...SPRING, velocity }),
      );
      runOnJS(changeDetent)(target);
    });
}

/** The pan of the grabber and navigation bar; a closing sheet ignores it. */
function useSheetPan(
  open: boolean,
  dragZone: number,
  track: SheetTrack,
  reports: SheetReports,
): PanGesture {
  const start = useSharedValue(0);
  const touchStart = useSharedValue({ x: 0, y: 0 });
  const { offset, geometry, hidden, restHalf } = track;
  const { hiddenNow, dismissByDrag, changeDetent } = reports;
  return useMemo(
    () =>
      withSheetDrag(
        withDragZone(
          Gesture.Pan()
            .withTestId("companion-sheet-drag")
            // A closing sheet is on its way out; grabbing it would strand it.
            .enabled(open),
          dragZone,
          touchStart,
        ),
        { offset, start, geometry, hidden, restHalf },
        { hiddenNow, dismissByDrag, changeDetent },
      ),
    [
      open,
      dragZone,
      touchStart,
      offset,
      start,
      geometry,
      hidden,
      restHalf,
      hiddenNow,
      dismissByDrag,
      changeDetent,
    ],
  );
}

/** Dims the app behind the sheet; a tap beside the sheet closes it. */
function SheetScrim({
  open,
  track,
  onDismiss,
  testID,
}: {
  open: boolean;
  track: SheetTrack;
  onDismiss: () => void;
  testID: string | undefined;
}): React.JSX.Element {
  const { offset, restHalf, hidden } = track;
  const scrimStyle = useAnimatedStyle(() => ({
    opacity: interpolate(
      offset.get(),
      [0, restHalf, hidden],
      [0.42, 0.22, 0],
      "clamp",
    ),
  }));
  return (
    <Animated.View
      pointerEvents={open ? "auto" : "none"}
      style={[StyleSheet.absoluteFill, styles.scrim, scrimStyle]}
    >
      <Pressable
        style={StyleSheet.absoluteFill}
        accessibilityRole="button"
        accessibilityLabel="Close"
        onPress={onDismiss}
        testID={testID ? `${testID}-scrim` : undefined}
      />
    </Animated.View>
  );
}

/**
 * A bottom sheet over an open app in two heights: half, with the app visible
 * above, and full. The grabber and the content's navigation bar drag it. The
 * content is laid out once at full height and only moves: at half height its
 * lower part rests below the screen (`HiddenBottomContext`), so the docked
 * composer stays put while the sheet grows or shrinks.
 */
export function CompanionSheet(props: CompanionSheetProps): React.JSX.Element {
  const { open, detent, barHeight, children, testID } = props;
  const { theme } = useTheme();
  const { height: windowHeight } = useWindowDimensions();
  const insets = useSafeAreaInsets();
  const geometry = useMemo(
    () => sheetGeometry(windowHeight, insets.top),
    [windowHeight, insets.top],
  );
  const restHalf = geometry.full - geometry.half;
  const hidden = geometry.full + 24;
  const offset = useSharedValue(hidden);
  const track: SheetTrack = { offset, geometry, restHalf, hidden };
  const reports = useSheetReports(props);
  useOpenMotion(open, detent === "full" ? 0 : restHalf, track, reports);
  const pan = useSheetPan(open, GRABBER_STRIP + barHeight, track, reports);
  const hiddenBottom = useDerivedValue(
    () => sheetHiddenBottom(offset.get(), geometry),
    [geometry],
  );
  const sheetStyle = useAnimatedStyle(() => ({
    transform: [{ translateY: offset.get() }],
  }));

  return (
    <View style={StyleSheet.absoluteFill} pointerEvents="box-none">
      <SheetScrim
        open={open}
        track={track}
        onDismiss={props.onDismiss}
        testID={testID}
      />
      <Animated.View
        testID={testID}
        style={[
          styles.sheet,
          {
            top: windowHeight - geometry.full,
            height: geometry.full + BOTTOM_BLEED,
            backgroundColor: theme.background,
          },
          sheetStyle,
        ]}
      >
        <HiddenBottomContext.Provider value={hiddenBottom}>
          <GestureDetector gesture={pan}>
            <View collapsable={false} style={{ height: geometry.full }}>
              <View style={styles.grabberStrip}>
                <View
                  style={[styles.grabber, { backgroundColor: theme.border }]}
                />
              </View>
              <View style={styles.content}>{children}</View>
            </View>
          </GestureDetector>
        </HiddenBottomContext.Provider>
      </Animated.View>
    </View>
  );
}

const styles = StyleSheet.create({
  scrim: { backgroundColor: "#000" },
  sheet: {
    position: "absolute",
    left: 0,
    right: 0,
    borderTopLeftRadius: CORNER_RADIUS,
    borderTopRightRadius: CORNER_RADIUS,
    borderCurve: "continuous",
    overflow: "hidden",
    shadowColor: "#000",
    shadowOpacity: 0.18,
    shadowRadius: 18,
    shadowOffset: { width: 0, height: -2 },
    elevation: 24,
  },
  grabberStrip: {
    height: GRABBER_STRIP,
    alignItems: "center",
    paddingTop: Platform.OS === "ios" ? 5 : 8,
  },
  grabber: { width: 36, height: 5, borderRadius: 3 },
  content: { flex: 1 },
});
