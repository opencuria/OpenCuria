import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { AppState } from "react-native";
import {
  DESKTOP_CONNECTION_TIMEOUT_MS,
  createDesktopReconnectBackoff,
  createPausableTimer,
} from "@opencuria/chat-core/desktopSurface";
import type { WorkspaceToolProps } from "../types";
import {
  type DesktopCursorImage,
  type DesktopScreenHandle,
} from "./DesktopScreen";
import { useDesktopViewer } from "./desktopSession";
import type { Size } from "./pointerMath";
import { parseDesktopViewerMessage, pointerCommand } from "./viewerBridge";

export type ViewerStatus = "connecting" | "connected" | "disconnected";

/**
 * The KasmVNC viewer page of the panel, mirroring the webapp's
 * DesktopSurface: its single-use ticket, connection status, recovery with
 * backoff and the messages it posts (state, framebuffer size, cursor).
 */
export function useViewerPage({
  client,
  workspaceId,
  viewer,
  pointer,
  setFb,
}: {
  client: WorkspaceToolProps["client"];
  workspaceId: string;
  viewer: ReturnType<typeof useDesktopViewer>;
  /** The pointer, put on the remote screen when the viewer connects. */
  pointer: React.RefObject<{ x: number; y: number }>;
  setFb: React.Dispatch<React.SetStateAction<Size>>;
}) {
  const { coordinator, snapshot } = viewer;
  const [generation, setGeneration] = useState(0);
  const [viewerStatus, setViewerStatus] = useState<ViewerStatus>("connecting");
  const [recoveryError, setRecoveryError] = useState(false);
  const [cursor, setCursor] = useState<DesktopCursorImage | null>(null);
  const viewerStatusRef = useRef<ViewerStatus>("connecting");
  // A new viewer waits for the held lease; a mounted one rides out outages.
  const mountedRoute = useRef<string | null>(null);
  const proxyUrl =
    snapshot.ready ||
    (mountedRoute.current !== null && snapshot.route === mountedRoute.current)
      ? snapshot.route
      : null;
  mountedRoute.current = proxyUrl;
  const proxyUrlRef = useRef(proxyUrl);
  proxyUrlRef.current = proxyUrl;
  const viewerKey = `${proxyUrl}:${String(snapshot.revision)}:${String(generation)}`;
  // Each viewer page opens with its own single-use ticket (never a token).
  const [url, setUrl] = useState("");

  const setStatus = useCallback((status: ViewerStatus) => {
    viewerStatusRef.current = status;
    setViewerStatus(status);
  }, []);
  const recoveryPending = useRef(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    // Effects may re-run (Fast Refresh, StrictMode); mark mounted each time.
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const recovery = useMemo(() => {
    const markDisconnected = () => {
      if (!proxyUrlRef.current) return;
      timeout.cancel();
      setStatus("disconnected");
      backoff.schedule();
      if (AppState.currentState !== "active") backoff.pause();
    };
    const timeout = createPausableTimer(() => {
      if (viewerStatusRef.current !== "connected") markDisconnected();
    });
    const startTimeout = () => {
      if (!timeout.pending) timeout.start(DESKTOP_CONNECTION_TIMEOUT_MS);
      if (AppState.currentState !== "active") timeout.pause();
    };
    const reconnect = async () => {
      if (recoveryPending.current) return;
      recoveryPending.current = true;
      try {
        // Reconcile the lease before loading another viewer page.
        const remount = await coordinator.reconnect(
          workspaceId,
          Boolean(proxyUrlRef.current),
        );
        if (remount && mountedRef.current) setGeneration((value) => value + 1);
      } finally {
        recoveryPending.current = false;
        if (mountedRef.current && viewerStatusRef.current !== "connected")
          startTimeout();
      }
    };
    const backoff = createDesktopReconnectBackoff(
      () => {
        if (AppState.currentState !== "active") return;
        setStatus("connecting");
        setRecoveryError(false);
        void reconnect();
      },
      () => {
        setRecoveryError(true);
      },
    );
    return { timeout, backoff, startTimeout, markDisconnected };
  }, [coordinator, setStatus, workspaceId]);

  useEffect(
    () => () => {
      recovery.timeout.cancel();
      recovery.backoff.reset();
    },
    [recovery],
  );

  useEffect(() => {
    setUrl("");
    if (!proxyUrl) return;
    const controller = new AbortController();
    client.desktop
      .viewerUrl(
        workspaceId,
        proxyUrl,
        {
          viewer_client_id: coordinator.viewerClientId,
          intent_revision: snapshot.revision,
        },
        controller.signal,
      )
      .then((next) => {
        if (!controller.signal.aborted) setUrl(next);
      })
      .catch(() => {
        if (!controller.signal.aborted) recovery.markDisconnected();
      });
    return () => {
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the ticket is issued with the remount key
  }, [viewerKey]);

  useEffect(() => {
    setStatus("connecting");
    setCursor(null);
    recovery.timeout.cancel();
    if (url) recovery.startTimeout();
  }, [recovery, setStatus, url, viewerKey]);

  useEffect(() => {
    const subscription = AppState.addEventListener("change", (state) => {
      if (state === "active") {
        recovery.timeout.resume();
        recovery.backoff.resume();
      } else {
        recovery.timeout.pause();
        recovery.backoff.pause();
      }
    });
    return () => {
      subscription.remove();
    };
  }, [recovery]);

  const screenRef = useRef<DesktopScreenHandle>(null);
  const inject = useCallback((script: string) => {
    screenRef.current?.inject(script);
  }, []);

  const markConnected = () => {
    setStatus("connected");
    setRecoveryError(false);
    recovery.timeout.cancel();
    recovery.backoff.reset();
    // Put the remote pointer where the native cursor is.
    inject(pointerCommand(pointer.current.x, pointer.current.y, 0));
  };

  const onMessage = (data: string) => {
    const message = parseDesktopViewerMessage(data);
    if (!message) return;
    if (message.type === "state") {
      if (message.state === "connected") {
        if (viewerStatusRef.current !== "connected") markConnected();
      } else if (message.state === "disconnected") {
        // Before the first connection the load timeout decides.
        if (viewerStatusRef.current === "connected")
          recovery.markDisconnected();
      } else if (viewerStatusRef.current !== "connected") {
        setStatus("connecting");
        recovery.startTimeout();
      }
    } else if (message.type === "framebuffer") {
      // The canvas only takes input once it has a size.
      inject(pointerCommand(pointer.current.x, pointer.current.y, 0));
      setFb((current) =>
        current.width === message.width && current.height === message.height
          ? current
          : { width: message.width, height: message.height },
      );
    } else if (message.type === "cursor") {
      setCursor(
        message.image
          ? {
              uri: message.image,
              width: message.width,
              height: message.height,
              hotX: message.hotX,
              hotY: message.hotY,
            }
          : null,
      );
    }
  };

  const retry = () => {
    if (!proxyUrl) {
      void coordinator.acquire(workspaceId);
      return;
    }
    recovery.timeout.cancel();
    setRecoveryError(false);
    setStatus("connecting");
    recovery.backoff.retryNow();
    recovery.startTimeout();
  };

  /** The page loaded: it must connect before the load timeout. */
  const onLoadEnd = () => {
    if (viewerStatusRef.current !== "connected") recovery.startTimeout();
  };
  /** A connected page failed to load again: recover. */
  const onLoadError = () => {
    if (viewerStatusRef.current === "connected") recovery.markDisconnected();
  };

  return {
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
  };
}
