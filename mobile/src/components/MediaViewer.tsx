import React, {
  createContext,
  useCallback,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  Modal,
  StyleSheet,
  View,
  useWindowDimensions,
  type LayoutChangeEvent,
} from "react-native";
import { StatusBar } from "expo-status-bar";
import {
  GestureDetector,
  GestureHandlerRootView,
} from "react-native-gesture-handler";
import Animated, {
  interpolateColor,
  useAnimatedStyle,
} from "react-native-reanimated";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { usePointMode } from "../voice/voiceRecording";
import { MediaViewerFrame } from "../ui/MediaViewerFrame";
import { useTheme } from "../ui/theme";
import { mediaKey, type MediaGallery } from "./chatGallery";
import type { MarkdownMedia } from "./markdownMedia";
import { PointerOverlay } from "./PointerOverlay";
import { RecordingOverlay } from "./RecordingOverlay";
import { createViewerGesture } from "./mediaViewerGesture";
import {
  shareMedia,
  useViewerMedia,
  useViewerRecording,
  useViewerSync,
  useViewerValues,
  type ViewerSize,
} from "./mediaViewerState";
import type {
  ChatMediaResolver,
  WorkspaceMediaState,
} from "./useWorkspaceMedia";
import {
  THUMB,
  THUMB_STRIP_PADDING,
  ThumbnailStrip,
  ViewerPage,
} from "./MediaViewerParts";

/**
 * Opens a tapped picture in the host's gallery. `siblings` are the pictures
 * shown beside it, for pictures the host does not list (e.g. tool output).
 */
export type OpenMediaGallery = (
  media: MarkdownMedia,
  siblings: readonly MarkdownMedia[],
) => void;

/** Provided by the transcript so every picture opens in one chat gallery. */
export const MediaGalleryContext = createContext<OpenMediaGallery | null>(null);

export interface MediaViewerProps {
  gallery: MediaGallery;
  resolveMedia?: ChatMediaResolver | undefined;
  /** Media-cache scope, as for the transcript's inline pictures. */
  scope: string;
  onClose: () => void;
}

const ORIENTATIONS = [
  "portrait",
  "portrait-upside-down",
  "landscape",
  "landscape-left",
  "landscape-right",
] as const;

const LOADING: WorkspaceMediaState = { status: "loading" };

/** The index of the gallery's tapped picture, within its items. */
function startIndex(gallery: MediaGallery): number {
  return Math.min(
    Math.max(0, gallery.index),
    Math.max(0, gallery.items.length - 1),
  );
}

/** The backdrop fades with a swipe away and darkens while the bars hide. */
function useViewerStyles(values: ReturnType<typeof useViewerValues>) {
  const { theme } = useTheme();
  const { fade, dismissY, height, dark, pageX } = values;
  const backdrop = useAnimatedStyle(() => ({
    opacity:
      fade.get() *
      (1 - Math.min(1, Math.abs(dismissY.get()) / (height.get() * 0.6))),
    backgroundColor: interpolateColor(
      dark.get(),
      [0, 1],
      [theme.background, "#000000"],
    ),
  }));
  const stage = useAnimatedStyle(() => ({
    opacity: fade.get(),
    transform: [
      { translateY: dismissY.get() },
      {
        scale: 1 - Math.min(1, Math.abs(dismissY.get()) / height.get()) * 0.25,
      },
    ],
  }));
  const track = useAnimatedStyle(() => ({
    transform: [{ translateX: pageX.get() }],
  }));
  return { backdrop, stage, track };
}

/** Natural sizes of the pictures, as their image views report them. */
function useNaturalSizes() {
  const [natural, setNatural] = useState<Record<string, ViewerSize>>({});
  const rememberSize = useCallback(
    (key: string, naturalWidth: number, naturalHeight: number) => {
      if (!naturalWidth || !naturalHeight) return;
      setNatural((previous) =>
        previous[key]?.width === naturalWidth &&
        previous[key].height === naturalHeight
          ? previous
          : {
              ...previous,
              [key]: { width: naturalWidth, height: naturalHeight },
            },
      );
    },
    [],
  );
  return { natural, rememberSize };
}

/** The viewer's size, from its layout. */
function useViewerSize() {
  const dimensions = useWindowDimensions();
  const [size, setSize] = useState<ViewerSize>({
    width: dimensions.width,
    height: dimensions.height,
  });
  const onLayout = useCallback((event: LayoutChangeEvent) => {
    const { width, height } = event.nativeEvent.layout;
    setSize((previous) =>
      previous.width === width && previous.height === height
        ? previous
        : { width, height },
    );
  }, []);
  return { size, onLayout };
}

