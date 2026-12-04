import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  Animated,
  Platform,
  StyleSheet,
  View,
  type LayoutChangeEvent,
} from "react-native";
import {
  KeyboardController,
  KeyboardGestureArea,
  useKeyboardAnimation,
  useReanimatedKeyboardAnimation,
} from "react-native-keyboard-controller";
import Reanimated, {
  makeMutable,
  useAnimatedReaction,
  useAnimatedStyle,
  useDerivedValue,
  useSharedValue,
  type DerivedValue,
  type SharedValue,
} from "react-native-reanimated";
import { Gesture, GestureDetector } from "react-native-gesture-handler";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { runOnJS } from "react-native-worklets";
import { useChromeTopInset, useHiddenBottom } from "../ui/chromeInset";
import { useTheme } from "../ui/theme";

/** Links the composer input to the keyboard's interactive-dismiss area. */
export const COMPOSER_INPUT_NATIVE_ID = "chat-composer-input";

/** Space between the docked composer and the top of an open keyboard. */
const KEYBOARD_GAP = 8;
/** Empty editor, toolbar and surface padding before the first native layout. */
const ESTIMATED_COMPOSER_HEIGHT = 104;
/** Transcript kept visible above the composer sheet stack. */
const SHEET_TRANSCRIPT_GAP = 72;
/** Share of the chat the sheet stack may cover while the keyboard is closed. */
const SHEET_MAX_SHARE = 0.55;
/** The sheet stack keeps its header and actions even on a short screen. */
const SHEET_MIN_HEIGHT = 168;
/** Downward pull on the composer that hands the keyboard its close animation. */
const COMPOSER_PULL = 12;
const IS_IOS = Platform.OS === "ios";
/**
 * Android 11+ hands keyboard insets to the gesture area so the IME follows the
 * finger; iOS uses the transcript's native interactive dismissal.
 */
const ANDROID_INTERACTIVE = Platform.OS === "android" && Platform.Version >= 30;
/**
 * On iPhone the dismiss area extends up to the composer, so a drag reaching the
 * composer takes the keyboard along. iPad skips it: a minimized hardware
 * keyboard can swallow the extender's keyboard events.
 */
const EXTENDS_DISMISS_AREA = Platform.OS === "ios" && !Platform.isPad;

/**
 * Scrolls the transcript to its newest message.
 * @internal Exported for its tests.
 */
export type TranscriptScrollToEnd = () => Promise<void>;

/** One translation of the dock's movement (several add up). */
interface DockTransform {
  translateY: Animated.AnimatedInterpolation<number>;
}

export interface ChatLayoutValue {
  /**
   * Docked composer, its sheet stack and bottom inset, plus the layout's part
   * below the visible area (`HiddenBottomContext`); the transcript scrolls above.
   */
  dockHeight: SharedValue<number>;
  /** The same height for layout on the JavaScript side. */
  dockOffset: number;
  /**
   * Transforms that move content with the dock: `share` 1 follows it, ½
   * moves half as far. Negative while the keyboard is open; natively driven
   * by keyboard frames, so it never waits for JavaScript or React.
   */
  dockShift: (share: number) => DockTransform[];
  /** Visible keyboard height, for gesture worklets. */
  keyboardHeight: DerivedValue<number>;
  /** Bottom inset the open keyboard covers; matches the dock's offset. */
  keyboardOffset: number;
  keyboardDismissMode: "interactive" | "on-drag" | "none";
  /** The composer reports its core height (without sheets or banners). */
  onComposerLayout: (event: LayoutChangeEvent) => void;
  /** The composer sheet stack reports the height it adds above the composer. */
  onSheetsHeight: (height: number) => void;
  /** Tallest the sheet stack may grow while keeping some transcript visible. */
  sheetMaxHeight: DerivedValue<number>;
  /** The transcript registers how to reach its end; returns an unregister. */
  registerScrollToEnd: (scrollToEnd: TranscriptScrollToEnd) => () => void;
  /** Closes the keyboard; after a send it also reveals the newest messages. */
  dismissKeyboard: (options?: { revealLatest?: boolean }) => void;
}

const zero = makeMutable(0);
const unbounded = makeMutable(Number.MAX_SAFE_INTEGER);

