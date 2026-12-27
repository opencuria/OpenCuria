/** State of the full-screen picture viewer: media, motion and recording. */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Alert, Platform, Share } from "react-native";
import * as Sharing from "expo-sharing";
import {
  cancelAnimation,
  useAnimatedReaction,
  useSharedValue,
  withTiming,
} from "react-native-reanimated";
import { runOnJS } from "react-native-worklets";
import {
  containedRect,
  imagePixel,
  visibleImageRegion,
  zoomedRect,
  type Rect,
} from "@opencuria/chat-core/visualRecording";
import type {
  VisualSurface,
  VisualSurfaceSpec,
} from "@opencuria/chat-core/visualRecorder";
import { errorMessage } from "@opencuria/client/failures";
import { useLatest } from "../ui/useLatest";
import { useRecordingSurface } from "../voice/useRecordingSurface";
import type { MarkdownMedia } from "./markdownMedia";
import {
  FADE,
  type Drag,
  type ViewerGestureValues,
} from "./mediaViewerGesture";
import { THUMB_WINDOW } from "./MediaViewerParts";
import { useImageSize } from "./useImageSize";
import {
  useWorkspaceMedia,
  type ChatMediaResolver,
  type WorkspaceMediaState,
} from "./useWorkspaceMedia";

/** A zoom or pan settles this long before a recording keeps its view. */
const VIEW_DEBOUNCE_MS = 250;
const FAILED: WorkspaceMediaState = { status: "failed" };

export interface ViewerSize {
  width: number;
  height: number;
}

/** The shown page and its neighbors load, and so do the visible thumbnails. */
function wantedPaths(
  items: readonly MarkdownMedia[],
  index: number,
  thumbRange: [number, number],
): string[] {
  const wanted = new Set<string>();
  const add = (position: number) => {
    const path = items[position]?.path;
    if (path) wanted.add(path);
  };
  for (let position = index - 1; position <= index + 1; position += 1)
    add(position);
  if (items.length > 1)
    for (let position = thumbRange[0]; position <= thumbRange[1]; position += 1)
      add(position);
  return [...wanted];
}

/**
 * The viewer's media leases. The shown picture always loads; others above
 * the autoload size show their preview.
 */
export function useViewerMedia({
  items,
  index,
  resolveMedia,
  scope,
}: {
  items: readonly MarkdownMedia[];
  index: number;
  resolveMedia: ChatMediaResolver | undefined;
  scope: string;
}) {
  const [thumbRange, setThumbRange] = useState<[number, number]>(() => [
    index - THUMB_WINDOW,
    index + THUMB_WINDOW,
  ]);
  const paths = useMemo(
    () => wantedPaths(items, index, thumbRange),
    [index, items, thumbRange],
  );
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
  return { stateOf, retry, reportDisplayError, setThumbRange };
}

/** Gesture state lives on the UI thread; JavaScript owns the page index. */
export function useViewerValues(
  size: ViewerSize,
  index: number,
  count: number,
): ViewerGestureValues & { dark: ViewerGestureValues["fade"] } {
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
  const drag = useSharedValue<Drag>("none");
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
  return useMemo(
    () => ({
      width,
      height,
      pageX,
      current,
      last,
      scale,
      offsetX,
      offsetY,
      contentWidth,
      contentHeight,
      dismissY,
      fade,
      dark,
      drag,
      pinching,
      rebase,
      start,
    }),
    [
      width,
      height,
      pageX,
      current,
      last,
      scale,
      offsetX,
      offsetY,
      contentWidth,
      contentHeight,
      dismissY,
      fade,
      dark,
      drag,
      pinching,
      rebase,
      start,
    ],
  );
}

function resetZoom(values: ViewerGestureValues): void {
  values.scale.set(1);
  values.offsetX.set(0);
  values.offsetY.set(0);
}

/**
 * Keeps the UI-thread state in step with the viewer: chrome dimming, page
 * count, size, the shown page and the shown picture's fitted size. Returns
 * how a swipe reports the page it already moved the pager to.
 */