/** The neighbors of the shown page that render. */
function pagesAround(index: number, count: number): number[] {
  const pages: number[] = [];
  for (let position = index - 1; position <= index + 1; position += 1)
    if (position >= 0 && position < count) pages.push(position);
  return pages;
}

interface ViewerStageProps {
  items: readonly MarkdownMedia[];
  index: number;
  size: ViewerSize;
  values: ReturnType<typeof useViewerValues>;
  gesture: ReturnType<typeof createViewerGesture>;
  media: ReturnType<typeof useViewerMedia>;
  rememberSize: (key: string, width: number, height: number) => void;
  onShow: (position: number) => void;
  onToggleChrome: () => void;
}

/** The shown page and its neighbors on the horizontal track. */
function ViewerPages({
  items,
  index,
  size,
  values,
  media,
  rememberSize,
  trackStyle,
}: Pick<
  ViewerStageProps,
  "items" | "index" | "size" | "values" | "media" | "rememberSize"
> & {
  trackStyle: ReturnType<typeof useViewerStyles>["track"];
}): React.JSX.Element {
  const count = items.length;
  return (
    <Animated.View
      style={[
        layout.track,
        { width: size.width * count, height: size.height },
        trackStyle,
      ]}
    >
      {pagesAround(index, count).map((position) => {
        const page = items[position];
        if (!page) return null;
        const key = mediaKey(page);
        return (
          <ViewerPage
            key={`${key}:${String(position)}`}
            item={page}
            state={media.stateOf(page) ?? LOADING}
            position={position}
            width={size.width}
            height={size.height}
            zoom={values}
            onSize={(naturalWidth, naturalHeight) => {
              rememberSize(key, naturalWidth, naturalHeight);
            }}
            onRetry={() => {
              if (page.path) media.retry(page.path);
            }}
            onDisplayError={() => {
              if (page.path) media.reportDisplayError(page.path);
            }}
          />
        );
      })}
    </Animated.View>
  );
}

/** The pager under the gesture; VoiceOver pages, retries or toggles the bars. */
function ViewerStage(props: ViewerStageProps): React.JSX.Element | null {
  const { items, index, media, onShow, onToggleChrome } = props;
  const styles = useViewerStyles(props.values);
  const item = items[index];
  if (!item) return null;
  const count = items.length;
  const positionLabel =
    count > 1 ? `${String(index + 1)} of ${String(count)}` : "";
  return (
    <>
      <Animated.View
        pointerEvents="none"
        style={[StyleSheet.absoluteFill, styles.backdrop]}
      />
      <GestureDetector gesture={props.gesture}>
        <Animated.View
          accessible
          accessibilityRole="adjustable"
          accessibilityLabel={item.label || "Image"}
          {...(positionLabel
            ? { accessibilityValue: { text: positionLabel } }
            : {})}
          accessibilityActions={[
            { name: "increment" },
            { name: "decrement" },
            { name: "activate" },
          ]}
          onAccessibilityAction={({ nativeEvent }) => {
            if (nativeEvent.actionName === "increment") onShow(index + 1);
            else if (nativeEvent.actionName === "decrement") onShow(index - 1);
            else if (media.stateOf(item)?.status === "failed" && item.path)
              media.retry(item.path);
            else onToggleChrome();
          }}
          style={[layout.fill, styles.stage]}
        >
          <ViewerPages {...props} trackStyle={styles.track} />
        </Animated.View>
      </GestureDetector>
    </>
  );
}

/** The pointer of a Point recording and the thumbnail strip. */
function ViewerOverlays({
  items,
  index,
  width,
  chrome,
  media,
  recording,
  onShow,
}: {
  items: readonly MarkdownMedia[];
  index: number;
  width: number;
  chrome: boolean;
  media: ReturnType<typeof useViewerMedia>;
  recording: ReturnType<typeof useViewerRecording>;
  onShow: (position: number) => void;
}): React.JSX.Element {
  const insets = useSafeAreaInsets();
  const pointMode = usePointMode();
  return (
    <>
      {recording.surface && pointMode ? (
        <PointerOverlay
          onPointer={(event, x, y) => {
            recording.pointAt(event, { x, y }, "point");
          }}
          testID="image-preview-pointer"
        />
      ) : null}
      {items.length > 1 ? (
        <ThumbnailStrip
          items={items}
          index={index}
          width={width}
          visible={chrome}
          bottomInset={insets.bottom}
          stateOf={media.stateOf}
          onSelect={onShow}
          onRangeChange={media.setThumbRange}
        />
      ) : null}
    </>
  );
}

/** Closes once: the system fades the modal; a swipe fades it away itself. */
function useCloseOnce(onClose: () => void): () => void {
  const closing = useRef(false);
  return useCallback(() => {
    if (closing.current) return;
    closing.current = true;
    onClose();
  }, [onClose]);
}

