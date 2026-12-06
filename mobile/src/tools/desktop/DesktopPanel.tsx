import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
  useWindowDimensions,
  type LayoutChangeEvent,
} from "react-native";
import { runOnUI, withTiming } from "react-native-reanimated";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import * as Clipboard from "expo-clipboard";
import { Ellipsis, Keyboard } from "lucide-react-native";
import { workspaceDesktopSize } from "@opencuria/chat-core/desktopSurface";
import { Button, IconButton } from "../../ui/controls";
import { NativeMenu, type NativeMenuAction } from "../../ui/NativeMenu";
import { useTheme } from "../../ui/theme";
import { showToast } from "../../ui/toast";
import { KEY_ACCESSORY_HEIGHT, KeyAccessoryBar } from "../KeyAccessoryBar";
import type { WorkspaceToolProps } from "../types";
import { DesktopScreen, useDesktopViewport } from "./DesktopScreen";
import { DesktopTrackpad } from "./DesktopTrackpad";
import {
  DESKTOP_ACCESSORY_KEYS,
  DESKTOP_KEYS,
  KEYBOARD_SENTINEL,
} from "./desktopKeys";
import { useDesktopViewer } from "./desktopSession";
import { useDesktopInput } from "./useDesktopInput";
import { useViewerPage } from "./useViewerPage";
import { clamp, clampPan, fitBox, type Size } from "./pointerMath";
import { NO_MODIFIERS, keyCommand } from "./viewerBridge";

const STATUS_BAR_HEIGHT = 44;
const GAP = 12;
const TRACKPAD_MIN_HEIGHT = 140;
const KEYBOARD_BUTTON_SIZE = 52;
/** Trackpad height kept while the keyboard covers the lower half. */
const TRACKPAD_MIN_KEYBOARD = 96;
/** Landscape windows lower than this are phones: the desktop goes full screen. */
const FULLSCREEN_MAX_HEIGHT = 600;
const FULLSCREEN_BACKGROUND = "#000000";

/**
 * The workspace's KasmVNC desktop: the remote screen on top, a trackpad for
 * the pointer below and a keyboard button at the bottom right. A phone turned
 * sideways shows the screen alone, like a full-screen video. The viewer
 * lease and recovery follow the webapp's shared rules; the desktop keeps
 * running while other sections of the tools sheet are shown.
 */
