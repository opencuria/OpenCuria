import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createDesktopViewerCoordinator,
  type DesktopStatus,
  type DesktopViewerIntent,
} from "../src/desktopViewer";
import { buildDesktopStatus } from "../src/desktopViewer.fixtures";

/** How long a released viewer intent waits for a replacement (chat-core desktopViewer.ts). */
const RELEASE_GRACE_MS = 1_500;

/** How long a desktop start may take before the viewer gives up (desktopViewer.ts). */
const DESKTOP_STARTUP_MS = 30_000;

const VIEWER = "11111111-2222-4333-8444-555555555555";

function heldStatus(revision: number, extra: Partial<DesktopStatus> = {}) {
  return buildDesktopStatus({
    active: true,
    proxy_url: "/ws/desktop/ws/",
    viewer_held: true,
    computer_use_active: false,
    viewer_lease_state: "held",
    revision,
    epoch: "epoch-1",
    ...extra,
  });
}

function transport(status: (intent: number) => DesktopStatus) {
  let revision = 0;
  const calls: { action: string; intent?: DesktopViewerIntent }[] = [];
  return {
    calls,
    port: {
      start: vi.fn((_id: string, intent: DesktopViewerIntent) => {
        revision = intent.intent_revision;
        calls.push({ action: "start", intent });
        return Promise.resolve({ task_id: "start" });
      }),
      stop: vi.fn((_id: string, intent: DesktopViewerIntent) => {
        calls.push({ action: "stop", intent });
        return Promise.resolve({ task_id: "stop" });
      }),
      renew: vi.fn((_id: string, intent: DesktopViewerIntent) => {
        calls.push({ action: "renew", intent });
        return Promise.resolve(status(revision));
      }),
      status: vi.fn(() => {
        calls.push({ action: "status" });
        return Promise.resolve(status(revision));
      }),
    },
  };
}

