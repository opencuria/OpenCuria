import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  buildDesktopViewerUrl,
  computerUseRunId,
  createDesktopReconnectBackoff,
  createPausableTimer,
  parseDesktopConnectionStatus,
  workspaceDesktopSize,
} from "../src/desktopSurface";
import {
  DEFAULT_DESKTOP_HEIGHT,
  DEFAULT_DESKTOP_WIDTH,
} from "../src/workspaceCreation";

const VIEWER = "11111111-2222-4333-8444-555555555555";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("viewer URL and size", () => {
  it("opens the viewer with a ticket and the viewer intent only", () => {
    const url = new URL(
      buildDesktopViewerUrl("https://curia.test", "/ws/desktop/ws/", "t:k", {
        viewer_client_id: VIEWER,
        intent_revision: 4,
      }),
    );
    expect(url.origin + url.pathname).toBe("https://curia.test/ws/desktop/ws/");
    expect(url.searchParams.get("ticket")).toBe("t:k");
    expect(url.searchParams.get("resize")).toBe("scale");
    expect(url.searchParams.get("viewer_client_id")).toBe(VIEWER);
    expect(url.searchParams.get("intent_revision")).toBe("4");
    // The proxy derives the WebSocket path; no credential is ever in a URL.
    expect(url.searchParams.has("path")).toBe(false);
    expect(url.searchParams.has("token")).toBe(false);
  });

  it("associates no viewer for observers and keeps the proxy's query", () => {
    const url = buildDesktopViewerUrl(
      "",
      "/ws/desktop/ws-1/?a=1&ticket=old",
      "tkt",
    );
    expect(url).not.toContain("viewer_client_id");
    const params = new URL(url, "https://curia.test").searchParams;
    expect(params.get("a")).toBe("1");
    expect(params.getAll("ticket")).toEqual(["tkt"]);
  });

  it("uses the workspace framebuffer, else the defaults", () => {
    expect(
      workspaceDesktopSize({ desktop_width: 1280, desktop_height: 800 }),
    ).toEqual({ width: 1280, height: 800 });
    expect(workspaceDesktopSize(null)).toEqual({
      width: DEFAULT_DESKTOP_WIDTH,
      height: DEFAULT_DESKTOP_HEIGHT,
    });
  });
});

describe("connection status messages", () => {
  it("accepts only supported KasmVNC connection status messages", () => {
    for (const status of ["connected", "disconnected", "connecting"]) {
      expect(
        parseDesktopConnectionStatus({
          action: "connection_state",
          value: status,
        }),
      ).toBe(status);
    }
    expect(
      parseDesktopConnectionStatus({ action: "other", value: "connected" }),
    ).toBeNull();
    expect(
      parseDesktopConnectionStatus({
        action: "connection_state",
        value: "connected\ntoken",
      }),
    ).toBeNull();
    expect(
      parseDesktopConnectionStatus({ action: "connection_state", value: 1 }),
    ).toBeNull();
    expect(parseDesktopConnectionStatus(null)).toBeNull();
    expect(parseDesktopConnectionStatus("connected")).toBeNull();
  });
});

describe("pausable timer", () => {
  it("keeps the remaining time while paused", () => {
    const done = vi.fn();
    const timer = createPausableTimer(done);
    expect(timer.pending).toBe(false);
    timer.start(1_000);
    vi.advanceTimersByTime(400);
    timer.pause();
    expect(timer.pending).toBe(true);
    vi.advanceTimersByTime(5_000);
    expect(done).not.toHaveBeenCalled();
    timer.resume();
    vi.advanceTimersByTime(599);
    expect(done).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(done).toHaveBeenCalledOnce();
    expect(timer.pending).toBe(false);
  });

  it("restarts on start, ignores idle pause and resume and cancels", () => {
    const done = vi.fn();
    const timer = createPausableTimer(done);
    timer.pause();
    timer.resume();
    expect(timer.pending).toBe(false);
    timer.start(1_000);
    vi.advanceTimersByTime(900);
    timer.start(1_000);
    vi.advanceTimersByTime(900);
    expect(done).not.toHaveBeenCalled();
    // Resuming a running timer does not schedule it twice.
    timer.resume();
    vi.advanceTimersByTime(100);
    expect(done).toHaveBeenCalledOnce();
    timer.start(-5);
    timer.cancel();
    vi.advanceTimersByTime(2_000);
    expect(done).toHaveBeenCalledOnce();
    expect(timer.pending).toBe(false);
  });
});

describe("reconnect backoff", () => {
  it("retries three times with growing pauses, then slowly", () => {
    const retry = vi.fn();
    const exhausted = vi.fn();
    const recovery = createDesktopReconnectBackoff(retry, exhausted);

    recovery.schedule();
    expect(recovery.attempts).toBe(1);
    vi.advanceTimersByTime(999);
    expect(retry).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(retry).toHaveBeenCalledTimes(1);

    recovery.schedule();
    expect(recovery.attempts).toBe(2);
    vi.advanceTimersByTime(2_000);
    expect(retry).toHaveBeenCalledTimes(2);

    recovery.schedule();
    expect(recovery.attempts).toBe(3);
    vi.advanceTimersByTime(4_000);
    expect(retry).toHaveBeenCalledTimes(3);

    for (const round of [1, 2]) {
      recovery.schedule();
      expect(exhausted).toHaveBeenCalledTimes(round);
      expect(recovery.attempts).toBe(3);
      vi.advanceTimersByTime(29_999);
      expect(retry).toHaveBeenCalledTimes(2 + round);
      vi.advanceTimersByTime(1);
      expect(retry).toHaveBeenCalledTimes(3 + round);
    }
  });

  it("schedules one retry at a time and pauses while hidden", () => {
    const retry = vi.fn();
    const recovery = createDesktopReconnectBackoff(retry, vi.fn());
    recovery.schedule();
    recovery.schedule();
    expect(recovery.attempts).toBe(1);
    recovery.pause();
    vi.advanceTimersByTime(10_000);
    expect(retry).not.toHaveBeenCalled();
    recovery.resume();
    vi.advanceTimersByTime(1_000);
    expect(retry).toHaveBeenCalledOnce();
  });

  it("starts over after a reset or a manual retry", () => {
    const retry = vi.fn();
    const exhausted = vi.fn();
    const recovery = createDesktopReconnectBackoff(retry, exhausted);
    recovery.schedule();
    recovery.schedule();
    recovery.reset();
    expect(recovery.attempts).toBe(0);
    vi.advanceTimersByTime(10_000);
    expect(retry).not.toHaveBeenCalled();
    recovery.schedule();
    recovery.retryNow();
    expect(retry).toHaveBeenCalledOnce();
    expect(recovery.attempts).toBe(0);
    vi.advanceTimersByTime(10_000);
    expect(retry).toHaveBeenCalledOnce();
    expect(exhausted).not.toHaveBeenCalled();
  });
});

describe("computerUseRunId", () => {
  it("names the Computer Use run and nothing else", () => {
    expect(
      computerUseRunId({
        agent: "ComputerUse",
        subtask_id: "t1",
        child_session_id: "c1",
      }),
    ).toBe("c1");
    expect(
      computerUseRunId({
        agent: "computeruse",
        subtask_id: "t1",
        child_session_id: "",
      }),
    ).toBe("t1");
    expect(computerUseRunId({ agent: "computeruse", subtask_id: "t1" })).toBe(
      "t1",
    );
    expect(computerUseRunId({ agent: "explore", subtask_id: "t1" })).toBeNull();
    expect(computerUseRunId({ agent: null, subtask_id: "t1" })).toBeNull();
  });
});
