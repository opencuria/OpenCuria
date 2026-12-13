import React, { useEffect, useState, useSyncExternalStore } from "react";
import {
  ActivityIndicator,
  Alert,
  StyleSheet,
  Text,
  View,
  type ColorValue,
  type LayoutChangeEvent,
} from "react-native";
import Reanimated, {
  cancelAnimation,
  useAnimatedStyle,
  useReducedMotion,
  useSharedValue,
  withRepeat,
  withTiming,
} from "react-native-reanimated";
import {
  ArrowUp,
  CircleAlert,
  CloudOff,
  RotateCcw,
  Square,
  X,
} from "lucide-react-native";
import {
  formatVoiceDuration,
  voiceWaveformBars,
} from "@opencuria/chat-core/voiceInput";
import type { VoiceClipStatus } from "@opencuria/chat-core/voiceTranscriptions";
import type {
  ComposerVoiceClip,
  ComposerVoiceRecording,
} from "../../voice/composerVoice";
import { ComposerAction } from "../../ui/ComposerAction";
import { useInk } from "../../ui/ink";
import { IconButton } from "../../ui/controls";
import { statusColor } from "../../ui/statusColors";
import { useTheme } from "../../ui/theme";

const noMeterSubscription = () => () => undefined;
const QUIET_METER = { elapsedMs: 0, levels: [] as readonly number[] };
const quietMeter = () => QUIET_METER;

/** Time and levels of `recording`, live from its meter when it has one. */
function useRecordingMeter(recording: ComposerVoiceRecording): {
  elapsedMs: number;
  levels: readonly number[];
} {
  const meter = recording.meter;
  const live = useSyncExternalStore(
    meter?.subscribe ?? noMeterSubscription,
    meter?.getSnapshot ?? quietMeter,
    meter?.getSnapshot ?? quietMeter,
  );
  return meter
    ? live
    : { elapsedMs: recording.elapsedMs, levels: recording.levels };
}

const BAR_WIDTH = 3;
const BAR_GAP = 3;
const BAR_MIN = 3;
const BAR_RANGE = 21;

/** Live microphone levels, newest at the trailing edge, as in the webapp. */
export function VoiceWaveform({
  levels,
  color,
}: {
  levels: readonly number[];
  color: ColorValue;
}): React.JSX.Element {
  const [width, setWidth] = useState(0);
  const count = Math.ceil((width + BAR_GAP) / (BAR_WIDTH + BAR_GAP));
  return (
    <View
      testID="voice-waveform"
      importantForAccessibility="no-hide-descendants"
      accessibilityElementsHidden
      onLayout={(event: LayoutChangeEvent) => {
        setWidth(Math.round(event.nativeEvent.layout.width));
      }}
      style={styles.waveform}
    >
      {voiceWaveformBars(levels, count).map((level, index) => (
        <View
          key={index}
          style={[
            styles.bar,
            {
              height: BAR_MIN + Math.round(level * BAR_RANGE),
              backgroundColor: color,
            },
          ]}
        />
      ))}
    </View>
  );
}