export function useViewerSync({
  values,
  size,
  index,
  count,
  chrome,
  naturalSize,
}: {
  values: ReturnType<typeof useViewerValues>;
  size: ViewerSize;
  index: number;
  count: number;
  chrome: boolean;
  naturalSize: ViewerSize | undefined;
}): (position: number) => void {
  const latest = useLatest({ index, width: size.width });
  /** Page a swipe already moved the pager to. */
  const swiped = useRef<number | null>(null);
  useEffect(() => {
    values.dark.set(withTiming(chrome ? 0 : 1, FADE));
  }, [chrome, values]);
  useEffect(() => {
    values.last.set(count - 1);
  }, [count, values]);
  useEffect(() => {
    values.width.set(size.width);
    values.height.set(size.height);
    cancelAnimation(values.pageX);
    values.pageX.set(-latest().index * size.width);
    resetZoom(values);
  }, [latest, size, values]);
  // A swipe has already moved the pager; a thumbnail jumps straight there.
  useEffect(() => {
    resetZoom(values);
    // Pages a swipe reports arrive in order; the pager already shows the last.
    if (swiped.current !== null) {
      if (swiped.current === index) swiped.current = null;
      return;
    }
    values.current.set(index);
    cancelAnimation(values.pageX);
    values.pageX.set(-index * latest().width);
  }, [index, latest, values]);
  useEffect(() => {
    const fit = naturalSize
      ? Math.min(
          size.width / naturalSize.width,
          size.height / naturalSize.height,
        )
      : 1;
    values.contentWidth.set(naturalSize ? naturalSize.width * fit : size.width);
    values.contentHeight.set(
      naturalSize ? naturalSize.height * fit : size.height,
    );
  }, [naturalSize, size, values]);
  return useCallback((position: number) => {
    swiped.current = position;
  }, []);
}

/** Where the shown picture is drawn now, after zoom and pan. */
function shownRect(
  values: ViewerGestureValues,
  size: ViewerSize,
  original: ViewerSize,
): Rect | null {
  const fitted = containedRect(
    { x: 0, y: 0, width: size.width, height: size.height },
    original,
  );
  return fitted
    ? zoomedRect(fitted, {
        scale: values.scale.get(),
        offsetX: values.offsetX.get(),
        offsetY: values.offsetY.get(),
      })
    : null;
}

/** Reports the visible part of the picture once a zoom or pan settles. */
function useZoomReports({
  values,
  surface,
  reportView,
}: {
  values: ViewerGestureValues;
  surface: VisualSurface | null;
  reportView: () => void;
}): void {
  const { scale, offsetX, offsetY } = values;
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
    watchingZoom.set(Boolean(surface));
  }, [surface, watchingZoom]);
  useAnimatedReaction(
    () =>
      watchingZoom.get()
        ? `${String(Math.round(scale.get() * 100))}:${String(Math.round(offsetX.get()))}:${String(Math.round(offsetY.get()))}`
        : "",
    (zoom, previous) => {
      if (zoom && previous !== null && zoom !== previous)
        runOnJS(zoomChanged)();
    },
    [zoomChanged],
  );
}

/**
 * A running recording sees the shown picture in its original pixels: what
 * part is visible, where the user taps (Use) or points (Point).
 */
export function useViewerRecording({
  item,
  state,
  values,
  size,
}: {
  item: MarkdownMedia | undefined;
  state: WorkspaceMediaState | undefined;
  values: ViewerGestureValues;
  size: ViewerSize;
}) {
  // The file's own pixels: an image view reports the size it decoded at,
  // which changes with the view.
  const original = useImageSize(
    item?.path && state?.status === "ready" ? state.uri : null,
  );
  const path = item?.path;
  const spec = useMemo<VisualSurfaceSpec | null>(
    () =>
      path && original
        ? {
            kind: "image",
            path,
            width: original.width,
            height: original.height,
          }
        : null,
    [path, original],
  );
  const surface = useRecordingSurface(spec);
  const reportView = useCallback(() => {
    const rect = original ? shownRect(values, size, original) : null;
    if (surface && rect && original)
      surface.view(visibleImageRegion(rect, size, original));
  }, [original, size, surface, values]);
  useZoomReports({ values, surface, reportView });
  const pointAt = useCallback(
    (
      event: "down" | "move" | "up",
      point: { x: number; y: number },
      mode: "use" | "point",
    ) => {
      const rect = original ? shownRect(values, size, original) : null;
      if (!surface || !rect || !original) return;
      surface.pointer({
        event,
        point: imagePixel(point, rect, original),
        mode,
      });
    },
    [original, size, surface, values],
  );
  /** A tap on the picture (Use) marks a spot; it also toggles the bars. */
  const latestPointAt = useLatest(pointAt);
  const tapped = useCallback(
    (x: number, y: number) => {
      latestPointAt()("down", { x, y }, "use");
      latestPointAt()("up", { x, y }, "use");
    },
    [latestPointAt],
  );
  return { surface, pointAt, tapped };
}

/** Shares the shown picture: its file, or the address of a web picture. */
export async function shareMedia(
  item: MarkdownMedia,
  state: WorkspaceMediaState | undefined,
): Promise<void> {
  try {
    if (item.path) {
      if (state?.status !== "ready") return;
      if (!(await Sharing.isAvailableAsync()))
        throw new Error("Sharing is not available on this device.");
      await Sharing.shareAsync(state.uri, { dialogTitle: item.label });
    } else if (item.uri) {
      await Share.share(
        Platform.OS === "ios" ? { url: item.uri } : { message: item.uri },
      );
    }
  } catch (error) {
    Alert.alert("Can't share image", errorMessage(error, "Please try again."));
  }
}
