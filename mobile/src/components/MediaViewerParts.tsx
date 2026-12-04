/** A page of the picture viewer and its thumbnail strip. */
import React, { useCallback, useEffect, useRef } from "react";
import {
  ActivityIndicator,
  ScrollView,
  StyleSheet,
  Text,
  View,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
} from "react-native";
import { Image } from "expo-image";
import Animated, {
  useAnimatedStyle,
  useSharedValue,
  withTiming,
  type SharedValue,
} from "react-native-reanimated";
import { Button, NativeAction } from "../ui/controls";
import { useTheme } from "../ui/theme";
import { mediaKey } from "./chatGallery";
import type { MarkdownMedia } from "./markdownMedia";
import { MediaPlaceholder } from "./MediaPlaceholder";
import { FADE } from "./mediaViewerGesture";
import {
  placeholderState,
  type WorkspaceMediaState,
} from "./useWorkspaceMedia";

export const THUMB = 40;
const THUMB_GAP = 4;
const THUMB_STEP = THUMB + THUMB_GAP;
/** The strip's padding above and below its thumbnails. */
export const THUMB_STRIP_PADDING = 20;
/** Thumbnails loaded around the strip's visible range before it reports one. */
export const THUMB_WINDOW = 4;
interface PageZoom {
  /** Page being shown; only it follows pinch and pan. */
  current: SharedValue<number>;
  scale: SharedValue<number>;
  offsetX: SharedValue<number>;
  offsetY: SharedValue<number>;
}

