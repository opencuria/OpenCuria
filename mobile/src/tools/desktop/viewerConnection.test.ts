import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DESKTOP_CONNECTION_TIMEOUT_MS } from "@opencuria/chat-core/desktopSurface";
import { ViewerConnection } from "./viewerConnection";

function connection(reconnect = vi.fn(() => Promise.resolve(true))) {
  const viewer = new ViewerConnection({ reconnect, foreground: () => true });
  viewer.start();
  viewer.followRoute("/ws/desktop/ws/");
  return { viewer, reconnect };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("ViewerConnection", () => {
  it("connects once and reconnects after the page drops", async () => {
    const { viewer, reconnect } = connection();
    viewer.pageChanged(true);
    expect(viewer.report("connected")).toBe(true);
    expect(viewer.report("connected")).toBe(false);
    expect(viewer.status).toBe("connected");

    viewer.report("disconnected");
    expect(viewer.status).toBe("disconnected");
    await vi.runOnlyPendingTimersAsync();
    expect(reconnect).toHaveBeenCalledWith(true);
    // The lease asked for a fresh page.
    expect(viewer.getSnapshot()).toMatchObject({
      status: "connecting",
      generation: 1,
    });
  });

  it("times out a page that never connects", () => {
    const { viewer } = connection();
    viewer.pageChanged(true);
    viewer.report("connecting");
    vi.advanceTimersByTime(DESKTOP_CONNECTION_TIMEOUT_MS);
    expect(viewer.status).toBe("disconnected");
  });

  it("does not recover without a route and keeps the cursor per page", () => {
    const { viewer } = connection();
    viewer.followRoute(null);
    viewer.markDisconnected();
    expect(viewer.status).toBe("connecting");

    viewer.showCursor({ uri: "data:", width: 1, height: 1, hotX: 0, hotY: 0 });
    viewer.pageChanged(false);
    expect(viewer.getSnapshot().cursor).toBeNull();
  });

  it("retries now and recovers a connected page that fails to load", () => {
    const { viewer } = connection();
    viewer.pageChanged(true);
    viewer.report("connected");
    viewer.loadFailed();
    expect(viewer.status).toBe("disconnected");
    viewer.retry();
    expect(viewer.getSnapshot()).toMatchObject({
      status: "connecting",
      recoveryError: false,
    });
    viewer.stop();
  });

  it("keeps trying slowly, and at once when the server is back", async () => {
    const { viewer, reconnect } = connection(
      vi.fn(() => Promise.resolve(false)),
    );
    viewer.pageChanged(true);
    viewer.report("connected");
    expect(viewer.recover()).toBe(false);

    viewer.report("disconnected");
    // Three quick tries, each followed by the load timeout.
    await vi.advanceTimersByTimeAsync(
      7_000 + 3 * DESKTOP_CONNECTION_TIMEOUT_MS,
    );
    expect(reconnect).toHaveBeenCalledTimes(3);
    expect(viewer.getSnapshot()).toMatchObject({
      status: "disconnected",
      recoveryError: true,
    });
    await vi.advanceTimersByTimeAsync(30_000);
    expect(reconnect).toHaveBeenCalledTimes(4);

    await vi.advanceTimersByTimeAsync(DESKTOP_CONNECTION_TIMEOUT_MS);
    expect(viewer.getSnapshot().recoveryError).toBe(true);
    expect(viewer.recover()).toBe(true);
    await vi.advanceTimersByTimeAsync(0);
    expect(reconnect).toHaveBeenCalledTimes(5);
    expect(viewer.getSnapshot()).toMatchObject({
      status: "connecting",
      recoveryError: false,
    });

    viewer.followRoute(null);
    expect(viewer.recover()).toBe(false);
    viewer.stop();
  });
});