/** Static geometry for transcripts rendered outside a chat layout (tests, previews). */
const DETACHED: ChatLayoutValue = {
  dockHeight: zero,
  dockOffset: 0,
  dockShift: () => [],
  keyboardHeight: zero,
  keyboardOffset: 0,
  keyboardDismissMode: IS_IOS ? "interactive" : "on-drag",
  onComposerLayout: () => undefined,
  onSheetsHeight: () => undefined,
  sheetMaxHeight: unbounded,
  registerScrollToEnd: () => () => undefined,
  dismissKeyboard: () => {
    void KeyboardController.dismiss().catch(() => undefined);
  },
};

const ChatLayoutContext = createContext<ChatLayoutValue>(DETACHED);

/** Geometry and keyboard actions shared by the transcript and the composer. */
export function useChatLayout(): ChatLayoutValue {
  return useContext(ChatLayoutContext);
}

export interface ChatLayoutProps {
  /** The transcript; it fills the screen and scrolls beneath the composer. */
  children: React.ReactNode;
  /** Composer docked to the bottom edge, riding on top of the keyboard. */
  composer?: React.ReactNode;
  /** Chrome drawn above the transcript, such as status banners. */
  overlay?: React.ReactNode;
}

/** Heights the composer and its sheet stack report, mirrored on the UI thread. */
function useDockHeights(docked: boolean, restingInset: number) {
  const [composerHeight, setComposerHeight] = useState(
    ESTIMATED_COMPOSER_HEIGHT,
  );
  const [sheetsHeight, setSheetsHeight] = useState(0);
  const heights = useRef({ composer: ESTIMATED_COMPOSER_HEIGHT, sheets: 0 });
  const dockOffset =
    (docked ? composerHeight + sheetsHeight : 0) + restingInset;
  /** The dock's own height; `dockHeight` adds the hidden bottom to it. */
  const dockBase = useSharedValue(dockOffset);
  useEffect(() => {
    dockBase.set(dockOffset);
  }, [dockBase, dockOffset]);
  const hiddenBottom = useHiddenBottom();
  const dockHeight = useSharedValue(dockOffset);
  // A sheet moving between its heights changes this every frame; the
  // transcript's end follows on the UI thread like it follows the keyboard.
  useAnimatedReaction(
    () => dockBase.get() + hiddenBottom.get(),
    (height) => {
      dockHeight.set(height);
    },
    [dockBase, dockHeight, hiddenBottom],
  );
  const report = useCallback(
    (part: "composer" | "sheets", height: number) => {
      heights.current[part] = height;
      // The transcript inset follows on the UI thread before React re-renders.
      dockBase.set(
        heights.current.composer + heights.current.sheets + restingInset,
      );
      if (part === "composer") setComposerHeight(height);
      else setSheetsHeight(height);
    },
    [dockBase, restingInset],
  );
  const onComposerLayout = useCallback(
    (event: LayoutChangeEvent) => {
      report("composer", Math.round(event.nativeEvent.layout.height));
    },
    [report],
  );
  const onSheetsHeight = useCallback(
    (height: number) => {
      report("sheets", Math.max(0, Math.round(height)));
    },
    [report],
  );
  return {
    composerHeight,
    sheetsHeight,
    dockOffset,
    dockHeight,
    onComposerLayout,
    onSheetsHeight,
  };
}

/**
 * The dock's movement with the keyboard: the keyboard's height plus the same
 * proportional offset as the transcript's keyboard padding, so the composer
 * and the newest message move as one.
 */
function useDockShift(
  keyboardOffset: number,
): (share: number) => DockTransform[] {
  const keyboard = useKeyboardAnimation();
  return useCallback(
    (share: number) => [
      {
        translateY: keyboard.height.interpolate({
          inputRange: [0, 1],
          outputRange: [0, share],
        }),
      },
      {
        translateY: keyboard.progress.interpolate({
          inputRange: [0, 1],
          outputRange: [0, share * keyboardOffset],
        }),
      },
    ],
    [keyboard.height, keyboard.progress, keyboardOffset],
  );
}

