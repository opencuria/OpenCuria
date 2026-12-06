import type { ViewerStatus } from "./viewerConnection";

/** What the panel knows about the desktop's connection. */
export interface ConnectionFacts {
  /** Nobody wants the desktop and it is not starting. */
  stopped: boolean;
  /** Starting the desktop failed, with the server's reason if any. */
  startupFailed: boolean;
  startupError: string | null;
  /** Reconnecting gave up. */
  recoveryError: boolean;
  connected: boolean;
  computerUseActive: boolean;
  viewerStatus: ViewerStatus;
  /** The viewer route, once the lease is held. */
  proxyUrl: string | null;
}

export type StatusTone = "muted" | "danger" | "warning" | "success";

/** The status bar's label and dot. */
export interface DesktopStatus {
  label: string;
  tone: StatusTone;
  /** Still on its way: a spinner shows next to the label. */
  busy: boolean;
}

function failed(facts: ConnectionFacts): boolean {
  return facts.startupFailed || facts.recoveryError;
}

/** Waiting for the page: starting, connecting or reconnecting. */
function waitingStatus({
  viewerStatus,
  proxyUrl,
}: ConnectionFacts): DesktopStatus {
  if (viewerStatus === "disconnected")
    return { label: "Reconnecting…", tone: "warning", busy: true };
  return {
    label: proxyUrl ? "Connecting…" : "Starting…",
    tone: "muted",
    busy: true,
  };
}

export function desktopStatus(facts: ConnectionFacts): DesktopStatus {
  if (facts.stopped) return { label: "Stopped", tone: "muted", busy: false };
  if (failed(facts))
    return { label: "Unavailable", tone: "danger", busy: false };
  if (!facts.connected) return waitingStatus(facts);
  return facts.computerUseActive
    ? { label: "Computer Use is in control", tone: "warning", busy: false }
    : { label: "Connected", tone: "success", busy: false };
}

/** A message over the screen while it shows no desktop. */
export type ScreenNotice =
  | { kind: "stopped"; title: string }
  | { kind: "failed"; title: string; detail: string | undefined }
  | { kind: "connecting"; title: string };

function connectingTitle({ viewerStatus, proxyUrl }: ConnectionFacts): string {
  if (viewerStatus === "disconnected")
    return "Desktop disconnected. Reconnecting…";
  return proxyUrl ? "Connecting to desktop…" : "Starting desktop…";
}

export function screenNotice(facts: ConnectionFacts): ScreenNotice | null {
  if (facts.stopped) return { kind: "stopped", title: "Desktop stopped" };
  if (failed(facts))
    return {
      kind: "failed",
      title: "Desktop connection failed",
      detail: facts.startupFailed
        ? (facts.startupError ?? undefined)
        : undefined,
    };
  if (!facts.connected)
    return { kind: "connecting", title: connectingTitle(facts) };
  return null;
}
