import React, { useState } from "react";
import {
  ActivityIndicator,
  StyleSheet,
  Text,
  View,
  type StyleProp,
  type ViewStyle,
} from "react-native";
import { Image } from "expo-image";
import { ArrowDown, Play } from "lucide-react-native";
import { formatAttachmentSize } from "@opencuria/chat-core/harnessAttachments";
import {
  FILE_TRANSFER_MAX_BYTES,
  MEBIBYTE,
} from "@opencuria/chat-core/workspaceFiles";
import { NativeAction } from "../ui/controls";
import { useTheme } from "../ui/theme";
import type { MediaPlaceholderState } from "./useWorkspaceMedia";

const TOO_LARGE = `Too large to show (max ${String(FILE_TRANSFER_MAX_BYTES / MEBIBYTE)} MB)`;
const SCRIM = "rgba(0, 0, 0, 0.55)";

type Mode = MediaPlaceholderState["status"];

/**
 * The blurred thumbnail and whether it has shown; a URL that failed is not
 * tried again, a renewed link loads again.
 */
function useThumbnail(url: string | null | undefined) {
  const [shown, setShown] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const thumbnail = url && failed !== url ? url : "";
  return {
    thumbnail,
    shown: Boolean(thumbnail) && shown === thumbnail,
    onLoad: () => {
      setShown(thumbnail);
    },
    onError: () => {
      setFailed(thumbnail);
    },
  };
}

/** The play or download button, or a spinner once tapped. */
function ActionIcon({
  mode,
  kind,
  compact,
}: {
  mode: Mode;
  kind: "image" | "video";
  compact: boolean;
}): React.JSX.Element {
  const icon = compact ? 14 : 20;
  return (
    <View style={[styles.button, compact && styles.compactButton]}>
      {mode === "loading" ? (
        <ActivityIndicator color="#FFFFFF" />
      ) : kind === "video" ? (
        <Play size={icon} color="#FFFFFF" fill="#FFFFFF" />
      ) : (
        <ArrowDown size={icon} color="#FFFFFF" />
      )}
    </View>
  );
}

/** The thumbnail with the button and size, or why the file cannot load. */
function PlaceholderContent({
  thumbnail,
  mode,
  kind,
  fit,
  compact,
  size,
}: {
  thumbnail: ReturnType<typeof useThumbnail>;
  mode: Mode;
  kind: "image" | "video";
  fit: "contain" | "cover";
  compact: boolean;
  size: string;
}): React.JSX.Element {
  return (
    <>
      {thumbnail.thumbnail ? (
        <Image
          source={{ uri: thumbnail.thumbnail }}
          blurRadius={compact ? 4 : 12}
          cachePolicy="memory"
          contentFit={fit}
          style={StyleSheet.absoluteFill}
          onLoad={thumbnail.onLoad}
          onError={thumbnail.onError}
        />
      ) : null}
      {mode === "too_large" ? (
        <Text
          numberOfLines={3}
          style={[styles.pill, compact && styles.compactText]}
        >
          {TOO_LARGE}
        </Text>
      ) : (
        <>
          <ActionIcon mode={mode} kind={kind} compact={compact} />
          {size && !compact ? <Text style={styles.pill}>{size}</Text> : null}
        </>
      )}
    </>
  );
}

/** What the placeholder announces: its state, name and size. */
function placeholderLabel(mode: Mode, label: string, size: string): string {
  if (mode === "loading") return `Loading ${label}`;
  if (mode === "too_large") return `${label}: ${TOO_LARGE}`;
  return `${label}${size ? `, ${size}` : ""}`;
}

/**
 * A workspace image or video that is not loaded, as in messaging apps: its
 * blurred thumbnail (a neutral box without one) with the file size and a
 * download or play button, a spinner once tapped, or why it cannot load.
 */
export function MediaPlaceholder({
  state: { status: mode, preview },
  kind,
  label,
  fit = "contain",
  compact = false,
  onLoad,
  style,
}: {
  /** Waiting for a tap, loading after one, or too large to load. */
  state: MediaPlaceholderState;
  kind: "image" | "video";
  label: string;
  /** How the thumbnail fills the frame, as the loaded media will. */
  fit?: "contain" | "cover";
  /** Small frames such as prompt thumbnails. */
  compact?: boolean;
  /** Makes a waiting placeholder a button that loads the file. */
  onLoad?: () => void;
  /** The frame of the loaded media, so rows keep their size. */
  style: StyleProp<ViewStyle>;
}): React.JSX.Element {
  const { theme } = useTheme();
  const thumbnail = useThumbnail(preview.thumbnailUrl);
  const size = formatAttachmentSize(preview.size);
  const frame = [
    styles.frame,
    // The thumbnail's own proportions show once it loaded.
    thumbnail.shown ? null : { backgroundColor: theme.surfaceMuted },
    style,
  ];
  const content = (
    <PlaceholderContent
      thumbnail={thumbnail}
      mode={mode}
      kind={kind}
      fit={fit}
      compact={compact}
      size={size}
    />
  );
  if (mode === "tap" && onLoad)
    return (
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={`${kind === "video" ? "Play video" : "Load image"} ${placeholderLabel("tap", label, size)}`}
        onPress={onLoad}
        style={frame}
      >
        {content}
      </NativeAction>
    );
  return (
    <View
      accessibilityLabel={placeholderLabel(mode, label, size)}
      style={frame}
    >
      {content}
    </View>
  );
}

const styles = StyleSheet.create({
  frame: {
    alignItems: "center",
    justifyContent: "center",
    gap: 8,
    overflow: "hidden",
  },
  button: {
    width: 48,
    height: 48,
    borderRadius: 24,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: SCRIM,
  },
  compactButton: { width: 30, height: 30, borderRadius: 15 },
  pill: {
    color: "#FFFFFF",
    backgroundColor: SCRIM,
    fontSize: 12,
    fontWeight: "500",
    textAlign: "center",
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 10,
    overflow: "hidden",
    marginHorizontal: 8,
  },
  compactText: { fontSize: 10, paddingHorizontal: 4, marginHorizontal: 4 },
});