/** Tallest the sheet stack may grow while keeping some transcript visible. */
function useSheetMaxHeight({
  layoutHeight,
  composerHeight,
  restingInset,
}: {
  layoutHeight: number;
  composerHeight: number;
  restingInset: number;
}): DerivedValue<number> {
  const chromeTop = useChromeTopInset();
  const hiddenBottom = useHiddenBottom();
  const { height: keyboardShift } = useReanimatedKeyboardAnimation();
  return useDerivedValue(() => {
    const visibleHeight = layoutHeight - Math.max(0, hiddenBottom.get());
    return Math.max(
      SHEET_MIN_HEIGHT,
      Math.min(
        visibleHeight * SHEET_MAX_SHARE,
        visibleHeight -
          chromeTop -
          SHEET_TRANSCRIPT_GAP -
          composerHeight -
          Math.max(-keyboardShift.get() + KEYBOARD_GAP, restingInset),
      ),
    );
  }, [chromeTop, composerHeight, hiddenBottom, layoutHeight, restingInset]);
}

/** The transcript's way to its end, and closing the keyboard after a send. */
function useTranscriptReveal() {
  const scrollToEnd = useRef<TranscriptScrollToEnd | null>(null);
  const registerScrollToEnd = useCallback((next: TranscriptScrollToEnd) => {
    scrollToEnd.current = next;
    return () => {
      if (scrollToEnd.current === next) scrollToEnd.current = null;
    };
  }, []);
  const dismissKeyboard = useCallback(
    ({ revealLatest = false }: { revealLatest?: boolean } = {}) => {
      const closing = KeyboardController.dismiss().catch(() => undefined);
      // At the end, the transcript already lowers with the closing keyboard
      // and keeps following; otherwise it scrolls once the keyboard is down.
      if (revealLatest)
        void closing.then(() => scrollToEnd.current?.()).catch(() => undefined);
    },
    [],
  );
  return { registerScrollToEnd, dismissKeyboard };
}

const KEYBOARD_DISMISS_MODE: ChatLayoutValue["keyboardDismissMode"] = IS_IOS
  ? "interactive"
  : ANDROID_INTERACTIVE
    ? "none"
    : "on-drag";

/**
 * The composer docked at the visible bottom edge (the layout may reach below
 * it), riding on the keyboard above a scrim that fades out the transcript.
 */
function Dock({
  style,
  children,
}: {
  style: { paddingBottom: number; transform: DockTransform[] };
  children: React.ReactNode;
}): React.JSX.Element {
  const { theme } = useTheme();
  const hiddenBottom = useHiddenBottom();
  const liftStyle = useAnimatedStyle(() => ({
    transform: [{ translateY: -hiddenBottom.get() }],
  }));
  return (
    <Reanimated.View
      pointerEvents="box-none"
      style={[styles.dock, liftStyle]}
      testID="chat-dock"
    >
      <Animated.View pointerEvents="box-none" style={style}>
        <View
          pointerEvents="none"
          style={[
            styles.scrim,
            {
              experimental_backgroundImage: `linear-gradient(to bottom, ${theme.background}00 0%, ${theme.background}99 45%, ${theme.background}E6 100%)`,
            },
          ]}
        />
        {children}
      </Animated.View>
    </Reanimated.View>
  );
}

/**
 * Chat surface in the style of native messengers: the transcript keeps a fixed
 * layout and only shifts its content, while the composer floats above it and
 * follows the keyboard frame by frame, including interactive dismissal.
 */
