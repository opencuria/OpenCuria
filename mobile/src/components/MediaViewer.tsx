import React, {
  createContext,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  Alert,
  Modal,
  Platform,
  Share,
  StyleSheet,
  View,
  useWindowDimensions,
  type LayoutChangeEvent,
} from "react-native";
import * as Sharing from "expo-sharing";
import { StatusBar } from "expo-status-bar";
import {
  GestureDetector,
  GestureHandlerRootView,
} from "react-native-gesture-handler";
import Animated, {
  cancelAnimation,
  interpolateColor,
  useAnimatedReaction,
  useAnimatedStyle,
  useSharedValue,
  withTiming,
} from "react-native-reanimated";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { runOnJS } from "react-native-worklets";
import {
  containedRect,
  imagePixel,
  visibleImageRegion,
  zoomedRect,
  type Rect,
} from "@opencuria/chat-core/visualRecording";
import type { VisualSurfaceSpec } from "@opencuria/chat-core/visualRecorder";
import { useRecordingSurface } from "../voice/useRecordingSurface";
import { usePointMode } from "../voice/voiceRecording";
import { MediaViewerFrame } from "../ui/MediaViewerFrame";
import { useTheme } from "../ui/theme";
import { mediaKey, type MediaGallery } from "./chatGallery";
import type { MarkdownMedia } from "./markdownMedia";
import { PointerOverlay, type PointerOverlayEvent } from "./PointerOverlay";
import { RecordingOverlay } from "./RecordingOverlay";
import { useImageSize } from "./useImageSize";
import { Drag, FADE, createViewerGesture } from "./mediaViewerGesture";
import {
  useWorkspaceMedia,
  type ChatMediaResolver,
  type WorkspaceMediaState,
} from "./useWorkspaceMedia";
import {
  THUMB,
  THUMB_STRIP_PADDING,
  THUMB_WINDOW,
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

/** A zoom or pan settles this long before a recording keeps its view. */
const VIEW_DEBOUNCE_MS = 250;
const ORIENTATIONS = [
  "portrait",
  "portrait-upside-down",
  "landscape",
  "landscape-left",
  "landscape-right",
] as const;

const LOADING: WorkspaceMediaState = { status: "loading" };
const FAILED: WorkspaceMediaState = { status: "failed" };

/**
 * Full-screen picture viewer in the manner of messaging apps: a native bar
 * with back and share, horizontal paging through the gallery, pinch and
 * double-tap zoom, a thumbnail strip, tap to hide the chrome and a vertical
 * swipe to close. It holds its own media leases while open. The shown
 * picture always loads; others above the autoload size show their preview.
 */
export function MediaViewer({
  gallery,
  resolveMedia,
  scope,
  onClose,
}: MediaViewerProps): React.JSX.Element | null {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const dimensions = useWindowDimensions();
  const { items } = gallery;
  const count = items.length;
  const [size, setSize] = useState({
    width: dimensions.width,
    height: dimensions.height,
  });
  const [index, setIndex] = useState(() =>
    Math.min(Math.max(0, gallery.index), Math.max(0, count - 1)),
  );
  const [chrome, setChrome] = useState(true);
  const [thumbRange, setThumbRange] = useState<[number, number]>(() => [
    index - THUMB_WINDOW,
    index + THUMB_WINDOW,
  ]);
  const [natural, setNatural] = useState<
    Record<string, { width: number; height: number }>
  >({});

  const paths = useMemo(() => {
    const wanted = new Set<string>();
    const add = (position: number) => {
      const path = items[position]?.path;
      if (path) wanted.add(path);
    };
    for (let position = index - 1; position <= index + 1; position += 1)
      add(position);
    if (count > 1)
      for (
        let position = thumbRange[0];
        position <= thumbRange[1];
        position += 1
      )
        add(position);
    return [...wanted];
  }, [count, index, items, thumbRange]);
  const { media, retry, request, reportDisplayError } = useWorkspaceMedia({
    paths,
    resolve: resolveMedia,
    scope,
    active: true,
  });
  const shownPath = items[index]?.path;
  useEffect(() => {
    if (shownPath) request(shownPath);
  }, [request, shownPath]);
  const stateOf = useCallback(
    (item: MarkdownMedia | undefined): WorkspaceMediaState | undefined => {
      if (!item) return undefined;
      if (!item.path)
        return item.uri ? { status: "ready", uri: item.uri } : FAILED;
      if (!resolveMedia) return FAILED;
      return media[item.path];
    },
    [media, resolveMedia],
  );

  // Gesture state lives on the UI thread; JavaScript owns the page index.
  const width = useSharedValue(size.width);
  const height = useSharedValue(size.height);
  const pageX = useSharedValue(-index * size.width);
  const current = useSharedValue(index);
  const last = useSharedValue(count - 1);
  const scale = useSharedValue(1);
  const offsetX = useSharedValue(0);
  const offsetY = useSharedValue(0);
  const contentWidth = useSharedValue(size.width);
  const contentHeight = useSharedValue(size.height);
  const dismissY = useSharedValue(0);
  /** Fades the picture and its backdrop as a swipe carries it away. */
  const fade = useSharedValue(1);
  const dark = useSharedValue(0);
  const drag = useSharedValue(Drag.None);
  const pinching = useSharedValue(false);
  const rebase = useSharedValue(false);
  const start = useSharedValue({
    page: 0,
    x: 0,
    y: 0,
    scale: 1,
    focalX: 0,
    focalY: 0,
  });
  const closing = useRef(false);
  const indexRef = useRef(index);
  indexRef.current = index;
  /** Page a swipe already moved the pager to. */
  const swiped = useRef<number | null>(null);

  useEffect(() => {
    dark.value = withTiming(chrome ? 0 : 1, FADE);
  }, [chrome, dark]);
  useEffect(() => {
    last.value = count - 1;
  }, [count, last]);
  useEffect(() => {
    width.value = size.width;
    height.value = size.height;
    cancelAnimation(pageX);
    pageX.value = -indexRef.current * size.width;
    scale.value = 1;
    offsetX.value = 0;
    offsetY.value = 0;
  }, [height, offsetX, offsetY, pageX, scale, size, width]);
  // A swipe has already moved the pager; a thumbnail jumps straight there.
  const widthRef = useRef(size.width);
  widthRef.current = size.width;
  useEffect(() => {
    scale.value = 1;
    offsetX.value = 0;
    offsetY.value = 0;
    // Pages a swipe reports arrive in order; the pager already shows the last.
    if (swiped.current !== null) {
      if (swiped.current === index) swiped.current = null;
      return;
    }
    current.value = index;
    cancelAnimation(pageX);
    pageX.value = -index * widthRef.current;
  }, [current, index, offsetX, offsetY, pageX, scale]);

  const currentItem = items[index];
  const currentKey = currentItem ? mediaKey(currentItem) : "";
  const naturalSize = natural[currentKey];
  useEffect(() => {
    const fit = naturalSize
      ? Math.min(
          size.width / naturalSize.width,
          size.height / naturalSize.height,
        )
      : 1;
    contentWidth.value = naturalSize ? naturalSize.width * fit : size.width;
    contentHeight.value = naturalSize ? naturalSize.height * fit : size.height;
  }, [contentHeight, contentWidth, naturalSize, size]);

  // A running recording sees the shown picture in its original pixels:
  // what part is visible, where the user taps (Use) or points (Point).
  const shownState = stateOf(currentItem);
  // The file's own pixels: an image view reports the size it decoded at,
  // which changes with the view.
  const original = useImageSize(
    currentItem?.path && shownState?.status === "ready" ? shownState.uri : null,
  );
  const imageSpec = useMemo<VisualSurfaceSpec | null>(
    () =>
      currentItem?.path && original
        ? {
            kind: "image",
            path: currentItem.path,
            width: original.width,
            height: original.height,
          }
        : null,
    [currentItem?.path, original],
  );
  const surface = useRecordingSurface(imageSpec);
  const pointMode = usePointMode();
  /** Where the shown picture is drawn now, after zoom and pan. */
  const shownRect = useCallback((): Rect | null => {
    if (!original) return null;
    const fitted = containedRect(
      { x: 0, y: 0, width: size.width, height: size.height },
      original,
    );
    return fitted
      ? zoomedRect(fitted, {
          scale: scale.value,
          offsetX: offsetX.value,
          offsetY: offsetY.value,
        })
      : null;
  }, [original, offsetX, offsetY, scale, size]);
  const reportView = useCallback(() => {
    const rect = shownRect();
    if (surface && rect && original)
      surface.view(visibleImageRegion(rect, size, original));
  }, [original, shownRect, size, surface]);
  useEffect(() => {
    if (surface) reportView();
  }, [reportView, surface]);
  const viewTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const zoomChanged = useCallback(() => {
    if (viewTimer.current) clearTimeout(viewTimer.current);
    viewTimer.current = setTimeout(reportView, VIEW_DEBOUNCE_MS);
  }, [reportView]);
  useEffect(
    () => () => {
      if (viewTimer.current) clearTimeout(viewTimer.current);
    },
    [],
  );
  const watchingZoom = useSharedValue(false);
  useEffect(() => {
    watchingZoom.value = Boolean(surface);
  }, [surface, watchingZoom]);
  useAnimatedReaction(
    () =>
      watchingZoom.value
        ? `${Math.round(scale.value * 100)}:${Math.round(offsetX.value)}:${Math.round(offsetY.value)}`
        : "",
    (zoom, previous) => {
      if (zoom && previous !== null && zoom !== previous)
        runOnJS(zoomChanged)();
    },
    [zoomChanged],
  );
  const pointAt = useCallback(
    (
      event: "down" | "move" | "up",
      x: number,
      y: number,
      mode: "use" | "point",
    ) => {
      const rect = shownRect();
      if (!surface || !rect || !original) return;
      surface.pointer({
        event,
        point: imagePixel({ x, y }, rect, original),
        mode,
      });
    },
    [original, shownRect, surface],
  );
  const pointed = useCallback<PointerOverlayEvent>(
    (event, x, y) => {
      pointAt(event, x, y, "point");
    },
    [pointAt],
  );
  /** A tap on the picture (Use) marks a spot; it also toggles the bars. */
  const tapRef = useRef<(x: number, y: number) => void>(() => undefined);
  tapRef.current = (x, y) => {
    pointAt("down", x, y, "use");
    pointAt("up", x, y, "use");
  };
  const tapped = useCallback((x: number, y: number) => {
    tapRef.current(x, y);
  }, []);

  // The system fades the modal in and out; a swipe fades it away itself.
  const close = useCallback(() => {
    if (closing.current) return;
    closing.current = true;
    onClose();
  }, [onClose]);
  const toggleChrome = useCallback(() => {
    setChrome((shown) => !shown);
  }, []);
  const show = useCallback(
    (position: number) => {
      if (position >= 0 && position < count) setIndex(position);
    },
    [count],
  );
  const settlePage = useCallback((position: number) => {
    swiped.current = position;
    setIndex(position);
  }, []);

  const gesture = useMemo(
    () =>
      createViewerGesture(
        {
          contentHeight,
          contentWidth,
          current,
          dismissY,
          drag,
          fade,
          height,
          last,
          offsetX,
          offsetY,
          pageX,
          pinching,
          rebase,
          scale,
          start,
          width,
        },
        { close, settlePage, tapped, toggleChrome },
      ),
    [
      close,
      contentHeight,
      contentWidth,
      current,
      dismissY,
      drag,
      fade,
      height,
      last,
      offsetX,
      offsetY,
      pageX,
      pinching,
      rebase,
      scale,
      settlePage,
      start,
      tapped,
      toggleChrome,
      width,
    ],
  );

  const backdropStyle = useAnimatedStyle(() => ({
    opacity:
      fade.value *
      (1 - Math.min(1, Math.abs(dismissY.value) / (height.value * 0.6))),
    backgroundColor: interpolateColor(
      dark.value,
      [0, 1],
      [theme.background, "#000000"],
    ),
  }));
  const stageStyle = useAnimatedStyle(() => ({
    opacity: fade.value,
    transform: [
      { translateY: dismissY.value },
      {
        scale: 1 - Math.min(1, Math.abs(dismissY.value) / height.value) * 0.25,
      },
    ],
  }));
  const trackStyle = useAnimatedStyle(() => ({
    transform: [{ translateX: pageX.value }],
  }));
  const zoom = useMemo(
    () => ({ current, scale, offsetX, offsetY }),
    [current, offsetX, offsetY, scale],
  );

  const onLayout = useCallback((event: LayoutChangeEvent) => {
    const { width: nextWidth, height: nextHeight } = event.nativeEvent.layout;
    setSize((previous) =>
      previous.width === nextWidth && previous.height === nextHeight
        ? previous
        : { width: nextWidth, height: nextHeight },
    );
  }, []);
  const rememberSize = useCallback(
    (key: string, naturalWidth: number, naturalHeight: number) => {
      if (!naturalWidth || !naturalHeight) return;
      setNatural((previous) =>
        previous[key]?.width === naturalWidth &&
        previous[key]?.height === naturalHeight
          ? previous
          : {
              ...previous,
              [key]: { width: naturalWidth, height: naturalHeight },
            },
      );
    },
    [],
  );

  const currentState = shownState;
  const share = useCallback(async () => {
    if (!currentItem) return;
    try {
      if (currentItem.path) {
        if (currentState?.status !== "ready") return;
        if (!(await Sharing.isAvailableAsync()))
          throw new Error("Sharing is not available on this device.");
        await Sharing.shareAsync(currentState.uri, {
          dialogTitle: currentItem.label,
        });
      } else if (currentItem.uri) {
        await Share.share(
          Platform.OS === "ios"
            ? { url: currentItem.uri }
            : { message: currentItem.uri },
        );
      }
    } catch (error) {
      Alert.alert(
        "Can't share image",
        error instanceof Error ? error.message : "Please try again.",
      );
    }
  }, [currentItem, currentState]);

  if (!currentItem) return null;
  const pages: number[] = [];
  for (let position = index - 1; position <= index + 1; position += 1)
    if (position >= 0 && position < count) pages.push(position);
  const positionLabel = count > 1 ? `${index + 1} of ${count}` : "";

  return (
    <Modal
      visible
      transparent
      animationType="fade"
      statusBarTranslucent
      navigationBarTranslucent
      supportedOrientations={[...ORIENTATIONS]}
      onRequestClose={close}
    >
      <StatusBar
        hidden={!chrome}
        style={chrome && theme.scheme === "light" ? "dark" : "light"}
        animated
      />
      <GestureHandlerRootView
        accessibilityViewIsModal
        onAccessibilityEscape={close}
        style={styles.fill}
      >
        <MediaViewerFrame
          title={currentItem.label || "Image"}
          chromeVisible={chrome}
          onBack={close}
          onShare={() => void share()}
          shareDisabled={
            currentItem.path ? currentState?.status !== "ready" : false
          }
        >
          <View testID="image-preview" onLayout={onLayout} style={styles.fill}>
            <Animated.View
              pointerEvents="none"
              style={[StyleSheet.absoluteFill, backdropStyle]}
            />
            <GestureDetector gesture={gesture}>
              <Animated.View
                accessible
                accessibilityRole="adjustable"
                accessibilityLabel={currentItem.label || "Image"}
                accessibilityValue={
                  positionLabel ? { text: positionLabel } : undefined
                }
                accessibilityActions={[
                  { name: "increment" },
                  { name: "decrement" },
                  { name: "activate" },
                ]}
                onAccessibilityAction={({ nativeEvent }) => {
                  if (nativeEvent.actionName === "increment") show(index + 1);
                  else if (nativeEvent.actionName === "decrement")
                    show(index - 1);
                  else if (
                    currentState?.status === "failed" &&
                    currentItem.path
                  )
                    retry(currentItem.path);
                  else toggleChrome();
                }}
                style={[styles.fill, stageStyle]}
              >
                <Animated.View
                  style={[
                    styles.track,
                    { width: size.width * count, height: size.height },
                    trackStyle,
                  ]}
                >
                  {pages.map((position) => {
                    const item = items[position]!;
                    const key = mediaKey(item);
                    return (
                      <ViewerPage
                        key={`${key}:${position}`}
                        item={item}
                        state={stateOf(item) ?? LOADING}
                        position={position}
                        width={size.width}
                        height={size.height}
                        zoom={zoom}
                        onSize={(naturalWidth, naturalHeight) => {
                          rememberSize(key, naturalWidth, naturalHeight);
                        }}
                        onRetry={() => {
                          if (item.path) retry(item.path);
                        }}
                        onDisplayError={() => {
                          if (item.path) reportDisplayError(item.path);
                        }}
                      />
                    );
                  })}
                </Animated.View>
              </Animated.View>
            </GestureDetector>
            {surface && pointMode ? (
              <PointerOverlay
                onPointer={pointed}
                testID="image-preview-pointer"
              />
            ) : null}
            {count > 1 ? (
              <ThumbnailStrip
                items={items}
                index={index}
                width={size.width}
                visible={chrome}
                bottomInset={insets.bottom}
                stateOf={stateOf}
                onSelect={show}
                onRangeChange={setThumbRange}
              />
            ) : null}
          </View>
        </MediaViewerFrame>
        <RecordingOverlay
          bottomOffset={count > 1 && chrome ? THUMB + THUMB_STRIP_PADDING : 0}
        />
      </GestureHandlerRootView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1 },
  track: { position: "absolute", top: 0, left: 0 },
});
