import React, {
  useCallback,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import {
  ActivityIndicator,
  Platform,
  StyleSheet,
  Text,
  View,
  useWindowDimensions,
  type LayoutChangeEvent,
} from "react-native";
import { Gesture, GestureDetector } from "react-native-gesture-handler";
import Animated, {
  FadeIn,
  FadeOut,
  useAnimatedStyle,
  useSharedValue,
  withSpring,
  type SharedValue,
} from "react-native-reanimated";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { runOnJS } from "react-native-worklets";
import { Check, X } from "lucide-react-native";
import { formatVoiceDuration } from "@opencuria/chat-core/voiceInput";
import { ComposerAction } from "../ui/ComposerAction";
import { ComposerSurface } from "../ui/ComposerSurface";
import { lightTapHaptic } from "../platform/haptics";
import { useInk } from "../ui/ink";
import { NativeSegmentedPicker } from "../ui/selection";
import { useTheme } from "../ui/theme";
import { useLatest } from "../ui/useLatest";
import { ToastSurface } from "../ui/ToastSurface";
import type { PointerMode } from "@opencuria/chat-core/visualRecording";
import type { RecordingPhase } from "../voice/voiceRecording";
import { RecordingLight, VoiceWaveform } from "./composer/ComposerVoice";
import type { ComposerVoiceMeter } from "../voice/composerVoice";

/** The composer's toolbar row (44) in its surface padding (6). */
const BAR_HEIGHT = 56;
const EDGE = 12;
const MAX_WIDTH = 440;
const MODES_WIDTH = 128;
const MODES: {
  value: PointerMode;
  label: string;
  accessibilityLabel: string;
}[] = [
  {
    value: "use",
    label: "Use",
    accessibilityLabel: "Use: taps, scrolling and zoom work as usual",
  },
  {
    value: "point",
    label: "Point",
    accessibilityLabel: "Point: show something without tapping it",
  },
];

/**
 * Where the bar rests in its container (`[x, y, width, height]`): known
 * before it renders, so the companion's native layer passes every other
 * touch to the app right away. `bottomOffset` keeps it above bottom chrome.
 */
export function recordingBarRegion(
  container: { width: number; height: number },
  insets: { top: number; bottom: number },
  atTop: boolean,
  bottomOffset = 0,
): [number, number, number, number] {
  const width = Math.min(container.width - EDGE * 2, MAX_WIDTH);
  const top = atTop
    ? insets.top + EDGE
    : container.height - insets.bottom - bottomOffset - EDGE - BAR_HEIGHT;
  return [(container.width - width) / 2, top, width, BAR_HEIGHT];
}
const HINT_MS = 5_000;
const METER_RENDER_MS = 250;
const SPRING = {
  stiffness: 420,
  damping: 40,
  mass: 1,
  overshootClamping: true,
};

export interface RecordingBarProps {
  phase: RecordingPhase;
  /** Time and levels; only the bar re-renders with them. */
  meter: ComposerVoiceMeter;
  mode: PointerMode;
  /** Offer Use/Point: what is shown takes pointers. */
  modes: boolean;
  onModeChange: (mode: PointerMode) => void;
  onCancel: () => void;
  onFinish: () => void;
  /** At the top edge of its container, else at the bottom. */
  atTop: boolean;
  onAtTopChange: (atTop: boolean) => void;
  /** Shown for a few seconds as the bar appears, while it offers modes. */
  hint?: string | undefined;
  /** Rests this far above the bottom edge, e.g. above a thumbnail strip. */
  bottomOffset?: number | undefined;
}

/** Four renders a second are enough; the JS thread stays free for touches. */
function useMeterSnapshot(meter: ComposerVoiceMeter) {
  const tick = useCallback(
    () => Math.floor(meter.getSnapshot().elapsedMs / METER_RENDER_MS),
    [meter],
  );
  useSyncExternalStore(meter.subscribe, tick, tick);
  return meter.getSnapshot();
}

/** The bar's container: the screen over an app, the sheet of a file viewer. */
function useContainer() {
  const { width, height } = useWindowDimensions();
  const [measured, setMeasured] = useState<{
    width: number;
    height: number;
  } | null>(null);
  const onLayout = useCallback((event: LayoutChangeEvent) => {
    const { width: nextWidth, height: nextHeight } = event.nativeEvent.layout;
    setMeasured((previous) =>
      previous?.width === nextWidth && previous.height === nextHeight
        ? previous
        : { width: nextWidth, height: nextHeight },
    );
  }, []);
  return { container: measured ?? { width, height }, onLayout };
}

/** The hint shows for a few seconds as the bar appears. */
function useHintVisible(): boolean {
  const [hint, setHint] = useState(true);
  useEffect(() => {
    const timer = setTimeout(() => {
      setHint(false);
    }, HINT_MS);
    return () => {
      clearTimeout(timer);
    };
  }, []);
  return hint;
}

/** Dragging rests the bar at the nearer edge, or the flung one. */
function edgeDrag({
  y,
  start,
  topY,
  bottomY,
  settle,
}: {
  y: SharedValue<number>;
  start: SharedValue<number>;
  topY: number;
  bottomY: number;
  settle: (top: boolean) => void;
}) {
  return Gesture.Pan()
    .activeOffsetY([-8, 8])
    .onStart(() => {
      "worklet";
      start.set(y.get());
    })
    .onUpdate((event) => {
      "worklet";
      y.set(
        Math.min(bottomY, Math.max(topY, start.get() + event.translationY)),
      );
    })
    .onEnd((event) => {
      "worklet";
      const top =
        event.velocityY < -500 ||
        (event.velocityY < 500 && y.get() < (topY + bottomY) / 2);
      y.set(withSpring(top ? topY : bottomY, SPRING));
      runOnJS(settle)(top);
    });
}

/** Where the bar rests and how it is dragged between the edges. */
function useBarPosition({
  topY,
  bottomY,
  atTop,
  onAtTopChange,
}: {
  topY: number;
  bottomY: number;
  atTop: boolean;
  onAtTopChange: (atTop: boolean) => void;
}) {
  const restY = atTop ? topY : bottomY;
  const y = useSharedValue(restY);
  const start = useSharedValue(restY);
  useEffect(() => {
    y.set(withSpring(restY, SPRING));
  }, [restY, y]);
  const placed = useLatest(onAtTopChange);
  const settle = useCallback(
    (top: boolean) => {
      lightTapHaptic();
      placed()(top);
    },
    [placed],
  );
  const drag = useMemo(
    () => edgeDrag({ y, start, topY, bottomY, settle }),
    [bottomY, settle, start, topY, y],
  );
  const position = useAnimatedStyle(() => ({
    transform: [{ translateY: y.get() }],
  }));
  return { drag, position };
}

function meterLabel(phase: RecordingPhase, elapsedMs: number): string {
  if (phase === "recording")
    return `Recording, ${formatVoiceDuration(elapsedMs)}`;
  return phase === "finishing" ? "Saving recording" : "Starting microphone";
}

/** Use or Point; a change ticks. */
function ModePicker({
  mode,
  onModeChange,
}: Pick<RecordingBarProps, "mode" | "onModeChange">): React.JSX.Element {
  const choose = (next: string) => {
    if (next === mode || (next !== "use" && next !== "point")) return;
    lightTapHaptic();
    onModeChange(next);
  };
  return (
    <View style={styles.modes}>
      <NativeSegmentedPicker
        label="Recording mode"
        value={mode}
        options={MODES}
        onChange={choose}
        testID="recording-mode"
      />
    </View>
  );
}

/** Time, level, modes, discard and done on the composer's glass. */
function BarControls({
  phase,
  meter,
  mode,
  modes,
  onModeChange,
  onCancel,
  onFinish,
  drag,
}: Pick<
  RecordingBarProps,
  | "phase"
  | "meter"
  | "mode"
  | "modes"
  | "onModeChange"
  | "onCancel"
  | "onFinish"
> & {
  drag: ReturnType<typeof edgeDrag>;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { elapsedMs, levels } = useMeterSnapshot(meter);
  return (
    <View
      style={[
        styles.float,
        Platform.OS === "android" && { backgroundColor: theme.surfaceMuted },
      ]}
    >
      <ComposerSurface>
        <View style={styles.bar}>
          <GestureDetector gesture={drag}>
            <View
              style={styles.meter}
              accessible
              accessibilityRole="text"
              accessibilityLabel={meterLabel(phase, elapsedMs)}
              accessibilityLiveRegion="polite"
            >
              <RecordingMeter
                phase={phase}
                elapsedMs={elapsedMs}
                levels={levels}
              />
            </View>
          </GestureDetector>
          {modes ? (
            <ModePicker mode={mode} onModeChange={onModeChange} />
          ) : null}
          <ComposerAction
            label="Discard recording"
            icon={X}
            disabled={phase === "finishing"}
            onPress={onCancel}
            testID="recording-cancel"
          />
          <ComposerAction
            label="Done"
            icon={Check}
            primary
            disabled={phase !== "recording"}
            onPress={onFinish}
            testID="recording-done"
          />
        </View>
      </ComposerSurface>
    </View>
  );
}

/**
 * Floats over whatever covers the composer while a recording runs (an open
 * app, a picture, a file), in the chat composer's liquid glass: time and
 * level, Use (taps, scrolling and zoom work as usual) or Point (touches only
 * show something), discard and done. It can be dragged between the top and
 * the bottom edge when it covers something. Over a light app the glass turns
 * light whatever the theme; its content is drawn inside the glass in
 * adaptive ink (`useInk`). Its parent must fill the screen or viewer.
 */
export function RecordingBar(props: RecordingBarProps): React.JSX.Element {
  const { atTop, hint: hintText, bottomOffset = 0 } = props;
  const insets = useSafeAreaInsets();
  const { container, onLayout } = useContainer();
  const [left, topY, width] = recordingBarRegion(container, insets, true);
  const bottomY = recordingBarRegion(container, insets, false, bottomOffset)[1];
  const { drag, position } = useBarPosition({
    topY,
    bottomY,
    atTop,
    onAtTopChange: props.onAtTopChange,
  });
  const hint = useHintVisible();
  const showsHint =
    hint && props.phase === "recording" && props.modes && Boolean(hintText);
  return (
    <View
      // Above sheets on Android too: touches there go by elevation, not
      // order, and a sheet's elevation would take the bar's taps.
      collapsable={false}
      pointerEvents="box-none"
      style={[StyleSheet.absoluteFill, styles.layer]}
      onLayout={onLayout}
    >
      <Animated.View
        pointerEvents="box-none"
        style={[styles.root, { left, width }, position]}
        testID="recording-bar"
      >
        {showsHint ? (
          <Animated.View
            entering={FadeIn}
            exiting={FadeOut}
            pointerEvents="none"
            style={[
              styles.hint,
              atTop ? { top: BAR_HEIGHT + 8 } : { bottom: BAR_HEIGHT + 8 },
            ]}
          >
            <ToastSurface>
              <RecordingHint text={hintText ?? ""} />
            </ToastSurface>
          </Animated.View>
        ) : null}
        <BarControls {...props} drag={drag} />
      </Animated.View>
    </View>
  );
}

/** Light, time and level; reads its ink inside the glass. */
function RecordingMeter({
  phase,
  elapsedMs,
  levels,
}: {
  phase: RecordingPhase;
  elapsedMs: number;
  levels: readonly number[];
}): React.JSX.Element {
  const ink = useInk();
  return (
    <>
      <RecordingLight active={phase === "recording"} />
      {phase === "finishing" ? (
        <ActivityIndicator size="small" color={ink.mutedText} />
      ) : (
        <Text
          testID="recording-elapsed"
          style={[styles.elapsed, { color: ink.text }]}
        >
          {formatVoiceDuration(elapsedMs)}
        </Text>
      )}
      <View style={styles.wave}>
        <VoiceWaveform levels={levels} color={ink.mutedText} />
      </View>
    </>
  );
}

function RecordingHint({ text }: { text: string }): React.JSX.Element {
  const ink = useInk();
  return <Text style={[styles.hintText, { color: ink.text }]}>{text}</Text>;
}

const styles = StyleSheet.create({
  // Transparent, so its elevation casts no shadow; only orders it on top.
  layer: { zIndex: 40, elevation: 40 },
  root: { position: "absolute", top: 0, height: BAR_HEIGHT },
  // Lifts the glass off the app below it.
  float: {
    borderRadius: BAR_HEIGHT / 2,
    borderCurve: "continuous",
    shadowColor: "#000",
    shadowOpacity: 0.16,
    shadowRadius: 14,
    shadowOffset: { width: 0, height: 4 },
    elevation: 8,
  },
  bar: {
    minHeight: 44,
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
  },
  meter: {
    flex: 1,
    minWidth: 0,
    height: 44,
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingStart: 10,
  },
  elapsed: {
    fontSize: 15,
    fontWeight: "500",
    fontVariant: ["tabular-nums"],
  },
  wave: { flex: 1, minWidth: 0, overflow: "hidden" },
  modes: { width: MODES_WIDTH, justifyContent: "center" },
  hint: { position: "absolute", left: 8, right: 8 },
  hintText: {
    fontSize: 13,
    lineHeight: 18,
    textAlign: "center",
    paddingHorizontal: 14,
    paddingVertical: 9,
  },
});