/** The viewer's paging, media, motion, recording and gesture. */
function useMediaViewer({
  gallery,
  resolveMedia,
  scope,
  onClose,
}: MediaViewerProps) {
  const { items } = gallery;
  const count = items.length;
  const { size, onLayout } = useViewerSize();
  const [index, setIndex] = useState(() => startIndex(gallery));
  const [chrome, setChrome] = useState(true);
  const media = useViewerMedia({ items, index, resolveMedia, scope });
  const values = useViewerValues(size, index, count);
  const { natural, rememberSize } = useNaturalSizes();
  const currentItem = items[index];
  const markSwiped = useViewerSync({
    values,
    size,
    index,
    count,
    chrome,
    naturalSize: natural[currentItem ? mediaKey(currentItem) : ""],
  });
  const shownState = media.stateOf(currentItem);
  const recording = useViewerRecording({
    item: currentItem,
    state: shownState,
    values,
    size,
  });
  const close = useCloseOnce(onClose);
  const toggleChrome = useCallback(() => {
    setChrome((shown) => !shown);
  }, []);
  const show = useCallback(
    (position: number) => {
      if (position >= 0 && position < count) setIndex(position);
    },
    [count],
  );
  const { tapped } = recording;
  const gesture = useMemo(
    () =>
      createViewerGesture(values, {
        close,
        settlePage: (position) => {
          markSwiped(position);
          setIndex(position);
        },
        tapped,
        toggleChrome,
      }),
    [close, markSwiped, tapped, toggleChrome, values],
  );
  return {
    items,
    index,
    size,
    onLayout,
    chrome,
    media,
    values,
    rememberSize,
    currentItem,
    shownState,
    recording,
    close,
    toggleChrome,
    show,
    gesture,
  };
}

/**
 * Full-screen picture viewer in the manner of messaging apps: a native bar
 * with back and share, horizontal paging through the gallery, pinch and
 * double-tap zoom, a thumbnail strip, tap to hide the chrome and a vertical
 * swipe to close. It holds its own media leases while open. The shown
 * picture always loads; others above the autoload size show their preview.
 */
export function MediaViewer(props: MediaViewerProps): React.JSX.Element | null {
  const viewer = useMediaViewer(props);
  const { items, index, chrome, currentItem, shownState, close } = viewer;
  if (!currentItem) return null;
  return (
    <ViewerModal
      chrome={chrome}
      onClose={close}
      recordingOffset={
        items.length > 1 && chrome ? THUMB + THUMB_STRIP_PADDING : 0
      }
    >
      <MediaViewerFrame
        title={currentItem.label || "Image"}
        chromeVisible={chrome}
        onBack={close}
        onShare={() => void shareMedia(currentItem, shownState)}
        shareDisabled={
          currentItem.path ? shownState?.status !== "ready" : false
        }
      >
        <View
          testID="image-preview"
          onLayout={viewer.onLayout}
          style={layout.fill}
        >
          <ViewerStage
            items={items}
            index={index}
            size={viewer.size}
            values={viewer.values}
            gesture={viewer.gesture}
            media={viewer.media}
            rememberSize={viewer.rememberSize}
            onShow={viewer.show}
            onToggleChrome={viewer.toggleChrome}
          />
          <ViewerOverlays
            items={items}
            index={index}
            width={viewer.size.width}
            chrome={chrome}
            media={viewer.media}
            recording={viewer.recording}
            onShow={viewer.show}
          />
        </View>
      </MediaViewerFrame>
    </ViewerModal>
  );
}

/** A transparent full-screen modal in every orientation; the bars may hide. */
function ViewerModal({
  chrome,
  onClose,
  recordingOffset,
  children,
}: {
  chrome: boolean;
  onClose: () => void;
  recordingOffset: number;
  children: React.ReactNode;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Modal
      visible
      transparent
      animationType="fade"
      statusBarTranslucent
      navigationBarTranslucent
      supportedOrientations={[...ORIENTATIONS]}
      onRequestClose={onClose}
    >
      <StatusBar
        hidden={!chrome}
        style={chrome && theme.scheme === "light" ? "dark" : "light"}
        animated
      />
      <GestureHandlerRootView
        accessibilityViewIsModal
        onAccessibilityEscape={onClose}
        style={layout.fill}
      >
        {children}
        <RecordingOverlay bottomOffset={recordingOffset} />
      </GestureHandlerRootView>
    </Modal>
  );
}

const layout = StyleSheet.create({
  fill: { flex: 1 },
  track: { position: "absolute", top: 0, left: 0 },
});
