import {
  DESKTOP_CONNECTION_TIMEOUT_MS,
  createDesktopReconnectBackoff,
  createPausableTimer,
} from "@opencuria/chat-core/desktopSurface";
import { ExternalStore } from "../../state/externalStore";
import type { DesktopViewerMessage } from "./viewerBridge";

export type ViewerStatus = "connecting" | "connected" | "disconnected";

/** Remote cursor image reported by the viewer, in framebuffer pixels. */
export interface DesktopCursorImage {
  uri: string;
  width: number;
  height: number;
  hotX: number;
  hotY: number;
}

export interface ViewerConnectionState {
  status: ViewerStatus;
  /** The desktop stays away: tries go on slowly, the user may try now. */
  recoveryError: boolean;
  /** Bumped when recovery needs a fresh viewer page. */
  generation: number;
  cursor: DesktopCursorImage | null;
}

interface ViewerConnectionParts {
  /** Reconciles the lease; true when a fresh viewer page must load. */
  reconnect: (hasRoute: boolean) => Promise<boolean>;
  /** OpenCuria is in the foreground: timers only run then. */
  foreground: () => boolean;
}

/**
 * The viewer page's connection, read by React as an external store: its
 * status, the load timeout and recovery with backoff (the webapp's
 * DesktopSurface rules). Recovery only runs while the viewer route is known
 * and between `start` and `stop`.
 */
export class ViewerConnection extends ExternalStore<ViewerConnectionState> {
  private route: string | null = null;
  private recovering = false;
  private active = false;
  private readonly timeout = createPausableTimer(() => {
    if (this.status !== "connected") this.markDisconnected();
  });
  private readonly backoff = createDesktopReconnectBackoff(
    () => {
      if (!this.parts.foreground()) return;
      this.set({ status: "connecting", recoveryError: false });
      void this.reconnect();
    },
    () => {
      this.set({ recoveryError: true });
    },
  );

  constructor(private readonly parts: ViewerConnectionParts) {
    super({
      status: "connecting",
      recoveryError: false,
      generation: 0,
      cursor: null,
    });
  }

  get status(): ViewerStatus {
    return this.getSnapshot().status;
  }

  start(): void {
    this.active = true;
  }

  stop(): void {
    this.active = false;
    this.timeout.cancel();
    this.backoff.reset();
  }

  /** The viewer route of the page on screen (null before the lease is held). */
  followRoute(route: string | null): void {
    this.route = route;
  }

  /** The page stopped answering: reconnect with backoff. */
  markDisconnected(): void {
    if (!this.route) return;
    this.timeout.cancel();
    this.set({ status: "disconnected" });
    this.backoff.schedule();
    if (!this.parts.foreground()) this.backoff.pause();
  }

  /** A new viewer page (or none): it must connect before the load timeout. */
  pageChanged(hasPage: boolean): void {
    this.set({ status: "connecting", cursor: null });
    this.timeout.cancel();
    if (hasPage) this.startTimeout();
  }

  /** What the page reports; true when it just connected. */
  report(
    state: Extract<DesktopViewerMessage, { type: "state" }>["state"],
  ): boolean {
    const connected = this.status === "connected";
    if (state === "connected") {
      if (connected) return false;
      this.set({ status: "connected", recoveryError: false });
      this.timeout.cancel();
      this.backoff.reset();
      return true;
    }
    // Before the first connection the load timeout decides.
    if (state === "disconnected") {
      if (connected) this.markDisconnected();
    } else if (!connected) {
      this.set({ status: "connecting" });
      this.startTimeout();
    }
    return false;
  }

  showCursor(cursor: DesktopCursorImage | null): void {
    this.set({ cursor });
  }

  /** The user retries now instead of waiting for the backoff. */
  retry(): void {
    this.timeout.cancel();
    this.set({ status: "connecting", recoveryError: false });
    this.backoff.retryNow();
    this.startTimeout();
  }

  /** The server or the runner is back: a lost page tries now; true if so. */
  recover(): boolean {
    if (!this.route || this.status === "connected") return false;
    this.retry();
    return true;
  }

  /** The page loaded: it must connect before the load timeout. */
  loaded(): void {
    if (this.status !== "connected") this.startTimeout();
  }

  /** A connected page failed to load again: recover. */
  loadFailed(): void {
    if (this.status === "connected") this.markDisconnected();
  }

  /** Timers pause in the background and resume in the foreground. */
  foregroundChanged(foreground: boolean): void {
    if (foreground) {
      this.timeout.resume();
      this.backoff.resume();
    } else {
      this.timeout.pause();
      this.backoff.pause();
    }
  }

  private startTimeout(): void {
    if (!this.timeout.pending)
      this.timeout.start(DESKTOP_CONNECTION_TIMEOUT_MS);
    if (!this.parts.foreground()) this.timeout.pause();
  }

  private async reconnect(): Promise<void> {
    if (this.recovering) return;
    this.recovering = true;
    try {
      // Reconcile the lease before loading another viewer page.
      const remount = await this.parts.reconnect(Boolean(this.route));
      if (remount && this.active)
        this.set({ generation: this.getSnapshot().generation + 1 });
    } finally {
      this.recovering = false;
      if (this.active && this.status !== "connected") this.startTimeout();
    }
  }
}