export function ViewerPage({
  item,
  state,
  position,
  width,
  height,
  zoom,
  onSize,
  onRetry,
  onDisplayError,
}: {
  item: MarkdownMedia;
  state: WorkspaceMediaState;
  position: number;
  width: number;
  height: number;
  zoom: PageZoom;
  onSize: (width: number, height: number) => void;
  onRetry: () => void;
  onDisplayError: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { current, scale, offsetX, offsetY } = zoom;
  const placeholder = placeholderState(state);
  const zoomStyle = useAnimatedStyle(() => {
    const shown = current.value === position;
    return {
      transform: [
        { translateX: shown ? offsetX.value : 0 },
        { translateY: shown ? offsetY.value : 0 },
        { scale: shown ? scale.value : 1 },
      ],
    };
  });
  return (
    <View style={[styles.page, { left: position * width, width, height }]}>
      {state.status === "ready" ? (
        <Animated.View style={[styles.fill, zoomStyle]}>
          <Image
            source={{ uri: state.uri }}
            contentFit="contain"
            style={styles.fill}
            accessibilityLabel={item.label}
            onLoad={({ source }) => {
              onSize(source.width, source.height);
            }}
            {...(item.path ? { onError: onDisplayError } : {})}
          />
        </Animated.View>
      ) : placeholder ? (
        // A page loads once shown; until then it shows its preview.
        <MediaPlaceholder
          state={placeholder}
          kind="image"
          label={item.label}
          style={{ width, height, backgroundColor: "transparent" }}
        />
      ) : state.status === "failed" ? (
        <View style={styles.status}>
          <Text style={[styles.statusText, { color: theme.mutedText }]}>
            Image unavailable
          </Text>
          {item.path ? (
            <Button title="Try again" compact onPress={onRetry} />
          ) : null}
        </View>
      ) : (
        <View style={styles.status}>
          <ActivityIndicator color={theme.subtleText} />
        </View>
      )}
    </View>
  );
}

/** One preview of the strip; large pictures keep their blurred preview. */
function Thumbnail({
  item,
  position,
  count,
  selected,
  state,
  onSelect,
}: {
  item: MarkdownMedia;
  position: number;
  count: number;
  selected: boolean;
  state: WorkspaceMediaState | undefined;
  onSelect: (index: number) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const thumbUri =
    state?.status === "ready"
      ? state.uri
      : placeholderState(state)?.preview.thumbnailUrl;
  return (
    <NativeAction
      accessibilityRole="button"
      accessibilityLabel={`Show image ${String(position + 1)} of ${String(count)}${item.label ? `, ${item.label}` : ""}`}
      accessibilityState={{ selected }}
      onPress={() => {
        onSelect(position);
      }}
      style={styles.thumbButton}
    >
      <View
        style={[
          styles.thumb,
          {
            backgroundColor: theme.surfaceMuted,
            borderColor: selected ? theme.text : "transparent",
            opacity: selected ? 1 : 0.7,
          },
        ]}
      >
        {thumbUri ? (
          <Image
            source={{ uri: thumbUri }}
            contentFit="cover"
            style={styles.fill}
            recyclingKey={mediaKey(item)}
          />
        ) : null}
      </View>
    </NativeAction>
  );
}

/** The strip fades and slides in while the viewer's chrome shows. */
function useStripFade(visible: boolean) {
  const shown = useSharedValue(visible ? 1 : 0);
  useEffect(() => {
    shown.value = withTiming(visible ? 1 : 0, FADE);
  }, [shown, visible]);
  return useAnimatedStyle(() => ({
    opacity: shown.value,
    transform: [{ translateY: (1 - shown.value) * 12 }],
  }));
}

/** Reports which previews are on screen whenever that range changes. */
function useVisibleRange(
  count: number,
  width: number,
  inset: number,
  onRangeChange: (range: [number, number]) => void,
) {
  const range = useRef<[number, number]>([-1, -1]);
  return useCallback(
    (offset: number) => {
      const first = Math.max(0, Math.floor((offset - inset) / THUMB_STEP));
      const lastVisible = Math.min(
        count - 1,
        Math.floor((offset + width - inset) / THUMB_STEP),
      );
      if (range.current[0] === first && range.current[1] === lastVisible)
        return;
      range.current = [first, lastVisible];
      onRangeChange([first, lastVisible]);
    },
    [inset, count, onRangeChange, width],
  );
}

/**
 * Keeps the shown picture centered: placed without animation once the
 * previews are laid out, scrolled to on every change after that.
 */
function useStripScroll(
  ref: React.RefObject<ScrollView | null>,
  index: number,
  reportRange: (offset: number) => void,
) {
  const placed = useRef(false);
  useEffect(() => {
    if (placed.current)
      ref.current?.scrollTo({ x: index * THUMB_STEP, animated: true });
  }, [index, ref]);
  const place = () => {
    // Open centered on the shown picture, without scrolling there.
    if (placed.current) return;
    placed.current = true;
    ref.current?.scrollTo({ x: index * THUMB_STEP, animated: false });
    reportRange(index * THUMB_STEP);
  };
  const onScroll = useCallback(
    (event: NativeSyntheticEvent<NativeScrollEvent>) => {
      reportRange(event.nativeEvent.contentOffset.x);
    },
    [reportRange],
  );
  return { place, onScroll };
}

/** Small previews of every picture; the shown one stays centered. */
export function ThumbnailStrip({
  items,
  index,
  width,
  visible,
  bottomInset,
  stateOf,
  onSelect,
  onRangeChange,
}: {
  items: readonly MarkdownMedia[];
  index: number;
  width: number;
  visible: boolean;
  bottomInset: number;
  stateOf: (item: MarkdownMedia) => WorkspaceMediaState | undefined;
  onSelect: (index: number) => void;
  onRangeChange: (range: [number, number]) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const inset = Math.max(0, (width - THUMB) / 2);
  const fadeStyle = useStripFade(visible);
  const reportRange = useVisibleRange(
    items.length,
    width,
    inset,
    onRangeChange,
  );
  const scrollRef = useRef<ScrollView>(null);
  const { place, onScroll } = useStripScroll(scrollRef, index, reportRange);
  return (
    <Animated.View
      pointerEvents={visible ? "auto" : "none"}
      accessibilityElementsHidden={!visible}
      importantForAccessibility={visible ? "auto" : "no-hide-descendants"}
      style={[
        styles.strip,
        { paddingBottom: bottomInset + 10, backgroundColor: theme.background },
        fadeStyle,
      ]}
    >
      <ScrollView
        ref={scrollRef}
        horizontal
        showsHorizontalScrollIndicator={false}
        contentContainerStyle={{ paddingHorizontal: inset, gap: THUMB_GAP }}
        onContentSizeChange={place}
        onScroll={onScroll}
        scrollEventThrottle={100}
        testID="image-preview-thumbnails"
      >
        {items.map((item, position) => (
          <Thumbnail
            key={`${mediaKey(item)}:${String(position)}`}
            item={item}
            position={position}
            count={items.length}
            selected={position === index}
            state={stateOf(item)}
            onSelect={onSelect}
          />
        ))}
      </ScrollView>
    </Animated.View>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1 },
  page: { position: "absolute", top: 0, overflow: "hidden" },
  status: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    gap: 12,
    padding: 32,
  },
  statusText: { fontSize: 15, textAlign: "center" },
  strip: {
    position: "absolute",
    left: 0,
    right: 0,
    bottom: 0,
    paddingTop: 10,
  },
  thumbButton: { width: THUMB, height: THUMB },
  thumb: {
    width: THUMB,
    height: THUMB,
    borderRadius: 6,
    borderWidth: 2,
    overflow: "hidden",
  },
});
