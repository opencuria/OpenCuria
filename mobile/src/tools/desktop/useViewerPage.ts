import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type Dispatch,
  type SetStateAction,
} from "react";
import { AppState } from "react-native";
import type { DesktopViewerSnapshot } from "@opencuria/chat-core/desktopViewer";
import type { WorkspaceToolProps } from "../types";
import type { DesktopScreenHandle } from "./DesktopScreen";
import { resumeDesktop, type DesktopViewerState } from "./desktopSession";
import type { Size } from "./pointerMath";
import type { PointerMirror } from "./pointerMirror";
import { ViewerConnection, type DesktopCursorImage } from "./viewerConnection";
import {
  parseDesktopViewerMessage,
  pointerCommand,
  type DesktopViewerMessage,
} from "./viewerBridge";

interface ViewerPageInput {
  client: WorkspaceToolProps["client"];
  workspaceId: string;
  viewer: DesktopViewerState;
  /** The pointer, put on the remote screen when the viewer connects. */
  pointer: PointerMirror;
  setFb: Dispatch<SetStateAction<Size>>;
}

/** A new viewer waits for the held lease; a mounted one rides out outages. */
function useViewerRoute(snapshot: DesktopViewerSnapshot): string | null {
  const [mounted, setMounted] = useState<string | null>(null);
  const route =
    snapshot.ready || (mounted !== null && snapshot.route === mounted)
      ? snapshot.route
      : null;
  if (route !== mounted) setMounted(route);
  return route;
}

/** The connection of one viewer identity and workspace (a store). */
function useConnection({ client, viewer, workspaceId }: ViewerPageInput) {
  const { coordinator } = viewer;
  const connection = useMemo(
    () =>
      new ViewerConnection({
        reconnect: (hasRoute) => coordinator.reconnect(workspaceId, hasRoute),
        foreground: () => AppState.currentState === "active",
      }),
    [coordinator, workspaceId],
  );
  useEffect(() => {
    connection.start();
    const subscription = AppState.addEventListener("change", (state) => {
      connection.foregroundChanged(state === "active");
    });
    return () => {
      subscription.remove();
      connection.stop();
    };
  }, [connection]);
  // Back again, a lost viewer does not wait for its next try.
  useEffect(() => {
    const recover = () => {
      if (!connection.recover()) resumeDesktop(coordinator, workspaceId);
    };
    const cleanups = [
      client.realtime.onReconnect(recover),
      client.realtime.on("runner:online", (event) => {
        if (event.workspace_id === workspaceId) recover();
      }),
    ];
    return () => {
      for (const cleanup of cleanups) cleanup();
    };
  }, [client, connection, coordinator, workspaceId]);
  return connection;
}

/** Each viewer page opens with its own single-use ticket (never a token). */
function useViewerTicket(
  { client, workspaceId, viewer }: ViewerPageInput,
  page: { proxyUrl: string | null; viewerKey: string },
  connection: ViewerConnection,
): string {
  const { coordinator, snapshot } = viewer;
  const { proxyUrl, viewerKey } = page;
  const revision = snapshot.revision;
  const [ticket, setTicket] = useState({ key: "", url: "" });
  useEffect(() => {
    if (!proxyUrl) return;
    const controller = new AbortController();
    const intent = {
      viewer_client_id: coordinator.viewerClientId,
      intent_revision: revision,
    };
    client.desktop
      .viewerUrl(workspaceId, proxyUrl, intent, controller.signal)
      .then((url) => {
        if (!controller.signal.aborted) setTicket({ key: viewerKey, url });
      })
      .catch(() => {
        if (!controller.signal.aborted) connection.markDisconnected();
      });
    return () => {
      controller.abort();
    };
  }, [
    client,
    workspaceId,
    coordinator,
    proxyUrl,
    revision,
    viewerKey,
    connection,
  ]);
  return ticket.key === viewerKey ? ticket.url : "";
}

/** The remote cursor image of a cursor message (null: the default arrow). */
function cursorImage(
  message: Extract<DesktopViewerMessage, { type: "cursor" }>,
): DesktopCursorImage | null {
  if (message.image === null) return null;
  const { image, width, height, hotX, hotY } = message;
  return { uri: image, width, height, hotX, hotY };
}

/** What the page posts: connection state, framebuffer size, cursor image. */
function handleMessage(
  data: string,
  connection: ViewerConnection,
  {
    inject,
    pointer,
    setFb,
  }: Pick<ViewerPageInput, "pointer" | "setFb"> & {
    inject: (script: string) => void;
  },
): void {
  const message = parseDesktopViewerMessage(data);
  // Put the remote pointer where the native cursor is (the canvas only takes
  // input once it has a size).
  const syncPointer = () => {
    inject(pointerCommand(pointer.x, pointer.y, 0));
  };
  if (message?.type === "state") {
    if (connection.report(message.state)) syncPointer();
  } else if (message?.type === "framebuffer") {
    syncPointer();
    const { width, height } = message;
    setFb((current) =>
      current.width === width && current.height === height
        ? current
        : { width, height },
    );
  } else if (message?.type === "cursor") {
    connection.showCursor(cursorImage(message));
  }
}

/**
 * The KasmVNC viewer page of the panel, mirroring the webapp's
 * DesktopSurface: its single-use ticket, connection status, recovery with
 * backoff and the messages it posts (state, framebuffer size, cursor).
 */
export function useViewerPage(input: ViewerPageInput) {
  const { viewer, workspaceId } = input;
  const proxyUrl = useViewerRoute(viewer.snapshot);
  const connection = useConnection(input);
  const state = useSyncExternalStore(
    connection.subscribe,
    connection.getSnapshot,
    connection.getSnapshot,
  );
  useLayoutEffect(() => {
    connection.followRoute(proxyUrl);
  }, [connection, proxyUrl]);
  const viewerKey = `${String(proxyUrl)}:${String(viewer.snapshot.revision)}:${String(state.generation)}`;
  const url = useViewerTicket(input, { proxyUrl, viewerKey }, connection);
  useEffect(() => {
    connection.pageChanged(url !== "");
  }, [connection, url, viewerKey]);
  const screenRef = useRef<DesktopScreenHandle>(null);
  const inject = useCallback((script: string) => {
    screenRef.current?.inject(script);
  }, []);
  return {
    ...{ proxyUrl, viewerKey, url, screenRef, inject },
    viewerStatus: state.status,
    recoveryError: state.recoveryError,
    cursor: state.cursor,
    onMessage: (data: string) => {
      handleMessage(data, connection, { ...input, inject });
    },
    onLoadEnd: () => {
      connection.loaded();
    },
    onLoadError: () => {
      connection.loadFailed();
    },
    retry: () => {
      if (proxyUrl) connection.retry();
      else void viewer.coordinator.acquire(workspaceId);
    },
  };
}
