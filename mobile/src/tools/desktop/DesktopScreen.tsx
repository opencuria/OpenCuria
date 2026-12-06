import React, {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
} from "react";
import {
  Image,
  PixelRatio,
  Platform,
  StyleSheet,
  View,
  type ViewStyle,
} from "react-native";
import { GestureDetector } from "react-native-gesture-handler";
import Animated, {
  useAnimatedStyle,
  useSharedValue,
} from "react-native-reanimated";
import Svg, { Path } from "react-native-svg";
import { WebView, type WebViewMessageEvent } from "react-native-webview";
import { clearSharedCookies } from "../../apps/appRuntime";
import { pointerOf, viewOf, type DesktopViewport } from "./desktopViewport";
import { pointerOnScreen, viewerPageSize, type Size } from "./pointerMath";
import { screenGesture, type ScreenHandlers } from "./screenGesture";
import { screenIdle } from "./screenGestures";
import type { DesktopCursorImage } from "./viewerConnection";
import {
  DESKTOP_VIEWER_BRIDGE,
  isDesktopViewerNavigation,
} from "./viewerBridge";

export interface DesktopScreenHandle {
  inject: (script: string) => void;
}

/** The viewer page in the screen and what it reports. */
interface ViewerPageProps {
  url: string;
  /** Remount key: a new viewer session loads a fresh page. */
  viewerKey: string;
  onMessage: (data: string) => void;
  onLoadEnd: () => void;
  onLoadError: () => void;
}

export interface DesktopScreenProps extends ViewerPageProps, ScreenHandlers {
  viewport: DesktopViewport;
  /** Remote framebuffer size in pixels. */
  framebuffer: Size;
  box: Size;
  /** A framed pane with rounded corners instead of edge to edge. */
  inset: boolean;
  /** Hide the page until KasmVNC reports a live connection. */
  visible: boolean;
  cursor: DesktopCursorImage | null;
  showCursor: boolean;
  /** Zoom and pan the view; also while only watching Computer Use. */
  zoomable: boolean;
  /** Taps click; off while Computer Use drives the desktop. */
  interactive: boolean;
  children?: React.ReactNode;
}

/** Longest side of the native cursor, whatever the remote image size. */
const CURSOR_MAX_POINTS = 26;
const DEFAULT_CURSOR = { width: 17, height: 25, hotX: 1.5, hotY: 1.5 };

function cursorSize(cursor: DesktopCursorImage | null) {
  if (!cursor) return DEFAULT_CURSOR;
  const scale = Math.min(
    0.85,
    CURSOR_MAX_POINTS / Math.max(cursor.width, cursor.height),
  );
  return {
    width: cursor.width * scale,
    height: cursor.height * scale,
    hotX: cursor.hotX * scale,
    hotY: cursor.hotY * scale,
  };
}

/** The page scaled natively by the zoom and moved by the pan. */
function useContentStyle(viewport: DesktopViewport, box: Size, page: Size) {
  const { zoom, panX, panY } = viewport;
  return useAnimatedStyle(() => {
    const scale = page.width > 0 ? (box.width / page.width) * zoom.get() : 1;
    // Scale around the top-left corner: RN transforms scale around the center.
    return {
      transform: [
        { translateX: -panX.get() - (page.width / 2) * (1 - scale) },
        { translateY: -panY.get() - (page.height / 2) * (1 - scale) },
        { scale },
      ],
    };
  }, [box.width, page.width, page.height]);
}

/** The native cursor over the pointer's pixel, with its hot spot on it. */
function NativeCursor({
  viewport,
  cursor,
}: {
  viewport: DesktopViewport;
  cursor: DesktopCursorImage | null;
}): React.JSX.Element {
  const size = cursorSize(cursor);
  const placement = useAnimatedStyle(() => {
    const at = pointerOnScreen(pointerOf(viewport), viewOf(viewport));
    return {
      transform: [
        { translateX: at.x - size.hotX },
        { translateY: at.y - size.hotY },
      ],
    };
  }, [size.hotX, size.hotY]);
  return (
    <Animated.View
      pointerEvents="none"
      style={[
        styles.cursor,
        { width: size.width, height: size.height },
        placement,
      ]}
      testID="desktop-cursor"
    >
      {cursor ? (
        <Image
          source={{ uri: cursor.uri }}
          style={{ width: size.width, height: size.height }}
          fadeDuration={0}
        />
      ) : (
        <ArrowCursor />
      )}
    </Animated.View>
  );
}

/**
 * KasmVNC in a WebView. Every navigation reaches the filter, which keeps the
 * WebView on this desktop's route; nothing is opened externally.
 */