export function ChatLayout({
  children,
  composer,
  overlay,
}: ChatLayoutProps): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const restingInset = insets.bottom > 0 ? insets.bottom : 12;
  const keyboardOffset = Math.max(0, restingInset - KEYBOARD_GAP);
  const docked = composer != null;
  const dock = useDockHeights(docked, restingInset);
  const [layoutHeight, setLayoutHeight] = useState(0);
  const onRootLayout = useCallback((event: LayoutChangeEvent) => {
    setLayoutHeight(Math.round(event.nativeEvent.layout.height));
  }, []);
  const dismissArea = dock.composerHeight + dock.sheetsHeight + KEYBOARD_GAP;
  const dockShift = useDockShift(keyboardOffset);
  const dockStyle = useMemo(
    () => ({ paddingBottom: restingInset, transform: dockShift(1) }),
    [dockShift, restingInset],
  );
  const { height: keyboardShift } = useReanimatedKeyboardAnimation();
  const keyboardHeight = useDerivedValue(() => -keyboardShift.get());
  const sheetMaxHeight = useSheetMaxHeight({
    layoutHeight,
    composerHeight: dock.composerHeight,
    restingInset,
  });
  const { registerScrollToEnd, dismissKeyboard } = useTranscriptReveal();
  const { dockHeight, dockOffset, onComposerLayout, onSheetsHeight } = dock;
  const value = useMemo<ChatLayoutValue>(
    () => ({
      dockHeight,
      dockOffset,
      dockShift,
      keyboardHeight,
      keyboardOffset,
      keyboardDismissMode: KEYBOARD_DISMISS_MODE,
      onComposerLayout,
      onSheetsHeight,
      sheetMaxHeight,
      registerScrollToEnd,
      dismissKeyboard,
    }),
    [
      dismissKeyboard,
      dockHeight,
      dockOffset,
      dockShift,
      keyboardHeight,
      keyboardOffset,
      onComposerLayout,
      onSheetsHeight,
      registerScrollToEnd,
      sheetMaxHeight,
    ],
  );

  return (
    <ChatLayoutContext.Provider value={value}>
      <View
        onLayout={onRootLayout}
        style={[styles.root, { backgroundColor: theme.background }]}
      >
        <KeyboardGestureArea
          style={styles.root}
          interpolator="ios"
          offset={docked ? dismissArea : 0}
          {...(EXTENDS_DISMISS_AREA && docked
            ? { textInputNativeID: COMPOSER_INPUT_NATIVE_ID }
            : {})}
        >
          {children}
        </KeyboardGestureArea>
        {docked ? <Dock style={dockStyle}>{composer}</Dock> : null}
        {overlay}
      </View>
    </ChatLayoutContext.Provider>
  );
}

/** A quick downward pull that does not hold and stays roughly vertical. */
function pullDecision(
  dx: number,
  dy: number,
  heldMs: number,
): "fail" | "activate" | null {
  "worklet";
  if (heldMs > 450 || dy < -8 || Math.abs(dx) > 16) return "fail";
  if (dy >= COMPOSER_PULL && dy > Math.abs(dx) * 1.5) return "activate";
  return null;
}

function composerPullGesture({
  enabled,
  keyboardHeight,
  start,
  dismiss,
}: {
  enabled: boolean;
  keyboardHeight: DerivedValue<number>;
  start: SharedValue<{ x: number; y: number; time: number }>;
  dismiss: () => void;
}) {
  return Gesture.Pan()
    .enabled(enabled)
    .manualActivation(true)
    .onTouchesDown((event, manager) => {
      "worklet";
      const touch = event.allTouches[0];
      if (!touch || event.numberOfTouches > 1 || keyboardHeight.get() <= 0) {
        manager.fail();
        return;
      }
      start.set({ x: touch.absoluteX, y: touch.absoluteY, time: Date.now() });
    })
    .onTouchesMove((event, manager) => {
      "worklet";
      const touch = event.allTouches[0];
      if (!touch) return;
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
      manager.fail();
    })
    .onStart(() => {
      "worklet";
      runOnJS(dismiss)();
    });
}

/**
 * Lets the composer be pulled down to close the keyboard. On Android 11+ the
 * keyboard follows the finger; elsewhere a short, quick pull starts the native
 * close animation and the dock rides along. Holds (caret, selection), side
 * swipes and drafts that scroll keep their native text gestures.
 */
export function ComposerDismissArea({
  enabled,
  children,
}: {
  enabled: boolean;
  /** A single native view: the composer surface. */
  children: React.ReactElement;
}): React.JSX.Element {
  const { dismissKeyboard, keyboardHeight } = useChatLayout();
  const start = useSharedValue({ x: 0, y: 0, time: 0 });
  const dismiss = useCallback(() => {
    dismissKeyboard();
  }, [dismissKeyboard]);
  const pull = useMemo(
    () => composerPullGesture({ enabled, keyboardHeight, start, dismiss }),
    [dismiss, enabled, keyboardHeight, start],
  );
  if (ANDROID_INTERACTIVE)
    return (
      <KeyboardGestureArea
        interpolator="linear"
        enableSwipeToDismiss={enabled}
        showOnSwipeUp={false}
      >
        {children}
      </KeyboardGestureArea>
    );
  return <GestureDetector gesture={pull}>{children}</GestureDetector>;
}

const styles = StyleSheet.create({
  root: { flex: 1 },
  // Fills the layout so the keyboard lifts the composer inside the dock's
  // bounds: Android hands taps to native controls only within every ancestor.
  dock: {
    position: "absolute",
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    justifyContent: "flex-end",
  },
  scrim: { position: "absolute", left: 0, right: 0, top: -18, bottom: 0 },
});
