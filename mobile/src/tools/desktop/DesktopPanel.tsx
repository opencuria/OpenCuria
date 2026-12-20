import React, { useState, type RefObject } from "react";
import {
  ActivityIndicator,
  StyleSheet,
  Text,
  View,
  useWindowDimensions,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { Button } from "../../ui/controls";
import { useTheme } from "../../ui/theme";
import { showToast } from "../../ui/toast";
import { KEY_ACCESSORY_HEIGHT } from "../KeyAccessoryBar";
import type { WorkspaceToolProps } from "../types";
import { DesktopKeyControls, DesktopKeyboardInput } from "./DesktopKeyboard";
import { DesktopLoginsSheet } from "./DesktopLoginsSheet";
import { DesktopScreen, type DesktopScreenHandle } from "./DesktopScreen";
import { DesktopStatusBar } from "./DesktopStatusBar";
import { DesktopTrackpad } from "./DesktopTrackpad";
import { GAP, desktopLayout, isFullscreen } from "./desktopLayout";
import { useDesktopViewer, type DesktopViewerState } from "./desktopSession";
import {
  desktopStatus,
  screenNotice,
  type ConnectionFacts,
  type ScreenNotice,
} from "./desktopStatus";
import { useDesktopViewport } from "./desktopViewport";
import type { Size } from "./pointerMath";
import { useDesktopInput } from "./useDesktopInput";
import {
  desktopMenu,
  useArea,
  useFramebuffer,
  useFullscreenReport,
  usePointerMirror,
  useScreenBox,
  useZoom,
} from "./useDesktopPanel";
import { useViewerPage } from "./useViewerPage";

const FULLSCREEN_BACKGROUND = "#000000";

/** The message over the screen and what it offers. */
function ScreenOverlay({
  notice,
  onStart,
  onRetry,
}: {
  notice: ScreenNotice | null;
  onStart: () => void;
  onRetry: () => void;
}): React.JSX.Element | null {
  if (!notice) return null;
  if (notice.kind === "stopped")
    return (
      <ScreenMessage
        title={notice.title}
        action={{ title: "Start desktop", onPress: onStart }}
        testID="desktop-stopped"
      />
    );
  if (notice.kind === "failed")
    return (
      <ScreenMessage
        title={notice.title}
        detail={notice.detail}
        action={{ title: "Try again", onPress: onRetry }}
        testID="desktop-failed"
      />
    );
  return (
    <ScreenMessage busy title={notice.title} testID="desktop-connecting" />
  );
}

/**
 * The status bar's control pill: Give back control while this viewer has
 * it, Take control while an agent drives or asked for the desktop. A
 * failure becomes a toast.
 */
function controlPill(
  viewer: DesktopViewerState,
  connected: boolean,
  requested: boolean,
) {
  const own = viewer.ownControl;
  if (!connected || !(own || viewer.computerUseActive || requested))
    return null;
  return {
    own,
    busy: viewer.controlBusy,
    onPress: () => {
      (own ? viewer.releaseControl() : viewer.takeControl()).catch(() => {
        showToast({
          title: own ? "Could not give control back" : "Could not take control",
          message: "Try again.",
          tone: "error",
        });
      });
    },
  };
}

/** The viewer page, the pointer and the input of the panel. */
function useDesktopSession({
  client,
  workspaceId,
  active,
}: WorkspaceToolProps) {
  const viewer = useDesktopViewer(client, workspaceId, active);
  const [fb, setFb] = useFramebuffer(client, workspaceId);
  const viewport = useDesktopViewport(fb);
  const pointer = usePointerMirror(viewport, fb);
  const { screenRef, ...page } = useViewerPage({
    ...{ client, workspaceId, viewer, pointer, setFb },
  });
  const connected = Boolean(page.proxyUrl) && page.viewerStatus === "connected";
  // Agents wait while the user has control, so the user may drive.
  const canControl =
    connected && (!viewer.computerUseActive || viewer.ownControl);
  const facts: ConnectionFacts = {
    stopped: !viewer.snapshot.wanted && !viewer.snapshot.connecting,
    startupFailed: viewer.snapshot.startupFailed,
    startupError: viewer.snapshot.error,
    recoveryError: page.recoveryError,
    connected,
    computerUseActive: viewer.computerUseActive,
    userControl: viewer.userControl,
    ownControl: viewer.ownControl,
    viewerStatus: page.viewerStatus,
    proxyUrl: page.proxyUrl,
  };
  return {
    ...{ viewer, fb, viewport, pointer, page, screenRef },
    ...{ connected, canControl, facts },
  };
}

/** Where the screen and trackpad go for this window, body and keyboard. */
function usePanelLayout(
  { bottomInset }: WorkspaceToolProps,
  view: { fb: Size; landscape: boolean; fullscreen: boolean },
  input: PanelInput,
) {
  const insets = useSafeAreaInsets();
  const { area, onLayout } = useArea();
  const layout = desktopLayout({
    ...view,
    ...{ area, insets, bottomInset },
    keyboard: {
      open: input.keyboardOpen,
      height: input.keyboard.height + KEY_ACCESSORY_HEIGHT,
    },
  });
  return { ...layout, insets, onLayout };
}

type Session = Omit<ReturnType<typeof useDesktopSession>, "screenRef">;
type PanelInput = Omit<ReturnType<typeof useDesktopInput>, "inputRef">;
type PanelLayout = ReturnType<typeof usePanelLayout>;

/** The body's style: full screen centered, else a row or column of panes. */
function bodyStyle(
  layout: PanelLayout,
  view: { landscape: boolean; fullscreen: boolean },
) {
  const { insets } = layout;
  if (view.fullscreen)
    return [
      styles.body,
      styles.fullscreen,
      {
        paddingLeft: insets.left,
        paddingRight: insets.right,
        paddingTop: insets.top,
      },
    ];
  return [
    styles.body,
    view.landscape ? styles.row : styles.column,
    { paddingBottom: layout.bottom + GAP },
    layout.edgeToEdge ? styles.edgeToEdge : null,
  ];
}

/** The trackpad fills the rest; in portrait it keeps its minimum height. */
function trackpadStyle(layout: PanelLayout, landscape: boolean) {
  if (landscape) return { flex: 1, alignSelf: "stretch" as const };
  return {
    flex: 1,
    alignSelf: "stretch" as const,
    // Edge to edge the body has no side padding; the pad keeps its inset.
    marginHorizontal: layout.edgeToEdge ? GAP : 0,
    minHeight: Math.min(layout.trackpadMin, Math.max(0, layout.body - GAP)),
  };
}

interface BodyProps {
  session: Session;
  input: PanelInput;
  layout: PanelLayout;
  view: { landscape: boolean; fullscreen: boolean };
  onZoomChange: (zoom: number) => void;
  workspaceId: string;
}

/** The remote screen and, unless full screen, the trackpad. */
function DesktopBody({
  session,
  screenRef,
  input,
  layout,
  view,
  onZoomChange,
  workspaceId,
}: BodyProps & {
  screenRef: RefObject<DesktopScreenHandle | null>;
}): React.JSX.Element {
  const { page, viewport, connected, canControl, viewer } = session;
  const { box, edgeToEdge } = layout;
  return (
    <View
      testID="desktop-body"
      style={bodyStyle(layout, view)}
      onLayout={layout.onLayout}
    >
      {box.width > 0 ? (
        <DesktopScreen
          ref={screenRef}
          {...{ viewport, box, url: page.url, viewerKey: page.viewerKey }}
          framebuffer={session.fb}
          inset={!edgeToEdge && !view.fullscreen}
          visible={connected}
          cursor={page.cursor}
          showCursor={canControl}
          zoomable={connected}
          interactive={canControl}
          onMessage={page.onMessage}
          onLoadEnd={page.onLoadEnd}
          onLoadError={page.onLoadError}
          onTapAt={input.tapAt}
          onZoomChange={onZoomChange}
        >
          <ScreenOverlay
            notice={screenNotice(session.facts)}
            onStart={() => void viewer.coordinator.acquire(workspaceId)}
            onRetry={page.retry}
          />
        </DesktopScreen>
      ) : null}
      {view.fullscreen ? null : (
        <DesktopTrackpad
          viewport={viewport}
          enabled={canControl}
          onMove={input.onMove}
          onClick={input.click}
          onButton={input.setLeftButton}
          onScroll={input.onScroll}
          style={trackpadStyle(layout, view.landscape)}
        />
      )}
    </View>
  );
}

/**
 * The workspace's KasmVNC desktop: the remote screen on top, a trackpad for
 * the pointer below and a keyboard button at the bottom right. A phone turned
 * sideways shows the screen alone, like a full-screen video. The viewer
 * lease and recovery follow the webapp's shared rules; the desktop keeps
 * running while other sections of the tools sheet are shown.
 */
export function DesktopPanel(props: WorkspaceToolProps): React.JSX.Element {
  const { workspaceId, active, bottomInset } = props;
  const { theme } = useTheme();
  const window = useWindowDimensions();
  const view = {
    landscape: window.width > window.height,
    fullscreen: isFullscreen(active, window),
  };
  useFullscreenReport(view.fullscreen, props.onFullscreenChange);
  const { screenRef, ...session } = useDesktopSession(props);
  const { page, viewer, canControl } = session;
  const { inputRef, ...input } = useDesktopInput({
    ...{ inject: page.inject, pointer: session.pointer, canControl },
    ...{ active, fullscreen: view.fullscreen },
  });
  const layout = usePanelLayout(props, { ...view, fb: session.fb }, input);
  useScreenBox(session.viewport, layout.box);
  const zoom = useZoom(session.viewport);
  const [loginsOpen, setLoginsOpen] = useState(false);
  const menu = desktopMenu({
    ...{ client: props.client, workspaceId, inject: page.inject, viewer },
    ...{ canControl, connected: session.connected, retry: page.retry },
    ...{ zoomLevel: zoom.zoomLevel, fitToScreen: zoom.fitToScreen },
    dismissKeyboard: input.dismissKeyboard,
    openLogins: () => {
      setLoginsOpen(true);
    },
  });
  const background = view.fullscreen ? FULLSCREEN_BACKGROUND : theme.background;
  // Slots stay in place across full screen (null instead of removal), so the
  // screen's WebView is never remounted when the phone turns.
  return (
    <View
      testID="desktop-panel"
      style={[styles.root, { backgroundColor: background }]}
    >
      {view.fullscreen ? null : (
        <DesktopStatusBar
          status={desktopStatus(session.facts)}
          zoomLevel={zoom.zoomLevel}
          onFit={zoom.fitToScreen}
          control={controlPill(
            viewer,
            session.connected,
            Boolean(props.desktopControlRequested),
          )}
          menu={menu}
        />
      )}
      <DesktopBody
        {...{ session, screenRef, input, layout, view, workspaceId }}
        onZoomChange={zoom.setZoomLevel}
      />
      <DesktopKeyboardInput
        input={input}
        inputRef={inputRef}
        canControl={canControl}
      />
      <DesktopKeyControls
        input={input}
        shown={active && canControl && !view.fullscreen}
        bottomInset={bottomInset}
      />
      {loginsOpen ? (
        <DesktopLoginsSheet
          client={props.client}
          workspaceId={workspaceId}
          viewerClientId={viewer.coordinator.viewerClientId}
          onClose={() => {
            setLoginsOpen(false);
          }}
        />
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
  detail?: string | undefined;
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
});