const ViewerPage = forwardRef<WebView, ViewerPageProps>(function ViewerPage(
  { url, viewerKey, onMessage, onLoadEnd, onLoadError },
  ref,
) {
  return (
    <WebView
      key={viewerKey}
      ref={ref}
      source={{ uri: url }}
      originWhitelist={["*"]}
      onShouldStartLoadWithRequest={(request) =>
        isDesktopViewerNavigation(url, request.url)
      }
      injectedJavaScriptBeforeContentLoaded={DESKTOP_VIEWER_BRIDGE}
      injectedJavaScript={DESKTOP_VIEWER_BRIDGE}
      onMessage={(event: WebViewMessageEvent) => {
        onMessage(event.nativeEvent.data);
      }}
      onLoadEnd={onLoadEnd}
      onError={onLoadError}
      onHttpError={onLoadError}
      onRenderProcessGone={onLoadError}
      onContentProcessDidTerminate={onLoadError}
      javaScriptEnabled
      domStorageEnabled
      // A data store of its own; Android has one store per process.
      incognito={Platform.OS === "ios"}
      scrollEnabled={false}
      bounces={false}
      overScrollMode="never"
      setBuiltInZoomControls={false}
      setSupportMultipleWindows={false}
      allowsLinkPreview={false}
      textInteractionEnabled={false}
      keyboardDisplayRequiresUserAction
      hideKeyboardAccessoryView
      mediaPlaybackRequiresUserAction
      allowsInlineMediaPlayback={false}
      webviewDebuggingEnabled={__DEV__}
      style={styles.webView}
      containerStyle={styles.webViewContainer}
      testID="desktop-webview"
    />
  );
});

/** Taps, pans and pinches of the screen (UI thread). */
function useScreenGesture({
  viewport,
  interactive,
  zoomable,
  onTapAt,
  onZoomChange,
}: DesktopScreenProps) {
  const machine = useSharedValue(screenIdle());
  return useMemo(
    () =>
      screenGesture(
        { viewport, machine, interactive },
        { onTapAt, onZoomChange },
        zoomable,
      ),
    [viewport, machine, interactive, onTapAt, onZoomChange, zoomable],
  );
}

/**
 * The remote screen: KasmVNC in a WebView laid out once at the framebuffer's
 * detail (`viewerPageSize`) and zoomed and panned purely natively, so zoom,
 * pan and the pointer never wait for the page or re-lay it out. The page
 * itself takes no touches; two fingers zoom around their midpoint and pan,
 * one finger pans a zoomed view (with momentum) and a tap clicks at the
 * touched pixel. The viewer's `desktop_auth` cookie stays out of reach of
 * installed apps: on iOS it lives in the WebView's own store (`incognito`),
 * and the shared cookies are cleared when the screen closes.
 */
export const DesktopScreen = forwardRef<
  DesktopScreenHandle,
  DesktopScreenProps
>(function DesktopScreen(props, ref) {
  const { viewport, framebuffer, box, inset, visible, children } = props;
  const webViewRef = useRef<WebView>(null);
  useImperativeHandle(ref, () => ({
    inject: (script: string) => webViewRef.current?.injectJavaScript(script),
  }));
  // Each viewer page signs in with a new ticket, so nothing needs the cookie later.
  useEffect(
    () => () => {
      void clearSharedCookies().catch(() => undefined);
    },
    [],
  );
  const page = viewerPageSize(framebuffer, box, PixelRatio.get());
  const content = useContentStyle(viewport, box, page);
  const gesture = useScreenGesture(props);

  return (
    <GestureDetector gesture={gesture}>
      <View
        testID="desktop-screen"
        accessibilityLabel="Remote desktop"
        style={[
          styles.box,
          inset ? styles.inset : styles.edge,
          { width: box.width, height: box.height },
        ]}
        collapsable={false}
      >
        <Animated.View
          style={[
            styles.content,
            { width: page.width, height: page.height },
            content,
            visible ? null : styles.hidden,
          ]}
          pointerEvents="none"
        >
          {props.url ? <ViewerPage ref={webViewRef} {...props} /> : null}
        </Animated.View>
        {props.showCursor ? (
          <NativeCursor viewport={viewport} cursor={props.cursor} />
        ) : null}
        {children}
      </View>
    </GestureDetector>
  );
});

/** The pointer until the remote desktop reports its own cursor image. */
function ArrowCursor(): React.JSX.Element {
  return (
    <Svg
      width={DEFAULT_CURSOR.width}
      height={DEFAULT_CURSOR.height}
      viewBox="0 0 17 25"
    >
      <Path
        d="M1.5 1.5 L1.5 20.5 L6.2 16.2 L9.4 23.3 L12.6 21.9 L9.5 15 L15.5 15 Z"
        fill="#FFFFFF"
        stroke="#111111"
        strokeWidth={1.4}
        strokeLinejoin="round"
      />
    </Svg>
  );
}

const styles = StyleSheet.create({
  box: {
    overflow: "hidden",
    // A dark pane that reads as a screen in both themes, also while nothing
    // is connected.
    backgroundColor: "#111113",
  } satisfies ViewStyle,
  inset: {
    borderRadius: 12,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: "rgba(255, 255, 255, 0.12)",
  } satisfies ViewStyle,
  // Android does not hold a zoomed WebView inside a plain rectangular clip:
  // the page spills over the panel. Any rounded clip, even this one, holds it.
  edge: { borderRadius: 1 } satisfies ViewStyle,
  content: { position: "absolute", left: 0, top: 0 },
  hidden: { opacity: 0 },
  webView: { flex: 1, backgroundColor: "#000000" },
  webViewContainer: { flex: 1, backgroundColor: "#000000" },
  cursor: { position: "absolute", left: 0, top: 0 },
});