export function DesktopPanel({
  client,
  workspaceId,
  active,
  bottomInset,
  onFullscreenChange,
}: WorkspaceToolProps): React.JSX.Element {
  const { theme } = useTheme();
  const dimensions = useWindowDimensions();
  const insets = useSafeAreaInsets();
  const viewer = useDesktopViewer(client, workspaceId, active);
  const { coordinator, snapshot, computerUseActive } = viewer;

  const landscape = dimensions.width > dimensions.height;
  // Tablets keep screen and trackpad side by side in landscape.
  const fullscreen =
    active && landscape && dimensions.height < FULLSCREEN_MAX_HEIGHT;
  useEffect(() => {
    if (!fullscreen || !onFullscreenChange) return;
    onFullscreenChange(true);
    return () => {
      onFullscreenChange(false);
    };
  }, [fullscreen, onFullscreenChange]);

  // --- Framebuffer size: workspace setting until the viewer reports it ---
  const [fb, setFb] = useState<Size>(() => workspaceDesktopSize(null));
  useEffect(() => {
    const controller = new AbortController();
    client.workspaces
      .get(workspaceId, controller.signal)
      .then((workspace) => {
        setFb(workspaceDesktopSize(workspace));
      })
      .catch(() => undefined);
    return () => {
      controller.abort();
    };
  }, [client, workspaceId]);
  const viewport = useDesktopViewport(fb);
  // JS mirror of the pointer: shared values written here are applied on the
  // UI thread later, so input is sent from this copy.
  const pointer = useRef({ x: fb.width / 2, y: fb.height / 2 });
  const setPointer = useCallback(
    (x: number, y: number) => {
      pointer.current = { x, y };
      viewport.pointerX.value = x;
      viewport.pointerY.value = y;
    },
    [viewport],
  );
  useEffect(() => {
    viewport.fb.value = fb;
    setPointer(
      clamp(pointer.current.x, 0, fb.width - 1),
      clamp(pointer.current.y, 0, fb.height - 1),
    );
  }, [fb, setPointer, viewport]);

  const {
    proxyUrl,
    viewerKey,
    url,
    viewerStatus,
    recoveryError,
    cursor,
    screenRef,
    inject,
    onMessage,
    onLoadEnd,
    onLoadError,
    retry,
  } = useViewerPage({ client, workspaceId, viewer, pointer, setFb });

  // --- Input ---
  const connected = Boolean(proxyUrl) && viewerStatus === "connected";
  const canControl = connected && !computerUseActive;
  const {
    modifiers,
    onMove,
    onScroll,
    click,
    setLeftButton,
    tapAt,
    sendKey,
    inputRef,
    inputGeneration,
    setInputFocused,
    keyboard,
    keyboardOpen,
    onChangeText,
    onKeyPress,
    onInputBlur,
    showKeyboard,
    dismissKeyboard,
    onAccessoryKey,
  } = useDesktopInput({
    inject,
    pointer,
    setPointer,
    canControl,
    active,
    fullscreen,
  });

  // --- Zoom ---
  const [zoomLevel, setZoomLevel] = useState(1);
  const fitToScreen = () => {
    const { zoom, panX, panY } = viewport;
    runOnUI(() => {
      "worklet";
      if (zoom.value <= 1) return;
      // Same timing for both keeps the pan inside the shrinking content.
      const timing = { duration: 220 };
      zoom.value = withTiming(1, timing);
      panX.value = withTiming(0, timing);
      panY.value = withTiming(0, timing);
    })();
    setZoomLevel(1);
  };

  // --- Clipboard ---
  const pasteFromDevice = async () => {
    const text = await Clipboard.getStringAsync().catch(() => "");
    if (!text) {
      showToast({ title: "Clipboard is empty", tone: "info" });
      return;
    }
    try {
      await client.desktop.writeClipboard(workspaceId, text);
      inject(keyCommand(DESKTOP_KEYS.v, { ...NO_MODIFIERS, ctrl: true }));
    } catch {
      showToast({
        title: "Paste failed",
        message: "Unable to write to the desktop clipboard.",
        tone: "error",
      });
    }
  };
  const copyFromDesktop = async () => {
    try {
      const { text } = await client.desktop.readClipboard(workspaceId);
      if (!text) {
        showToast({ title: "Desktop clipboard is empty", tone: "info" });
        return;
      }
      await Clipboard.setStringAsync(text);
      // Android 13+ confirms copies itself.
      if (Platform.OS !== "android" || Number(Platform.Version) < 33)
        showToast({ title: "Copied from desktop", tone: "success" });
    } catch {
      showToast({
        title: "Copy failed",
        message: "Unable to read the desktop clipboard.",
        tone: "error",
      });
    }
  };
  const takeControl = () => {
    viewer.takeControl().catch(() =>
      showToast({
        title: "Could not take control",
        message: "Computer Use is still running. Try again.",
        tone: "error",
      }),
    );
  };

  const menuActions: NativeMenuAction[] = [
    {
      id: "paste",
      title: "Paste from clipboard",
      symbol: "doc.on.clipboard",
      disabled: !canControl,
    },
    {
      id: "copy",
      title: "Copy desktop clipboard",
      symbol: "doc.on.doc",
      disabled: !connected,
    },
    {
      id: "fit",
      title: "Fit to screen",
      symbol: "arrow.down.right.and.arrow.up.left",
      disabled: zoomLevel <= 1,
    },
    {
      id: "reconnect",
      title: "Reconnect",
      symbol: "arrow.clockwise",
      disabled: !snapshot.wanted,
    },
    snapshot.wanted
      ? {
          id: "stop",
          title: "Stop desktop",
          symbol: "stop.circle",
          destructive: true,
        }
      : { id: "start", title: "Start desktop", symbol: "play.circle" },
  ];
  const onMenu = (id: string) => {
    if (id === "paste") void pasteFromDevice();
    else if (id === "copy") void copyFromDesktop();
    else if (id === "fit") fitToScreen();
    else if (id === "reconnect") retry();
    else if (id === "stop") {
      dismissKeyboard();
      void coordinator.close(workspaceId);
    } else if (id === "start") void coordinator.acquire(workspaceId);
  };

  // --- Layout ---
  const [area, setArea] = useState<Size>({ width: 0, height: 0 });
  const onLayout = (event: LayoutChangeEvent) => {
    const { width, height } = event.nativeEvent.layout;
    setArea((current) =>
      current.width === width && current.height === height
        ? current
        : { width, height },
    );
  };
  const bottom = keyboardOpen
    ? keyboard.height + KEY_ACCESSORY_HEIGHT
    : bottomInset;
  const trackpadMin = keyboardOpen
    ? TRACKPAD_MIN_KEYBOARD
    : TRACKPAD_MIN_HEIGHT;
  // Height of the body without its bottom padding (bottom inset + GAP).
  const body = Math.max(0, area.height - bottom - GAP);
  // Portrait: the screen spans the phone's full width, flush under the
  // status bar, whenever the trackpad keeps its minimum height below it;
  // otherwise it is a framed pane fitted to the height.
  const fullHeight = fb.width > 0 ? (area.width * fb.height) / fb.width : 0;
  const edgeToEdge =
    !landscape && area.width > 0 && fullHeight <= body - GAP - trackpadMin;
  const box: Size = fullscreen
    ? // Clear of notch and system bars; the home indicator may overlap.
      fitBox(fb, {
        width: area.width - insets.left - insets.right,
        height: area.height - insets.top,
      })
    : edgeToEdge
      ? { width: area.width, height: fullHeight }
      : landscape
        ? fitBox(fb, {
            width: (area.width - GAP * 2) * 0.62,
            height: Math.max(0, body - GAP),
          })
        : fitBox(fb, {
            width: area.width - GAP * 2,
            height: Math.max(0, body - GAP * 2 - trackpadMin),
          });
  const boxWidth = box.width;
  const boxHeight = box.height;
  useEffect(() => {
    const { box: shown, zoom, panX, panY } = viewport;
    const size = { width: boxWidth, height: boxHeight };
    runOnUI(() => {
      "worklet";
      // A resized screen (rotation, keyboard) keeps showing the same part of
      // a zoomed desktop.
      const previous = shown.value;
      shown.value = size;
      if (previous.width <= 0 || previous.height <= 0) return;
      const pan = clampPan(
        {
          x: (panX.value * size.width) / previous.width,
          y: (panY.value * size.height) / previous.height,
        },
        size,
        zoom.value,
      );
      panX.value = pan.x;
      panY.value = pan.y;
    })();
  }, [boxWidth, boxHeight, viewport]);

  // --- Presentation ---
  const stopped = !snapshot.wanted && !snapshot.connecting;
  const startupFailed = snapshot.startupFailed;
  const status = stopped
    ? { label: "Stopped", color: theme.subtleText }
    : startupFailed || recoveryError
      ? { label: "Unavailable", color: theme.danger }
      : connected
        ? computerUseActive
          ? { label: "Computer Use is in control", color: theme.warning }
          : { label: "Connected", color: theme.success }
        : viewerStatus === "disconnected"
          ? { label: "Reconnecting…", color: theme.warning }
          : {
              label: proxyUrl ? "Connecting…" : "Starting…",
              color: theme.subtleText,
            };
  const busy = !stopped && !startupFailed && !recoveryError && !connected;

  const overlay = stopped ? (
    <ScreenMessage
      title="Desktop stopped"
      action={{
        title: "Start desktop",
        onPress: () => void coordinator.acquire(workspaceId),
      }}
      testID="desktop-stopped"
    />
  ) : startupFailed || recoveryError ? (
    <ScreenMessage
      title="Desktop connection failed"
      detail={startupFailed ? (snapshot.error ?? undefined) : undefined}
      action={{ title: "Try again", onPress: retry }}
      testID="desktop-failed"
    />
  ) : !connected ? (
    <ScreenMessage
      busy
      title={
        viewerStatus === "disconnected"
          ? "Desktop disconnected. Reconnecting…"
          : proxyUrl
            ? "Connecting to desktop…"
            : "Starting desktop…"
      }
      testID="desktop-connecting"
    />
  ) : null;

  const trackpadStyle = landscape
    ? { flex: 1, alignSelf: "stretch" as const }
    : {
        flex: 1,
        alignSelf: "stretch" as const,
        // Edge to edge the body has no side padding; the pad keeps its inset.
        marginHorizontal: edgeToEdge ? GAP : 0,
        minHeight: Math.min(trackpadMin, Math.max(0, body - GAP)),
      };

  const pillStyle = ({ pressed }: { pressed: boolean }) => [
    styles.pill,
    { backgroundColor: theme.controlFill, opacity: pressed ? 0.6 : 1 },
  ];

  // Slots stay in place across full screen (null instead of removal), so the
  // screen's WebView is never remounted when the phone turns.
  return (
    <View
      testID="desktop-panel"
      style={[
        styles.root,
        {
          backgroundColor: fullscreen
            ? FULLSCREEN_BACKGROUND
            : theme.background,
        },
      ]}
    >
      {fullscreen ? null : (
        <View style={[styles.bar, { borderBottomColor: theme.border }]}>
          <View style={[styles.dot, { backgroundColor: status.color }]} />
          <Text
            style={[styles.status, { color: theme.mutedText }]}
            numberOfLines={1}
            testID="desktop-status"
          >
            {status.label}
          </Text>
          {busy ? (
            <ActivityIndicator size="small" color={theme.subtleText} />
          ) : null}
          <View style={styles.spacer} />
          {zoomLevel > 1 ? (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Zoom ${zoomLevel.toFixed(1)} times. Fit to screen`}
              onPress={fitToScreen}
              style={pillStyle}
              testID="desktop-zoom"
            >
              <Text
                style={[
                  styles.pillLabel,
                  styles.zoomLabel,
                  { color: theme.text },
                ]}
              >
                {`${zoomLevel.toFixed(1)}×`}
              </Text>
            </Pressable>
          ) : null}
          {connected && computerUseActive ? (
            // The screen stays fully visible and read-only meanwhile.
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Take control"
              accessibilityHint="Stops Computer Use so you can use the desktop"
              accessibilityState={{ disabled: viewer.takeControlBusy }}
              disabled={viewer.takeControlBusy}
              onPress={takeControl}
              style={pillStyle}
              testID="desktop-take-control"
            >
              <Text style={[styles.pillLabel, { color: theme.primary }]}>
                Take control
              </Text>
            </Pressable>
          ) : null}
          <NativeMenu
            label="Desktop options"
            actions={menuActions}
            onSelect={onMenu}
            style={styles.menu}
            testID="desktop-menu"
          >
            <View style={styles.menuIcon}>
              <Ellipsis size={20} color={theme.text} />
            </View>
          </NativeMenu>
        </View>
      )}

      <View
        testID="desktop-body"
        style={
          fullscreen
            ? [
                styles.body,
                styles.fullscreen,
                {
                  paddingLeft: insets.left,
                  paddingRight: insets.right,
                  paddingTop: insets.top,
                },
              ]
            : [
                styles.body,
                landscape ? styles.row : styles.column,
                { paddingBottom: bottom + GAP },
                edgeToEdge ? styles.edgeToEdge : null,
              ]
        }
        onLayout={onLayout}
      >
        {box.width > 0 ? (
          <DesktopScreen
            ref={screenRef}
            viewport={viewport}
            framebuffer={fb}
            box={box}
            inset={!edgeToEdge && !fullscreen}
            url={url}
            viewerKey={viewerKey}
            visible={connected}
            cursor={cursor}
            showCursor={canControl}
            zoomable={connected}
            interactive={canControl}
            onMessage={onMessage}
            onLoadEnd={onLoadEnd}
            onLoadError={onLoadError}
            onTapAt={tapAt}
            onZoomChange={setZoomLevel}
          >
            {overlay}
          </DesktopScreen>
        ) : null}
        {fullscreen ? null : (
          <DesktopTrackpad
            viewport={viewport}
            enabled={canControl}
            onMove={onMove}
            onClick={click}
            onButton={setLeftButton}
            onScroll={onScroll}
            style={trackpadStyle}
          />
        )}
      </View>

      <TextInput
        key={inputGeneration}
        ref={inputRef}
        defaultValue={KEYBOARD_SENTINEL}
        onChangeText={onChangeText}
        onKeyPress={(event) => {
          onKeyPress(event.nativeEvent.key);
        }}
        onSubmitEditing={() => {
          if (canControl) sendKey(DESKTOP_KEYS.enter);
        }}
        submitBehavior="submit"
        onFocus={() => {
          setInputFocused(true);
        }}
        onBlur={onInputBlur}
        autoCorrect={false}
        spellCheck={false}
        autoCapitalize="none"
        autoComplete="off"
        importantForAutofill="no"
        textContentType="none"
        smartInsertDelete={false}
        keyboardType={
          Platform.OS === "android" ? "visible-password" : "default"
        }
        keyboardAppearance={theme.scheme}
        returnKeyType="default"
        caretHidden
        contextMenuHidden
        accessibilityElementsHidden
        importantForAccessibility="no-hide-descendants"
        style={styles.hiddenInput}
        testID="desktop-keyboard-input"
      />

      {keyboardOpen && canControl ? (
        <KeyAccessoryBar
          keys={DESKTOP_ACCESSORY_KEYS.map((entry) => ({
            id: entry.id,
            label: entry.label,
            selected:
              entry.kind === "modifier" && modifiers.has(entry.modifier),
            uppercase: /^[a-z ]+$/.test(entry.label),
          }))}
          onPress={onAccessoryKey}
          onDismiss={dismissKeyboard}
          background={theme.background}
          foreground={theme.text}
          testIDPrefix="desktop"
        />
      ) : active && canControl && !fullscreen && !keyboard.isVisible ? (
        <View
          style={[styles.keyboardButton, { bottom: bottomInset + GAP + 10 }]}
          pointerEvents="box-none"
        >
          <IconButton
            label="Show keyboard"
            symbol="keyboard"
            icon={<Keyboard size={20} color={theme.text} />}
            tone="floating"
            size={KEYBOARD_BUTTON_SIZE}
            onPress={showKeyboard}
            testID="desktop-show-keyboard"
          />
        </View>
      ) : null}
    </View>
  );
}

function ScreenMessage({
  title,
  detail,
  busy,
  action,
  testID,
}: {
  title: string;
  detail?: string;
  busy?: boolean;
  action?: { title: string; onPress: () => void };
  testID: string;
}): React.JSX.Element {
  return (
    <View style={styles.message} testID={testID}>
      {busy ? <ActivityIndicator color="#FFFFFF" /> : null}
      <Text style={styles.messageTitle}>{title}</Text>
      {detail ? (
        <Text style={styles.messageDetail} numberOfLines={3}>
          {detail}
        </Text>
      ) : null}
      {action ? (
        <Button
          title={action.title}
          variant="secondary"
          compact
          onPress={action.onPress}
          style={styles.messageAction}
          testID={`${testID}-action`}
        />
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1 },
  bar: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingLeft: 16,
    paddingRight: 6,
    height: STATUS_BAR_HEIGHT,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  dot: { width: 8, height: 8, borderRadius: 4 },
  status: { fontSize: 13, fontWeight: "500", flexShrink: 1 },
  spacer: { flex: 1 },
  /** Small inline actions of the bar: zoom level, Take control. */
  pill: {
    height: 28,
    minWidth: 44,
    paddingHorizontal: 10,
    borderRadius: 14,
    alignItems: "center",
    justifyContent: "center",
  },
  pillLabel: { fontSize: 13, fontWeight: "600" },
  zoomLabel: { fontVariant: ["tabular-nums"] },
  menu: { width: 44, height: 44 },
  menuIcon: {
    width: 44,
    height: 44,
    alignItems: "center",
    justifyContent: "center",
  },
  body: { flex: 1, padding: GAP, gap: GAP },
  // The screen runs edge to edge; the trackpad keeps its own margins.
  edgeToEdge: { paddingTop: 0, paddingHorizontal: 0 },
  // The screen alone, centered like a video.
  fullscreen: { padding: 0, alignItems: "center", justifyContent: "center" },
  column: { flexDirection: "column", alignItems: "center" },
  row: { flexDirection: "row", alignItems: "flex-start" },
  message: {
    position: "absolute",
    left: 0,
    right: 0,
    top: 0,
    bottom: 0,
    alignItems: "center",
    justifyContent: "center",
    gap: 10,
    paddingHorizontal: 20,
  },
  messageTitle: {
    color: "#FFFFFF",
    fontSize: 15,
    fontWeight: "600",
    textAlign: "center",
  },
  messageAction: { alignSelf: "center" },
  messageDetail: {
    color: "rgba(255, 255, 255, 0.72)",
    fontSize: 13,
    textAlign: "center",
  },
  hiddenInput: {
    position: "absolute",
    width: 1,
    height: 1,
    left: -100,
    top: 0,
    opacity: 0,
  },
  keyboardButton: { position: "absolute", right: GAP + 10 },
});
