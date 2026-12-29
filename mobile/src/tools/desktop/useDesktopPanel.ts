import { useEffect, useState } from "react";
import { Platform, type LayoutChangeEvent } from "react-native";
import { withTiming } from "react-native-reanimated";
import { scheduleOnUI } from "react-native-worklets";
import * as Clipboard from "expo-clipboard";
import { workspaceDesktopSize } from "@opencuria/chat-core/desktopSurface";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import { showToast } from "../../ui/toast";
import type { WorkspaceToolProps } from "../types";
import type { Inject } from "./desktopInput";
import { DESKTOP_KEYS } from "./desktopKeys";
import type { DesktopViewerState } from "./desktopSession";
import { setPan, viewOf, type DesktopViewport } from "./desktopViewport";
import { clampPan, type Size } from "./pointerMath";
import { PointerMirror } from "./pointerMirror";
import { NO_MODIFIERS, keyCommand } from "./viewerBridge";

type Client = WorkspaceToolProps["client"];

/** The framebuffer size: the workspace setting until the viewer reports it. */
export function useFramebuffer(client: Client, workspaceId: string) {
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
  return [fb, setFb] as const;
}

/** The pointer's JavaScript copy; a resized framebuffer keeps it on screen. */
export function usePointerMirror(viewport: DesktopViewport, fb: Size) {
  const [pointer] = useState(
    () => new PointerMirror(viewport, { x: fb.width / 2, y: fb.height / 2 }),
  );
  useEffect(() => {
    viewport.fb.set(fb);
    pointer.fit(fb);
  }, [fb, pointer, viewport.fb]);
  return pointer;
}

/** Zooms a zoomed view back out to the whole screen (UI thread). */
function fitView(viewport: DesktopViewport): void {
  "worklet";
  if (viewport.zoom.get() <= 1) return;
  // Same timing for both keeps the pan inside the shrinking content.
  const timing = { duration: 220 };
  viewport.zoom.set(withTiming(1, timing));
  viewport.panX.set(withTiming(0, timing));
  viewport.panY.set(withTiming(0, timing));
}

/** The zoom shown in the status bar, and fitting the view to the screen. */
export function useZoom(viewport: DesktopViewport) {
  const [zoomLevel, setZoomLevel] = useState(1);
  const fitToScreen = () => {
    scheduleOnUI(fitView, viewport);
    setZoomLevel(1);
  };
  return { zoomLevel, setZoomLevel, fitToScreen };
}

/** A resized screen (rotation, keyboard) keeps showing the same part (UI thread). */
function resizeView(viewport: DesktopViewport, size: Size): void {
  "worklet";
  const { box: previous, zoom, pan } = viewOf(viewport);
  viewport.box.set(size);
  if (previous.width <= 0 || previous.height <= 0) return;
  const scaled = {
    x: (pan.x * size.width) / previous.width,
    y: (pan.y * size.height) / previous.height,
  };
  setPan(viewport, clampPan(scaled, size, zoom));
}

/** The viewport follows the screen box's size. */
export function useScreenBox(viewport: DesktopViewport, box: Size): void {
  const { width, height } = box;
  useEffect(() => {
    scheduleOnUI(resizeView, viewport, { width, height });
  }, [width, height, viewport]);
}

/** The panel's body size as laid out natively. */
export function useArea() {
  const [area, setArea] = useState<Size>({ width: 0, height: 0 });
  const onLayout = (event: Pick<LayoutChangeEvent, "nativeEvent">) => {
    const { width, height } = event.nativeEvent.layout;
    setArea((current) =>
      current.width === width && current.height === height
        ? current
        : { width, height },
    );
  };
  return { area, onLayout };
}

/** Tells the host while the panel is full screen. */
export function useFullscreenReport(
  fullscreen: boolean,
  onFullscreenChange: ((fullscreen: boolean) => void) | undefined,
): void {
  useEffect(() => {
    if (!fullscreen || !onFullscreenChange) return;
    onFullscreenChange(true);
    return () => {
      onFullscreenChange(false);
    };
  }, [fullscreen, onFullscreenChange]);
}

interface ClipboardParts {
  client: Client;
  workspaceId: string;
  inject: Inject;
}

/** Pastes the phone's clipboard into the desktop (Ctrl+V). */
async function pasteFromDevice({
  client,
  workspaceId,
  inject,
}: ClipboardParts) {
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
}

/** Copies the desktop's clipboard to the phone. */
async function copyFromDesktop({ client, workspaceId }: ClipboardParts) {
  try {
    const { text } = await client.desktop.readClipboard(workspaceId);
    if (!text) {
      showToast({ title: "Desktop clipboard is empty", tone: "info" });
      return;
    }
    await Clipboard.setStringAsync(text);
    // Android 13+ confirms copies itself.
    if (Platform.OS !== "android" || Platform.Version < 33)
      showToast({ title: "Copied from desktop", tone: "success" });
  } catch {
    showToast({
      title: "Copy failed",
      message: "Unable to read the desktop clipboard.",
      tone: "error",
    });
  }
}

/** What the desktop menu offers and runs. */
export interface MenuParts extends ClipboardParts {
  viewer: DesktopViewerState;
  canControl: boolean;
  connected: boolean;
  zoomLevel: number;
  fitToScreen: () => void;
  retry: () => void;
  dismissKeyboard: () => void;
  /** Opens the logins of the desktop browser's active tab. */
  openLogins: () => void;
}

/** The desktop options: clipboard, logins, zoom, reconnect, start and stop. */
export function desktopMenu(parts: MenuParts) {
  const { viewer, workspaceId } = parts;
  const wanted = viewer.snapshot.wanted;
  const actions: NativeMenuAction[] = [
    {
      id: "paste",
      title: "Paste from clipboard",
      symbol: "doc.on.clipboard",
      disabled: !parts.canControl,
    },
    {
      id: "copy",
      title: "Copy desktop clipboard",
      symbol: "doc.on.doc",
      disabled: !parts.connected,
    },
    {
      id: "logins",
      title: "Logins",
      symbol: "person.badge.key",
      disabled: !parts.connected,
    },
    {
      id: "fit",
      title: "Fit to screen",
      symbol: "arrow.down.right.and.arrow.up.left",
      disabled: parts.zoomLevel <= 1,
    },
    {
      id: "reconnect",
      title: "Reconnect",
      symbol: "arrow.clockwise",
      disabled: !wanted,
    },
    wanted
      ? {
          id: "stop",
          title: "Stop desktop",
          symbol: "stop.circle",
          destructive: true,
        }
      : { id: "start", title: "Start desktop", symbol: "play.circle" },
  ];
  const run: Record<string, () => void> = {
    paste: () => void pasteFromDevice(parts),
    copy: () => void copyFromDesktop(parts),
    logins: () => {
      parts.dismissKeyboard();
      parts.openLogins();
    },
    fit: parts.fitToScreen,
    reconnect: parts.retry,
    stop: () => {
      parts.dismissKeyboard();
      void viewer.coordinator.close(workspaceId);
    },
    start: () => void viewer.coordinator.acquire(workspaceId),
  };
  return { actions, onSelect: (id: string) => run[id]?.() };
}