/** The red recording light, pulsing like the system's while it records. */
export function RecordingLight({
  active,
}: {
  active: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  const ink = useInk();
  const reduceMotion = useReducedMotion();
  const opacity = useSharedValue(1);
  useEffect(() => {
    if (!active || reduceMotion) {
      cancelAnimation(opacity);
      opacity.value = 1;
      return;
    }
    opacity.value = withRepeat(withTiming(0.25, { duration: 700 }), -1, true);
    return () => {
      cancelAnimation(opacity);
    };
  }, [active, opacity, reduceMotion]);
  const animated = useAnimatedStyle(() => ({ opacity: opacity.value }));
  return (
    <Reanimated.View
      style={[
        styles.light,
        {
          backgroundColor: active
            ? statusColor("critical", theme)
            : ink.subtleText,
        },
        animated,
      ]}
    />
  );
}

/**
 * Replaces the composer toolbar while recording: discard, the running time
 * and waveform, stop (the text stays for editing) and send.
 */
export function VoiceRecordingBar({
  recording,
  onCancel,
  onFinish,
}: {
  recording: ComposerVoiceRecording;
  onCancel: () => void;
  onFinish: (send: boolean) => void;
}): React.JSX.Element {
  const ink = useInk();
  const live = recording.phase === "recording";
  const { elapsedMs, levels } = useRecordingMeter(recording);
  return (
    <View
      testID="voice-recording-bar"
      accessibilityLabel="Voice input"
      style={styles.recording}
    >
      <ComposerAction
        label="Discard recording"
        icon={X}
        disabled={recording.phase === "finishing"}
        onPress={onCancel}
        testID="voice-cancel"
      />
      <View
        style={styles.meter}
        accessible
        accessibilityRole="text"
        accessibilityLabel={
          live
            ? `Recording, ${formatVoiceDuration(elapsedMs)}`
            : recording.phase === "starting"
              ? "Starting microphone"
              : "Saving recording"
        }
        accessibilityLiveRegion="polite"
      >
        <RecordingLight active={live} />
        {recording.phase === "finishing" ? (
          <ActivityIndicator size="small" color={ink.mutedText} />
        ) : null}
        <Text
          testID="voice-elapsed"
          style={[styles.elapsed, { color: ink.text }]}
        >
          {formatVoiceDuration(elapsedMs)}
        </Text>
        <VoiceWaveform levels={levels} color={ink.mutedText} />
      </View>
      <ComposerAction
        label="Stop and edit"
        icon={Square}
        iconSize={13}
        filledIcon
        disabled={!live}
        onPress={() => {
          onFinish(false);
        }}
        testID="voice-stop"
      />
      <ComposerAction
        label="Stop and send"
        icon={ArrowUp}
        primary
        iconSize={22}
        disabled={!live}
        onPress={() => {
          onFinish(true);
        }}
        testID="voice-send"
      />
    </View>
  );
}

function clipStatusText(status: VoiceClipStatus): string {
  switch (status.kind) {
    case "queued":
    case "transcribing":
      return "Transcribing…";
    case "waiting":
      return status.failure.kind === "offline"
        ? "Saved. Transcribes when online."
        : "Saved. Trying again shortly…";
    case "failed":
      return status.failure.message;
  }
}

type ClipStatus = ComposerVoiceClip["status"];

function ClipIcon({ status }: { status: ClipStatus }): React.JSX.Element {
  const { theme } = useTheme();
  const working = status.kind === "queued" || status.kind === "transcribing";
  return (
    <View style={[styles.clipIcon, { backgroundColor: theme.controlFill }]}>
      {working ? (
        <ActivityIndicator size="small" color={theme.mutedText} />
      ) : status.kind === "failed" ? (
        <CircleAlert size={17} color={theme.danger} />
      ) : (
        <CloudOff size={17} color={theme.mutedText} />
      )}
    </View>
  );
}

/** "Recording · 0:12" and what happens to it. */
function ClipText({ clip }: { clip: ComposerVoiceClip }): React.JSX.Element {
  const { theme } = useTheme();
  const { status } = clip;
  const duration = formatVoiceDuration(clip.durationMs);
  return (
    <View
      style={styles.clipText}
      accessible
      accessibilityRole="text"
      accessibilityLabel={`Voice recording, ${duration}. ${clipStatusText(status)}`}
    >
      <View style={styles.clipTitleRow}>
        <Text
          numberOfLines={1}
          style={[styles.clipTitle, styles.clipName, { color: theme.text }]}
        >
          Recording
        </Text>
        {/* The length always shows; only the name gives way. */}
        <Text style={[styles.clipTitle, { color: theme.text }]}>
          {` · ${duration}`}
        </Text>
      </View>
      <Text
        testID={`voice-clip-status-${clip.id}`}
        numberOfLines={2}
        style={[
          styles.clipStatus,
          { color: status.kind === "failed" ? theme.danger : theme.mutedText },
        ]}
      >
        {clipStatusText(status)}
      </Text>
    </View>
  );
}

/** Asks before discarding a recording whose text has not arrived. */
function confirmDiscard(discard: () => void): void {
  Alert.alert(
    "Discard recording?",
    "Its text has not reached your message yet.",
    [
      { text: "Keep", style: "cancel" },
      { text: "Discard", style: "destructive", onPress: discard },
    ],
  );
}

function VoiceClipRow({
  clip,
  onRetry,
  onDiscard,
}: {
  clip: ComposerVoiceClip;
  onRetry: (id: string) => void;
  onDiscard: (id: string) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { status } = clip;
  const retryable = status.kind === "failed" || status.kind === "waiting";
  return (
    <View
      testID={`voice-clip-${clip.id}`}
      style={[styles.clip, { backgroundColor: theme.controlFill }]}
    >
      <ClipIcon status={status} />
      <ClipText clip={clip} />
      {retryable ? (
        <IconButton
          symbol="arrow.clockwise"
          icon={<RotateCcw size={18} color={theme.mutedText} />}
          label="Try again"
          tone="quiet"
          onPress={() => {
            onRetry(clip.id);
          }}
          testID={`voice-clip-retry-${clip.id}`}
        />
      ) : null}
      <IconButton
        symbol="xmark"
        icon={<X size={18} color={theme.mutedText} />}
        label="Discard recording"
        tone="quiet"
        onPress={() => {
          confirmDiscard(() => {
            onDiscard(clip.id);
          });
        }}
        testID={`voice-clip-discard-${clip.id}`}
      />
    </View>
  );
}

/**
 * Recordings of this chat that wait for their text, above the editor like
 * attachments. They are saved on the device, so nothing is lost offline.
 */
export function VoiceClipRows({
  clips,
  onRetry,
  onDiscard,
}: {
  clips: readonly ComposerVoiceClip[];
  onRetry: (id: string) => void;
  onDiscard: (id: string) => void;
}): React.JSX.Element {
  return (
    <View style={styles.clips}>
      {clips.map((clip) => (
        <VoiceClipRow
          key={clip.id}
          clip={clip}
          onRetry={onRetry}
          onDiscard={onDiscard}
        />
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  recording: {
    minHeight: 44,
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
  },
  meter: {
    flex: 1,
    minWidth: 0,
    height: 36,
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingHorizontal: 6,
  },
  light: { width: 8, height: 8, borderRadius: 4 },
  elapsed: {
    fontSize: 15,
    fontWeight: "500",
    fontVariant: ["tabular-nums"],
  },
  waveform: {
    flex: 1,
    minWidth: 0,
    height: 28,
    flexDirection: "row-reverse",
    alignItems: "center",
    gap: BAR_GAP,
    overflow: "hidden",
  },
  bar: { width: BAR_WIDTH, borderRadius: BAR_WIDTH / 2 },
  clips: { gap: 6, paddingHorizontal: 6, paddingTop: 6 },
  clip: {
    minHeight: 52,
    borderRadius: 22,
    borderCurve: "continuous",
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    paddingLeft: 7,
    paddingRight: 2,
  },
  clipIcon: {
    width: 36,
    height: 36,
    borderRadius: 18,
    alignItems: "center",
    justifyContent: "center",
  },
  clipText: { flex: 1, minWidth: 0, paddingVertical: 7, gap: 1 },
  clipTitleRow: { flexDirection: "row", minWidth: 0 },
  clipTitle: {
    fontSize: 15,
    fontWeight: "500",
    fontVariant: ["tabular-nums"],
  },
  clipName: { flexShrink: 1 },
  clipStatus: { fontSize: 13, lineHeight: 17 },
});