async function settle() {
  for (let index = 0; index < 5; index += 1) await Promise.resolve();
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("desktop viewer coordinator", () => {
  it("starts an intent and exposes an immutable ready snapshot", async () => {
    const { port, calls } = transport((revision) => heldStatus(revision));
    const coordinator = createDesktopViewerCoordinator({
      transport: port,
      viewerClientId: VIEWER,
    });
    const listener = vi.fn();
    coordinator.subscribe("ws", listener);
    coordinator.retain("ws", {});
    const before = coordinator.snapshot("ws");
    expect(before).toBe(coordinator.snapshot("ws"));
    expect(Object.isFrozen(before)).toBe(true);

    await coordinator.acquire("ws");
    await settle();

    const snapshot = coordinator.snapshot("ws");
    expect(snapshot).not.toBe(before);
    expect(snapshot).toMatchObject({
      ready: true,
      wanted: true,
      connecting: false,
      leaseState: "held",
      route: "/ws/desktop/ws/",
      startupFailed: false,
      revision: 1,
    });
    expect(calls[0]).toEqual({
      action: "start",
      intent: { viewer_client_id: VIEWER, intent_revision: 1 },
    });
    expect(coordinator.intent("ws")).toEqual({
      viewer_client_id: VIEWER,
      intent_revision: 1,
    });
    // Changes are coalesced per microtask.
    expect(listener).toHaveBeenCalled();
    expect(listener.mock.calls.length).toBeLessThan(5);
  });

  it("renews a held lease and re-acquires an expired one with a newer revision", async () => {
    let expireFirstIntent = false;
    const { port } = transport((revision) =>
      heldStatus(revision, {
        viewer_lease_state:
          expireFirstIntent && revision === 1 ? "expired" : "held",
      }),
    );
    const coordinator = createDesktopViewerCoordinator({ transport: port });
    coordinator.retain("ws", {});
    await coordinator.acquire("ws");
    await settle();

    await vi.advanceTimersByTimeAsync(45_000);
    expect(port.renew).toHaveBeenCalledWith(
      "ws",
      { viewer_client_id: coordinator.viewerClientId, intent_revision: 1 },
      expect.any(AbortSignal),
    );

    expireFirstIntent = true;
    await coordinator.refresh("ws");
    await settle();
    expect(port.start).toHaveBeenLastCalledWith(
      "ws",
      { viewer_client_id: coordinator.viewerClientId, intent_revision: 2 },
      expect.any(AbortSignal),
    );
    expect(port.start).toHaveBeenCalledTimes(2);
    expect(coordinator.snapshot("ws")).toMatchObject({
      ready: true,
      revision: 2,
    });
  });

  it("sends the tombstone after the release grace unless re-retained", async () => {
    const { port } = transport((revision) => heldStatus(revision));
    const coordinator = createDesktopViewerCoordinator({ transport: port });
    const first = {};
    coordinator.retain("ws", first);
    await coordinator.acquire("ws");
    await settle();

    void coordinator.release("ws", first);
    coordinator.retain("ws", {});
    await vi.advanceTimersByTimeAsync(RELEASE_GRACE_MS + 10);
    expect(port.stop).not.toHaveBeenCalled();

    const owner = {};
    const coordinator2 = createDesktopViewerCoordinator({ transport: port });
    coordinator2.retain("ws", owner);
    await coordinator2.acquire("ws");
    await settle();
    const released = coordinator2.release("ws", owner);
    await vi.advanceTimersByTimeAsync(RELEASE_GRACE_MS + 10);
    await expect(released).resolves.toBe(true);
    expect(port.stop).toHaveBeenCalledWith("ws", {
      viewer_client_id: coordinator2.viewerClientId,
      intent_revision: 1,
    });
    expect(coordinator2.snapshot("ws")).toMatchObject({
      wanted: false,
      ready: false,
      route: null,
    });
  });

  it("reports a startup that never becomes ready as failed", async () => {
    const { port } = transport((revision) =>
      heldStatus(revision, { active: false, proxy_url: null }),
    );
    const coordinator = createDesktopViewerCoordinator({ transport: port });
    coordinator.retain("ws", {});
    await coordinator.acquire("ws");
    await vi.advanceTimersByTimeAsync(DESKTOP_STARTUP_MS + 1_000);
    const snapshot = coordinator.snapshot("ws");
    expect(snapshot.startupFailed).toBe(true);
    expect(snapshot.ready).toBe(false);
    expect(snapshot.route).toBeNull();
    expect(snapshot.error).toMatch(/could not be confirmed/);
  });

  it("reconnects: restores a wanted intent or confirms a mounted viewer", async () => {
    const { port } = transport((revision) => heldStatus(revision));
    const coordinator = createDesktopViewerCoordinator({ transport: port });
    coordinator.retain("ws", {});
    await coordinator.acquire("ws");
    await settle();

    await expect(coordinator.reconnect("ws", true)).resolves.toBe(true);
    expect(port.renew).toHaveBeenCalledTimes(1);

    const start = vi.fn(() => Promise.resolve());
    await expect(coordinator.reconnect("ws", false, start)).resolves.toBe(
      false,
    );
    expect(start).toHaveBeenCalledTimes(1);

    await coordinator.close("ws");
    start.mockClear();
    await coordinator.reconnect("ws", false, start);
    expect(start).not.toHaveBeenCalled();
  });

  it.each([
    ["is back", heldStatus(1), true],
    ["is gone", heldStatus(1, { active: false, proxy_url: null }), false],
  ])(
    "reconnects by the newest report when an event overtakes its request: the desktop %s",
    async (_name, newest, remount) => {
      const { port } = transport((revision) => heldStatus(revision));
      const coordinator = createDesktopViewerCoordinator({ transport: port });
      coordinator.retain("ws", {});
      await coordinator.acquire("ws");
      await settle();

      const answers: ((status: DesktopStatus) => void)[] = [];
      port.status.mockImplementation(
        () => new Promise((resolve) => answers.push(resolve)),
      );
      const reconnected = coordinator.reconnect("ws", true);
      await vi.waitFor(() => {
        expect(answers).toHaveLength(1);
      });
      // The runner announces the desktop while the first request is on its way.
      const announced = coordinator.refresh("ws");
      await vi.advanceTimersByTimeAsync(0);
      expect(answers).toHaveLength(2);
      answers[0]?.(heldStatus(1));
      await settle();
      answers[1]?.(newest);

      await expect(announced).resolves.toEqual(newest);
      await expect(reconnected).resolves.toBe(remount);
    },
  );

  it("does not reconnect a desktop that is stopped meanwhile, though others keep it on", async () => {
    const { port } = transport((revision) => heldStatus(revision));
    const coordinator = createDesktopViewerCoordinator({ transport: port });
    coordinator.retain("ws", {});
    await coordinator.acquire("ws");
    await settle();

    let answer: (status: DesktopStatus) => void = () => undefined;
    port.status.mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    port.status.mockClear();
    const reconnected = coordinator.reconnect("ws", true);
    await vi.waitFor(() => {
      expect(port.status).toHaveBeenCalledTimes(1);
    });
    await coordinator.close("ws");
    answer(heldStatus(1));

    await expect(reconnected).resolves.toBe(false);
  });

  it("resumes a start that failed while the server was away", async () => {
    const { port } = transport((revision) => heldStatus(revision));
    const coordinator = createDesktopViewerCoordinator({ transport: port });
    const away = new Error("offline");
    port.start.mockRejectedValue(away);
    port.status.mockRejectedValue(away);
    coordinator.retain("ws", {});
    await coordinator.acquire("ws");
    await vi.advanceTimersByTimeAsync(DESKTOP_STARTUP_MS + 1_000);
    expect(coordinator.snapshot("ws").startupFailed).toBe(true);

    const back = transport((revision) => heldStatus(revision)).port;
    port.start.mockImplementation(back.start);
    port.status.mockImplementation(back.status);
    await coordinator.resume("ws");
    expect(coordinator.snapshot("ws")).toMatchObject({
      ready: true,
      startupFailed: false,
    });
  });

  it("resumes a held viewer by asking for its state, not by a start", async () => {
    const { port } = transport((revision) => heldStatus(revision));
    const coordinator = createDesktopViewerCoordinator({ transport: port });
    coordinator.retain("ws", {});
    await coordinator.acquire("ws");
    port.status.mockRejectedValueOnce(new Error("offline"));
    await coordinator.refresh("ws");
    expect(coordinator.snapshot("ws").ready).toBe(false);

    await coordinator.resume("ws");
    expect(coordinator.snapshot("ws")).toMatchObject({
      ready: true,
      error: null,
    });
    expect(port.start).toHaveBeenCalledOnce();

    // Nor does it start a desktop nobody asked for.
    await coordinator.close("ws");
    await coordinator.resume("ws");
    expect(port.start).toHaveBeenCalledOnce();
  });
});

describe("desktop viewer close", () => {
  /** A coordinator holding a ready intent whose stop request waits. */
  async function closing() {
    const { port } = transport((revision) => heldStatus(revision));
    const coordinator = createDesktopViewerCoordinator({ transport: port });
    coordinator.retain("ws", {});
    await coordinator.acquire("ws");
    await settle();
    let answer!: { resolve: () => void; reject: (error: Error) => void };
    port.stop.mockReturnValueOnce(
      new Promise((resolve, reject) => {
        answer = {
          resolve: () => {
            resolve({ task_id: "stop" });
          },
          reject,
        };
      }),
    );
    return { port, coordinator, closed: coordinator.close("ws"), answer };
  }

  it("leaves an intent started while the tombstone was on its way alone", async () => {
    const { port, coordinator, closed, answer } = await closing();
    await coordinator.acquire("ws");
    await settle();
    const observed = port.status.mock.calls.length;
    answer.resolve();
    await expect(closed).resolves.toBe(true);
    expect(port.status.mock.calls.length).toBe(observed);
    expect(coordinator.snapshot("ws")).toMatchObject({
      wanted: true,
      ready: true,
      revision: 2,
    });
  });

  it("retries a failed tombstone, but never once a newer intent exists", async () => {
    const failed = await closing();
    failed.answer.reject(new Error("offline"));
    await expect(failed.closed).resolves.toBe(false);
    expect(failed.coordinator.snapshot("ws").error).toBe("offline");
    await vi.advanceTimersByTimeAsync(46_000);
    expect(failed.port.stop).toHaveBeenCalledTimes(2);
    expect(failed.port.stop).toHaveBeenLastCalledWith("ws", {
      viewer_client_id: failed.coordinator.viewerClientId,
      intent_revision: 1,
    });

    const superseded = await closing();
    await superseded.coordinator.acquire("ws");
    superseded.answer.reject(new Error("offline"));
    await expect(superseded.closed).resolves.toBe(false);
    expect(superseded.coordinator.snapshot("ws")).toMatchObject({
      wanted: true,
      error: null,
    });
    await vi.advanceTimersByTimeAsync(46_000);
    expect(superseded.port.stop).toHaveBeenCalledTimes(1);

    const reacquired = await closing();
    reacquired.answer.reject(new Error("offline"));
    await expect(reacquired.closed).resolves.toBe(false);
    await reacquired.coordinator.acquire("ws");
    await vi.advanceTimersByTimeAsync(46_000);
    expect(reacquired.port.stop).toHaveBeenCalledTimes(1);

    // Another surface of this viewer reported a newer intent meanwhile.
    const reported = await closing();
    reported.answer.reject(new Error("offline"));
    await expect(reported.closed).resolves.toBe(false);
    reported.port.status.mockReturnValueOnce(Promise.resolve(heldStatus(5)));
    await reported.coordinator.refresh("ws");
    await vi.advanceTimersByTimeAsync(46_000);
    expect(reported.port.stop).toHaveBeenCalledTimes(1);
  });
});
